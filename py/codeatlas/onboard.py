"""入职导读。

图适合探索，不适合第一眼。新人打开仓库后需要的是一份能读完的短文：
这个系统有多大、先看哪一条链路、哪里还没被解析、哪些表被谁写。

内容全部来自图，不另写一套说法，所以代码变了导读会跟着变。
"""

from __future__ import annotations

import re
from collections import defaultdict

from .model import EDGE_READS, EDGE_WRITES, Graph, KIND_TABLE


def render_onboard(graph: Graph, overview: dict, tour: dict, repo_name: str = "repo") -> str:
    lines: list[str] = []
    lines.append(f"# {repo_name} 入职导读")
    lines.append("")
    sentence = overview.get("sentence") or "还没有足够的结构可以总结。"
    lines.append(sentence)
    lines.append("")
    lines.append("交互图在同目录的 `index.html`，双击打开。这份文档只负责把第一眼该看的东西写下来。")
    lines.append("")

    steps = tour.get("steps") or []
    if steps:
        lines.append("## 先看这一条")
        lines.append("")
        lines.append(tour.get("title") or "跟着一次请求走一遍")
        lines.append("")
        for i, step in enumerate(steps, 1):
            text = _plain(step.get("text") or "")
            loc = ""
            if step.get("file"):
                loc = f" `{step['file']}:{step.get('line') or 0}`"
            lines.append(f"{i}. {text}{loc}")
        lines.append("")

    lines.append("## 入口")
    lines.append("")
    entries = [n for n in graph.nodes.values()
               if n.kind in ("page", "route", "lowcode_form", "lowcode_flow")]
    entries.sort(key=lambda n: (-len(graph.in_edges(n.id)) - len(graph.out_edges(n.id)), n.name))
    if not entries:
        lines.append("没有识别到页面、接口或低代码入口。")
    else:
        for n in entries[:24]:
            loc = f"`{n.file}:{n.line}`" if n.file else ""
            extra = ""
            route = n.attrs.get("route")
            if route:
                extra = f" 路由 `{route}`"
            lines.append(f"- **{n.name}**（{n.kind}）{extra} {loc}".rstrip())
        if len(entries) > 24:
            lines.append(f"- 另有 {len(entries) - 24} 个入口，在图里看")
    lines.append("")

    lines.append("## 谁在写表")
    lines.append("")
    writers: dict[str, list[str]] = defaultdict(list)
    for e in graph.edges.values():
        if e.kind != EDGE_WRITES:
            continue
        dst = graph.get(e.dst)
        src = graph.get(e.src)
        if dst is None or dst.kind != KIND_TABLE or src is None:
            continue
        if src.name not in writers[dst.name]:
            writers[dst.name].append(src.name)
    if not writers:
        lines.append("没有识别到写入。可能 SQL 不在注解或 XML 里，或者用的是运行时拼出来的表名。")
    else:
        for table in sorted(writers)[:20]:
            who = "、".join(writers[table][:6])
            lines.append(f"- `{table}` ← {who}")
    lines.append("")

    reads: dict[str, int] = defaultdict(int)
    for e in graph.edges.values():
        if e.kind != EDGE_READS:
            continue
        dst = graph.get(e.dst)
        if dst is not None and dst.kind == KIND_TABLE:
            reads[dst.name] += 1
    only_read = sorted(set(reads) - set(writers))
    if only_read:
        lines.append("只读的表（相对安全，但可能被别的服务写）：")
        lines.append("")
        for table in only_read[:10]:
            lines.append(f"- `{table}`（{reads[table]} 处读取）")
        lines.append("")

    if graph.unresolved:
        actionable = [u for u in graph.unresolved if u.get("kind") != "lowcode_stub"]
        stubs = len(graph.unresolved) - len(actionable)
        lines.append("## 还没确定的地方")
        lines.append("")
        if stubs:
            lines.append(
                f"其中 {stubs} 处是低代码平台的运行时引用：规则存在平台里，"
                f"导出文件只有编号。这些不是缺陷，但读代码永远看不到它们。"
            )
            lines.append("")
        if actionable:
            lines.append("下面这些有线索但证据不够，所以没有画成边。接手时优先看这里。")
            lines.append("")
            for item in actionable[:20]:
                ev = (item.get("evidence") or [{}])[0]
                loc = f" `{ev.get('file')}:{ev.get('line')}`" if ev.get("file") else ""
                lines.append(f"- `{item.get('dst') or item.get('src')}` — {item.get('reason')}{loc}")
            if len(actionable) > 20:
                lines.append(f"- 另有 {len(actionable) - 20} 条")
        lines.append("")

    reading = reading_order(graph, steps)
    if reading:
        lines.append("## 建议的阅读顺序")
        lines.append("")
        lines.append("按这个顺序打开文件，每读一个都能立刻知道它在链路里的位置。")
        lines.append("")
        for i, item in enumerate(reading, 1):
            lines.append(f"{i}. `{item['file']}`{(':' + str(item['line'])) if item.get('line') else ''}"
                         f" — {item['why']}")
        lines.append("")

    return "\n".join(lines)


def reading_order(graph: Graph, tour_steps: list[dict], limit: int = 12) -> list[dict]:
    """从导览链路里推出"先读哪些文件"。

    规则很直白：按链路行进顺序取文件，同一个文件只留第一次出现，
    并说明这个文件在这条链路里扮演什么角色。不按目录树排，因为目录树不反映执行顺序。
    """
    if not tour_steps:
        return []
    out: list[dict] = []
    seen: set[str] = set()
    for step in tour_steps:
        node_id = step.get("node")
        node = graph.get(node_id) if node_id else None
        if node is None:
            continue
        file = node.file
        if not file or file in seen:
            continue
        seen.add(file)
        out.append({
            "file": file,
            "line": node.line,
            "why": _role_hint(node),
        })
        if len(out) >= limit:
            break
    return out


def _role_hint(node) -> str:
    kind = node.kind
    if kind == "page":
        return "用户从这里进来"
    if kind == "api_call":
        return "前端发出的请求"
    if kind == "route":
        return "后端接口定义"
    if kind in ("controller", "method"):
        return "承接请求并转给业务层"
    if kind == "service":
        return "业务规则在这里"
    if kind == "mapper":
        return "与数据库交互"
    if kind == "table":
        return "数据落点"
    if kind.startswith("lowcode"):
        return "低代码配置，逻辑不在源码里"
    if kind == "module":
        return "模块边界"
    return "链路中的一环"


def _plain(text: str) -> str:
    return re.sub(r"</?b>", "", text)
