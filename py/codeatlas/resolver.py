"""跨层解析：把前端请求、低码动作匹配到后端路由，并处理模块归集。

匹配规则按强度排序，遇到多个等价候选就拒绝出边（记 unresolved），
绝不用"最像的那个"糊过去——错误的链路会让人做出错误的判断。
"""

from __future__ import annotations

import re
from collections import defaultdict

from .model import (
    CONF_EXACT,
    CONF_HEURISTIC,
    CONF_STRONG,
    EDGE_CONTAINS,
    EDGE_HTTP_CALL,
    EDGE_LOWCODE_BIND,
    Evidence,
    Graph,
    KIND_API_CALL,
    KIND_MODULE,
    KIND_ROUTE,
)
from .frontend import FrontEndpoint, normalize_path, path_variants
from .scanner import Repo


# ---------------------------------------------------------------- 路由索引

class RouteIndex:
    def __init__(self, graph: Graph, extra_prefixes: tuple[str, ...] = ()) -> None:
        self.graph = graph
        self.extra_prefixes = extra_prefixes
        # 归一化路径 -> [(verb, node_id, 原始路径)]
        self.by_template: dict[str, list[tuple[str, str, str]]] = defaultdict(list)
        for n in graph.nodes.values():
            if n.kind != KIND_ROUTE:
                continue
            path = str(n.attrs.get("path", ""))
            verb = str(n.attrs.get("method", "GET")).upper()
            tpl = normalize_path(path)
            self.by_template[tpl].append((verb, n.id, path))

    def match(self, path: str, verb: str = "GET") -> tuple[str | None, str]:
        """返回 (node_id, 说明)。歧义或未命中返回 (None, 原因)。"""
        verb = (verb or "GET").upper()
        cands: list[tuple[str, str, str]] = []
        for variant in path_variants(normalize_path(path), self.extra_prefixes):
            cands.extend(self.by_template.get(variant, []))
        if not cands:
            # 退一步：允许前端比后端多出 /api 之类的前缀
            for tpl, entries in self.by_template.items():
                if _suffix_match(normalize_path(path), tpl):
                    cands.extend(entries)
        if not cands:
            return None, "后端没有匹配的路由"
        if verb != "ANY":
            exact_verb = [c for c in cands if c[0] == verb]
            if exact_verb:
                cands = exact_verb
            elif all(c[0] != "ANY" for c in cands):
                return None, f"路径命中但方法不符（候选 {', '.join(sorted({c[0] for c in cands}))}）"
        unique = {(c[0], c[1]) for c in cands}
        if len(unique) > 1:
            return None, f"命中 {len(unique)} 个候选路由，拒绝猜测"
        return cands[0][1], "matched"


def _suffix_match(a: str, b: str) -> bool:
    """a 与 b 允许一方是另一方的后缀（只差 API 前缀时）。"""
    if a == b:
        return True
    if a.endswith(b) and a[-len(b) - 1: -len(b)] == "/":
        return True
    if b.endswith(a) and b[-len(a) - 1: -len(a)] == "/":
        return True
    return False


# ---------------------------------------------------------------- 主流程

def resolve(
    repo: Repo,
    graph: Graph,
    endpoints: list[FrontEndpoint],
    lowcode_pending: list[dict],
    lowcode_stats: dict,
    extra_prefixes: tuple[str, ...] = (),
) -> dict:
    idx = RouteIndex(graph, extra_prefixes)
    matched = 0
    refused = 0

    # 前端请求 -> 后端路由
    for ep in endpoints:
        api_id = f"api:{ep.file}::{ep.method} {ep.template_path}"
        node = graph.get(api_id)
        if node is None:
            continue
        target, why = idx.match(ep.template_path, ep.method)
        if target is None:
            graph.refuse(
                api_id, ep.template_path, EDGE_HTTP_CALL, why,
                evidence=[{"file": ep.file, "line": ep.line, "rule": ep.rule}],
            )
            refused += 1
            continue
        conf = CONF_EXACT if why == "matched" else CONF_STRONG
        graph.link(
            api_id, target, EDGE_HTTP_CALL, confidence=conf,
            attrs={"raw_path": ep.raw_path, "template": ep.template_path},
            evidence=[Evidence(ep.file, ep.line, ep.rule or "frontend-request", ep.raw_path)],
        )
        matched += 1

    # 低码动作 -> 后端路由
    lc_matched = 0
    for p in lowcode_pending:
        target, why = idx.match(p["path"], p.get("method", "ANY"))
        if target is None:
            graph.refuse(
                p["node"], p["path"], EDGE_LOWCODE_BIND, why,
                evidence=[{"file": p["file"], "line": p["line"], "rule": "lowcode-api"}],
            )
            refused += 1
            continue
        conf = CONF_STRONG if p["adapter"].startswith("descriptor:") else CONF_HEURISTIC
        graph.link(
            p["node"], target, EDGE_LOWCODE_BIND, confidence=conf,
            attrs={"raw_path": p["path"]},
            evidence=[Evidence(p["file"], p["line"], "lowcode-api", p["path"])],
        )
        lc_matched += 1

    # 模块归集：按目录树聚成 module 节点，方便"先看大图再下钻"
    modules = build_modules(repo, graph)

    return {
        "frontend_endpoints": len(endpoints),
        "frontend_matched": matched,
        "lowcode_actions": len(lowcode_pending),
        "lowcode_matched": lc_matched,
        "refused": refused,
        "routes": sum(len(v) for v in idx.by_template.values()),
        "modules": modules,
    }


def build_modules(repo: Repo, graph: Graph, depth: int = 2) -> int:
    """把文件按目录前缀聚成模块，并建立 contains 边。返回模块数。"""
    prefix_to_module: dict[str, str] = {}
    count = 0
    for n in list(graph.nodes.values()):
        if not n.file or n.kind in (KIND_MODULE, KIND_ROUTE) or n.file.endswith(".json"):
            continue
        parts = n.file.split("/")
        if len(parts) < 2:
            continue
        # 跳过根通用目录，找有意义的层级
        seg = "/".join(parts[:min(depth, len(parts) - 1)])
        seg = _strip_common_prefix(seg)
        if not seg:
            continue
        mid = f"module:{seg}"
        if mid not in prefix_to_module:
            prefix_to_module[mid] = mid
            graph.ensure(mid, KIND_MODULE, seg, attrs={"dir": seg})
            count += 1
        graph.link(mid, n.id, EDGE_CONTAINS, confidence=CONF_EXACT,
                   evidence=[Evidence(n.file, n.line, "dir-prefix", seg)])

    # 模块之间的依赖：src 文件所在模块 -> dst 文件所在模块
    node_to_module: dict[str, str] = {}
    for e in graph.edges.values():
        if e.kind == EDGE_CONTAINS and e.src.startswith("module:"):
            node_to_module.setdefault(e.dst, e.src)
    for e in list(graph.edges.values()):
        if e.kind == EDGE_CONTAINS:
            continue
        ms, md = node_to_module.get(e.src), node_to_module.get(e.dst)
        if ms and md and ms != md and e.confidence >= CONF_HEURISTIC:
            graph.link(
                ms, md, f"depends:{e.kind}", confidence=e.confidence,
                evidence=e.evidence[:2],
            )
    return count


_COMMON_ROOTS = {"src", "main", "java", "com", "app", "web", "module", "client", "server"}


def _strip_common_prefix(seg: str) -> str:
    parts = seg.split("/")
    # 只剥掉通用根，保留到第一个有业务含义的目录
    while len(parts) > 1 and parts[0].lower() in _COMMON_ROOTS:
        parts = parts[1:]
    if len(parts) == 1 and parts[0].lower() in _COMMON_ROOTS:
        return ""
    return "/".join(parts[:3])
