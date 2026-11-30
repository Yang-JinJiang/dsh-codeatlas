"""大规模图的可读性：语义缩放 + 聚合。

问题：真实仓库 5000+ 节点，全画出来是一张毛线球，而且浏览器卡死。
这不是"优化"，是能不能用的问题。

三个手段：

1. **语义缩放（semantic zoom）**
   按缩放级别决定画什么：
     - 远景：只画模块（10~30 个盒子）
     - 中景：模块 + 每模块里的类/接口
     - 近景：加上方法
   人先看大图，再逐步下钻——这才是理解复杂系统的自然顺序。

2. **默认聚合**
   同一类的多个方法在远景下合成一个节点，标签写「OrderService (3 个方法)」。
   点开才展开。

3. **预算裁剪**
   超过 max_nodes 时不画"最不重要"的节点，并在图上明确标注"省略了 N 个"。
   宁可少画并且说清楚，也不要画成一团让人误以为看全了。
"""

from __future__ import annotations

from collections import defaultdict

from .model import (
    EDGE_CONTAINS,
    KIND_MODULE,
    KIND_TABLE,
    Graph,
)


# 层级：数字越大越细
ZOOM_MODULE = 0
ZOOM_TYPE = 1
ZOOM_METHOD = 2

# 各层级保留哪些 kind
_KIND_BY_ZOOM = {
    ZOOM_MODULE: {KIND_MODULE, "page", "route", "lowcode_form", "lowcode_flow", KIND_TABLE},
    ZOOM_TYPE: {KIND_MODULE, "page", "route", "lowcode_form", "lowcode_flow", KIND_TABLE,
                "controller", "service", "mapper", "component", "lowcode_action"},
    ZOOM_METHOD: None,  # 全画
}


def choose_zoom(node_count: int, edge_count: int) -> int:
    """按图的规模自动选一个能看清的层级。"""
    if node_count <= 120:
        return ZOOM_METHOD
    if node_count <= 600:
        return ZOOM_TYPE
    return ZOOM_MODULE


def aggregate(graph: Graph, zoom: int, max_nodes: int = 220) -> dict:
    """把图压到指定层级，返回给前端用的精简结构。

    返回的节点带 agg 字段：聚合节点会列出它代表哪些原始节点，
    前端点开时再用这些 id 去查完整数据。
    """
    keep_kinds = _KIND_BY_ZOOM.get(zoom)

    # 1. 决定参与渲染的节点
    picked: dict[str, dict] = {}
    for n in graph.nodes.values():
        if keep_kinds is not None and n.kind not in keep_kinds:
            continue
        picked[n.id] = {
            "id": n.id, "kind": n.kind, "name": n.name,
            "file": n.file, "line": n.line,
            "attrs": {k: v for k, v in n.attrs.items()
                      if isinstance(v, (str, int, float, bool))},
        }

    # 2. 聚合：把被过滤掉的方法挂到它所属的类型上
    agg: dict[str, list[str]] = defaultdict(list)
    if zoom < ZOOM_METHOD:
        type_of_method: dict[str, str] = {}
        for n in graph.nodes.values():
            if n.kind not in ("method",):
                continue
            owner = str(n.attrs.get("owner", ""))
            if owner:
                type_of_method[n.id] = f"java:Type:{owner}"
        for method_id, type_id in type_of_method.items():
            if type_id in picked and method_id not in picked:
                agg[type_id].append(method_id)

    for tid, members in agg.items():
        if tid in picked:
            picked[tid]["agg"] = {
                "count": len(members),
                "members": members[:200],
                "label": f"{picked[tid]['name']}（{len(members)} 个方法）",
            }

    # 3. 预算裁剪：超出上限时按"度数"裁掉最不重要的
    truncated = 0
    if len(picked) > max_nodes:
        deg: dict[str, int] = defaultdict(int)
        for e in graph.edges.values():
            if e.src in picked:
                deg[e.src] += 1
            if e.dst in picked:
                deg[e.dst] += 1
        # 入口和表永远保留——它们是理解全局的锚点
        anchors = {nid for nid, n in picked.items()
                   if n["kind"] in ("route", "page", "lowcode_form", "lowcode_flow", KIND_TABLE, KIND_MODULE)}
        rest = sorted(
            (nid for nid in picked if nid not in anchors),
            key=lambda x: -deg.get(x, 0),
        )
        budget = max_nodes - len(anchors)
        kept = anchors | set(rest[:max(0, budget)])
        truncated = len(picked) - len(kept)
        picked = {k: v for k, v in picked.items() if k in kept}

    # 4. 边：两端都在才保留；把落到聚合节点上的边归并
    edge_out: list[dict] = []
    seen: set[tuple[str, str, str]] = set()
    for e in graph.edges.values():
        src, dst = e.src, e.dst
        # 被聚合的方法边，重定向到它所属的类型
        if src not in picked:
            owner = _owner_of(graph, src)
            src = owner if owner in picked else src
        if dst not in picked:
            owner = _owner_of(graph, dst)
            dst = owner if owner in picked else dst
        if src not in picked or dst not in picked or src == dst:
            continue
        if e.kind == EDGE_CONTAINS:
            continue
        key = (src, dst, e.kind)
        if key in seen:
            continue
        seen.add(key)
        edge_out.append({
            "src": src, "dst": dst, "kind": e.kind,
            "confidence": e.confidence,
        })

    return {
        "zoom": zoom,
        "nodes": list(picked.values()),
        "edges": edge_out,
        "truncated": truncated,
        "total_nodes": len(graph.nodes),
    }


def _owner_of(graph: Graph, node_id: str) -> str:
    n = graph.get(node_id)
    if n is None:
        return node_id
    owner = str(n.attrs.get("owner", ""))
    return f"java:Type:{owner}" if owner else node_id


def overview_numbers(graph: Graph) -> dict:
    """给人看的一句话结论，替代"37 节点 68 边"这种无意义统计。"""
    from collections import Counter

    kinds = Counter(n.kind for n in graph.nodes.values())
    routes = kinds.get("route", 0)
    pages = kinds.get("page", 0)
    lowcode = kinds.get("lowcode_form", 0) + kinds.get("lowcode_flow", 0)
    tables = kinds.get(KIND_TABLE, 0)

    # 有多少接口能从某个前端/低码入口走到表
    from .trace import Tracer

    t = Tracer(graph)
    reachable = 0
    checked = 0
    for n in graph.nodes.values():
        if n.kind != "route":
            continue
        checked += 1
        for e in graph.out_edges(n.id):
            # 往下走三步内能碰到表，就算走得通
            frontier = [e.dst]
            depth = 0
            found = False
            while frontier and depth < 8:
                nxt = []
                for x in frontier:
                    xn = graph.get(x)
                    if xn is not None and xn.kind == KIND_TABLE:
                        found = True
                        break
                    nxt.extend(ed.dst for ed in graph.out_edges(x))
                if found:
                    break
                frontier = nxt
                depth += 1
            if found:
                reachable += 1
                break

    unresolved = len(graph.unresolved)
    evidence_backed = sum(
        1 for e in graph.edges.values()
        if e.evidence and e.kind != EDGE_CONTAINS
    )
    total_edges = sum(1 for e in graph.edges.values() if e.kind != EDGE_CONTAINS)

    # 分层破坏是"能不能安全改动"的关键信号，放在结论里而不是藏在 doctor 里
    from .fitness import layer_violations
    violations = len(layer_violations(graph))

    # 未解析项要分开看：
    #   stub      低码运行时引用，本来就不在仓库里，不是缺陷
    #   actionable 真的应该有却解析不到的，这才是待办
    stub_items = [u for u in graph.unresolved if u.get("kind") == "lowcode_stub"]
    actionable = len(graph.unresolved) - len(stub_items)

    return {
        "routes": routes,
        "pages": pages,
        "lowcode": lowcode,
        "tables": tables,
        "routes_to_table": reachable,
        "routes_checked": checked,
        "unresolved": len(graph.unresolved),
        "unresolved_actionable": actionable,
        "unresolved_stub": len(stub_items),
        "layer_violations": violations,
        "evidence_ratio": round(evidence_backed / total_edges, 2) if total_edges else 0.0,
        "sentence": _sentence(
            routes, pages, lowcode, tables, reachable, checked, actionable, violations,
        ),
    }


def _sentence(routes, pages, lowcode, tables, reachable, checked, unresolved,
              violations: int = 0) -> str:
    bits = []
    if pages:
        bits.append(f"{pages} 个页面")
    if routes:
        bits.append(f"{routes} 个接口")
    if lowcode:
        bits.append(f"{lowcode} 个低代码资产")
    if tables:
        bits.append(f"{tables} 张表")
    head = "、".join(bits) if bits else "没有识别到入口"

    if checked:
        if reachable == checked:
            tail = f"{checked} 个接口都能从入口一路走到表"
        elif reachable == 0:
            tail = "没有任何接口能走到表（数据层可能没解析到）"
        else:
            tail = f"{checked} 个接口里有 {reachable} 个能走到表，其余可能只做计算或调外部服务"
    else:
        tail = "没有可追踪的接口"
    if violations:
        tail += f"；有 {violations} 处控制器直接调用数据层"
    if unresolved:
        tail += f"；另有 {unresolved} 处无法确定，需人工确认"
    return f"{head}。{tail}。"