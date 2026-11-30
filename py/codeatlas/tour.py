"""故事模式：从真实链路里自动挑一条能讲清楚的，切成 6 步导览。

为什么自动挑而不是手写：
手写的导览一旦代码改了就会错，而且没人会去维护。
自动生成的不完美，但永远和代码一致——一致性比精致更重要。

挑选策略（按优先级）：
  1. 跨层最多的一条链路（页面 → … → 表），因为它最能说明"系统怎么跑"
  2. 如果有低代码参与，优先选它，因为那部分人最不熟悉
  3. 步数控制在 5~8 步，太多人看不完
"""

from __future__ import annotations

from .model import Graph, KIND_TABLE
from .trace import DOWN_KINDS, Tracer, _skip_edge

MAX_STEPS = 8
MIN_STEPS = 3


def build_tour(graph: Graph, focus: str | None = None) -> dict:
    """生成一个导览。focus 给定时优先讲那条链路。"""
    tracer = Tracer(graph)

    candidates: list[tuple[int, str, list[dict]]] = []
    for start in _candidate_starts(graph, focus):
        steps = tracer.walk_down(start, max_steps=MAX_STEPS)
        if len(steps) < MIN_STEPS - 1:
            continue
        score = _score(graph, start, steps)
        candidates.append((score, start, steps))

    if not candidates:
        return {"title": "", "steps": []}

    candidates.sort(key=lambda x: -x[0])
    _, start, steps = candidates[0]
    return {
        "title": f"跟着一次请求走一遍",
        "steps": _to_tour_steps(graph, start, steps),
    }


def _candidate_starts(graph: Graph, focus: str | None) -> list[str]:
    if focus and focus in graph.nodes:
        return [focus]
    # 优先低代码入口（人最不熟），再页面，最后接口
    lowcode = [n.id for n in graph.nodes.values()
               if n.kind in ("lowcode_flow", "lowcode_form")]
    pages = [n.id for n in graph.nodes.values() if n.kind == "page"]
    routes = [n.id for n in graph.nodes.values() if n.kind == "route"]
    return lowcode + pages + routes


def _score(graph: Graph, start: str, steps: list[dict]) -> int:
    """跨层越多越好，能到表更好。"""
    kinds: set[str] = set()
    reaches_table = False
    for s in steps:
        kinds.add(s["to_kind"])
        if s["to_kind"] == KIND_TABLE:
            reaches_table = True
    score = len(kinds) * 10 + len(steps)
    if reaches_table:
        score += 30
    n = graph.get(start)
    if n is not None and n.kind.startswith("lowcode"):
        score += 15
    return score


def _to_tour_steps(graph: Graph, start: str, steps: list[dict]) -> list[dict]:
    out: list[dict] = []
    head = graph.get(start)
    if head is None:
        return out

    out.append({
        "node": start,
        "text": _entry_sentence(head),
        "file": head.file,
        "line": head.line,
    })

    for s in steps:
        dst = graph.get(s["to_id"])
        if dst is None:
            continue
        out.append({
            "node": s["to_id"],
            "text": _step_sentence(s, dst),
            "file": s["file"] or dst.file,
            "line": s["line"] or dst.line,
        })
        if len(out) >= MAX_STEPS:
            break

    tail = graph.get(out[-1]["node"]) if out else None
    if tail is not None and tail.kind == KIND_TABLE and len(out) > 1:
        # 上一步已经讲过这张表时不要重复：表是终点，写一次就够了
        prev = graph.get(out[-2]["node"])
        if prev is None or prev.kind != KIND_TABLE:
            out.append({
                "node": tail.id,
                "text": f"数据最终落到表 <b>{_h(tail.name)}</b>。"
                        f"如果这张表还被别的业务写入，改动这里要一起考虑。",
                "file": tail.file,
                "line": tail.line,
            })
    return out


def _entry_sentence(node) -> str:
    if node.kind == "page":
        return (f"从页面 <b>{_h(node.name)}</b> 开始。"
                f"用户在界面上做的操作，最终都会变成一次跨层调用。")
    if node.kind == "route":
        return (f"这是后端暴露的接口 <b>{_h(node.name)}</b>。"
                f"接下来看它把请求交给谁。")
    if node.kind.startswith("lowcode"):
        return (f"<b>{_h(node.name)}</b> 是低代码平台配出来的，"
                f"逻辑不在源码里，所以读代码是找不到的。")
    return f"从 <b>{_h(node.name)}</b> 开始。"


_EDGE_TEXT = {
    "handles": "被这个处理器接手",
    "calls": "调用",
    "injects": "注入依赖",
    "reads": "读取",
    "writes": "写入",
    "http_call": "发起请求",
    "lowcode_bind": "绑定到",
    "renders": "渲染",
    "imports": "引用",
    "contains": "包含",
}


def _step_sentence(step: dict, dst) -> str:
    rel = _EDGE_TEXT.get(step["edge"], step["edge"])
    name = _h(dst.name)
    kind = {
        "controller": "控制器", "method": "方法", "service": "服务",
        "mapper": "数据访问", "table": "数据表", "route": "接口",
        "lowcode_action": "低码动作",
    }.get(dst.kind, "")

    if step["edge"] == "writes":
        return f"<b>{name}</b> 写入了这张表。写操作要特别留意事务和幂等。"
    if step["edge"] == "reads":
        return f"<b>{name}</b> 从这张表读数据。"
    if kind:
        return f"{rel} <b>{name}</b>（{kind}）。"
    return f"{rel} <b>{name}</b>。"


def _h(s: str) -> str:
    return (s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))
