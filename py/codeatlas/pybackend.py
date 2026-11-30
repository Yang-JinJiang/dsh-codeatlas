"""Python 后端解析（FastAPI / Flask / Django）。

只抽链路需要的骨架：路由装饰器、函数调用、SQL 表。

支持范围刻意收窄到这三种框架的路由写法，因为它们是实际企业项目里的绝大多数。
其他写法（自定义注册、元类魔法）解析不到就留在 unresolved，不猜。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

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
    KIND_METHOD,
    KIND_ROUTE,
    KIND_SERVICE,
    KIND_TABLE,
)
from .scanner import Repo, SourceFile

# FastAPI / Flask
_FASTAPI = re.compile(
    r"""@\s*(\w+)\s*\.\s*(get|post|put|delete|patch)\s*\(\s*['"]([^'"]+)['"]""",
    re.I,
)
_FLASK = re.compile(
    r"""@\s*(\w+)\s*\.\s*route\s*\(\s*['"]([^'"]+)['"]([^)]*)\)""",
)
# Django
_DJANGO = re.compile(
    r"""\b(path|re_path)\s*\(\s*['"]([^'"]+)['"]\s*,\s*([\w.]+)""",
)

# 路由前缀：APIRouter(prefix="/x") / Blueprint(..., url_prefix='/x')
_ROUTER_PREFIX = re.compile(
    r"""(\w+)\s*=\s*(?:APIRouter|Blueprint)\s*\([^)]*?(?:prefix|url_prefix)\s*=\s*['"]([^'"]+)['"]""",
    re.S,
)
_INCLUDE = re.compile(
    r"""include_router\s*\(\s*(\w+)[^)]*?(?:prefix\s*=\s*['"]([^'"]+)['"])?"""
)

_FUNC = re.compile(r"""^(\s*)(?:async\s+)?def\s+(\w+)\s*\(([^)]*)\)""", re.M)

_SQL_TABLE = re.compile(
    r"""(?is)\b(select|insert\s+into|update|delete\s+from)\b(.{0,300}?)(?:;|['"]{3}|$)"""
)
_TABLE_NAME = re.compile(r"(?i)\b(?:from|join|into|update)\s+[`\"]?(\w+)[`\"]?")

_KEYWORDS = {
    "if", "for", "while", "return", "print", "len", "range", "dict", "list",
    "set", "str", "int", "float", "bool", "open", "super", "isinstance",
    "getattr", "setattr", "hasattr", "format", "join", "split", "strip",
    "append", "update", "items", "keys", "values", "query", "filter",
    "all", "first", "count", "commit", "rollback", "close",
}


@dataclass
class PyFunc:
    name: str
    params: list[str]
    body: str
    line: int
    file: str

    @property
    def id(self) -> str:
        return f"py:Func:{self.file}#{self.name}"

    @property
    def display(self) -> str:
        return self.name


class PythonParser:
    def __init__(self, repo: Repo, graph: Graph) -> None:
        self.repo = repo
        self.graph = graph
        self.funcs: dict[str, PyFunc] = {}
        self.by_name: dict[str, list[PyFunc]] = {}

    def parse(self) -> list:
        from .frontend import FrontEndpoint, normalize_path

        files = self.repo.by_lang("python")
        # 跳过测试和脚本：它们不是服务入口
        files = [f for f in files if not _looks_like_script(f.rel)]
        for sf in files:
            self._parse_file(sf)

        routes = self._emit_routes(files, normalize_path, FrontEndpoint)
        self._emit_calls()
        self._emit_sql()
        return routes

    def _parse_file(self, sf: SourceFile) -> None:
        text = sf.text
        matches = list(_FUNC.finditer(text))
        for i, m in enumerate(matches):
            indent, name = m.group(1), m.group(2)
            start = m.end()
            # 函数体到下一个同级或更浅缩进的 def 为止
            end = len(text)
            for nxt in matches[i + 1:]:
                if len(nxt.group(1)) <= len(indent):
                    end = nxt.start()
                    break
            body = text[start:end]
            fn = PyFunc(
                name=name,
                params=[p.split(":")[0].strip() for p in m.group(3).split(",") if p.strip()],
                body=body,
                line=sf.line_of(m.start()),
                file=sf.rel,
            )
            self.funcs[fn.id] = fn
            self.by_name.setdefault(name, []).append(fn)

    def _emit_routes(self, files: list[SourceFile], normalize, Endpoint) -> list:
        out = []
        # 前缀表：router 变量 -> 前缀
        prefixes: dict[str, str] = {}
        for sf in files:
            for m in _ROUTER_PREFIX.finditer(sf.text):
                prefixes[m.group(1)] = m.group(2).rstrip("/")
            for m in _INCLUDE.finditer(sf.text):
                rvar = m.group(1)
                extra = m.group(2)
                if rvar in prefixes and extra:
                    prefixes[rvar] = (extra.rstrip("/") + prefixes[rvar]).rstrip("/")

        for sf in files:
            text = sf.text
            decorators: list[tuple[int, str, str, str]] = []  # (offset, router, verb, path)
            for m in _FASTAPI.finditer(text):
                decorators.append((m.start(), m.group(1), m.group(2).upper(), m.group(3)))
            for m in _FLASK.finditer(text):
                verb = "GET"
                methods = re.search(r"methods\s*=\s*\[([^\]]*)\]", m.group(3) or "")
                if methods:
                    first = re.search(r"['\"](\w+)['\"]", methods.group(1))
                    if first:
                        verb = first.group(1).upper()
                decorators.append((m.start(), m.group(1), verb, m.group(2)))

            for off, router, verb, path in decorators:
                full = prefixes.get(router, "") + path
                if not full.startswith("/"):
                    full = "/" + full
                tpl = normalize(full)
                # 找装饰器下面的函数。装饰器和 def 之间可能有别的装饰器，
                # 所以从装饰器起点往后找第一个 def，而不是要求紧邻。
                after = text[off:]
                fm = re.search(r"^[\s@][^\n]*\n\s*(?:async\s+)?def\s+(\w+)", after, re.M)
                if not fm:
                    fm = re.search(r"(?:async\s+)?def\s+(\w+)", after)
                if not fm:
                    continue
                fn_name = fm.group(1)
                rid = f"route:{verb} {tpl}"
                line = sf.line_of(off)
                self.graph.ensure(
                    rid, KIND_ROUTE, f"{verb} {tpl}",
                    file=sf.rel, line=line,
                    attrs={"method": verb, "path": tpl, "lang": "python"},
                )
                cands = self.by_name.get(fn_name, [])
                if len(cands) == 1:
                    fn = cands[0]
                    self.graph.ensure(
                        fn.id, KIND_METHOD, fn.display, file=fn.file, line=fn.line,
                        attrs={"lang": "python"},
                    )
                    self.graph.link(
                        rid, fn.id, EDGE_ROUTE_HANDLER, confidence=CONF_EXACT,
                        evidence=[Evidence(sf.rel, line, "py-route", fn_name)],
                    )
                elif len(cands) > 1:
                    self.graph.unresolved.append({
                        "src": rid,
                        "dst": fn_name,
                        "kind": "py-handler",
                        "reason": f"有 {len(cands)} 个同名函数，拒绝猜测",
                    })
                out.append(Endpoint(
                    file=sf.rel, line=line, raw_path=full, method=verb,
                    template_path=tpl, rule="py-route",
                ))

            # Django urls.py
            for m in _DJANGO.finditer(text):
                path, view = m.group(2), m.group(3)
                view_name = view.split(".")[-1]
                tpl = normalize(path if path.startswith("/") else "/" + path)
                rid = f"route:GET {tpl}"
                self.graph.ensure(
                    rid, KIND_ROUTE, f"GET {tpl}", file=sf.rel, line=sf.line_of(m.start()),
                    attrs={"method": "GET", "path": tpl, "lang": "python"},
                )
                cands = self.by_name.get(view_name, [])
                if len(cands) == 1:
                    self.graph.link(
                        rid, cands[0].id, EDGE_ROUTE_HANDLER, confidence=CONF_STRONG,
                        evidence=[Evidence(sf.rel, sf.line_of(m.start()), "django-url", view)],
                    )
                out.append(Endpoint(
                    file=sf.rel, line=sf.line_of(m.start()), raw_path=path,
                    method="GET", template_path=tpl, rule="django-url",
                ))
        return out

    def _emit_calls(self) -> None:
        for fn in self.funcs.values():
            # 方法调用也要抓：repo.find_by_id(...) 里的 find_by_id
            for m in re.finditer(r"(?:\w+\s*\.\s*)?(\w+)\s*\(", fn.body):
                name = m.group(1)
                if name in _KEYWORDS or name == fn.name:
                    continue
                cands = self.by_name.get(name, [])
                if len(cands) != 1:
                    continue
                tgt = cands[0]
                if tgt.id == fn.id:
                    continue
                self.graph.link(
                    fn.id, tgt.id, EDGE_CALLS, confidence=CONF_HEURISTIC,
                    evidence=[Evidence(fn.file, fn.line, "py-call", f"{name}()")],
                )

    def _emit_sql(self) -> None:
        for fn in self.funcs.values():
            body = fn.body
            if not re.search(r"(?i)\b(select|insert|update|delete)\b", body):
                continue
            for m in re.finditer(r"(?is)\b(select|insert\s+into|update|delete\s+from)\b(.{0,300})", body):
                raw = m.group(1).lower()
                verb = "select" if raw.startswith("select") else (
                    "insert" if raw.startswith("insert") else (
                        "update" if raw.startswith("update") else "delete"))
                for t in _TABLE_NAME.finditer(m.group(0)):
                    table = t.group(1)
                    if table.lower() in ("where", "set", "values", "dual", "select"):
                        continue
                    tid = f"table:{table}"
                    self.graph.ensure(tid, KIND_TABLE, table, attrs={"source": "py-sql"})
                    self.graph.link(
                        fn.id, tid,
                        EDGE_READS if verb == "select" else EDGE_WRITES,
                        confidence=CONF_HEURISTIC,
                        evidence=[Evidence(fn.file, fn.line, "py-sql", f"{verb} {table}")],
                    )


def _looks_like_script(rel: str) -> bool:
    low = rel.lower()
    if "/test" in low or low.startswith("test") or "/tests/" in low:
        return True
    name = low.rsplit("/", 1)[-1]
    return name in ("setup.py", "conftest.py") or name.startswith("manage.py")
