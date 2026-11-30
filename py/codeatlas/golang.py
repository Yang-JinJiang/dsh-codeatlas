"""Go 解析器（Gin / Echo / net/http / chi）。

不追求完整的 Go 语义分析，只抽出链路需要的骨架：
handler 注册、路由、service 调用、SQL 表。

为什么值得支持 Go：企业里新服务越来越多是 Go 写的，
而老系统是 Java。链路分析只覆盖一半，跨语言那段就永远是断的。

所有边都带 file:line。解析不了就记 unresolved，不猜。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .model import (
    CONF_EXACT,
    CONF_HEURISTIC,
    CONF_STRONG,
    EDGE_CALLS,
    EDGE_READS,
    EDGE_ROUTE_HANDLER,
    EDGE_WRITES,
    Evidence,
    Graph,
    KIND_CONTROLLER,
    KIND_METHOD,
    KIND_ROUTE,
    KIND_SERVICE,
    KIND_TABLE,
)
from .scanner import Repo, SourceFile, strip_comments

# Gin: r.GET("/x", h.List) / g.Group("/api")
_GIN_ROUTE = re.compile(
    r"""\b(\w+)\s*\.\s*(GET|POST|PUT|DELETE|PATCH|Any)\s*\(\s*"([^"]*)"\s*,\s*([\w.]+)""",
    re.I,
)
# Echo: e.GET("/x", h.List)
_ECHO_ROUTE = _GIN_ROUTE
# net/http / chi: r.Get("/x", h.List) / mux.HandleFunc("/x", h.List)
_CHI_ROUTE = re.compile(
    r"""\b(\w+)\s*\.\s*(Get|Post|Put|Delete|Patch|HandleFunc|Handle)\s*\(\s*"([^"]*)"\s*,\s*([\w.]+)""",
    re.I,
)
# 路由组: r.Group("/api/v1") 或 v1 := r.Group("/api/v1")
_GROUP = re.compile(r"""(\w+)\s*:?=\s*(\w+)\s*\.\s*Group\s*\(\s*"([^"]*)\"""")

_FUNC = re.compile(
    r"""^func\s+(?:\(\s*(\w+)\s+\*?(\w+)\s*\)\s*)?(\w+)\s*\(([^)]*)\)""",
    re.M,
)
_STRUCT = re.compile(r"^type\s+(\w+)\s+struct\s*\{", re.M)
_IFACE = re.compile(r"^type\s+(\w+)\s+interface\s*\{", re.M)
_IMPORT = re.compile(r'"([^"]+)"')

# SQL
_SQL_TABLE = re.compile(
    r"""(?i)\b(?:from|join|into|update)\s+[`"]?(\w+)[`"]?"""
)
_SQL_VERB = re.compile(r"(?i)\b(select|insert\s+into|update|delete\s+from)\b")


def _sql_tables(text: str) -> list[tuple[str, str]]:
    """从一段 SQL 里抽出 (动词, 表名)。动词已归一成 select/insert/update/delete。

    单独写出来是因为 `insert  into` 中间可能有多个空格，
    之前用 `\\b` 分组加正则嵌套，表名会漏。
    """
    out: list[tuple[str, str]] = []
    for m in re.finditer(r"(?is)\b(select|insert\s+into|update|delete\s+from)\b(.*?)(?:;|$|\"|\+)", text):
        raw_verb = re.sub(r"\s+", " ", m.group(1).lower())
        verb = "select" if raw_verb.startswith("select") else (
            "insert" if raw_verb.startswith("insert") else (
                "update" if raw_verb.startswith("update") else "delete"))
        body = m.group(2)
        for t in re.finditer(r"(?i)\b(?:from|join|into|update)\s+[`\"]?(\w+)[`\"]?", body):
            table = t.group(1)
            if table.lower() in ("where", "set", "values", "select", "dual"):
                continue
            out.append((verb, table))
        # insert into 的表名在动词本身里
        if verb == "insert":
            t = re.search(r"(?i)into\s+[`\"]?(\w+)[`\"]?", m.group(0))
            if t and t.group(1).lower() not in ("where", "set", "values"):
                out.append((verb, t.group(1)))
    # 去重
    seen: set[tuple[str, str]] = set()
    uniq: list[tuple[str, str]] = []
    for item in out:
        if item in seen:
            continue
        seen.add(item)
        uniq.append(item)
    return uniq

# 方法调用: svc.Do(...) / s.repo.Find(...)
_METHOD_CALL = re.compile(r"\b(\w+)\s*\.\s*(\w+)\s*\(")

_KEYWORDS = {
    "if", "for", "range", "switch", "select", "return", "func", "go", "defer",
    "make", "new", "append", "len", "cap", "copy", "delete", "panic", "recover",
    "fmt", "errors", "context", "strings", "strconv", "time", "json", "log",
    "os", "io", "http", "bytes", "sort", "sync", "reflect", "regexp",
}


@dataclass
class GoFunc:
    name: str
    receiver: str          # 所在 struct 名，空表示普通函数
    params: list[str]
    body: str
    line: int
    file: str
    body_offset: int = 0
    src: str = ""          # 文件全文，用来把 body 内偏移换算成行号

    def line_of_offset(self, offset: int) -> int:
        return self.src.count("\n", 0, offset) + 1

    @property
    def id(self) -> str:
        owner = self.receiver or "pkg"
        return f"go:Func:{owner}#{self.name}"

    @property
    def display(self) -> str:
        return f"{self.receiver}.{self.name}" if self.receiver else self.name


@dataclass
class GoStruct:
    name: str
    fields: dict[str, str] = field(default_factory=dict)
    methods: list[GoFunc] = field(default_factory=list)
    file: str = ""
    line: int = 0


def _block(text: str, start: int) -> tuple[int, int]:
    """从 start 找配对的 {}，返回 (内容起点, 内容终点)。"""
    i = text.find("{", start)
    if i < 0:
        return -1, -1
    depth = 0
    j = i
    while j < len(text):
        c = text[j]
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return i + 1, j
        j += 1
    return i + 1, len(text)


class GoParser:
    def __init__(self, repo: Repo, graph: Graph) -> None:
        self.repo = repo
        self.graph = graph
        self.funcs: dict[str, GoFunc] = {}
        self.structs: dict[str, GoStruct] = {}

    def parse(self) -> list:
        from .frontend import FrontEndpoint

        for sf in self.repo.by_lang("go"):
            self._parse_file(sf)
        self._emit_types()
        routes = self._emit_routes()
        self._emit_calls()
        self._emit_sql()
        return routes

    # -- 文件 ------------------------------------------------------------
    def _parse_file(self, sf: SourceFile) -> None:
        text = strip_comments(sf.text)
        for m in _STRUCT.finditer(text):
            name = m.group(1)
            start, end = _block(text, m.start())
            st = GoStruct(name=name, file=sf.rel, line=sf.line_of(m.start()))
            if start >= 0:
                for fm in re.finditer(r"^\s*(\w+)\s+(\*?[\w.\[\]]+)", text[start:end], re.M):
                    st.fields[fm.group(1)] = fm.group(2).lstrip("*").split(".")[-1]
            self.structs[name] = st

        for m in _FUNC.finditer(text):
            recv, recv_type, name = m.group(1), m.group(2), m.group(3)
            start, end = _block(text, m.end())
            if start < 0:
                continue
            fn = GoFunc(
                name=name,
                receiver=recv_type or "",
                params=[p.strip().split()[-1] for p in m.group(4).split(",") if p.strip()],
                body=text[start:end],
                line=sf.line_of(m.start()),
                file=sf.rel,
                body_offset=start,
                src=text,
            )
            self.funcs[fn.id] = fn
            if recv_type and recv_type in self.structs:
                self.structs[recv_type].methods.append(fn)

    def _emit_types(self) -> None:
        for st in self.structs.values():
            has_handler = any(m.name in (
                "List", "Get", "Create", "Update", "Delete",
                "Handle", "ServeHTTP",
            ) for m in st.methods)
            kind = KIND_CONTROLLER if has_handler else KIND_SERVICE
            self.graph.ensure(
                f"go:Type:{st.name}", kind, st.name, file=st.file, line=st.line,
                attrs={"lang": "go", "fields": len(st.fields)},
            )
            for fn in st.methods:
                self.graph.ensure(
                    fn.id, KIND_METHOD, fn.display, file=fn.file, line=fn.line,
                    attrs={"owner": st.name, "lang": "go"},
                )
                self.graph.link(
                    f"go:Type:{st.name}", fn.id, EDGE_CALLS, confidence=CONF_EXACT,
                    evidence=[Evidence(fn.file, fn.line, "go-method", fn.name)],
                )

    def _emit_routes(self) -> list:
        from .frontend import FrontEndpoint, normalize_path

        out: list[FrontEndpoint] = []
        for sf in self.repo.by_lang("go"):
            text = strip_comments(sf.text)
            # 路由组前缀
            groups: dict[str, str] = {}
            for m in _GROUP.finditer(text):
                child, parent, prefix = m.group(1), m.group(2), m.group(3)
                base = groups.get(parent, "")
                groups[child] = (base.rstrip("/") + "/" + prefix.lstrip("/")).rstrip("/")

            for rx in (_GIN_ROUTE, _CHI_ROUTE):
                for m in rx.finditer(text):
                    router, verb, path, handler = m.group(1), m.group(2), m.group(3), m.group(4)
                    verb = verb.upper()
                    if verb in ("HANDLEFUNC", "HANDLE", "ANY"):
                        verb = "ANY"
                    prefix = groups.get(router, "")
                    full = (prefix.rstrip("/") + "/" + path.lstrip("/")) if prefix else path
                    if not full.startswith("/"):
                        full = "/" + full
                    tpl = normalize_path(full)
                    rid = f"route:{verb if verb != 'ANY' else 'GET'} {tpl}"
                    self.graph.ensure(
                        rid, KIND_ROUTE, f"{verb if verb != 'ANY' else 'GET'} {tpl}",
                        file=sf.rel, line=sf.line_of(m.start()),
                        attrs={"method": verb if verb != "ANY" else "GET",
                               "path": tpl, "lang": "go"},
                    )
                    # handler 形如 h.List 或 List
                    target = self._resolve_handler(handler)
                    if target is not None:
                        self.graph.link(
                            rid, target, EDGE_ROUTE_HANDLER, confidence=CONF_EXACT,
                            evidence=[Evidence(sf.rel, sf.line_of(m.start()), "go-route", handler)],
                        )
                    out.append(FrontEndpoint(
                        file=sf.rel, line=sf.line_of(m.start()),
                        raw_path=full, method=verb if verb != "ANY" else "GET",
                        template_path=tpl, rule="go-route",
                    ))
        return out

    def _resolve_handler(self, handler: str) -> str | None:
        """h.Detail -> 先按变量名反查类型，再按类型名找，最后按唯一同名函数。

        Gin 的注册写法是 `api.GET("/x", h.Detail)`，`h` 是 main 里的局部变量，
        不是类型名。所以要先从赋值语句里推出 h 的类型。
        """
        parts = handler.split(".")
        name = parts[-1]

        if len(parts) >= 2:
            var = parts[-2]
            # 从所有文件里找 `var := &Type{}` / `var := NewType(...)` / `var Type`
            recv_type = self._infer_var_type(var)
            if recv_type:
                cands = [f for f in self.funcs.values()
                         if f.receiver == recv_type and f.name == name]
                if len(cands) == 1:
                    return cands[0].id
            # 变量名恰好等于类型名（少见但存在）
            cands = [f for f in self.funcs.values() if f.receiver == var and f.name == name]
            if len(cands) == 1:
                return cands[0].id

        cands = [f for f in self.funcs.values() if f.name == name and not f.receiver]
        if len(cands) == 1:
            return cands[0].id
        # 方法名唯一时也接受（跨文件小项目常见）
        methods = [f for f in self.funcs.values() if f.name == name and f.receiver]
        if len(methods) == 1:
            return methods[0].id
        if len(cands) + len(methods) > 1:
            self.graph.unresolved.append({
                "src": handler,
                "dst": name,
                "kind": "go-handler",
                "reason": f"有 {len(cands) + len(methods)} 个同名 handler，拒绝猜测",
            })
        return None

    def _infer_var_type(self, var: str) -> str | None:
        """从赋值语句推变量类型。只认最直白的几种写法，不猜。"""
        if not hasattr(self, "_var_types"):
            table: dict[str, str] = {}
            for sf in self.repo.by_lang("go"):
                text = strip_comments(sf.text)
                for m in re.finditer(
                    rf"\b{re.escape(var)}\s*:?=\s*(?:&|\*?)?([A-Z]\w*)\s*\{{", text
                ):
                    table.setdefault(var, m.group(1))
                for m in re.finditer(
                    rf"\b{re.escape(var)}\s*:?=\s*New([A-Z]\w*)\s*\(", text
                ):
                    table.setdefault(var, m.group(1))
                for m in re.finditer(
                    rf"\b{re.escape(var)}\s+(\*?[A-Z]\w*)\b", text
                ):
                    table.setdefault(var, m.group(1).lstrip("*"))
            self._var_types = table
        return self._var_types.get(var)

    def _emit_calls(self) -> None:
        # struct 字段名 -> 类型
        field_types: dict[str, dict[str, str]] = {}
        for st in self.structs.values():
            field_types[st.name] = st.fields

        by_recv_name: dict[tuple[str, str], list[GoFunc]] = {}
        for fn in self.funcs.values():
            by_recv_name.setdefault((fn.receiver, fn.name), []).append(fn)
        by_name: dict[str, list[GoFunc]] = {}
        for fn in self.funcs.values():
            by_name.setdefault(fn.name, []).append(fn)

        for fn in self.funcs.values():
            fields = field_types.get(fn.receiver, {})
            for m in _METHOD_CALL.finditer(fn.body):
                recv, name = m.group(1), m.group(2)
                if recv in _KEYWORDS or name in _KEYWORDS:
                    continue
                target_type = fields.get(recv)
                if target_type:
                    cands = by_recv_name.get((target_type, name), [])
                elif recv == fn.receiver:
                    cands = by_recv_name.get((fn.receiver, name), [])
                else:
                    # 包级函数调用，只有唯一同名才算
                    cands = [x for x in by_name.get(name, []) if not x.receiver]
                if len(cands) != 1:
                    continue
                tgt = cands[0]
                if tgt.id == fn.id:
                    continue
                self.graph.link(
                    fn.id, tgt.id, EDGE_CALLS, confidence=CONF_STRONG,
                    evidence=[Evidence(fn.file, fn.line_of_offset(fn.body_offset + m.start()),
                                       "go-call", f"{recv}.{name}()")],
                )

    def _emit_sql(self) -> None:
        for fn in self.funcs.values():
            if not re.search(r"(?i)\b(select|insert|update|delete)\b", fn.body):
                continue
            for verb, table in _sql_tables(fn.body):
                kind = EDGE_READS if verb == "select" else EDGE_WRITES
                tid = f"table:{table}"
                self.graph.ensure(tid, KIND_TABLE, table, attrs={"source": "go-sql"})
                self.graph.link(
                    fn.id, tid, kind, confidence=CONF_HEURISTIC,
                    evidence=[Evidence(
                        fn.file, fn.line,
                        "go-sql", f"{verb} {table}",
                    )],
                )


def _line_of(file_text: str, offset: int) -> int:
    return file_text.count("\n", 0, offset) + 1
