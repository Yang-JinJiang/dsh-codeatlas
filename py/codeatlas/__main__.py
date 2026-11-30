"""命令行入口。

  python -m codeatlas build  <repo>
  python -m codeatlas trace  <repo> --target /api/order
  python -m codeatlas impact <repo> --target OrderService
  python -m codeatlas serve  <repo>          # 启动 MCP stdio 服务
  python -m codeatlas open   <repo>          # 生成并在浏览器打开
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import webbrowser

from . import __version__
from .pipeline import build, load_cached, write_outputs
from .trace import Tracer, narrate, to_mermaid
from . import trace


def _ontology_summary(onto: dict) -> str:
    lines = ["# 本体摘要", "", "## 概念（✔ 表示本项目里真的出现过）"]
    for c in onto["tbox"]["classes"]:
        mark = "✔" if c["realized"] else "·"
        cid = c["@id"].rsplit("#", 1)[-1]
        lines.append(f"- {mark} **{c['label']}**（{cid}）：{c['definition']}")
    lines.append("")
    lines.append("## 关系")
    for p in onto["tbox"]["properties"]:
        mark = "✔" if p["realized"] else "·"
        lines.append(f"- {mark} **{p['label']}**：{p['definition']}")
    lines.append("")
    lines.append("## 实际出现的业务名词")
    for ctype, terms in onto["glossary"]["terms_by_concept"].items():
        if terms:
            lines.append(f"- {ctype}：{', '.join(terms[:20])}")
    lines.append("")
    cov = onto["coverage"]
    lines.append("## 覆盖度")
    lines.append(f"- 已映射类型：{', '.join(cov['kinds_mapped']) or '无'}")
    if cov["kinds_unmapped"]:
        lines.append(f"- 未映射类型：{', '.join(cov['kinds_unmapped'])}（这部分还没有语义解释）")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="codeatlas", description="代码跨层链路图谱")
    ap.add_argument("--version", action="version", version=f"codeatlas {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    b = sub.add_parser("build", help="扫描仓库并生成全部产物")
    b.add_argument("repo")
    b.add_argument("-o", "--out", default=None, help="输出目录，默认 <repo>/.codeatlas")
    b.add_argument("--json", action="store_true", help="同时把摘要打到 stdout")

    t = sub.add_parser("trace", help="追踪一条链路")
    t.add_argument("repo")
    t.add_argument("--target", required=True, help="节点名、路由、方法名，支持模糊匹配")
    t.add_argument("--mermaid", action="store_true", help="同时输出 Mermaid")

    i = sub.add_parser("impact", help="看某个改动会波及谁")
    i.add_argument("repo")
    i.add_argument("--target", required=True)
    i.add_argument("--depth", type=int, default=6)

    s = sub.add_parser("serve", help="以 MCP stdio 协议提供服务")
    s.add_argument("repo")
    s.add_argument("--out", default=None)

    o = sub.add_parser("open", help="生成并打开 HTML 视图")
    o.add_argument("repo")
    o.add_argument("-o", "--out", default=None)

    m = sub.add_parser("mermaid", help="输出 Mermaid 图")
    m.add_argument("repo")
    m.add_argument("--target", default="")
    m.add_argument("--kind", default="sequence", choices=["sequence", "flowchart"])

    u = sub.add_parser("unresolved", help="列出拒绝推断的位置")
    u.add_argument("repo")
    u.add_argument("--limit", type=int, default=50)
    u.add_argument("--kind", default=None)

    on = sub.add_parser("ontology", help="输出本体")
    on.add_argument("repo")
    on.add_argument("--format", default="summary", choices=["summary", "jsonld", "turtle"])

    sn = sub.add_parser("snapshot", help="保存当前图的快照，供之后 diff")
    sn.add_argument("repo")
    sn.add_argument("--label", default="", help="快照标签，比如 before-refund 或 HEAD~1")
    sn.add_argument("-o", "--out", default=None)

    ch = sub.add_parser("change", help="对比两个版本，输出变更影响报告")
    ch.add_argument("repo")
    ch.add_argument("--base-ref", default=None, help="git 引用，如 origin/main、HEAD~1")
    ch.add_argument("--base-snapshot", default=None, help="快照标签或文件路径")
    ch.add_argument("--uncommitted", action="store_true", help="对比未提交改动（推断能力有限）")
    ch.add_argument("--json", action="store_true", help="输出 JSON 而不是 Markdown")
    ch.add_argument("-o", "--out", default=None)

    gate = sub.add_parser("gate", help="CI 门禁：高风险超过上限就失败")
    gate.add_argument("repo")
    gate.add_argument("--base-snapshot", required=True)
    gate.add_argument("--max-high", type=int, default=0)
    gate.add_argument("-o", "--out", default=None)

    doc = sub.add_parser("doctor", help="架构体检：分层破坏和没人调用的接口")
    doc.add_argument("repo")
    doc.add_argument("-o", "--out", default=None)

    ob = sub.add_parser("onboard", help="打印入职导读，接手仓库时先看这个")
    ob.add_argument("repo")

    jn = sub.add_parser("join", help="把多个仓的图合并成跨仓链路图")
    jn.add_argument("outs", nargs="+", help="各个仓的 build 输出目录")
    jn.add_argument("-o", "--out", required=True)

    args = ap.parse_args(argv)

    if args.cmd in ("build", "open"):
        out = args.out or os.path.join(os.path.abspath(args.repo), ".codeatlas")
        res = build(args.repo, out)
        paths = write_outputs(res, out, repo_name=os.path.basename(os.path.abspath(args.repo)))
        print(res.brief())
        print()
        print(f"HTML   {paths['html']}")
        print(f"图数据 {paths['graph']}")
        print(f"本体   {paths['ontology']} / {paths['turtle']}")
        print(f"链路   {paths['flows']}")
        print(f"导读   {paths['onboard']}")
        if args.cmd == "open":
            webbrowser.open("file://" + paths["html"].replace("\\", "/"))
        if getattr(args, "json", False):
            print(json.dumps(res.meta, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "trace":
        g = _load_or_build(args.repo)
        print(narrate(g, args.target))
        if args.mermaid:
            node = _resolve_target(g, args.target)
            if node:
                print("\n```mermaid")
                print(to_mermaid(g, [node.id]))
                print("```")
        return 0

    if args.cmd == "impact":
        g = _load_or_build(args.repo)
        node = _resolve_target(g, args.target)
        if node is None:
            print(f"没有找到 {args.target}")
            return 1
        t = Tracer(g)
        hits = t.impact(node.id, depth=args.depth)
        print(f"{node.name} 的上游影响（{len(hits)} 个）：")
        for h in hits:
            n = g.get(h)
            if n:
                print(f"  - {n.name}  [{n.kind}]  {n.file}:{n.line}")
        return 0

    if args.cmd == "serve":
        from .mcp import serve
        out = args.out or os.path.join(os.path.abspath(args.repo), ".codeatlas")
        return serve(os.path.abspath(args.repo), out)

    if args.cmd == "mermaid":
        g = _load_or_build(args.repo)
        if not args.target:
            print("```mermaid")
            print(trace.to_flowchart_mermaid(g))
            print("```")
            return 0
        node = _resolve_target(g, args.target)
        if node is None:
            print(f"没有找到 {args.target}")
            return 1
        print("```mermaid")
        if args.kind == "flowchart":
            print(trace.to_flowchart_mermaid(g))
        else:
            print(to_mermaid(g, [node.id]))
        print("```")
        return 0

    if args.cmd == "unresolved":
        g = _load_or_build(args.repo)
        items = [u for u in g.unresolved if not args.kind or u.get("kind") == args.kind]
        if not items:
            print("没有未解析项。")
            return 0
        print(f"# 未解析项（共 {len(items)}）\n")
        from collections import Counter

        for k, c in Counter(u.get("kind", "?") for u in items).most_common():
            print(f"- {k}: {c}")
        print()
        for u in items[: args.limit]:
            ev = (u.get("evidence") or [{}])[0]
            loc = f"  ({ev.get('file')}:{ev.get('line')})" if ev.get("file") else ""
            print(f"- `{u.get('dst') or u.get('src')}` — {u.get('reason')}{loc}")
        return 0

    if args.cmd == "ontology":
        from . import ontology as onto_mod

        g = _load_or_build(args.repo)
        onto = onto_mod.build_ontology(g, os.path.basename(os.path.abspath(args.repo)))
        if args.format == "jsonld":
            print(json.dumps(onto, ensure_ascii=False, indent=2))
        elif args.format == "turtle":
            print(onto_mod.to_turtle(onto))
        else:
            print(_ontology_summary(onto))
        return 0

    if args.cmd == "snapshot":
        from . import change

        root = os.path.abspath(args.repo)
        out = args.out or os.path.join(root, ".codeatlas")
        res = build(root, out)
        write_outputs(res, out, repo_name=os.path.basename(root))
        path = change.snapshot(res, args.label, out)
        print(f"快照已保存：{path}")
        print(f"之后可用 --base-snapshot {args.label or 'current'} 对比")
        return 0

    if args.cmd == "gate":
        return _cmd_gate(args)

    if args.cmd == "doctor":
        from .fitness import render_doctor
        from .scale import overview_numbers

        root = os.path.abspath(args.repo)
        graph = _load_or_build(root)
        text = render_doctor(graph, overview_numbers(graph))
        print(text)
        out = args.out or os.path.join(root, ".codeatlas")
        os.makedirs(out, exist_ok=True)
        with open(os.path.join(out, "doctor.md"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        return 0

    if args.cmd == "onboard":
        from .onboard import render_onboard
        from .scale import overview_numbers
        from .tour import build_tour

        root = os.path.abspath(args.repo)
        graph = _load_or_build(root)
        print(render_onboard(
            graph, overview_numbers(graph), build_tour(graph),
            os.path.basename(root),
        ))
        return 0

    if args.cmd == "join":
        from .join import join_paths

        try:
            result = join_paths(args.outs, args.out)
        except (FileNotFoundError, ValueError) as exc:
            print(f"合并失败：{exc}")
            return 1
        stats = result["stats"]
        print(f"合并 {len(stats['repos'])} 个仓")
        for repo in stats["repos"]:
            print(f"  {repo['label']}: 节点 {repo['nodes']} · 边 {repo['edges']}"
                  f" · 接口 {repo['routes']} · 出站请求 {repo['outbound']}")
        print(f"跨仓连接：{stats['cross_links']}")
        if stats["unlinked_calls"]:
            print(f"没有找到对端的请求：{stats['unlinked_calls']}（对端可能不在这次合并的仓里）")
        print(f"\nHTML  {result['paths']['html']}")
        return 0

    if args.cmd == "change":
        return _cmd_change(args)

    return 2


def _cmd_gate(args) -> int:
    """给 CI 用：对比基线，高风险条数超过上限就非零退出。"""
    import contextlib
    import io

    buf = io.StringIO()
    args.base_ref = None
    args.uncommitted = False
    args.json = True
    with contextlib.redirect_stdout(buf):
        rc = _cmd_change(args)
    text = buf.getvalue()
    if rc != 0 and not text.strip().startswith("{"):
        print(text)
        return rc
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        print(text)
        return rc or 1
    high = [r for r in data.get("risks", []) if r.get("level") == "high"]
    print(f"高风险 {len(high)}（上限 {args.max_high}）")
    for r in high:
        print(f"- {r.get('why')}")
    return 1 if len(high) > args.max_high else 0


def _cmd_change(args) -> int:
    from . import change

    root = os.path.abspath(args.repo)
    out = args.out or os.path.join(root, ".codeatlas")
    os.makedirs(out, exist_ok=True)

    # 1. 取基线
    base_label = ""
    base_graph = None
    changed_files: list[dict] = []

    if args.base_snapshot:
        base_graph, _meta, base_label = change.load_snapshot(
            args.base_snapshot, root, out)
        base_label = f"快照 {base_label}"
    elif args.base_ref:
        if not change.git_available(root):
            print("这个仓库没有可用的 git，请改用 --base-snapshot。")
            return 1
        print(f"正在构建 {args.base_ref} 的历史版本…")
        base_graph, _m = change.build_at_ref(root, args.base_ref, out)
        base_label = f"git {args.base_ref}"
        changed_files = change.git_changed_files(root, args.base_ref)
    elif args.uncommitted:
        if not change.git_available(root):
            print("这个仓库没有可用的 git，请改用 --base-snapshot。")
            return 1
        # 未提交改动：没有历史版本的图，只能基于文件级关联给提示
        cur = _load_or_build(root)
        changed_files = change.git_worktree_changes(root)
        if not changed_files:
            print("没有未提交改动。")
            return 0
        touched = change._match_changed(changed_files, cur)
        print("# 未提交改动涉及的文件")
        print("")
        for f, ids in touched.items():
            print(f"- `{f}` → {len(ids)} 个节点")
            for nid in ids[:6]:
                n = cur.get(nid)
                if n:
                    print(f"    - {n.name} [{n.kind}] `{n.file}:{n.line}`")
            if len(ids) > 6:
                print(f"    - 另有 {len(ids) - 6} 个")
        unmapped = [c["path"] for c in changed_files if c["path"] not in touched]
        if unmapped:
            print("")
            print(f"- 未映射到任何节点（可能是新文件或非代码文件）：{len(unmapped)} 个")
            for p in unmapped[:10]:
                print(f"    - `{p}`")
        print("")
        print("提示：没有基线图，无法判断链路形态变化。")
        print("建议流程：改动前 `codeatlas snapshot <repo> --label before`，改完再 `codeatlas change <repo> --base-snapshot before`。")
        return 0
    else:
        print("需要指定基线：--base-ref / --base-snapshot / --uncommitted 三选一。")
        return 2

    # 2. 当前版本
    cur = _load_or_build(root)

    # 3. 找出改动涉及的源节点
    # 关键：不能只看"文件变了的地方"。绕过中间层这类变化，
    # 被绕过的节点所在文件往往没动（比如 StockService 一行没改），
    # 所以必须把 diff 里所有增删节点也并进来。
    d = change.diff_graphs(base_graph, cur)
    sources: list[str] = []
    if changed_files:
        touched = change._match_changed(changed_files, cur)
        sources.extend(i for ids in touched.values() for i in ids)
    sources.extend(n.id for n in d["nodes"]["added"])
    sources.extend(n.id for n in d["nodes"]["removed"])
    sources.extend(c["node"].id for c in d["nodes"]["changed"])
    for e in d["edges"]["added"]:
        sources.append(e.src)
        sources.append(e.dst)
    for e in d["edges"]["removed"]:
        sources.append(e.src)
        sources.append(e.dst)
    sources = sorted(set(sources))

    diff = d
    chains = change.compare_chains(base_graph, cur, sources[:200])
    from .runtime import load_runtime

    risks = change.assess_risk(diff, chains, cur, base_graph, load_runtime(root))
    report = change.render_report(diff, chains, risks, sources, cur, base_label)

    if args.json:
        payload = {
            "base": base_label,
            "sources": sources,
            "counts": diff["counts"],
            "risks": risks,
            "chains": chains,
            "nodes": {
                "added": [{"id": n.id, "name": n.name, "kind": n.kind,
                           "file": n.file, "line": n.line} for n in diff["nodes"]["added"]],
                "removed": [{"id": n.id, "name": n.name, "kind": n.kind,
                             "file": n.file, "line": n.line} for n in diff["nodes"]["removed"]],
                "changed": [{"id": c["node"].id, "name": c["node"].name,
                             "kind": c["node"].kind, "deltas": c["deltas"]}
                            for c in diff["nodes"]["changed"]],
            },
            "edges": {
                "added": [{"src": e.src, "dst": e.dst, "kind": e.kind,
                           "confidence": e.confidence} for e in diff["edges"]["added"]],
                "removed": [{"src": e.src, "dst": e.dst, "kind": e.kind,
                             "confidence": e.confidence} for e in diff["edges"]["removed"]],
                "changed": [{"src": c["edge"].src, "dst": c["edge"].dst,
                             "kind": c["edge"].kind,
                             "old": c["old_confidence"], "new": c["new_confidence"]}
                            for c in diff["edges"]["changed"]],
            },
            "unresolved_added": diff["unresolved"]["added"],
            "unresolved_resolved": diff["unresolved"]["resolved"],
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        # JSON 也落盘，HTML 视图靠它显示"本次变更"
        with open(os.path.join(out, "change.json"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(payload, ensure_ascii=False, indent=1))
    else:
        print(report)
        os.makedirs(out, exist_ok=True)
        p = os.path.join(out, "change-report.md")
        with open(p, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(report)
        # 同时写一份 JSON，让 HTML 视图能把变更叠在图上
        payload = {
            "base": base_label,
            "counts": diff["counts"],
            "risks": risks,
            "nodes": {
                "added": [{"id": n.id, "name": n.name} for n in diff["nodes"]["added"]],
                "removed": [{"id": n.id, "name": n.name} for n in diff["nodes"]["removed"]],
                "changed": [{"id": c["node"].id, "name": c["node"].name}
                            for c in diff["nodes"]["changed"]],
            },
        }
        with open(os.path.join(out, "change.json"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(payload, ensure_ascii=False, indent=1))
        # 重写 HTML，把变更标记叠进去
        try:
            from . import view

            html_path = os.path.join(out, "index.html")
            if os.path.isfile(html_path):
                overlay = _overlay_from(payload)
                with open(html_path, "w", encoding="utf-8", newline="\n") as fh:
                    fh.write(view.to_html(
                        cur,
                        title=f"{os.path.basename(root)} · 代码链路图",
                        change=overlay,
                    ))
        except Exception:  # noqa: BLE001
            pass
        print(f"\n（报告已保存 {p}）")

    return 0


def _overlay_from(payload: dict) -> dict:
    nodes: dict[str, dict] = {}
    for n in payload.get("nodes", {}).get("added", []):
        nodes[n["id"]] = {"op": "added"}
    for n in payload.get("nodes", {}).get("removed", []):
        nodes[n["id"]] = {"op": "removed"}
    for c in payload.get("nodes", {}).get("changed", []):
        nodes[c["id"]] = {"op": "changed"}
    high = [r for r in payload.get("risks", []) if r.get("level") == "high"]
    name_of: dict[str, str] = {}
    for bucket in ("added", "removed", "changed"):
        for n in payload.get("nodes", {}).get(bucket, []):
            name_of[n["id"]] = n.get("name", "")
    for nid, meta in nodes.items():
        nm = name_of.get(nid, "")
        if not nm:
            continue
        for r in high:
            if nm in r.get("why", ""):
                meta["risk"] = r["why"]
                break
    return {
        "base": payload.get("base", ""),
        "counts": payload.get("counts", {}),
        "nodes": nodes,
        "risks": high[:12],
    }


def _load_or_build(repo: str, force: bool = False) -> "Graph":
    from .pipeline import is_stale

    root = os.path.abspath(repo)
    out = os.path.join(root, ".codeatlas")
    if not force and not is_stale(root, os.path.join(out, "graph.json")):
        g, _meta = load_cached(root)
        if g is not None and g.nodes:
            return g
    res = build(root, out)
    write_outputs(res, out, repo_name=os.path.basename(root))
    return res.graph


def _resolve_target(g, needle: str):
    n = g.get(needle)
    if n is not None:
        return n
    hits = g.find_by_name(needle)
    if not hits:
        return None
    hits.sort(key=lambda x: (len(x.name), x.name))
    return hits[0]


if __name__ == "__main__":
    sys.exit(main())
