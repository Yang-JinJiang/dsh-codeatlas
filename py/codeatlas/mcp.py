"""MCP 服务器（stdio，JSON-RPC 2.0，零依赖）。

为什么自己做而不是用官方 SDK：这台机器和很多内网机器不一定能装依赖。
协议本身很小，自己实现反而更稳，也便于打包进插件。

暴露的工具是刻意设计成"agent 改代码前会问的问题"：
  codeatlas_overview       这个仓库长什么样
  codeatlas_search         我该改的文件在哪
  codeatlas_trace          这个接口/方法往下会做什么（改之前必问）
  codeatlas_impact         改这个会波及谁
  codeatlas_flow_mermaid   给我一张能贴进说明的图
  codeatlas_ontology       这个项目的业务概念和关系
  codeatlas_unresolved     哪些地方工具不敢下结论（要人工看）
"""

from __future__ import annotations

import json
import os
import sys
import traceback
from typing import Any, Callable

from . import __version__, ontology
from .pipeline import build, load_cached, write_outputs
from .trace import Tracer, narrate, to_mermaid, to_flowchart_mermaid

PROTOCOL_VERSION = "2025-06-18"


class Server:
    def __init__(self, repo: str, out_dir: str) -> None:
        self.repo = repo
        self.out_dir = out_dir
        self.graph = None
        self.meta: dict = {}
        self._load()

    # -- 状态 ------------------------------------------------------------
    def _load(self) -> None:
        from .pipeline import is_stale

        cache_file = os.path.join(self.out_dir, "graph.json")
        if not is_stale(self.repo, cache_file):
            g, meta = load_cached(self.repo)
            if g is not None and g.nodes:
                self.graph, self.meta = g, meta
                return
        res = build(self.repo, self.out_dir)
        write_outputs(res, self.out_dir, repo_name=os.path.basename(self.repo))
        self.graph, self.meta = res.graph, res.meta

    def rebuild(self) -> None:
        res = build(self.repo, self.out_dir)
        write_outputs(res, self.out_dir, repo_name=os.path.basename(self.repo))
        self.graph, self.meta = res.graph, res.meta

    # -- 工具 ------------------------------------------------------------
    def tool_specs(self) -> list[dict]:
        return [
            {
                "name": "codeatlas_overview",
                "description": (
                    "查看仓库的跨层结构概览：有多少前端页面、后端接口、低代码资产、数据表，"
                    "以及前端请求到后端接口的匹配率。在动手改代码前先调用这个建立全局认知。"
                ),
                "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
            },
            {
                "name": "codeatlas_search",
                "description": "按名字或文件路径搜索节点（页面、接口、类、方法、表、低码资产）。",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "节点名或路径片段"},
                        "kinds": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "可选，限定类型：page/route/method/service/table/lowcode_form 等",
                        },
                        "limit": {"type": "integer", "description": "返回条数上限，默认 20"},
                    },
                    "required": ["query"],
                    "additionalProperties": False,
                },
            },
            {
                "name": "codeatlas_trace",
                "description": (
                    "追踪一条完整链路：谁触发了它、往下依次调用了什么、最后落到哪张表。"
                    "每步都带 file:line 与置信度。修改任何逻辑前调用这个，避免改错层。"
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "target": {"type": "string", "description": "接口路径、类名、方法名或节点 id"},
                        "with_mermaid": {"type": "boolean", "description": "是否附带 Mermaid 图"},
                    },
                    "required": ["target"],
                    "additionalProperties": False,
                },
            },
            {
                "name": "codeatlas_impact",
                "description": "评估改动影响面：这个节点被哪些入口/上游依赖。改公共方法或表之前必问。",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "target": {"type": "string"},
                        "depth": {"type": "integer", "description": "向上追溯深度，默认 6"},
                    },
                    "required": ["target"],
                    "additionalProperties": False,
                },
            },
            {
                "name": "codeatlas_flow_mermaid",
                "description": "生成可直接贴进 PR / 文档的 Mermaid 图。支持单条链路或整体缩略图。",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "target": {"type": "string", "description": "留空则输出整体模块缩略图"},
                        "kind": {
                            "type": "string",
                            "enum": ["sequence", "flowchart"],
                            "description": "sequence 是单链路时序图，flowchart 是整体结构图",
                        },
                    },
                    "additionalProperties": False,
                },
            },
            {
                "name": "codeatlas_ontology",
                "description": (
                    "获取这个项目的本体：业务域、概念定义、实体列表、关系断言。"
                    "用于统一术语、理解业务模型，或回答「这个名词对应哪段代码」。"
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "format": {"type": "string", "enum": ["summary", "jsonld", "turtle"]},
                    },
                    "additionalProperties": False,
                },
            },
            {
                "name": "codeatlas_unresolved",
                "description": (
                    "列出工具拒绝推断的位置（有线索但证据不足）。这些地方是人工补充映射的清单，"
                    "也是判断「哪里还没被理解」的可靠指标。"
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "limit": {"type": "integer"},
                        "kind": {"type": "string", "description": "只看某类未解析项"},
                    },
                    "additionalProperties": False,
                },
            },
            {
                "name": "codeatlas_join",
                "description": (
                    "把多个仓的图合并成一张跨仓链路图。每个仓先各自 build，再传输出目录。"
                    "只有在两边都明确声明了同一路径时才连边（比如 A 的 Feign 声明了某个接口，"
                    "B 的 Controller 暴露了它），其余一律不猜。"
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "outs": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "各个仓的 build 输出目录",
                        },
                        "out": {"type": "string", "description": "合并结果写到哪"},
                    },
                    "required": ["outs", "out"],
                    "additionalProperties": False,
                },
            },
            {
                "name": "codeatlas_onboard",
                "description": (
                    "接手陌生仓库时第一个调用的工具。返回入职导读：一句话结论、"
                    "建议先看的那条链路、入口列表、谁在写表、还没确定的位置。"
                    "不要先通读源码，先读这份导读，再用 codeatlas_trace 下钻。"
                ),
                "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
            },
            {
                "name": "codeatlas_doctor",
                "description": (
                    "架构体检。指出控制器直接调用 Mapper 这种分层破坏，以及没有任何页面或低代码调用的接口。"
                    "改公共入口或准备重构之前调用。分层破坏必须在写代码前处理，不能留到联调。"
                ),
                "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
            },
            {
                "name": "codeatlas_rebuild",
                "description": "代码改动后重建图谱。修改完代码、需要最新链路时调用。",
                "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
            },
            {
                "name": "codeatlas_snapshot",
                "description": (
                    "保存当前图谱快照。改代码之前调用一次（label 用 before），"
                    "改完后再用 codeatlas_change 对比，就能看出这次改动影响了哪些节点、"
                    "链路形态发生了什么变化。这是防止生产事故最有效的一步。"
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "label": {"type": "string", "description": "快照标签，建议用 before / 需求名"},
                    },
                    "additionalProperties": False,
                },
            },
            {
                "name": "codeatlas_change",
                "description": (
                    "对比改动前后的图谱，输出变更影响报告：新增/删除/字段变化的节点，"
                    "新增/消失的跨层调用，链路形态的前后对比，以及按风险分级的告警。"
                    "能识别 git diff 看不出来的问题，例如绕过中间层、"
                    "表从只读变可写、低码流程新增绑定。"
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "base_ref": {"type": "string", "description": "git 引用，如 origin/main、HEAD~1"},
                        "base_snapshot": {"type": "string", "description": "快照标签，如 before"},
                        "uncommitted": {"type": "boolean", "description": "只对比未提交改动（推断能力有限）"},
                        "format": {"type": "string", "enum": ["markdown", "json"]},
                    },
                    "additionalProperties": False,
                },
            },
        ]

    def call(self, name: str, args: dict) -> str:
        fn = {
            "codeatlas_overview": self._overview,
            "codeatlas_search": self._search,
            "codeatlas_trace": self._trace,
            "codeatlas_impact": self._impact,
            "codeatlas_flow_mermaid": self._mermaid,
            "codeatlas_ontology": self._ontology,
            "codeatlas_unresolved": self._unresolved,
            "codeatlas_rebuild": self._rebuild,
            "codeatlas_snapshot": self._snapshot,
            "codeatlas_change": self._change,
            "codeatlas_onboard": self._onboard,
            "codeatlas_doctor": self._doctor,
            "codeatlas_join": self._join,
        }.get(name)
        if fn is None:
            raise ValueError(f"未知工具：{name}")
        return fn(args)

    def _snapshot(self, args: dict) -> str:
        from .pipeline import build, write_outputs
        from . import change

        label = str(args.get("label") or "before")
        res = build(self.repo, self.out_dir)
        write_outputs(res, self.out_dir, repo_name=os.path.basename(self.repo))
        self.graph, self.meta = res.graph, res.meta
        path = change.snapshot(res, label, self.out_dir)
        return (
            f"已保存快照 `{label}`（{path}）。\n\n"
            f"现在可以改代码，改完调用 codeatlas_change 并传 base_snapshot={label}。"
        )

    def _change(self, args: dict) -> str:
        from . import change
        from .pipeline import build, write_outputs

        root = self.repo
        base_graph = None
        base_label = ""
        changed_files: list[dict] = []

        if args.get("base_snapshot"):
            base_graph, _m, base_label = change.load_snapshot(
                str(args["base_snapshot"]), root, self.out_dir)
            base_label = f"快照 {base_label}"
        elif args.get("base_ref"):
            if not change.git_available(root):
                return "这个仓库没有可用的 git。请改用 base_snapshot（先 codeatlas_snapshot，改完再对比）。"
            base_graph, _m = change.build_at_ref(root, str(args["base_ref"]), self.out_dir)
            base_label = f"git {args['base_ref']}"
            changed_files = change.git_changed_files(root, str(args["base_ref"]))
        elif args.get("uncommitted"):
            if not change.git_available(root):
                return "这个仓库没有可用的 git。请改用 base_snapshot。"
            changed_files = change.git_worktree_changes(root)
            if not changed_files:
                return "没有未提交改动。"
            cur = self.graph
            touched = change._match_changed(changed_files, cur)
            lines = ["# 未提交改动涉及的文件", ""]
            for f, ids in touched.items():
                lines.append(f"- `{f}` → {len(ids)} 个节点")
            lines.append("")
            lines.append("没有基线图，无法判断链路形态变化。")
            lines.append("建议流程：改动前 codeatlas_snapshot，改完再 codeatlas_change --base_snapshot。")
            return "\n".join(lines)
        else:
            return "请提供 base_ref / base_snapshot / uncommitted 之一。"

        res = build(root, self.out_dir)
        write_outputs(res, self.out_dir, repo_name=os.path.basename(root))
        cur = res.graph
        self.graph, self.meta = cur, res.meta

        # 不能只看"文件变了的地方"：被绕过的节点所在文件通常没改，
        # 所以要把 diff 里所有增删节点也并进 sources。
        d0 = change.diff_graphs(base_graph, cur)
        sources: list[str] = []
        if changed_files:
            touched = change._match_changed(changed_files, cur)
            sources.extend(i for ids in touched.values() for i in ids)
        sources.extend(n.id for n in d0["nodes"]["added"])
        sources.extend(n.id for n in d0["nodes"]["removed"])
        sources.extend(c["node"].id for c in d0["nodes"]["changed"])
        for e in d0["edges"]["added"]:
            sources.extend([e.src, e.dst])
        for e in d0["edges"]["removed"]:
            sources.extend([e.src, e.dst])
        sources = sorted(set(sources))

        diff = d0
        chains = change.compare_chains(base_graph, cur, sources[:200])
        from .runtime import load_runtime

        risks = change.assess_risk(diff, chains, cur, base_graph, load_runtime(root))

        if (args.get("format") or "markdown") == "json":
            return json.dumps({
                "base": base_label,
                "counts": diff["counts"],
                "risks": risks,
                "chains": chains,
            }, ensure_ascii=False, indent=2)
        return change.render_report(diff, chains, risks, sources, cur, base_label)

    def _overview(self, _args: dict) -> str:
        g = self.graph
        s = g.stats()
        m = self.meta
        lines = [
            "# 仓库概览",
            f"- 根目录：{self.repo}",
            f"- 扫描文件：{m.get('files', 0)}（{m.get('by_lang', {})}）",
            f"- 节点 {s['nodes']} / 边 {s['edges']} / 未解析 {s['unresolved']}",
            "",
            "## 各层规模",
        ]
        for k, v in s["nodes_by_kind"].items():
            lines.append(f"- {k}: {v}")
        lines.append("")
        lines.append("## 跨层匹配")
        lines.append(
            f"- 前端请求 {m.get('frontend_matched', 0)}/{m.get('frontend_endpoints', 0)} 匹配到后端接口"
        )
        lines.append(
            f"- 低码动作 {m.get('lowcode_matched', 0)}/{m.get('lowcode_actions', 0)} 绑定到后端接口"
        )
        if m.get("lowcode_note"):
            lines.append(f"- 低码提示：{m['lowcode_note']}")
        lines.append("")
        lines.append("## 主要模块")
        mods = [n for n in g.nodes.values() if n.kind == "module"]
        for n in sorted(mods, key=lambda x: len(g.out_edges(x.id)), reverse=True)[:15]:
            lines.append(f"- {n.name}")
        lines.append("")
        lines.append("## 下一步")
        lines.append("- 先调用 codeatlas_onboard，不要从目录树开始读")
        lines.append("- 再调用 codeatlas_doctor，确认没有控制器直连数据层")
        lines.append("- 然后用 codeatlas_trace 追一条真实链路到表")
        return "\n".join(lines)

    def _join(self, args: dict) -> str:
        from .join import join_paths

        outs = args.get("outs") or []
        out = str(args.get("out") or "")
        if not isinstance(outs, list) or not outs or not out:
            return "需要 outs（目录列表）和 out"
        try:
            result = join_paths([str(x) for x in outs], out)
        except (FileNotFoundError, ValueError) as exc:
            return f"合并失败：{exc}"
        stats = result["stats"]
        lines = [f"# 跨仓合并（{len(stats['repos'])} 个仓）", ""]
        for repo in stats["repos"]:
            lines.append(
                f"- {repo['label']}：节点 {repo['nodes']}，边 {repo['edges']}，"
                f"接口 {repo['routes']}，出站 {repo['outbound']}"
            )
        lines.append("")
        lines.append(f"确定的跨仓连接：{stats['cross_links']}")
        if stats["unlinked_calls"]:
            lines.append(f"没有对端的请求：{stats['unlinked_calls']}（对端可能没参与这次合并）")
        lines.append(f"产物：{result['paths']['html']}")
        return "\n".join(lines)

    def _onboard(self, _args: dict) -> str:
        from .onboard import render_onboard
        from .scale import overview_numbers
        from .tour import build_tour

        overview = overview_numbers(self.graph)
        tour = build_tour(self.graph)
        text = render_onboard(
            self.graph, overview, tour, os.path.basename(self.repo),
        )
        return text + (
            "\n## 下一步\n"
            "- 对导读里的第一条链路调用 codeatlas_trace\n"
            "- 调用 codeatlas_doctor 看分层有没有被绕过\n"
        )

    def _doctor(self, _args: dict) -> str:
        from .fitness import render_doctor
        from .scale import overview_numbers

        text = render_doctor(self.graph, overview_numbers(self.graph))
        return text + (
            "\n## 下一步\n"
            "- 有分层破坏时，先把调用挪回服务层，再改业务\n"
            "- 没有调用方的接口，用 codeatlas_trace 确认是外部系统还是死接口\n"
        )

    def _search(self, args: dict) -> str:
        q = str(args.get("query", "")).strip()
        if not q:
            return "请提供 query"
        kinds = args.get("kinds") or None
        limit = int(args.get("limit") or 20)
        hits = self.graph.find_by_name(q, kinds)
        if not hits:
            return f"没有匹配 `{q}` 的节点。"
        hits.sort(key=lambda n: (len(n.name), n.name))
        out = [f"# 搜索 `{q}`（{len(hits)} 个）", ""]
        for n in hits[:limit]:
            out.append(f"- **{n.name}**  [{n.kind}]  `{n.file}:{n.line}`  id=`{n.id}`")
        if len(hits) > limit:
            out.append(f"- 另有 {len(hits) - limit} 个")
        return "\n".join(out)

    def _trace(self, args: dict) -> str:
        target = str(args.get("target", "")).strip()
        node = self.graph.get(target) or _best(self.graph, target)
        if node is None:
            return f"没有找到 `{target}`。可以先用 codeatlas_search 定位。"
        text = narrate(self.graph, node.id)
        if args.get("with_mermaid"):
            text += "\n\n```mermaid\n" + to_mermaid(self.graph, [node.id]) + "\n```\n"
        return text

    def _impact(self, args: dict) -> str:
        target = str(args.get("target", "")).strip()
        node = self.graph.get(target) or _best(self.graph, target)
        if node is None:
            return f"没有找到 `{target}`。"
        depth = int(args.get("depth") or 6)
        hits = Tracer(self.graph).impact(node.id, depth=depth)
        out = [f"# 影响面：{node.name}", f"上游共 {len(hits)} 个节点", ""]
        for h in hits[:60]:
            n = self.graph.get(h)
            if n:
                out.append(f"- {n.name} [{n.kind}] `{n.file}:{n.line}`")
        if len(hits) > 60:
            out.append(f"- 另有 {len(hits) - 60} 个未列出")
        if not hits:
            out.append("- 没有上游依赖，可能是个孤岛或被低码/外部系统调用")
        return "\n".join(out)

    def _mermaid(self, args: dict) -> str:
        target = str(args.get("target") or "").strip()
        kind = args.get("kind") or "sequence"
        if not target:
            return "```mermaid\n" + to_flowchart_mermaid(self.graph) + "\n```"
        node = self.graph.get(target) or _best(self.graph, target)
        if node is None:
            return f"没有找到 `{target}`。"
        if kind == "flowchart":
            return "```mermaid\n" + to_flowchart_mermaid(self.graph) + "\n```"
        return "```mermaid\n" + to_mermaid(self.graph, [node.id]) + "\n```"

    def _ontology(self, args: dict) -> str:
        fmt = args.get("format") or "summary"
        onto = ontology.build_ontology(self.graph, os.path.basename(self.repo))
        if fmt == "jsonld":
            return "```json\n" + json.dumps(onto, ensure_ascii=False, indent=2) + "\n```"
        if fmt == "turtle":
            return "```turtle\n" + ontology.to_turtle(onto) + "\n```"
        lines = ["# 本体摘要", "", "## 概念（已实现的会标 ✔）"]
        for c in onto["tbox"]["classes"]:
            mark = "✔" if c["realized"] else "·"
            lines.append(f"- {mark} **{c['label']}**（{c['@id'].rsplit('#', 1)[-1]}）：{c['definition']}")
        lines.append("")
        lines.append("## 实际出现的业务名词")
        for ctype, terms in onto["glossary"]["terms_by_concept"].items():
            if not terms:
                continue
            lines.append(f"- {ctype}：{', '.join(terms[:20])}")
        lines.append("")
        cov = onto["coverage"]
        lines.append(f"## 覆盖度")
        lines.append(f"- 已映射类型：{', '.join(cov['kinds_mapped']) or '无'}")
        if cov["kinds_unmapped"]:
            lines.append(f"- 未映射类型：{', '.join(cov['kinds_unmapped'])}（这部分还没有语义解释）")
        return "\n".join(lines)

    def _unresolved(self, args: dict) -> str:
        limit = int(args.get("limit") or 50)
        kind = args.get("kind")
        items = [u for u in self.graph.unresolved if not kind or u.get("kind") == kind]
        if not items:
            return "没有未解析项。"
        out = [f"# 未解析项（共 {len(items)}）", "", "这些是工具选择不猜的位置：", ""]
        from collections import Counter

        for k, c in Counter(u.get("kind", "?") for u in items).most_common():
            out.append(f"- {k}: {c}")
        out.append("")
        for u in items[:limit]:
            ev = (u.get("evidence") or [{}])[0]
            out.append(
                f"- `{u.get('dst') or u.get('src')}` — {u.get('reason')}"
                + (f"  (`{ev.get('file')}:{ev.get('line')}`)" if ev.get("file") else "")
            )
        return "\n".join(out)

    def _rebuild(self, _args: dict) -> str:
        self.rebuild()
        s = self.graph.stats()
        return f"已重建：节点 {s['nodes']} / 边 {s['edges']} / 未解析 {s['unresolved']}"


def _best(graph, needle: str):
    hits = graph.find_by_name(needle)
    if not hits:
        return None
    hits.sort(key=lambda x: (len(x.name), x.name))
    return hits[0]


# ---------------------------------------------------------------- JSON-RPC

def serve(repo: str, out_dir: str) -> int:
    srv = Server(repo, out_dir)
    _write_msg = _stdout_writer()

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            continue
        resp = _handle(srv, req)
        if resp is not None:
            _write_msg(resp)
    return 0


def _stdout_writer() -> Callable[[dict], None]:
    def w(obj: dict) -> None:
        sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
        sys.stdout.flush()
    return w


def _handle(srv: Server, req: dict) -> dict | None:
    if not isinstance(req, dict):
        return _err(None, -32600, "无效请求")
    method = req.get("method")
    rid = req.get("id")
    is_notification = "id" not in req

    try:
        if method == "initialize":
            return _ok(rid, {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "codeatlas", "version": __version__},
            })
        if method == "notifications/initialized":
            return None
        if method == "ping":
            return _ok(rid, {})
        if method == "tools/list":
            return _ok(rid, {"tools": srv.tool_specs()})
        if method == "tools/call":
            params = req.get("params") or {}
            name = params.get("name", "")
            args = params.get("arguments") or {}
            try:
                text = srv.call(name, args)
                return _ok(rid, {"content": [{"type": "text", "text": text}], "isError": False})
            except Exception as exc:  # noqa: BLE001
                return _ok(rid, {
                    "content": [{"type": "text", "text": f"工具执行失败：{exc}"}],
                    "isError": True,
                })
        if method == "resources/list":
            return _ok(rid, {"resources": []})
        if method == "prompts/list":
            return _ok(rid, {"prompts": []})
        if is_notification:
            return None
        return _err(rid, -32601, f"不支持的方法：{method}")
    except Exception:  # noqa: BLE001
        return _err(rid, -32603, traceback.format_exc(limit=3))


def _ok(rid: Any, result: dict) -> dict:
    return {"jsonrpc": "2.0", "id": rid, "result": result}


def _err(rid: Any, code: int, msg: str) -> dict:
    return {"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": msg}}
