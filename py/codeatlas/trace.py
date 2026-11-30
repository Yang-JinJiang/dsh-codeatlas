"""链路追踪与讲解生成。

这是给人看的核心：从任意一个节点出发，向上找入口、向下找落点，
输出一条带行号、可点击、能贴进 PR 的步骤清单。

刻意不做"完整 BFS 全图"——那种输出没人读。默认只走主链路，
并且在每个分支处标出"这里还有 N 条支路"，让人自己决定要不要下钻。
"""

from __future__ import annotations

from collections import deque

from .model import (
    EDGE_CALLS,
    EDGE_CONTAINS,
    EDGE_HTTP_CALL,
    EDGE_IMPORTS,
    EDGE_INJECTS,
    EDGE_LOWCODE_BIND,
    EDGE_READS,
    EDGE_RENDERS,
    EDGE_ROUTE_HANDLER,
    EDGE_WRITES,
    Graph,
    KIND_LOWCODE_ACTION,
    KIND_LOWCODE_FLOW,
    KIND_LOWCODE_FORM,
    KIND_PAGE,
    KIND_ROUTE,
    KIND_TABLE,
)

# 沿这些边往下走是"业务流程方向"
DOWN_KINDS = (
    EDGE_HTTP_CALL, EDGE_ROUTE_HANDLER, EDGE_CALLS, EDGE_INJECTS,
    EDGE_READS, EDGE_WRITES, EDGE_LOWCODE_BIND, EDGE_RENDERS, EDGE_IMPORTS,
    EDGE_CONTAINS,
)
# 沿这些边往上走是"谁触发了我"
UP_KINDS = (EDGE_HTTP_CALL, EDGE_ROUTE_HANDLER, EDGE_CALLS, EDGE_RENDERS, EDGE_LOWCODE_BIND, EDGE_CONTAINS)

# 低代码节点的包含边是"结构顺序"，前端页面的包含边是"这个页面发起了这些请求"，
# 两者都应当走进去。模块包含与 Java 内部结构会让链路在无关节点之间乱窜，必须排除。
_SKIP_CONTAINS_PREFIXES = ("module:", "java:")

_NOISE = (EDGE_CONTAINS, "depends:")


def _kind_of_edge(e) -> str:
    return e.kind


class Tracer:
    def __init__(self, graph: Graph) -> None:
        self.g = graph

    # -- 找入口 ----------------------------------------------------------
    def entries_for(self, node_id: str, max_depth: int = 12) -> list[list[str]]:
        """向上回溯，返回若干条到入口节点的路径（每条从入口到该节点）。"""
        paths: list[list[str]] = []
        seen: set[str] = set()

        def walk(cur: str, trail: list[str], depth: int) -> None:
            if depth <= 0 or len(paths) >= 6:
                if trail:
                    paths.append(list(reversed(trail)))
                return
            ups = [
                e for e in self.g.in_edges(cur, UP_KINDS)
                if not e.kind.startswith("depends") and not _skip_edge(e)
            ]
            if not ups:
                paths.append(list(reversed(trail)))
                return
            for e in sorted(ups, key=lambda x: -x.confidence)[:3]:
                if e.src in seen:
                    continue
                seen.add(e.src)
                trail.append(e.src)
                walk(e.src, trail, depth - 1)
                trail.pop()

        walk(node_id, [node_id], max_depth)
        # 去重、去环
        out: list[list[str]] = []
        keys = set()
        for p in paths:
            key = "->".join(p)
            if key in keys:
                continue
            keys.add(key)
            out.append(p)
        return out

    # -- 主链路 ----------------------------------------------------------
    def walk_down(self, start: str, max_steps: int = 40) -> list[dict]:
        """从 start 往下走一条主干，返回带证据的步骤列表。

        主干选择不是简单的边优先级：在几个候选里挑"能继续走到数据层"的那个，
        因为那才是业务流程真正的主干。其余记作支路。
        """
        steps: list[dict] = []
        visited = {start}
        cur = start
        for _ in range(max_steps):
            edges = [
                e for e in self.g.out_edges(cur, DOWN_KINDS)
                if e.dst not in visited and not _skip_edge(e)
            ]
            if not edges:
                break
            edges.sort(key=lambda e: (
                # 1) 能不能一路走到数据层：走到表的才是业务主干
                # 2) 边类型：直接调用比文件导入更贴近真实调用链
                # 3) 到表的距离：越短越主干
                # 4) 置信度
                _can_reach_data(self.g, e.dst, visited),
                _priority(e.kind),
                -_depth_to_data(self.g, e.dst, visited),
                -e.confidence,
            ))
            main = edges[0]
            others = edges[1:]
            visited.add(main.dst)
            steps.append(self._step(main, others))
            nxt = self.g.get(main.dst)
            if nxt is None or nxt.kind == KIND_TABLE:
                break
            cur = main.dst
        return steps

    def _step(self, edge, others) -> dict:
        src = self.g.get(edge.src)
        dst = self.g.get(edge.dst)
        ev = edge.evidence[0] if edge.evidence else None
        # 支路按目标节点去重：同一个组件既被 import 又被 render 时
        # 会出现两条边指向同一个节点，对读者是噪音。
        seen_targets: set[str] = set()
        branches: list[dict] = []
        for o in sorted(others, key=lambda x: (-x.confidence, x.kind)):
            if o.dst in seen_targets:
                continue
            seen_targets.add(o.dst)
            n = self.g.get(o.dst)
            branches.append({"to": n.name if n else o.dst, "kind": o.kind})
        return {
            "from": src.name if src else edge.src,
            "to": dst.name if dst else edge.dst,
            "from_id": edge.src,
            "to_id": edge.dst,
            "from_kind": src.kind if src else "",
            "to_kind": dst.kind if dst else "",
            "edge": edge.kind,
            "confidence": edge.confidence,
            "file": ev.file if ev else "",
            "line": ev.line if ev else 0,
            "rule": ev.rule if ev else "",
            "note": ev.note if ev else "",
            "branches": branches[:8],
            "branch_total": len(branches),
        }

    # -- 反向影响面 ------------------------------------------------------
    def impact(self, node_id: str, depth: int = 6, limit: int = 200) -> list[str]:
        """哪些入口会受影响（向上可达集合）。"""
        seen: set[str] = set()
        q = deque([(node_id, 0)])
        hits: list[str] = []
        while q:
            cur, d = q.popleft()
            if d >= depth:
                continue
            for e in self.g.in_edges(cur, UP_KINDS):
                if e.src in seen or _skip_edge(e):
                    continue
                seen.add(e.src)
                hits.append(e.src)
                if len(hits) >= limit:
                    return hits
                q.append((e.src, d + 1))
        return hits


def _priority(kind: str) -> int:
    """数字越小越靠前，代表越接近"业务流程的主干"。"""
    return {
        EDGE_HTTP_CALL: 0,
        EDGE_ROUTE_HANDLER: 1,
        EDGE_CALLS: 2,
        EDGE_LOWCODE_BIND: 4,
        EDGE_CONTAINS: 4,
        EDGE_INJECTS: 5,
        EDGE_READS: 5,
        EDGE_WRITES: 5,
        EDGE_RENDERS: 7,
        EDGE_IMPORTS: 8,
    }.get(kind, 9)


def _skip_edge(e) -> bool:
    """文件/模块级的包含与依赖不是业务链路，遍历时跳过。"""
    if e.kind == EDGE_CONTAINS:
        return e.src.startswith(_SKIP_CONTAINS_PREFIXES)
    if e.kind.startswith("depends:"):
        return True
    return False


def _can_reach_data(graph: Graph, node_id: str, visited: set[str], budget: int = 8) -> int:
    """能不能一路走到表。0 表示能，1 表示不能（排序时能到的靠前）。"""
    node = graph.get(node_id)
    if node is None:
        return 1
    if node.kind == KIND_TABLE:
        return 0
    if budget <= 0:
        return 1
    for e in graph.out_edges(node_id, DOWN_KINDS):
        if e.dst in visited or _skip_edge(e):
            continue
        if _can_reach_data(graph, e.dst, visited | {e.dst}, budget - 1) == 0:
            return 0
    return 1


def _depth_to_data(graph: Graph, node_id: str, visited: set[str], budget: int = 8) -> int:
    """到最近数据表的距离。到不了返回 0（排序时用 -depth，越近越靠前）。"""
    node = graph.get(node_id)
    if node is not None and node.kind == KIND_TABLE:
        return 1
    if budget <= 0:
        return 0
    best = 0
    for e in graph.out_edges(node_id, DOWN_KINDS):
        if e.dst in visited or _skip_edge(e):
            continue
        d = _depth_to_data(graph, e.dst, visited | {e.dst}, budget - 1)
        if d:
            best = max(best, d + 1)
    return best


# ---------------------------------------------------------------- 讲解输出

def narrate(graph: Graph, target: str, max_entries: int = 3) -> str:
    """给一个人/一个 agent 读的链路说明，Markdown。"""
    t = Tracer(graph)
    node = graph.get(target)
    if node is None:
        hits = graph.find_by_name(target)
        if not hits:
            return f"没有找到与 `{target}` 相关的节点。"
        node = hits[0]
    lines: list[str] = []
    lines.append(f"# 链路：{node.name}")
    lines.append("")
    lines.append(f"- 节点：`{node.id}`")
    if node.file:
        lines.append(f"- 位置：`{node.file}:{node.line}`")
    if node.attrs:
        attrs = ", ".join(f"{k}={v}" for k, v in node.attrs.items() if v not in ("", None))
        if attrs:
            lines.append(f"- 属性：{attrs}")
    lines.append("")

    paths = t.entries_for(node.id)
    lines.append(f"## 入口（共找到 {len(paths)} 条回溯路径）")
    lines.append("")
    for i, p in enumerate(paths[:max_entries], 1):
        chain = " → ".join(_label(graph, x) for x in p)
        lines.append(f"{i}. {chain}")
    if len(paths) > max_entries:
        lines.append(f"- 另有 {len(paths) - max_entries} 条路径未展开")
    lines.append("")

    steps = t.walk_down(node.id)
    if steps:
        lines.append("## 往下执行的步骤")
        lines.append("")
        for i, s in enumerate(steps, 1):
            loc = f"`{s['file']}:{s['line']}`" if s["file"] else ""
            conf = f" 置信度 {s['confidence']:.2f}"
            lines.append(f"{i}. **{s['from']}** --{s['edge']}--> **{s['to']}**  {loc}{conf}")
            dst = graph.get(s["to_id"])
            if dst is not None and dst.attrs.get("auth"):
                lines.append(f"   - 权限：`{dst.attrs['auth']}`")
            if s["note"]:
                lines.append(f"   - 依据：{s['note']}（规则 {s['rule']}）")
            if s["branch_total"]:
                names = ", ".join(b["to"] for b in s["branches"][:5])
                more = "" if s["branch_total"] <= 5 else f" 等 {s['branch_total']} 个"
                lines.append(f"   - 此处另有支路：{names}{more}")
        lines.append("")

    imp = t.impact(node.id)
    if imp:
        lines.append(f"## 谁会被这个改动影响（{len(imp)} 个上游节点）")
        lines.append("")
        for x in imp[:20]:
            n = graph.get(x)
            if n:
                lines.append(f"- {n.name}（{n.kind}）`{n.file}:{n.line}`")
        if len(imp) > 20:
            lines.append(f"- 另有 {len(imp) - 20} 个未列出")
        lines.append("")

    lines.append("## 交给人看的说明")
    lines.append("")
    lines.append("写进 PR 或回复时用这几行，不要另起一套说法：")
    lines.append("")
    if node.file:
        lines.append(f"- 位置：`{node.file}:{node.line}`")
    if steps:
        lines.append(f"- 主干终点：{steps[-1]['to']}（{steps[-1]['edge']}）")
    if imp:
        names = []
        for item_id in imp[:5]:
            upstream = graph.get(item_id)
            if upstream is not None:
                names.append(upstream.name)
        if names:
            lines.append("- 上游：" + "、".join(names))
    if node.attrs.get("auth"):
        lines.append(f"- 权限：`{node.attrs['auth']}`")
    lines.append("- 改完调用 codeatlas_change，高风险项逐条写结论")
    lines.append("")

    return "\n".join(lines)


def _label(graph: Graph, node_id: str) -> str:
    n = graph.get(node_id)
    if n is None:
        return node_id
    return f"{n.name}"


# ---------------------------------------------------------------- Mermaid

_MERMAID_ID = __import__("re").compile(r"[^A-Za-z0-9_]")


def _mid(node_id: str) -> str:
    return "n" + str(abs(hash(node_id)) % 10_000_000)


def to_mermaid(graph: Graph, node_ids: list[str] | None = None, max_nodes: int = 120) -> str:
    """把链路渲染成 Mermaid 时序图；只画主干，支路不展开。"""
    t = Tracer(graph)
    if node_ids is None:
        node_ids = [n.id for n in graph.nodes.values() if n.kind == KIND_ROUTE][:1]
    if not node_ids:
        return "%% 空图"
    start = node_ids[0]
    steps = t.walk_down(start)
    if not steps:
        return f"%% {start} 没有可展开的下游"

    seq: list[str] = [start]
    for s in steps:
        seq.append(s["to_id"])

    seen: dict[str, str] = {}
    participants: list[tuple[str, str]] = []

    def pid(node_id: str) -> str:
        if node_id in seen:
            return seen[node_id]
        n = graph.get(node_id)
        raw = n.name if n else node_id
        alias = _MERMAID_ID.sub("_", raw.split("(")[0].split(" ")[0]) or "p"
        if alias[0].isdigit():
            alias = "p_" + alias
        base, i = alias, 1
        while alias in seen.values():
            i += 1
            alias = f"{base}_{i}"
        seen[node_id] = alias
        participants.append((alias, raw))
        return alias

    for nid in seq:
        pid(nid)

    out = ["sequenceDiagram", "    autonumber"]
    for alias, name in participants:
        out.append(f"    participant {alias} as {name}")
    for i in range(len(steps)):
        s = steps[i]
        note = f" [{s['file']}:{s['line']}]" if s["file"] else ""
        arrow = "-->>" if s["confidence"] < 0.8 else "->>"
        out.append(f"    {pid(s['from_id'])}{arrow}{pid(s['to_id'])}: {s['edge']}{note}")
    return "\n".join(out)


def to_flowchart_mermaid(graph: Graph, kinds: tuple[str, ...] | None = None, max_nodes: int = 150) -> str:
    """整图缩略：模块级 flowchart，适合放进 README。"""
    nodes = [n for n in graph.nodes.values() if kinds is None or n.kind in kinds]
    nodes = nodes[:max_nodes]
    keep = {n.id for n in nodes}
    out = ["flowchart TD"]
    for n in nodes:
        label = n.name.replace('"', "'")
        out.append(f'    {_mid(n.id)}["{label}<br/><small>{n.kind}</small>"]')
    for e in graph.edges.values():
        if e.src in keep and e.dst in keep:
            out.append(f"    {_mid(e.src)} -->|{e.kind}| {_mid(e.dst)}")
    return "\n".join(out)
