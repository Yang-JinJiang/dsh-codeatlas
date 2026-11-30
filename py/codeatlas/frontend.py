"""前端解析器：Vue / TS / JS。

抽出：页面、组件、发起的 HTTP 请求、与后端的匹配线索。

前端代码里请求路径经常是拼接的（`/api/user/${id}`），这里会把它规范成
`/api/user/:id` 模板，后端路由也做同样归一，再做匹配。匹配不唯一时拒绝出边。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .model import (
    CONF_EXACT,
    CONF_HEURISTIC,
    CONF_STRONG,
    EDGE_CALLS,
    EDGE_HTTP_CALL,
    EDGE_IMPORTS,
    EDGE_RENDERS,
    Evidence,
    Graph,
    KIND_API_CALL,
    KIND_COMPONENT,
    KIND_PAGE,
)
from .scanner import Repo, SourceFile
from .jsconst import collect_constants, resolve_path_expr, url_exprs

# fetch('...') / axios.get('...') / request({url: '...'})
_REQ_PATTERNS = [
    (re.compile(r"""(?:fetch|\$fetch|useFetch|useLazyFetch)\s*\(\s*[`'"]([^`'"]+)[`'"]"""), "fetch"),
    (re.compile(r"""axios\s*\.\s*(get|post|put|delete|patch)\s*\(\s*[`'"]([^`'"]+)[`'"]""", re.I), "axios.method"),
    (re.compile(r"""request\s*\.\s*(get|post|put|delete|patch)\s*\(\s*[`'"]([^`'"]+)[`'"]""", re.I), "request.method"),
    (re.compile(r"""http\s*\.\s*(get|post|put|delete|patch)\s*\(\s*[`'"]([^`'"]+)[`'"]""", re.I), "http.method"),
    (re.compile(r"""axios(?:\.\w+)?\s*\(\s*[`'"]([^`'"]+)[`'"]"""), "axios"),
]

# 对象字面量形式：{ url: '/x', method: 'post' }
# 单独抽出来是因为方法名在 url 后面，必须一起看。
_OBJECT_URL_RE = re.compile(r"""\burl\s*:\s*[`'"]([^`'"]+)[`'"]""")
_METHOD_KEY_RE = re.compile(r"""\bmethod\s*:\s*['"](\w+)['"]""", re.I)

_IMPORT_RE = re.compile(
    r"""import\s+(?:(\w+)\s*,?\s*)?(?:\{([^}]*)\})?\s*from\s*['"]([^'"]+)['"]"""
)
_COMPONENT_TAG_RE = re.compile(r"<([A-Z][\w-]*)")

_PAGE_DIRS = ("views", "pages", "page", "screens")
_COMP_DIRS = ("components", "component", "widgets", "shared")


def _api_node_id(rel: str, verb: str, template: str) -> str:
    """前端请求节点的稳定 id。

    刻意不含行号：代码整体上移一行不该让整个图 diff 变成"全删全增"。
    一个文件里同一路径同一方法出现两次（极少见）会被合并成一条，
    这种情况本来也不该区分——它们的语义是同一个调用。
    """
    return f"api:{rel}::{verb} {template}"

# 常见的路径别名。Vue/React 项目里 @/ 几乎是标配，
# 不做这一步前端内部的 import 图会整片断掉。
_ALIAS_ROOTS = ("@/", "~/", "src/", "@/src/")

# 常见的 API 前缀，匹配时会尝试剥离
API_PREFIXES = ("/api", "/api/v1", "/api/v2", "/v1", "/v2")


@dataclass
class FrontEndpoint:
    file: str
    line: int
    raw_path: str
    method: str
    template_path: str
    var: str = ""
    rule: str = ""


def normalize_path(path: str) -> str:
    """把 /user/${id} /user/:id /user/{id} 统一成 /user/:id，并去掉协议与主机。"""
    p = path.strip()
    if "://" in p:
        p = re.sub(r"^https?://[^/]+", "", p)
    # 去掉查询串与 hash
    p = p.split("?")[0].split("#")[0]
    # 变量替换
    p = re.sub(r"\$\{[^}]*\}", ":p", p)
    p = re.sub(r"\{[^}]*\}", ":p", p)
    p = re.sub(r":(?!p\b)[A-Za-z_]\w*", ":p", p)
    # 去掉结尾多余斜杠
    if len(p) > 1:
        p = p.rstrip("/")
    return p or "/"


def path_variants(p: str, extra: tuple[str, ...] = ()) -> list[str]:
    """一个路径的等价写法：原样 + 去掉各层 API 前缀 + 配置里的网关前缀。"""
    out = [p]
    for pre in API_PREFIXES + extra:
        if not pre or pre == "/":
            continue
        if p == pre:
            out.append("/")
        elif p.startswith(pre + "/"):
            out.append(p[len(pre):])
        elif p.startswith("/"):
            out.append(pre.rstrip("/") + p)
    # 去重保序
    seen: set[str] = set()
    uniq = []
    for item in out:
        if item not in seen:
            seen.add(item)
            uniq.append(item)
    return uniq


class FrontendParser:
    def __init__(self, repo: Repo, graph: Graph, extra_prefixes: tuple[str, ...] = ()) -> None:
        self.repo = repo
        self.graph = graph
        self.extra_prefixes = extra_prefixes
        self.endpoints: list[FrontEndpoint] = []
        self.file_nodes: dict[str, str] = {}       # rel -> node id

    def parse(self) -> None:
        for sf in self.repo.by_lang("vue", "ts", "js", "tsx"):
            self._parse_file(sf)
        self._emit_imports()
        self._emit_renders()
        self._emit_vue_router()
        self.link_calls()

    def _parse_file(self, sf: SourceFile) -> None:
        rel = sf.rel
        kind = _file_kind(rel)
        node_id = f"fe:{rel}"
        self.file_nodes[rel] = node_id
        self.graph.ensure(
            node_id, kind, _display_name(rel), file=rel, line=1,
            attrs={"lang": sf.lang},
        )
        self._extract_requests(sf, node_id)

    def link_calls(self) -> None:
        """页面 -> 它实际调用的那个请求函数 -> 具体请求。

        没有这一步，一个 api 文件里有三个请求，页面上点任何按钮都会被画到同一个上。
        按导入的符号名匹配，匹配不到就只保留文件级导入，不猜。
        """
        # (file, 函数名) -> [api 节点 id]
        api_by_fn: dict[tuple[str, str], list[str]] = {}
        for sf in self.repo.by_lang("vue", "ts", "js", "tsx"):
            for nid, n in list(self.graph.nodes.items()):
                if n.kind != KIND_API_CALL or n.file != sf.rel:
                    continue
                fn = str(n.attrs.get("fn", ""))
                if fn:
                    api_by_fn.setdefault((sf.rel, fn), []).append(nid)

        for sf in self.repo.by_lang("vue", "tsx"):
            src_id = self.file_nodes.get(sf.rel)
            if not src_id:
                continue
            # 这个文件导入了哪些符号、来自哪个文件
            imported: dict[str, str] = {}
            for m in _IMPORT_RE.finditer(sf.text):
                spec = m.group(3)
                bases = _alias_candidates(sf.rel, spec)
                if not bases:
                    continue
                target = None
                for base in bases:
                    for cand in candidate_rels(base):
                        if cand in self.file_nodes:
                            target = cand
                            break
                    if target:
                        break
                if target is None:
                    continue
                named = m.group(2)
                if named:
                    for part in named.split(","):
                        alias = part.split(" as ")[-1].strip()
                        if alias:
                            imported[alias] = target
                single = m.group(1)
                if single:
                    imported[single.strip()] = target

            body = sf.text
            for sym, target in imported.items():
                # 符号真的在这个文件里被调用了吗
                if not re.search(r"(?<![\w.])" + re.escape(sym) + r"\s*\(", body):
                    continue
                for api_id in api_by_fn.get((target, sym), []):
                    api = self.graph.get(api_id)
                    if api is None:
                        continue
                    ev = (api.evidence or [None])[0]
                    self.graph.link(
                        src_id, api_id, EDGE_CALLS, confidence=CONF_STRONG,
                        attrs={"via": "imported-function"},
                        evidence=[Evidence(
                            sf.rel,
                            sf.text.count("\n", 0, body.find(sym)) + 1,
                            "imported-call", sym,
                        )],
                    )

    def _extract_requests(self, sf: SourceFile, node_id: str) -> None:
        text = sf.text
        # 先收直接形态（fetch/axios.get 等带 URL 的调用）
        found: list[tuple[int, str, str, str]] = []   # (offset, path, verb, rule)
        for rx, rule in _REQ_PATTERNS:
            for m in rx.finditer(text):
                groups = [g for g in m.groups() if g]
                if not groups:
                    continue
                path = groups[-1]
                verb = groups[0].upper() if len(groups) >= 2 else "GET"
                found.append((m.start(), path, verb, rule))

        # 再收对象形态：url 与 method 在同一个对象字面量里
        for m in _OBJECT_URL_RE.finditer(text):
            path = m.group(1)
            if not (path.startswith("/") or path.startswith("http")):
                continue
            obj = _enclosing_object(text, m.start())
            verb = "GET"
            if obj is not None:
                mm = _METHOD_KEY_RE.search(obj)
                if mm:
                    verb = mm.group(1).upper()
            found.append((m.start(), path, verb, "object-url"))

        # 常量折叠：URL 由文件内常量拼出来的情况
        consts = collect_constants(text)
        if consts:
            already = {offset for offset, _ in found}
            for off, expr in url_exprs(text):
                if off in already:
                    continue
                folded = resolve_path_expr(expr, consts)
                if not folded:
                    continue
                obj = _enclosing_object(text, off)
                verb = "GET"
                if obj is not None:
                    mm = _METHOD_KEY_RE.search(obj)
                    if mm:
                        verb = mm.group(1).upper()
                found.append((off, folded, verb, "const-fold"))

        # 同一位置可能被多个正则命中（例如 axios.post(...) 同时命中通用 axios 规则），
        # 只保留能确定 method 的那条，除非它本身只是 GET 兜底。
        best: dict[int, tuple[int, str, str, str]] = {}
        for off, path, verb, rule in found:
            prev = best.get(off)
            if prev is None:
                best[off] = (off, path, verb, rule)
                continue
            # 已有明确 method 的不被 GET 兜底覆盖
            if prev[2] != "GET" and verb == "GET":
                continue
            if prev[2] == "GET" and verb != "GET":
                best[off] = (off, path, verb, rule)

        # 按 (路径, 方法) 去重：同一路径的不同方法都是真实调用，都要保留
        seen: set[tuple[str, str]] = set()
        for off in sorted(best):
            _, path, verb, rule = best[off]
            tpl = normalize_path(path)
            if (tpl, verb) in seen:
                continue
            seen.add((tpl, verb))
            line = sf.line_of(off)
            var_m = re.search(r"(?:const|let|var)\s+(\w+)\s*=", text[max(0, off - 200): off])
            fn = _enclosing_function(text, off) or (var_m.group(1) if var_m else "")
            self.endpoints.append(
                FrontEndpoint(
                    file=sf.rel, line=line, raw_path=path, method=verb,
                    template_path=tpl, var=fn, rule=rule,
                )
            )
            api_id = _api_node_id(sf.rel, verb, tpl)
            self.graph.ensure(
                api_id, KIND_API_CALL, f"{verb} {path}",
                file=sf.rel, line=line,
                attrs={"method": verb, "path": path, "template": tpl, "fn": fn},
            )
            self.graph.link(
                node_id, api_id, "contains", confidence=CONF_EXACT,
                evidence=[Evidence(sf.rel, line, "frontend-request", rule)],
            )

    def _emit_imports(self) -> None:
        for sf in self.repo.by_lang("vue", "ts", "js", "tsx"):
            src_id = self.file_nodes.get(sf.rel)
            if not src_id:
                continue
            for m in _IMPORT_RE.finditer(sf.text):
                spec = m.group(3)
                bases = _alias_candidates(sf.rel, spec)
                if not bases:
                    continue
                dst_id = None
                for base in bases:
                    for cand in candidate_rels(base):
                        if cand in self.file_nodes:
                            dst_id = self.file_nodes[cand]
                            break
                    if dst_id:
                        break
                if not dst_id:
                    self.graph.unresolved.append({
                        "src": sf.rel,
                        "dst": spec,
                        "kind": EDGE_IMPORTS,
                        "reason": "相对导入指向的文件不在扫描范围内",
                        "evidence": [{"file": sf.rel, "line": sf.line_of(m.start()), "rule": "es-import"}],
                    })
                    continue
                self.graph.link(
                    src_id, dst_id, EDGE_IMPORTS, confidence=CONF_EXACT,
                    evidence=[Evidence(sf.rel, sf.line_of(m.start()), "es-import", spec)],
                )

    def _emit_vue_router(self) -> None:
        """路由表把 URL 和页面绑在一起。没有这一步，新人知道有个 .vue，不知道它在哪个地址。"""
        rx = re.compile(
            r"""path\s*:\s*['"]([^'"]+)['"][\s\S]{0,600}?import\(\s*['"]([^'"]+)['"]"""
        )
        for sf in self.repo.by_lang("js", "ts"):
            if "import(" not in sf.text:
                continue
            for m in rx.finditer(sf.text):
                route, spec = m.group(1), m.group(2)
                if not (spec.startswith(".") or spec.startswith("@") or spec.startswith("~")):
                    continue
                dst = None
                for base in _alias_candidates(sf.rel, spec):
                    for cand in candidate_rels(base):
                        if cand in self.file_nodes:
                            dst = self.file_nodes[cand]
                            break
                    if dst:
                        break
                node = self.graph.get(dst) if dst else None
                if node is None:
                    continue
                routes = node.attrs.get("routes")
                if not isinstance(routes, list):
                    routes = []
                if route not in routes:
                    routes.append(route)
                node.attrs["routes"] = routes
                node.attrs["route"] = routes[0]
                node.evidence.append(Evidence(sf.rel, sf.line_of(m.start()), "vue-router", route))

    def _emit_renders(self) -> None:
        """Vue/JSX 里用到的组件标签 -> renders 边。"""
        by_pascal: dict[str, str] = {}
        for rel, nid in self.file_nodes.items():
            stem = rel.rsplit("/", 1)[-1].split(".")[0]
            by_pascal.setdefault(stem.lower(), nid)
            if "-" in stem:
                by_pascal.setdefault(stem.replace("-", "").lower(), nid)
        for sf in self.repo.by_lang("vue", "tsx"):
            src_id = self.file_nodes.get(sf.rel)
            if not src_id:
                continue
            tpl = _template_region(sf)
            if not tpl:
                continue
            base, offset = tpl
            for m in _COMPONENT_TAG_RE.finditer(base):
                tag = m.group(1)
                dst_id = by_pascal.get(tag.lower()) or by_pascal.get(tag.replace("-", "").lower())
                if not dst_id or dst_id == src_id:
                    continue
                self.graph.link(
                    src_id, dst_id, EDGE_RENDERS, confidence=CONF_HEURISTIC,
                    evidence=[Evidence(sf.rel, sf.line_of(offset + m.start()), "component-tag", tag)],
                )


def _template_region(sf: SourceFile) -> tuple[str, int] | None:
    if sf.lang == "vue":
        m = re.search(r"<template>(.*)</template>", sf.text, re.S)
        if m:
            return m.group(1), m.start(1)
        return None
    m = re.search(r"return\s*\(", sf.text)
    if m:
        return sf.text[m.end():], m.end()
    return sf.text, 0


def _file_kind(rel: str) -> str:
    low = rel.lower()
    parts = low.split("/")
    name = parts[-1]
    if name.endswith(".spec.ts") or name.endswith(".test.ts"):
        return KIND_COMPONENT
    for p in parts[:-1]:
        if p in _PAGE_DIRS:
            return KIND_PAGE
    if "router" in name or "routes" in name:
        return KIND_PAGE
    for p in parts[:-1]:
        if p in _COMP_DIRS:
            return KIND_COMPONENT
    return KIND_COMPONENT


def _display_name(rel: str) -> str:
    return rel.rsplit("/", 1)[-1]


def _enclosing_object(text: str, pos: int, max_span: int = 1200) -> str | None:
    """找到包含 pos 的最内层 {...}，返回其内容。

    直接开窗会串到相邻的请求对象上（一个文件里连着三个 request({...})），
    所以这里真的做括号配对。
    """
    start = -1
    depth = 0
    i = pos - 1
    limit = max(0, pos - max_span)
    while i >= limit:
        c = text[i]
        if c in ")]}":
            depth += 1
        elif c in "([{":
            if depth == 0:
                if c == "{":
                    start = i
                    break
                return None
            depth -= 1
        i -= 1
    if start < 0:
        return None
    depth = 0
    j = start
    limit2 = min(len(text), pos + max_span)
    while j < limit2:
        c = text[j]
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return text[start + 1: j]
        j += 1
    return None


def _enclosing_function(text: str, pos: int) -> str:
    """找到包含 pos 的函数名。

    前端一个 api 文件里通常有多个导出函数，链路要能落到"调用的是哪个函数"，
    否则页面上点三个按钮都会被画到同一个请求上。
    """
    head = text[:pos]
    # function foo(...) / async function foo(...)
    matches = list(re.finditer(
        r"(?:export\s+)?(?:async\s+)?function\s+(\w+)\s*\(", head))
    # const foo = (...) => / const foo = async (...) =>
    matches += list(re.finditer(
        r"(?:export\s+)?const\s+(\w+)\s*=\s*(?:async\s*)?(?:\([^)]*\)|\w+)\s*=>", head))
    # foo(...) { } 形式的方法定义（较少见，兜底）
    if not matches:
        return ""
    matches.sort(key=lambda m: m.start())
    return matches[-1].group(1)


def _alias_candidates(from_rel: str, spec: str) -> list[str]:
    """把 import 说明符展开成若干候选仓库相对路径（不含扩展名）。

    支持：
      ./Foo、../api/user   相对路径
      @/api/order          Vue/React 别名。注意它指向的是**最近的 src 目录**，
                           在多模块仓库里通常是 frontend/src 而不是仓库根的 src，
                           所以这里把每个前缀的 src 都作为候选。
      ~/api/order          Nuxt 常用别名
    其它（npm 包名等）返回空列表，不猜。
    """
    if spec.startswith("."):
        base = from_rel.rsplit("/", 1)[0]
        segs = base.split("/") if base else []
        for part in spec.split("/"):
            if part in ("", "."):
                continue
            if part == "..":
                if segs:
                    segs.pop()
                continue
            segs.append(part)
        return ["/".join(segs)]

    tail = None
    for alias in ("@/", "~/"):
        if spec.startswith(alias):
            tail = spec[len(alias):]
            break
    if tail is None:
        if spec.startswith("src/"):
            return [spec]
        return []

    out: list[str] = []
    # 从近到远：先试导入方所在目录的 src，再逐层往上
    parts = from_rel.split("/")[:-1]
    for i in range(len(parts), -1, -1):
        root = "/".join(parts[:i])
        # 只有当 root 本身不是 src 时才需要补 src
        prefix = root if root.endswith("/src") else f"{root}/src" if root else "src"
        out.append(f"{prefix}/{tail}")
    seen: set[str] = set()
    uniq: list[str] = []
    for c in out:
        if c not in seen:
            seen.add(c)
            uniq.append(c)
    return uniq


def candidate_rels(rel: str) -> list[str]:
    """候选文件路径：先原样，再补扩展名，最后试 index.*。"""
    if re.search(r"\.(ts|js|vue|tsx|jsx|json)$", rel):
        return [rel]
    out = [rel]
    for e in (".ts", ".tsx", ".js", ".jsx", ".vue"):
        out.append(rel + e)
    for e in ("/index.ts", "/index.tsx", "/index.js", "/index.vue"):
        out.append(rel + e)
    return out
