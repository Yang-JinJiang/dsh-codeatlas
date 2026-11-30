"""架构体检。

这些不是风格建议，是企业项目里已经反复出过事故的分层破坏：
控制器直接打到 Mapper，等于把校验、事务和权限整层跳过。
静态图看得见调用，就该在这里说出来，而不是等线上才发现。
"""

from __future__ import annotations

from .model import EDGE_CALLS, EDGE_HTTP_CALL, EDGE_LOWCODE_BIND, Graph


def layer_violations(graph: Graph) -> list[dict]:
    found: list[dict] = []
    for edge in graph.edges.values():
        if edge.kind != EDGE_CALLS:
            continue
        src = graph.get(edge.src)
        dst = graph.get(edge.dst)
        if src is None or dst is None:
            continue
        src_kind = _owner_kind(graph, src)
        dst_kind = _owner_kind(graph, dst)
        if src_kind == "controller" and dst_kind == "mapper":
            found.append({
                "level": "high",
                "rule": "controller-calls-mapper",
                "why": f"{src.name} 直接调用了 {dst.name}",
                "detail": "控制器绕过了服务层。事务、校验和权限如果写在 Service 上，这条路径不会经过它们。",
                "file": src.file,
                "line": src.line,
            })
    found.sort(key=lambda item: (item["file"], item["line"], item["why"]))
    return found


def orphan_entries(graph: Graph) -> list[dict]:
    """没有任何页面或低代码调用的接口。可能是给别的系统用的，也可能是死接口。"""
    out: list[dict] = []
    for node in graph.nodes.values():
        if node.kind != "route":
            continue
        callers = [
            edge for edge in graph.in_edges(node.id)
            if edge.kind in (EDGE_HTTP_CALL, EDGE_LOWCODE_BIND)
        ]
        if callers:
            continue
        out.append({
            "name": node.name,
            "file": node.file,
            "line": node.line,
        })
    out.sort(key=lambda item: item["name"])
    return out


def render_doctor(graph: Graph, overview: dict) -> str:
    lines = ["# 架构体检", ""]
    sentence = overview.get("sentence")
    if sentence:
        lines.append(sentence)
        lines.append("")
    violations = layer_violations(graph)
    lines.append(f"## 分层破坏（{len(violations)}）")
    lines.append("")
    if not violations:
        lines.append("没有发现控制器直接调用 Mapper。")
    else:
        for item in violations:
            loc = f"`{item['file']}:{item['line']}`" if item["file"] else ""
            lines.append(f"- **{item['why']}** {loc}")
            lines.append(f"  - {item['detail']}")
    lines.append("")
    orphans = orphan_entries(graph)
    lines.append(f"## 没有调用方的接口（{len(orphans)}）")
    lines.append("")
    lines.append("页面和低代码都没连到这些接口。确认是外部系统在用，还是已经没人调用。")
    lines.append("")
    if not orphans:
        lines.append("每个接口至少有一个页面或低代码调用。")
    else:
        for item in orphans[:30]:
            loc = f"`{item['file']}:{item['line']}`" if item["file"] else ""
            lines.append(f"- {item['name']} {loc}".rstrip())
        if len(orphans) > 30:
            lines.append(f"- 另有 {len(orphans) - 30} 个")
    lines.append("")
    return "\n".join(lines)


def _owner_kind(graph: Graph, node) -> str:
    owner = str(node.attrs.get("owner") or "")
    if not owner:
        return node.kind
    typed = graph.get(f"java:Type:{owner}")
    if typed is None:
        return ""
    return typed.kind
