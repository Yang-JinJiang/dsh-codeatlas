"""CodeAtlas 图模型。

设计原则：每一条边都必须带上"证据"（文件、行号、命中的规则、置信度）。
证据不足时宁可不画，也不要猜——一条错的边比一条缺的边危害大得多。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field, asdict
from typing import Any, Iterable


# 节点种类。前缀分组用 kind 的冒号左边。
KIND_REPO = "repo"
KIND_MODULE = "module"
KIND_PAGE = "page"
KIND_COMPONENT = "component"
KIND_API_CALL = "api_call"
KIND_ROUTE = "route"
KIND_CONTROLLER = "controller"
KIND_METHOD = "method"
KIND_SERVICE = "service"
KIND_MAPPER = "mapper"
KIND_TABLE = "table"
KIND_LOWCODE_FORM = "lowcode_form"
KIND_LOWCODE_FLOW = "lowcode_flow"
KIND_LOWCODE_ACTION = "lowcode_action"
KIND_UNKNOWN = "unknown"

# 边的种类
EDGE_HTTP_CALL = "http_call"      # 前端调用 -> 后端路由
EDGE_ROUTE_HANDLER = "handles"    # 路由 -> 处理方法
EDGE_INJECTS = "injects"          # 类 -> 依赖的类
EDGE_CALLS = "calls"              # 方法 -> 方法
EDGE_READS = "reads"              # 方法 -> 表
EDGE_WRITES = "writes"            # 方法 -> 表
EDGE_RENDERS = "renders"          # 页面 -> 组件
EDGE_IMPORTS = "imports"          # 文件 -> 文件
EDGE_LOWCODE_BIND = "lowcode_bind"  # 低码配置 -> 代码或表
EDGE_CONTAINS = "contains"        # 模块 -> 子节点

# 置信度分档，不是概率，只是固定规则的强弱。
CONF_EXACT = 1.0      # 源码里字面写死的
CONF_STRONG = 0.85    # 类型可解析、命名唯一
CONF_HEURISTIC = 0.65 # 命名推断、约定推断
CONF_WEAK = 0.45      # 仅凭字符串相似

# 低于这个阈值不画边，只记入 unresolved。
MIN_CONFIDENCE = 0.6


@dataclass
class Evidence:
    file: str = ""
    line: int = 0
    rule: str = ""
    note: str = ""

    def to_dict(self) -> dict:
        d = {"file": self.file, "line": self.line, "rule": self.rule}
        if self.note:
            d["note"] = self.note
        return d


@dataclass
class Node:
    id: str
    kind: str
    name: str
    file: str = ""
    line: int = 0
    attrs: dict[str, Any] = field(default_factory=dict)
    evidence: list[Evidence] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "kind": self.kind,
            "name": self.name,
            "file": self.file,
            "line": self.line,
            "attrs": self.attrs,
            "evidence": [e.to_dict() for e in self.evidence],
        }


@dataclass
class Edge:
    src: str
    dst: str
    kind: str
    confidence: float = CONF_EXACT
    attrs: dict[str, Any] = field(default_factory=dict)
    evidence: list[Evidence] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "src": self.src,
            "dst": self.dst,
            "kind": self.kind,
            "confidence": self.confidence,
            "attrs": self.attrs,
            "evidence": [e.to_dict() for e in self.evidence],
        }


def graph_from_dict(data: dict) -> Graph:
    g = Graph()
    for n in data.get("nodes", []):
        g.add_node(Node(
            id=n["id"], kind=n["kind"], name=n["name"], file=n.get("file", ""),
            line=n.get("line", 0), attrs=n.get("attrs", {}),
            evidence=[Evidence(**e) for e in n.get("evidence", [])],
        ))
    for e in data.get("edges", []):
        g.add_edge(Edge(
            src=e["src"], dst=e["dst"], kind=e["kind"],
            confidence=e.get("confidence", 1.0), attrs=e.get("attrs", {}),
            evidence=[Evidence(**ev) for ev in e.get("evidence", [])],
        ))
    g.unresolved = data.get("unresolved", [])
    return g


class Graph:
    """可增量构建的图。重名节点自动去重，边按 (src,dst,kind) 去重。"""

    def __init__(self) -> None:
        self.nodes: dict[str, Node] = {}
        self.edges: dict[tuple[str, str, str], Edge] = {}
        self.unresolved: list[dict] = []
        # 邻接索引。企业仓库几千节点、上万条边时，
        # out_edges/in_edges 每次全表扫描会让 trace 和 change 变成分钟级。
        # 用一个惰性重建的缓存：写入时置脏，查询时按需重建一次。
        self._out: dict[str, list[Edge]] | None = None
        self._in: dict[str, list[Edge]] | None = None

    def _invalidate(self) -> None:
        self._out = None
        self._in = None

    def _build_index(self) -> None:
        out: dict[str, list[Edge]] = {}
        inc: dict[str, list[Edge]] = {}
        for e in self.edges.values():
            out.setdefault(e.src, []).append(e)
            inc.setdefault(e.dst, []).append(e)
        self._out = out
        self._in = inc

    # -- nodes ------------------------------------------------------------
    def add_node(self, node: Node) -> Node:
        exist = self.nodes.get(node.id)
        if exist is None:
            self.nodes[node.id] = node
            return node
        # 合并：后到的信息补全先到的空缺
        if not exist.file and node.file:
            exist.file = node.file
            exist.line = node.line
        for k, v in node.attrs.items():
            exist.attrs.setdefault(k, v)
        exist.evidence.extend(node.evidence)
        return exist

    def ensure(self, node_id: str, kind: str, name: str, **kw) -> Node:
        exist = self.nodes.get(node_id)
        if exist is not None:
            return exist
        return self.add_node(Node(id=node_id, kind=kind, name=name, **kw))

    def get(self, node_id: str) -> Node | None:
        return self.nodes.get(node_id)

    # -- edges ------------------------------------------------------------
    def add_edge(self, edge: Edge) -> bool:
        if edge.confidence < MIN_CONFIDENCE:
            self.unresolved.append(
                {
                    "src": edge.src,
                    "dst": edge.dst,
                    "kind": edge.kind,
                    "confidence": edge.confidence,
                    "reason": "置信度低于阈值，未绘制",
                    "evidence": [e.to_dict() for e in edge.evidence],
                }
            )
            return False
        key = (edge.src, edge.dst, edge.kind)
        exist = self.edges.get(key)
        if exist is None:
            self.edges[key] = edge
            self._invalidate()
            return True
        # 同一条边多次命中：取更高置信度，证据累加（最多保留 8 条）
        exist.confidence = max(exist.confidence, edge.confidence)
        if len(exist.evidence) < 8:
            exist.evidence.extend(edge.evidence)
        return True

    def link(self, src: str, dst: str, kind: str, **kw) -> bool:
        return self.add_edge(Edge(src=src, dst=dst, kind=kind, **kw))

    def refuse(self, src: str, dst: str, kind: str, reason: str, **kw) -> None:
        self.unresolved.append({"src": src, "dst": dst, "kind": kind, "reason": reason, **kw})

    # -- queries ----------------------------------------------------------
    def out_edges(self, node_id: str, kinds: Iterable[str] | None = None) -> list[Edge]:
        if self._out is None:
            self._build_index()
        entries = self._out.get(node_id, [])  # type: ignore[union-attr]
        if not kinds:
            return list(entries)
        ks = set(kinds)
        return [e for e in entries if e.kind in ks]

    def in_edges(self, node_id: str, kinds: Iterable[str] | None = None) -> list[Edge]:
        if self._in is None:
            self._build_index()
        entries = self._in.get(node_id, [])  # type: ignore[union-attr]
        if not kinds:
            return list(entries)
        ks = set(kinds)
        return [e for e in entries if e.kind in ks]

    def find_by_name(self, needle: str, kinds: Iterable[str] | None = None) -> list[Node]:
        low = needle.lower()
        ks = set(kinds) if kinds else None
        hits = []
        for n in self.nodes.values():
            if ks is not None and n.kind not in ks:
                continue
            if low in n.name.lower() or low in n.id.lower():
                hits.append(n)
        return hits

    # -- output -----------------------------------------------------------
    def stats(self) -> dict:
        by_kind: dict[str, int] = {}
        for n in self.nodes.values():
            by_kind[n.kind] = by_kind.get(n.kind, 0) + 1
        by_edge: dict[str, int] = {}
        for e in self.edges.values():
            by_edge[e.kind] = by_edge.get(e.kind, 0) + 1
        return {
            "nodes": len(self.nodes),
            "edges": len(self.edges),
            "unresolved": len(self.unresolved),
            "nodes_by_kind": dict(sorted(by_kind.items())),
            "edges_by_kind": dict(sorted(by_edge.items())),
        }

    def to_dict(self) -> dict:
        return {
            "version": 1,
            "stats": self.stats(),
            "nodes": [n.to_dict() for n in self.nodes.values()],
            "edges": [e.to_dict() for e in self.edges.values()],
            "unresolved": self.unresolved,
        }

    def to_json(self, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=indent)
