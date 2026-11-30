"""跨仓联图。

企业项目几乎不会把所有服务放在一个仓库里。前端一个仓、后端几个服务各一个仓、
低代码平台导出的配置又是一个仓。单个仓分析出来的图天然是断的。

做法不去猜：只在**两边都明确声明了同一组路由**时才连。
  仓 A 的 Feign 客户端声明 POST /api/order/cancel
  仓 B 的 Controller 暴露 POST /api/order/cancel
这种情况是确定的，可以连。其他情况一律不连。

用法：
  python -m codeatlas build A -o outA
  python -m codeatlas build B -o outB
  python -m codeatlas join outA outB -o merged

跨仓边会带上 attrs.crossRepo，视图和报告能分清"同仓调用"和"跨仓调用"。
"""

from __future__ import annotations

import json
import os
from collections import defaultdict

from .model import (
    CONF_STRONG,
    EDGE_HTTP_CALL,
    Evidence,
    Graph,
    graph_from_dict,
)
KIND_ROUTE = "route"
KIND_API = "api_call"


def join(graphs: list[tuple[str, Graph]]) -> tuple[Graph, dict]:
    """把多个仓的图合成一张，只连确定性的跨仓边。"""
    merged = Graph()
    stats: dict = {"repos": [], "cross_links": 0, "unlinked_calls": 0}

    for label, g in graphs:
        repo_stat = {
            "label": label,
            "nodes": len(g.nodes),
            "edges": len(g.edges),
            "routes": 0,
            "outbound": 0,
        }
        for node in g.nodes.values():
            clone = _clone_node(node, label)
            merged.add_node(clone)
            if node.kind == KIND_ROUTE:
                repo_stat["routes"] += 1
            elif node.kind == KIND_API:
                repo_stat["outbound"] += 1
        for edge in g.edges.values():
            merged.add_edge(_clone_edge(edge, label))
        for item in g.unresolved:
            merged.unresolved.append({**item, "_repo": label})
        stats["repos"].append(repo_stat)

    # 建索引：归一化路径 -> [(repo, verb, node_id)]
    routes: dict[str, list[tuple[str, str, str]]] = defaultdict(list)
    calls: list[tuple[str, str, str, str]] = []  # (repo, path, verb, node_id)
    for label, g in graphs:
        for node in g.nodes.values():
            if node.kind == KIND_ROUTE:
                path = str(node.attrs.get("path") or "")
                verb = str(node.attrs.get("method") or "GET").upper()
                routes[_norm(path)].append((label, verb, _prefixed(node.id, label)))
            elif node.kind == KIND_API:
                tpl = str(node.attrs.get("template") or node.attrs.get("path") or "")
                verb = str(node.attrs.get("method") or "GET").upper()
                calls.append((label, _norm(tpl), verb, _prefixed(node.id, label)))

    # 只在"另一个仓"里找目标；同仓的边已经在单仓分析时连过了
    for repo, path, verb, src_id in calls:
        cands = []
        for other_repo, other_verb, dst_id in routes.get(path, []):
            if other_repo == repo:
                continue
            if verb != "ANY" and other_verb not in (verb, "ANY"):
                continue
            cands.append((other_repo, dst_id))
        if len(cands) > 1:
            merged.unresolved.append({
                "src": src_id,
                "dst": path,
                "kind": "cross-repo",
                "reason": f"多个仓都暴露了这个路径（{', '.join(sorted({c[0] for c in cands}))}），拒绝猜测",
            })
            continue
        if not cands:
            continue
        other_repo, dst_id = cands[0]
        merged.link(
            src_id, dst_id, EDGE_HTTP_CALL, confidence=CONF_STRONG,
            attrs={"crossRepo": True, "from": repo, "to": other_repo},
            evidence=[Evidence("", 0, "cross-repo", f"{repo} → {other_repo}: {path}")],
        )
        stats["cross_links"] += 1

    stats["unlinked_calls"] = sum(
        1 for _, path, verb, _ in calls
        if not any(True for _ in routes.get(path, []))
    )
    merged._invalidate()
    return merged, stats


def join_paths(out_dirs: list[str], out_dir: str) -> dict:
    """从多个已构建的输出目录读图，合并后写盘。"""
    from . import ontology, view
    from .onboard import render_onboard
    from .scale import choose_zoom, overview_numbers
    from .tour import build_tour

    graphs: list[tuple[str, Graph]] = []
    for d in out_dirs:
        path = os.path.join(d, "graph.json")
        if not os.path.isfile(path):
            raise FileNotFoundError(f"缺少 {path}，先对该仓运行 build")
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        label = os.path.basename(os.path.dirname(path)) or os.path.basename(d)
        meta_path = os.path.join(d, "meta.json")
        if os.path.isfile(meta_path):
            try:
                with open(meta_path, "r", encoding="utf-8") as fh:
                    meta = json.load(fh)
                label = meta.get("repoName") or os.path.basename(str(meta.get("root") or label))
            except (OSError, json.JSONDecodeError):
                pass
        graphs.append((label, graph_from_dict(data)))

    if not graphs:
        raise ValueError("没有可合并的图")

    merged, stats = join(graphs)
    os.makedirs(out_dir, exist_ok=True)

    overview = overview_numbers(merged)
    tour_payload = build_tour(merged)
    scale_payload = {
        "overview": overview,
        "zoom": choose_zoom(len(merged.nodes), len(merged.edges)),
        "total_nodes": len(merged.nodes),
        "total_edges": len(merged.edges),
    }
    repo_name = " + ".join(label for label, _ in graphs)

    def write(name: str, text: str) -> str:
        p = os.path.join(out_dir, name)
        with open(p, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        return p

    paths = {
        "graph": write("graph.json", merged.to_json()),
        "html": write("index.html", view.to_html(
            merged, title=f"{repo_name} · 跨仓链路图",
            scale=scale_payload, tour=tour_payload,
        )),
        "meta": write("meta.json", json.dumps(
            {"join": stats, "overview": overview}, ensure_ascii=False, indent=2)),
        "onboard": write("onboard.md", render_onboard(merged, overview, tour_payload, repo_name)),
        "ontology": write("ontology.jsonld", json.dumps(
            ontology.build_ontology(merged, repo_name), ensure_ascii=False, indent=2)),
        "turtle": write("ontology.ttl", ontology.to_turtle(
            ontology.build_ontology(merged, repo_name))),
    }
    return {"paths": paths, "stats": stats}


def _norm(path: str) -> str:
    from .frontend import normalize_path

    return normalize_path(path or "/")


def _prefixed(node_id: str, label: str) -> str:
    """给节点 id 加仓前缀，否则两个仓的同名节点会互相覆盖。"""
    return f"{label}::{node_id}"


def _clone_node(node, label: str):
    from .model import Node

    return Node(
        id=_prefixed(node.id, label),
        kind=node.kind,
        name=node.name,
        file=node.file,
        line=node.line,
        attrs={**node.attrs, "_repo": label},
        evidence=list(node.evidence),
    )


def _clone_edge(edge, label: str):
    from .model import Edge

    return Edge(
        src=_prefixed(edge.src, label),
        dst=_prefixed(edge.dst, label),
        kind=edge.kind,
        confidence=edge.confidence,
        attrs=dict(edge.attrs),
        evidence=list(edge.evidence),
    )
