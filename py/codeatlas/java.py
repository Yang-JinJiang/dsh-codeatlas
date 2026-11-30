"""Java / Spring 解析器。

目标不是完整的 Java 语义分析（那需要编译器），而是在"确定性优先"的原则下
抽出够用的骨架：类、注入关系、路由、方法调用、SQL 表。

所有结果都带 file:line 证据。解析不了就记入 unresolved，不猜。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .model import (
    CONF_EXACT,
    CONF_HEURISTIC,
    CONF_STRONG,
    EDGE_CALLS,
    EDGE_INJECTS,
    EDGE_READS,
    EDGE_ROUTE_HANDLER,
    EDGE_WRITES,
    Evidence,
    Graph,
    KIND_CONTROLLER,
    KIND_MAPPER,
    KIND_METHOD,
    KIND_ROUTE,
    KIND_SERVICE,
    KIND_TABLE,
    KIND_UNKNOWN,
    Evidence,
    Graph,
    Node,
)
from .scanner import Repo, SourceFile, strip_comments

# ---------------------------------------------------------------- 基础工具

_IDENT = r"[A-Za-z_$][\w$]*"
_TYPE = r"[A-Za-z_$][\w$.]*(?:<[^;{}]*?>)?(?:\[\])*"

_ANN_RE = re.compile(r"@([A-Za-z_$][\w$.]*)(\s*\((?:[^()]|\([^()]*\))*\))?")

_CLASS_DECL_RE = re.compile(
    r"(?:^|\s)(?:(?:public|protected|private|abstract|final|static|sealed|non-sealed)\s+)*"
    r"(class|interface|enum|record|@interface)\s+(" + _IDENT + r")"
)

_FIELD_RE = re.compile(
    r"^(?:(?:public|protected|private)\s+)?(?:(?:static|final|volatile|transient)\s+)*"
    r"(" + _TYPE + r")\s+(" + _IDENT + r")\s*(?:\[[^\]]*\])?\s*(?:=.*)?$",
    re.S,
)

_METHOD_SIG_RE = re.compile(
    r"^(?:(?:public|protected|private|static|final|abstract|synchronized|default|native|strictfp)\s+)*"
    r"(?:<[^>]+>\s*)?"
    r"(" + _TYPE + r")\s+(" + _IDENT + r")\s*\((.*)\)\s*(?:throws\s+[\w.,\s]+)?$",
    re.S,
)

_CALL_RE = re.compile(r"(" + _IDENT + r")\s*\.\s*(" + _IDENT + r")\s*\(")
_BARE_CALL_RE = re.compile(r"(?<![\w.$])(" + _IDENT + r")\s*\(")
_LOCAL_VAR_RE = re.compile(r"\b(" + _TYPE + r")\s+(" + _IDENT + r")\s*=")

_TABLE_FROM_SQL_RE = re.compile(
    r"\b(?:from|join|into|update)\s+([`\"\[]?[A-Za-z_][\w$]*[`\"\]]?)", re.I
)

KEYWORDS = {
    "if", "for", "while", "switch", "catch", "return", "new", "throw", "else",
    "try", "do", "synchronized", "super", "this", "assert", "instanceof",
    "String", "Integer", "Long", "Object", "Math", "List", "Map", "Set",
    "Arrays", "Collections", "Objects", "Optional", "Stream", "Collectors",
    "System", "Thread", "Exception", "Boolean", "Double", "BigDecimal",
    "StringUtils", "log", "LOG", "logger", "println",
}

# 类型名 -> 归一到简单名
def simple_type(t: str) -> str:
    t = re.sub(r"<.*>", "", t).strip()
    t = t.replace("[]", "").strip()
    if "." in t:
        t = t.rsplit(".", 1)[-1]
    return t.strip()


def _blank_annotations(masked: str) -> str:
    """把注解整体抹成等长空白，长度不变。

    目的：`@PostMapping({"/a","/b"})` 里的花括号不能参与成员切分，
    否则会被误判成方法体的开始。抹掉后结构判定就只剩纯语法符号。
    字符串已经被 mask_strings 处理过，所以这里的括号一定成对属于注解。
    """
    out = list(masked)
    i, n = 0, len(masked)
    while i < n:
        if masked[i] != "@":
            i += 1
            continue
        j = i + 1
        # 注解名（可能带包名）
        while j < n and (masked[j].isalnum() or masked[j] in "_.$"):
            j += 1
        # 跳过空白后看是否有参数括号
        k = j
        while k < n and masked[k] in " \t\r\n":
            k += 1
        end = j
        if k < n and masked[k] == "(":
            depth = 0
            while k < n:
                if masked[k] == "(":
                    depth += 1
                elif masked[k] == ")":
                    depth -= 1
                    if depth == 0:
                        end = k + 1
                        break
                k += 1
        for p in range(i, end):
            if out[p] != "\n":
                out[p] = " "
        i = end
    return "".join(out)


def mask_strings(text: str) -> str:
    """把字符串/字符字面量的内部替换成空格，长度不变。用于结构分析。"""
    out = list(text)
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch in "\"'":
            q = ch
            j = i + 1
            while j < n:
                if text[j] == "\\":
                    out[j] = " "
                    if j + 1 < n:
                        out[j + 1] = " "
                    j += 2
                    continue
                if text[j] == q:
                    break
                if text[j] == "\n":  # 未闭合的字面量，止损
                    break
                out[j] = " "
                j += 1
            i = j + 1
            continue
        i += 1
    return "".join(out)


# ---------------------------------------------------------------- 数据结构

@dataclass
class JavaMethod:
    name: str
    params: list[tuple[str, str]]      # (type, name)
    return_type: str
    annotations: list[tuple[str, str]]  # (name, args_text)
    body: str
    line: int
    owner: "JavaClass"
    mods: str = ""
    body_offset: int = 0   # body 在文件全文中的起始偏移，用于算准行号

    def ann(self, name: str) -> str | None:
        for a, args in self.annotations:
            if a == name or a.endswith("." + name):
                return args
        return None

    @property
    def id(self) -> str:
        return f"java:Method:{self.owner.fqn}#{self.name}/{len(self.params)}"


@dataclass
class JavaClass:
    name: str
    fqn: str
    kind: str                              # class / interface / enum / record
    annotations: list[tuple[str, str]]
    file: str
    line: int
    fields: dict[str, str] = field(default_factory=dict)      # name -> type
    field_anns: dict[str, list[tuple[str, str]]] = field(default_factory=dict)
    methods: list[JavaMethod] = field(default_factory=list)
    extends: str = ""
    extends_arg: str = ""
    implements: list[str] = field(default_factory=list)
    ctors: list[list[tuple[str, str]]] = field(default_factory=list)
    src: str = ""      # 源文件全文，用于把方法体内的偏移换算成行号

    def ann(self, name: str) -> str | None:
        for a, args in self.annotations:
            if a == name or a.endswith("." + name):
                return args
        return None

    def has_ann(self, *names: str) -> bool:
        return any(self.ann(n) is not None for n in names)

    def line_of_offset(self, offset: int) -> int:
        return self.src.count("\n", 0, offset) + 1

    @property
    def id(self) -> str:
        return f"java:Type:{self.fqn}"


# ---------------------------------------------------------------- 解析器

class JavaParser:
    def __init__(self, repo: Repo, graph: Graph) -> None:
        self.repo = repo
        self.graph = graph
        self.classes: dict[str, JavaClass] = {}       # fqn -> class
        self.by_simple: dict[str, list[str]] = {}     # simple name -> [fqn]
        self.package_of: dict[str, str] = {}          # rel path -> package

    # -- 入口 ------------------------------------------------------------
    def parse(self) -> None:
        for sf in self.repo.by_lang("java", "kotlin"):
            self._parse_file(sf)
        self._emit_type_nodes()
        self._emit_injections()
        self.context_prefix = self._context_prefix()
        self._emit_routes()
        self._synthesize_base_mapper()
        self._emit_call_edges()
        self._emit_sql_edges()
        self.outbound = self._emit_feign()

    # -- 单文件 ----------------------------------------------------------
    def _parse_file(self, sf: SourceFile) -> None:
        raw = strip_comments(sf.text)
        mask = mask_strings(raw)
        pkg_m = re.search(r"^\s*package\s+([\w.]+)\s*;", mask, re.M)
        pkg = pkg_m.group(1) if pkg_m else ""
        self.package_of[sf.rel] = pkg

        for m in _CLASS_DECL_RE.finditer(mask):
            kw, name = m.group(1), m.group(2)
            head_start = self._decl_head_start(mask, m.start())
            anns = self._collect_annotations(raw, head_start, m.start())
            body_start, body_end = self._brace_block(mask, m.end())
            if body_start < 0:
                continue
            line = sf.line_of(m.start())
            fqn = f"{pkg}.{name}" if pkg else name
            cls = JavaClass(
                name=name, fqn=fqn, kind=kw, annotations=anns,
                file=sf.rel, line=line, src=raw,
            )
            ext = re.search(r"\bextends\s+(" + _TYPE + r")", mask[m.end(): body_start])
            if ext:
                cls.extends = simple_type(ext.group(1))
                generic = re.search(r"<\s*([A-Za-z_][\w.]*)", ext.group(1))
                if generic:
                    cls.extends_arg = simple_type(generic.group(1))
            impl = re.search(r"\bimplements\s+([^{]+?)(?:\{|$)", mask[m.end(): body_start])
            if impl:
                cls.implements = [
                    simple_type(t) for t in impl.group(1).split(",") if t.strip()
                ]
            self._parse_members(sf, cls, raw, mask, body_start, body_end)
            self.classes[fqn] = cls
            self.by_simple.setdefault(name, []).append(fqn)

    def _decl_head_start(self, mask: str, pos: int) -> int:
        """声明头的起点：从 class 关键字往前找到最近的语句边界。

        之前的实现会逐词回退解析注解参数，遇到不匹配就原地死循环；
        这里退化成"找边界"，够用且不可能不收敛。
        """
        i = pos - 1
        while i >= 0:
            if mask[i] in ";{}":
                return i + 1
            i -= 1
        return 0

    def _collect_annotations(self, raw: str, start: int, end: int) -> list[tuple[str, str]]:
        out = []
        for m in _ANN_RE.finditer(raw, start, end):
            name = m.group(1)
            args = self._strip_parens(m.group(2))
            out.append((name, args))
        return out

    @staticmethod
    def _strip_parens(s: str | None) -> str:
        if not s:
            return ""
        s = s.strip()
        if s.startswith("(") and s.endswith(")"):
            return s[1:-1].strip()
        return s

    @staticmethod
    def _brace_block(mask: str, pos: int) -> tuple[int, int]:
        """从 pos 起找第一个 { 并返回 (花括号内容起点, 结尾下标)。"""
        i = mask.find("{", pos)
        if i < 0:
            return -1, -1
        depth = 0
        j = i
        n = len(mask)
        while j < n:
            c = mask[j]
            if c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    return i + 1, j
            j += 1
        return i + 1, n

    # -- 成员 ------------------------------------------------------------
    def _parse_members(self, sf: SourceFile, cls: JavaClass, raw: str, mask: str, start: int, end: int) -> None:
        """按语句边界切分成员。

        难点：注解参数里可能有花括号（`@PostMapping({"/a","/b"})`），
        直接把 '{' 当方法体开始会切错。所以先把注解整体抹成等长空白再做结构判定。
        """
        clean = _blank_annotations(mask)
        buf_start = start
        depth = 0
        i = start
        while i < end:
            c = clean[i]
            if c == "{":
                if depth == 0:
                    # buf_start..i 是一个带方法体的成员声明
                    self._classify_member(sf, cls, raw, clean, buf_start, i, body=True, bracket=i)
                    _, bend = self._brace_block(clean, i)
                    if bend < 0 or bend > end:
                        return
                    buf_start = bend + 1
                    i = bend + 1
                    continue
                depth += 1
            elif c == "}":
                depth -= 1
            elif c == ";" and depth == 0:
                self._classify_member(sf, cls, raw, clean, buf_start, i, body=False, bracket=i)
                buf_start = i + 1
            i += 1

    def _classify_member(
        self, sf: SourceFile, cls: JavaClass, raw: str, clean: str,
        start: int, end: int, body: bool, bracket: int = -1,
    ) -> None:
        text = raw[start:end].strip()
        mtext = clean[start:end].strip()
        if not mtext or mtext in (";", "}"):
            return
        anns = self._collect_annotations(raw, start, end)
        # 去掉注解与修饰符后判断是字段还是方法
        stripped = clean[start:end].strip()
        stripped = re.sub(
            r"^(?:(?:public|protected|private|static|final|transient|volatile|abstract|synchronized|default|native|strictfp)\s+)*",
            "", stripped,
        ).strip()
        if not stripped:
            return

        is_method_shape = "(" in stripped.split("=")[0]
        ctor = re.match(rf"^{re.escape(cls.name)}\s*\((.*)\)\s*$", stripped, re.S)
        if ctor:
            cls.ctors.append(self._parse_params(ctor.group(1)))
            return
        if is_method_shape:
            mm = _METHOD_SIG_RE.match(stripped)
            if not mm:
                return
            rtype, name, params_raw = mm.group(1), mm.group(2), mm.group(3)
            if name in ("if", "for", "while", "switch", "catch"):
                return
            params = self._parse_params(params_raw)
            body_text = ""
            body_offset = bracket
            if body and bracket >= 0:
                _, bend = self._brace_block(clean, bracket)
                body_text = raw[bracket + 1: bend]
                body_offset = bracket + 1
            line = sf.line_of(start + len(mtext) - len(mtext.lstrip()))
            cls.methods.append(
                JavaMethod(
                    name=name, params=params, return_type=simple_type(rtype),
                    annotations=anns, body=body_text, line=line, owner=cls,
                    body_offset=body_offset,
                )
            )
            return

        # 字段
        fm = _FIELD_RE.match(stripped)
        if fm:
            ftype, fname = simple_type(fm.group(1)), fm.group(2)
            if ftype in ("return", "new", "else"):
                return
            cls.fields[fname] = ftype
            cls.field_anns[fname] = anns

    @staticmethod
    def _parse_params(raw: str) -> list[tuple[str, str]]:
        if not raw.strip():
            return []
        parts, depth, cur = [], 0, ""
        for ch in raw:
            if ch == "<":
                depth += 1
            elif ch == ">":
                depth -= 1
            if ch == "," and depth == 0:
                parts.append(cur)
                cur = ""
                continue
            cur += ch
        parts.append(cur)
        out = []
        for p in parts:
            p = _ANN_RE.sub(" ", p).strip()
            p = re.sub(r"\bfinal\b", "", p).strip()
            bits = p.split()
            if len(bits) >= 2:
                out.append((simple_type(" ".join(bits[:-1])), bits[-1]))
            elif bits:
                out.append((simple_type(bits[0]), bits[0]))
        return out

    # -- 类型解析 --------------------------------------------------------
    def resolve_type(self, name: str, prefer_pkg: str = "") -> str | None:
        name = simple_type(name)
        if not name:
            return None
        cands = self.by_simple.get(name, [])
        if not cands:
            return None
        if len(cands) == 1:
            return cands[0]
        if prefer_pkg:
            same = [c for c in cands if c.rsplit(".", 1)[0] == prefer_pkg]
            if len(same) == 1:
                return same[0]
        return None  # 歧义：不猜

    def impl_of(self, fqn: str) -> str | None:
        """接口 -> 实现类。若没有实现类则用接口自身（MyBatis Mapper 就是这样）。

        有多个实现时返回 None：选哪个都是猜。
        """
        cls = self.classes.get(fqn)
        if cls is None or cls.kind != "interface":
            return fqn
        impls = self.implementations_of(cls)
        if len(impls) == 1:
            return impls[0].fqn
        if not impls:
            return fqn
        return None

    def implementations_of(self, cls: JavaClass) -> list[JavaClass]:
        return [
            c for c in self.classes.values()
            if c.kind == "class" and (c.extends == cls.name or cls.name in c.implements)
        ]

    # -- 输出节点 --------------------------------------------------------
    def _emit_type_nodes(self) -> None:
        for cls in self.classes.values():
            if cls.has_ann("RestController", "Controller"):
                kind = KIND_CONTROLLER
            elif cls.extends in ("BaseMapper", "JpaRepository", "CrudRepository"):
                kind = KIND_MAPPER
            elif cls.has_ann("Mapper") or cls.kind == "interface" and any(
                m.ann(n) for m in cls.methods for n in ("Select", "Insert", "Update", "Delete")
            ):
                kind = KIND_MAPPER
            elif cls.has_ann("Service", "Component", "Repository"):
                kind = KIND_SERVICE
            elif cls.has_ann("Entity", "TableName", "Document"):
                kind = KIND_TABLE
            else:
                kind = KIND_UNKNOWN
            table = ""
            tn = cls.ann("TableName") or cls.ann("Table")
            if tn:
                mm = re.search(r"[\"']([^\"']+)[\"']", tn)
                if mm:
                    table = mm.group(1)
            elif cls.ann("Entity") is not None:
                table = _snake(cls.name)
            attrs = {"fqn": cls.fqn, "type_kind": cls.kind}
            if table:
                attrs["table"] = table
            self.graph.add_node(
                Node(
                    id=cls.id, kind=kind, name=cls.name, file=cls.file, line=cls.line,
                    attrs=attrs,
                    evidence=[Evidence(cls.file, cls.line, "java-class-decl")],
                )
            )
            if table:
                t_id = f"table:{table}"
                self.graph.ensure(t_id, KIND_TABLE, table, attrs={"source": "java-entity"})

    def _emit_injections(self) -> None:
        for cls in self.classes.values():
            src = self.graph.get(cls.id)
            if src is None:
                continue
            prefer = cls.fqn.rsplit(".", 1)[0] if "." in cls.fqn else ""
            for fname, ftype in cls.fields.items():
                anns = [a for a, _ in cls.field_anns.get(fname, [])]
                if not any(a.endswith(x) for a in anns for x in ("Autowired", "Resource", "Inject")):
                    continue
                target = self.resolve_type(ftype, prefer)
                if target is None:
                    continue
                impl = self.impl_of(target)
                if impl is None:
                    continue
                dst = self.graph.get(f"java:Type:{impl}")
                if dst is None:
                    continue
                self.graph.link(
                    cls.id, dst.id, EDGE_INJECTS, confidence=CONF_STRONG,
                    attrs={"field": fname},
                    evidence=[Evidence(cls.file, cls.line, "field-annotation", f"{fname}: {ftype}")],
                )
            # 构造器注入：Spring 4.3 起单构造器不必写 Autowired，企业项目里这是主流写法。
            for params in cls.ctors:
                for ptype, pname in params:
                    self._link_inject(cls, ptype, prefer, "constructor", pname)
            if cls.has_ann("RequiredArgsConstructor", "AllArgsConstructor"):
                for fname, ftype in cls.fields.items():
                    self._link_inject(cls, ftype, prefer, "lombok-ctor", fname)

    def _link_inject(self, cls: JavaClass, ftype: str, prefer: str, rule: str, name: str) -> None:
        target = self.resolve_type(ftype, prefer)
        if target is None:
            return
        impl = self.impl_of(target)
        if impl is None:
            return
        dst = self.graph.get(f"java:Type:{impl}")
        if dst is None:
            return
        self.graph.link(
            cls.id, dst.id, EDGE_INJECTS, confidence=CONF_STRONG,
            attrs={"via": rule, "name": name},
            evidence=[Evidence(cls.file, cls.line, rule, f"{name}: {ftype}")],
        )

    def _context_prefix(self) -> str:
        """Spring 的 server.servlet.context-path。网关或统一前缀不补上，前后端永远对不上。"""
        found: list[str] = []
        for sf in self.repo.files:
            if not sf.rel.endswith((".yml", ".yaml", ".properties")):
                continue
            for m in re.finditer(
                r"context-path\s*[:=]\s*['\"]?(/[^'\"\s#]+)", sf.text
            ):
                found.append(m.group(1).rstrip("/"))
            for m in re.finditer(
                r"servlet\.context-path\s*=\s*(/[^\s#]+)", sf.text
            ):
                found.append(m.group(1).rstrip("/"))
        uniq = sorted(set(found))
        if len(uniq) == 1:
            return uniq[0]
        if len(uniq) > 1:
            self.graph.unresolved.append({
                "src": "config",
                "dst": ",".join(uniq),
                "kind": "context-path",
                "reason": "发现多个 context-path，拒绝猜测该用哪一个",
            })
        return ""

    def _emit_feign(self) -> list:
        """Feign 接口是企业项目里另一类前端：它不在浏览器里，但同样是跨服务调用。"""
        from .frontend import FrontEndpoint, normalize_path

        out: list[FrontEndpoint] = []
        for cls in self.classes.values():
            raw = cls.ann("FeignClient")
            if raw is None:
                continue
            base = _mapping_paths(raw) or [""]
            for m in cls.methods:
                verb, args = "GET", None
                for ann_name, v in (
                    ("GetMapping", "GET"), ("PostMapping", "POST"),
                    ("PutMapping", "PUT"), ("DeleteMapping", "DELETE"),
                    ("RequestMapping", "ANY"),
                ):
                    args = m.ann(ann_name)
                    if args is not None:
                        verb = v
                        if ann_name == "RequestMapping":
                            vm = re.search(r"method\s*=\s*(?:RequestMethod\.)?(\w+)", args)
                            verb = vm.group(1) if vm else "ANY"
                        break
                if args is None:
                    continue
                for sub in _mapping_paths(args) or [""]:
                    for b in base:
                        path = _join_path(self.context_prefix, _join_path(b, sub))
                        tpl = normalize_path(path)
                        api_id = f"api:{cls.file}::{verb} {tpl}"
                        self.graph.ensure(
                            api_id, "api_call", f"{verb} {path}",
                            file=cls.file, line=m.line,
                            attrs={"method": verb, "path": path, "template": tpl, "via": "feign"},
                        )
                        self.graph.link(
                            cls.id, api_id, "contains", confidence=CONF_EXACT,
                            evidence=[Evidence(cls.file, m.line, "feign", path)],
                        )
                        out.append(FrontEndpoint(
                            file=cls.file, line=m.line, raw_path=path, method=verb,
                            template_path=tpl, rule="feign",
                        ))
        return out

    def _emit_routes(self) -> None:
        for cls in self.classes.values():
            if not cls.has_ann("RestController", "Controller"):
                continue
            base = _mapping_paths(cls.ann("RequestMapping"))
            if not base:
                base = [""]
            for m in cls.methods:
                for ann_name, verb in (
                    ("GetMapping", "GET"), ("PostMapping", "POST"),
                    ("PutMapping", "PUT"), ("DeleteMapping", "DELETE"),
                    ("PatchMapping", "PATCH"),
                ):
                    args = m.ann(ann_name)
                    if args is None:
                        continue
                    for sub in _mapping_paths(args) or [""]:
                        for b in base:
                            path = _join_path(self.context_prefix, _join_path(b, sub))
                            rid = f"route:{verb} {path}"
                            self.graph.ensure(
                                rid, KIND_ROUTE, f"{verb} {path}",
                                file=cls.file, line=m.line,
                                attrs={"method": verb, "path": path},
                            )
                            self.graph.ensure(
                                m.id, KIND_METHOD, f"{cls.name}.{m.name}",
                                file=cls.file, line=m.line,
                                attrs={"owner": cls.fqn, "returns": m.return_type},
                            )
                            self.graph.link(
                                rid, m.id, EDGE_ROUTE_HANDLER, confidence=CONF_EXACT,
                                evidence=[Evidence(cls.file, m.line, f"@{ann_name}", path)],
                            )
                # 方法上直接写 @RequestMapping 且带 method 属性的情况
                args = m.ann("RequestMapping")
                if args:
                    verb_m = re.search(r"method\s*=\s*(?:RequestMethod\.)?(\w+)", args)
                    if verb_m:
                        for sub in _mapping_paths(args) or [""]:
                            for b in base:
                                path = _join_path(self.context_prefix, _join_path(b, sub))
                                rid = f"route:{verb_m.group(1)} {path}"
                                self.graph.ensure(
                                    rid, KIND_ROUTE, f"{verb_m.group(1)} {path}",
                                    file=cls.file, line=m.line,
                                    attrs={"method": verb_m.group(1), "path": path},
                                )
                                self.graph.ensure(
                                    m.id, KIND_METHOD, f"{cls.name}.{m.name}",
                                    file=cls.file, line=m.line,
                                    attrs={"owner": cls.fqn, "returns": m.return_type},
                                )
                                self.graph.link(
                                    rid, m.id, EDGE_ROUTE_HANDLER, confidence=CONF_EXACT,
                                    evidence=[Evidence(cls.file, m.line, "@RequestMapping")],
                                )
        # 所有方法都建节点，方便后续调用边挂接
        for cls in self.classes.values():
            seen_sigs: dict[str, int] = {}
            for m in cls.methods:
                sig = f"{m.name}/{len(m.params)}"
                seen_sigs[sig] = seen_sigs.get(sig, 0) + 1
                if seen_sigs[sig] > 1:
                    # 同一签名重复声明：Java 里编译不过，但 AI 改代码时真的会出现。
                    # 静默合并会让"新增方法"在 diff 里消失，所以必须报出来。
                    self.graph.refuse(
                        cls.id, m.id, EDGE_CALLS,
                        f"同一类里 {m.name} 有重复声明（参数个数相同），"
                        f"两份定义会合并成一个节点，diff 可能漏掉其中一个",
                        evidence=[{"file": cls.file, "line": m.line, "rule": "duplicate-method"}],
                    )
                node = self.graph.ensure(
                    m.id, KIND_METHOD, f"{cls.name}.{m.name}",
                    file=cls.file, line=m.line,
                    attrs={"owner": cls.fqn, "returns": m.return_type},
                )
                _attach_auth(node, m)
                if m.ann("Scheduled") is not None:
                    job_id = f"job:{cls.fqn}#{m.name}"
                    self.graph.ensure(
                        job_id, "job", f"定时 {cls.name}.{m.name}",
                        file=cls.file, line=m.line,
                        attrs={"owner": cls.fqn},
                    )
                    self.graph.link(
                        job_id, m.id, EDGE_ROUTE_HANDLER, confidence=CONF_EXACT,
                        evidence=[Evidence(cls.file, m.line, "@Scheduled", m.name)],
                    )

    def _synthesize_base_mapper(self) -> None:
        """ORM 基类上的方法经常不写在源码里，但业务代码天天在调。

        BaseMapper 是 MyBatis-Plus，JpaRepository / CrudRepository 是 Spring Data。
        这些边标成启发式：表名来自实体注解或类名，不是 SQL 原文。
        """
        families = {
            "BaseMapper": ("mybatis-plus", (
                ("selectById", EDGE_READS, 1),
                ("selectList", EDGE_READS, 1),
                ("insert", EDGE_WRITES, 1),
                ("updateById", EDGE_WRITES, 1),
                ("deleteById", EDGE_WRITES, 1),
            )),
            "JpaRepository": ("spring-data", (
                ("findById", EDGE_READS, 1),
                ("save", EDGE_WRITES, 1),
                ("deleteById", EDGE_WRITES, 1),
            )),
            "CrudRepository": ("spring-data", (
                ("findById", EDGE_READS, 1),
                ("save", EDGE_WRITES, 1),
                ("deleteById", EDGE_WRITES, 1),
            )),
        }
        for cls in self.classes.values():
            spec = families.get(cls.extends)
            if spec is None or not cls.extends_arg:
                continue
            source, standard = spec
            prefer = cls.fqn.rsplit(".", 1)[0] if "." in cls.fqn else ""
            entity_fqn = self.resolve_type(cls.extends_arg, prefer)
            table = ""
            if entity_fqn:
                ent = self.graph.get(f"java:Type:{entity_fqn}")
                if ent is not None:
                    table = str(ent.attrs.get("table") or "")
            if not table:
                table = _snake(cls.extends_arg)
            t_id = f"table:{table}"
            self.graph.ensure(t_id, KIND_TABLE, table, attrs={"source": source})
            for name, kind, arity in standard:
                if any(m.name == name and len(m.params) == arity for m in cls.methods):
                    continue
                method = JavaMethod(
                    name=name,
                    params=[("Object", "entity")] * arity,
                    return_type="Object",
                    annotations=[],
                    body="",
                    line=cls.line,
                    owner=cls,
                )
                cls.methods.append(method)
                node = self.graph.ensure(
                    method.id, KIND_METHOD, f"{cls.name}.{name}",
                    file=cls.file, line=cls.line,
                    attrs={"owner": cls.fqn, "returns": "Object", "synthetic": cls.extends},
                )
                _attach_auth(node, method)
                self.graph.link(
                    method.id, t_id, kind, confidence=CONF_HEURISTIC,
                    evidence=[Evidence(
                        cls.file, cls.line, source,
                        f"{name} 继承自 {cls.extends}<{cls.extends_arg}>",
                    )],
                )

    def _emit_call_edges(self) -> None:
        method_index: dict[tuple[str, str], list[JavaMethod]] = {}
        for cls in self.classes.values():
            for m in cls.methods:
                method_index.setdefault((cls.fqn, m.name), []).append(m)
        for cls in self.classes.values():
            prefer = cls.fqn.rsplit(".", 1)[0] if "." in cls.fqn else ""
            # 字段名 -> 目标类 fqn
            field_types: dict[str, str] = {}
            for fname, ftype in cls.fields.items():
                t = self.resolve_type(ftype, prefer)
                if t is None:
                    continue
                impl = self.impl_of(t)
                if impl:
                    field_types[fname] = impl
            for m in cls.methods:
                if not m.body:
                    continue
                body_mask = mask_strings(strip_comments(m.body))
                local_types: dict[str, str] = {}
                for lm in _LOCAL_VAR_RE.finditer(body_mask):
                    t = self.resolve_type(lm.group(1), prefer)
                    if t:
                        local_types[lm.group(2)] = self.impl_of(t) or t

                src_id = m.id
                for cm in _CALL_RE.finditer(m.body):
                    qual, name = cm.group(1), cm.group(2)
                    if name in KEYWORDS or qual in KEYWORDS:
                        continue
                    target_fqn = (
                        field_types.get(qual)
                        or local_types.get(qual)
                        or self.resolve_type(qual, prefer)
                        or (cls.fqn if qual == "this" else None)
                    )
                    if target_fqn is None:
                        continue
                    cands = method_index.get((target_fqn, name))
                    if not cands:
                        continue
                    confident = qual in field_types or qual in local_types or qual == "this"
                    call_line = cls.line_of_offset(m.body_offset + cm.start())
                    for tgt in cands:
                        if tgt.id == src_id:
                            continue
                        self.graph.link(
                            src_id, tgt.id, EDGE_CALLS,
                            confidence=CONF_STRONG if confident else CONF_HEURISTIC,
                            evidence=[Evidence(
                                m.owner.file, call_line, "method-call", f"{qual}.{name}()",
                            )],
                        )
                for cm in _BARE_CALL_RE.finditer(body_mask):
                    name = cm.group(1)
                    if name in KEYWORDS:
                        continue
                    cands = method_index.get((cls.fqn, name))
                    if not cands:
                        continue
                    call_line = cls.line_of_offset(m.body_offset + cm.start())
                    for tgt in cands:
                        if tgt.id == src_id:
                            continue
                        self.graph.link(
                            src_id, tgt.id, EDGE_CALLS, confidence=CONF_STRONG,
                            evidence=[Evidence(
                                m.owner.file, call_line, "bare-call", f"{name}()",
                            )],
                        )
        self._emit_dispatch_edges(method_index)

    def _emit_dispatch_edges(self, method_index: dict[tuple[str, str], list[JavaMethod]]) -> None:
        """接口方法 -> 实现类方法，以及接口类 -> 实现类。

        没有这一环，链路会在 "UserService.findById" 处断掉，
        看起来像"这个接口什么都没做"，实际是走接口多态了。
        """
        for cls in self.classes.values():
            if cls.kind != "interface":
                continue
            impls = self.implementations_of(cls)
            if len(impls) != 1:
                if len(impls) > 1:
                    self.graph.refuse(
                        cls.id, ",".join(c.fqn for c in impls), EDGE_CALLS,
                        f"接口有 {len(impls)} 个实现，拒绝猜测走哪个",
                        evidence=[{"file": cls.file, "line": cls.line, "rule": "interface-impl"}],
                    )
                continue
            impl = impls[0]
            self.graph.link(
                cls.id, impl.id, EDGE_INJECTS, confidence=CONF_STRONG,
                attrs={"via": "implements"},
                evidence=[Evidence(impl.file, impl.line, "implements", impl.fqn)],
            )
            for im in impl.methods:
                same = method_index.get((cls.fqn, im.name), [])
                # 参数个数一致才算同一个方法，避免重载串味
                matched = [x for x in same if len(x.params) == len(im.params)]
                for target in matched:
                    self.graph.link(
                        target.id, im.id, EDGE_CALLS, confidence=CONF_STRONG,
                        attrs={"via": "dispatch"},
                        evidence=[Evidence(
                            im.owner.file, im.line, "interface-impl",
                            f"{cls.name}#{im.name}",
                        )],
                    )

    def _emit_sql_edges(self) -> None:
        for cls in self.classes.values():
            for m in cls.methods:
                for ann, kind in (
                    ("Select", EDGE_READS), ("Insert", EDGE_WRITES),
                    ("Update", EDGE_WRITES), ("Delete", EDGE_WRITES),
                ):
                    args = m.ann(ann)
                    if not args:
                        continue
                    for tm in _TABLE_FROM_SQL_RE.finditer(args):
                        table = tm.group(1).strip("`\"[]")
                        if table.lower() in ("select", "where", "set", "values"):
                            continue
                        t_id = f"table:{table}"
                        self.graph.ensure(t_id, KIND_TABLE, table, attrs={"source": "mybatis"})
                        self.graph.link(
                            m.id, t_id, kind, confidence=CONF_STRONG,
                            evidence=[Evidence(cls.file, m.line, f"@{ann}", f"SQL 提及 {table}")],
                        )


def _N(node_id: str, kind: str, name: str):
    return Node(id=node_id, kind=kind, name=name)


def sf_line(file: str, base_line: int, offset: int) -> int:
    """方法体内偏移 -> 文件行号（方法体从 base_line 起，粗略但够用）。"""
    return base_line + offset // 40 + 1


def _attach_auth(node, method: JavaMethod) -> None:
    """把权限注解挂到方法节点上。链路里看不见权限，改接口时最容易漏。"""
    for ann_name in ("PreAuthorize", "RolesAllowed", "Secured"):
        value = method.ann(ann_name)
        if value is None:
            continue
        node.attrs["auth"] = value.strip() or ann_name
        return


def _snake(name: str) -> str:
    s = re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()
    return s


def _mapping_paths(args: str | None) -> list[str]:
    """从 @XxxMapping 的参数里抽出路径列表。

    要处理三种写法：
      @GetMapping("/a")
      @PostMapping({"/a", "/b"})
      @RequestMapping(value = "/a", method = RequestMethod.POST)
    属性名与 method/params 之类的杂项不能被当路径。
    """
    if not args:
        return []
    # 先摘掉 value = / path = 之后的数组，避免把 method 属性当路径
    cleaned = args
    for attr in ("method", "params", "headers", "consumes", "produces", "name"):
        cleaned = re.sub(
            rf"\b{attr}\s*=\s*(\{{[^}}]*\}}|[^,)]*)", " ", cleaned
        )
    out: list[str] = []
    for m in re.finditer(r"[\"']([^\"']*)[\"']", cleaned):
        v = m.group(1)
        if v.startswith("/") or v == "":
            out.append(v)
    # 去重保序
    seen: set[str] = set()
    uniq: list[str] = []
    for v in out:
        if v not in seen:
            seen.add(v)
            uniq.append(v)
    return uniq


def _join_path(base: str, sub: str) -> str:
    if not base:
        return sub or "/"
    if not sub:
        return base
    return base.rstrip("/") + "/" + sub.lstrip("/")


# ---------------------------------------------------------------- MyBatis XML

def parse_mybatis_xml(repo: Repo, graph: Graph, parser: JavaParser) -> None:
    """把 XML mapper 里的 SQL 也挂到方法节点上。

    namespace + id 能唯一定位一个方法；定位不到就记入 unresolved。
    """
    for sf in repo.by_lang("xml"):
        if "<mapper" not in sf.text:
            continue
        ns = re.search(r"<mapper\s+namespace\s*=\s*[\"']([\w.$]+)[\"']", sf.text)
        if not ns:
            continue
        namespace = ns.group(1)
        for m in re.finditer(
            r"<(select|insert|update|delete)\s+([^>]*)>(.*?)</\1>", sf.text, re.S | re.I
        ):
            tag, attrs, sql = m.group(1).lower(), m.group(2), m.group(3)
            idm = re.search(r"\bid\s*=\s*[\"']([\w$]+)[\"']", attrs)
            if not idm:
                continue
            mid = idm.group(1)
            method_id = f"java:Method:{namespace}#{mid}/"
            target = None
            for nid, node in graph.nodes.items():
                if nid.startswith(method_id):
                    target = node
                    break
            if target is None:
                graph.unresolved.append({
                    "src": f"xml:{sf.rel}",
                    "dst": f"{namespace}#{mid}",
                    "kind": "sql-binding",
                    "reason": "XML 里声明了 SQL，但仓库中找不到对应方法",
                    "evidence": [{"file": sf.rel, "line": sf.line_of(m.start()), "rule": "mybatis-xml"}],
                })
                continue
            kind = EDGE_READS if tag == "select" else EDGE_WRITES
            for tm in _TABLE_FROM_SQL_RE.finditer(sql):
                table = tm.group(1).strip("`\"[]")
                if table.lower() in ("select", "where", "set", "values", "dual"):
                    continue
                t_id = f"table:{table}"
                graph.ensure(t_id, KIND_TABLE, table, attrs={"source": "mybatis-xml"})
                graph.link(
                    target.id, t_id, kind, confidence=CONF_STRONG,
                    evidence=[Evidence(sf.rel, sf.line_of(m.start()), f"<{tag} id=\"{mid}\">", table)],
                )
