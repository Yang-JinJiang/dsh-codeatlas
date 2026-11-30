"""编排层：扫描 -> 解析 -> 匹配 -> 落盘。

其他入口（CLI / MCP / DSH 插件）都只调 build()，保证结果一致。
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field

from . import lowcode, ontology, tour, view
from .onboard import render_onboard
from .fitness import layer_violations
from .frontend import FrontendParser
from .golang import GoParser
from .pybackend import PythonParser
from .runtime import coverage_by_file, heat_level, load_runtime, runtime_for
from .java import JavaParser, parse_mybatis_xml
from .model import Graph
from .resolver import resolve
from .config import load_config
from .scanner import Repo
from .scale import choose_zoom, overview_numbers

# 解析逻辑变化时必须递增，否则旧缓存会被误用。
PARSER_VERSION = 8


@dataclass
class BuildResult:
    root: str
    graph: Graph
    meta: dict = field(default_factory=dict)
    out_dir: str = ""

    def brief(self) -> str:
        s = self.graph.stats()
        m = self.meta
        lines = [
            f"仓库：{self.root}",
            f"文件：{m.get('files', 0)}（{_fmt_langs(m.get('by_lang', {}))}）",
            f"节点 {s['nodes']} · 边 {s['edges']} · 拒绝推断 {s['unresolved']}",
            f"入口：页面 {s['nodes_by_kind'].get('page', 0)}"
            f" / 接口 {s['nodes_by_kind'].get('route', 0)}"
            f" / 低码 {s['nodes_by_kind'].get('lowcode_form', 0) + s['nodes_by_kind'].get('lowcode_flow', 0)}",
            f"链路匹配：前端 {m.get('frontend_matched', 0)}/{m.get('frontend_endpoints', 0)}"
            f" · 低码 {m.get('lowcode_matched', 0)}/{m.get('lowcode_actions', 0)}",
            f"分层破坏：{m.get('layer_violations', 0)}",
        ]
        if m.get("lowcode_note"):
            lines.append(f"低码：{m['lowcode_note']}")
        return "\n".join(lines)


def _fmt_langs(d: dict) -> str:
    return ", ".join(f"{k} {v}" for k, v in d.items()) or "无"


def _api_prefixes(cfg: dict, repo: Repo) -> list[str]:
    """配置里写的前缀，加上仓库里唯一能确定的 axios baseURL。

    前缀太多就不自动采用：多套 baseURL 同时套上去会把不该匹配的接口配上。
    """
    out: list[str] = []
    for item in cfg.get("apiPrefixes") or []:
        if isinstance(item, str) and item.startswith("/"):
            out.append(item.rstrip("/") or "/")
    found: list[str] = []
    rx = __import__("re").compile(r"""baseURL\s*:\s*['"](/[^'"]+)['"]""")
    for sf in repo.by_lang("js", "ts", "vue", "tsx"):
        for m in rx.finditer(sf.text):
            p = m.group(1).rstrip("/")
            if p and p != "/":
                found.append(p)
    uniq = sorted(set(found))
    if len(uniq) <= 3:
        out.extend(uniq)
    return list(dict.fromkeys(out))


def build(root: str, out_dir: str | None = None, ignores: set[str] | None = None, quiet: bool = True) -> BuildResult:
    t0 = time.time()
    cfg = load_config(root)
    extra_ignores = set(cfg.get("ignore") or [])
    repo = Repo(root, ignores=(ignores or set()) | extra_ignores).scan()
    graph = Graph()

    prefixes = _api_prefixes(cfg, repo)

    jp = JavaParser(repo, graph)
    jp.parse()
    parse_mybatis_xml(repo, graph, jp)

    fp = FrontendParser(repo, graph, extra_prefixes=tuple(prefixes))
    fp.parse()
    fp.endpoints.extend(getattr(jp, "outbound", []) or [])

    # Go 服务：handler 注册的路由也进匹配表，供前端和跨服务调用对上
    gp = GoParser(repo, graph)
    fp.endpoints.extend(gp.parse() or [])

    # Python 后端：FastAPI / Flask / Django
    pybackend_parser = PythonParser(repo, graph)
    fp.endpoints.extend(pybackend_parser.parse() or [])

    lc_stats = lowcode.parse_lowcode(repo, graph)
    rs = resolve(
        repo, graph, fp.endpoints,
        lc_stats.get("pending_api_bindings", []), lc_stats,
        extra_prefixes=tuple(prefixes),
    )

    meta = {
        "root": root,
        "parser_version": PARSER_VERSION,
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "elapsed_ms": int((time.time() - t0) * 1000),
        **repo.stats(),
        **{k: v for k, v in rs.items()},
        "lowcode_note": lc_stats.get("note", ""),
        "lowcode_adapters": lc_stats.get("adapters_loaded", []),
        "lowcode_files": lc_stats.get("files_recognized", 0),
        "api_prefixes": prefixes,
        "config_error": cfg.get("_error", ""),
        "repoName": os.path.basename(os.path.abspath(root)),
        "layer_violations": len(layer_violations(graph)),
        "has_runtime": bool(load_runtime(root)),
        "coverage_files": len(coverage_by_file(root)),
    }
    # 未解析列表里去掉"待匹配"的内部条目，保持对外干净
    graph.unresolved = [u for u in graph.unresolved if "_pending_api" not in u]
    return BuildResult(root=root, graph=graph, meta=meta, out_dir=out_dir or "")


def write_outputs(result: BuildResult, out_dir: str, repo_name: str = "repo") -> dict:
    os.makedirs(out_dir, exist_ok=True)
    g = result.graph
    g_root = result.root
    paths: dict[str, str] = {}

    p = os.path.join(out_dir, "graph.json")
    _write(p, g.to_json())
    paths["graph"] = p

    # 概览结论 + 规模自适应 + 故事导览
    overview = overview_numbers(g)
    zoom = choose_zoom(len(g.nodes), len(g.edges))
    scale_payload = {"overview": overview, "zoom": zoom,
                     "total_nodes": len(g.nodes), "total_edges": len(g.edges)}
    tour_payload = tour.build_tour(g)

    p = os.path.join(out_dir, "index.html")
    _write(p, view.to_html(
        g,
        title=f"{repo_name} · 代码链路图",
        scale=scale_payload,
        tour=tour_payload,
    ))
    paths["html"] = p

    p = os.path.join(out_dir, "tour.json")
    _write(p, json.dumps(tour_payload, ensure_ascii=False, indent=2))
    paths["tour"] = p

    p = os.path.join(out_dir, "onboard.md")
    _write(p, render_onboard(g, overview, tour_payload, repo_name))
    paths["onboard"] = p

    from .fitness import render_doctor
    p = os.path.join(out_dir, "doctor.md")
    _write(p, render_doctor(g, overview))
    paths["doctor"] = p

    p = os.path.join(out_dir, "ontology.jsonld")
    _write(p, json.dumps(ontology.build_ontology(g, repo_name), ensure_ascii=False, indent=2))
    paths["ontology"] = p

    p = os.path.join(out_dir, "ontology.ttl")
    _write(p, ontology.to_turtle(ontology.build_ontology(g, repo_name)))
    paths["turtle"] = p

    p = os.path.join(out_dir, "meta.json")
    _write(p, json.dumps({**result.meta, "overview": overview}, ensure_ascii=False, indent=2))
    paths["meta"] = p

    # 如果已有变更报告，也挂进页面，避免它只活在终端里
    report = os.path.join(out_dir, "change-report.md")
    change_payload = None
    change_json_path = os.path.join(out_dir, "change.json")
    if os.path.isfile(change_json_path):
        try:
            with open(change_json_path, "r", encoding="utf-8") as fh:
                change_payload = _change_overlay(json.load(fh))
        except (OSError, json.JSONDecodeError):
            change_payload = None

    # 运行时热度：有数据才注入，没数据时视图不显示任何热度标记
    runtime = load_runtime(g_root)
    heat: dict = {}
    if runtime:
        for node in g.nodes.values():
            metrics = runtime_for(node, runtime)
            if not metrics:
                continue
            level = heat_level(metrics)
            if level == "unknown":
                continue
            heat[node.id] = {"level": level, **{k: v for k, v in metrics.items()
                                               if isinstance(v, (str, int, float))}}
    if heat:
        scale_payload["runtime"] = heat

    if change_payload or heat:
        p = os.path.join(out_dir, "index.html")
        _write(p, view.to_html(
            g,
            title=f"{repo_name} · 代码链路图",
            change=change_payload,
            scale=scale_payload,
            tour=tour_payload,
        ))
        paths["html"] = p
    if os.path.isfile(report):
        paths["change_report"] = report

    # Mermaid：给每个有下游的入口出一条
    p = os.path.join(out_dir, "flows.md")
    flows = _flows_markdown(g)
    _write(p, flows)
    paths["flows"] = p

    result.out_dir = out_dir
    return paths


def _flows_markdown(graph: Graph) -> str:
    from . import trace as trace_mod

    t = trace_mod.Tracer(graph)
    routes = [n for n in graph.nodes.values() if n.kind == "route"]
    routes.sort(key=lambda n: n.name)
    parts = [f"# 链路清单\n\n共 {len(routes)} 个后端接口。\n"]
    for n in routes[:120]:
        steps = t.walk_down(n.id)
        if not steps:
            continue
        parts.append(f"\n## {n.name}\n")
        if n.file:
            parts.append(f"位置：`{n.file}:{n.line}`\n")
        parts.append("```mermaid")
        parts.append(trace_mod.to_mermaid(graph, [n.id]))
        parts.append("```\n")
        parts.append("| # | 从 | 关系 | 到 | 位置 | 置信度 |")
        parts.append("|---|----|------|----|------|--------|")
        for i, s in enumerate(steps, 1):
            parts.append(
                f"| {i} | {s['from']} | {s['edge']} | {s['to']} | "
                f"`{s['file']}:{s['line']}` | {s['confidence']:.2f} |"
            )
        parts.append("")
    return "\n".join(parts)


def _write(path: str, text: str) -> None:
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def _change_overlay(payload: dict) -> dict | None:
    """把 change 的 JSON 压成 HTML 视图能直接用的小结构。

    只保留"哪个节点变了、什么风险"，其余细节留在终端报告里。
    视图里塞太多会让图变成看不清的彩点。
    """
    nodes: dict[str, dict] = {}
    for n in payload.get("nodes", {}).get("added", []):
        nodes[n["id"]] = {"op": "added"}
    for n in payload.get("nodes", {}).get("removed", []):
        nodes[n["id"]] = {"op": "removed"}
    for c in payload.get("nodes", {}).get("changed", []):
        nodes[c["id"]] = {"op": "changed"}

    # 把高风险项的标题挂到它涉及的节点上，点开节点就能看到原因。
    # 匹配靠"节点名出现在风险标题里"，这比路径匹配更稳：
    # 报告的标题就是用节点名拼的。
    high = [r for r in payload.get("risks", []) if r.get("level") == "high"]
    for nid, meta in nodes.items():
        name = _node_name_in_payload(payload, nid)
        if not name:
            continue
        for r in high:
            if name and name in r.get("why", ""):
                meta["risk"] = r["why"]
                break

    return {
        "base": payload.get("base", ""),
        "counts": payload.get("counts", {}),
        "nodes": nodes,
        "risks": high[:12],
    }


def _node_name_in_payload(payload: dict, nid: str) -> str:
    for bucket in ("added", "removed"):
        for n in payload.get("nodes", {}).get(bucket, []):
            if n.get("id") == nid:
                return n.get("name", "")
    for c in payload.get("nodes", {}).get("changed", []):
        if c.get("id") == nid:
            return c.get("name", "")
    return ""


# ---------------------------------------------------------------- 缓存

def cache_path(root: str) -> str:
    return os.path.join(root, ".codeatlas", "graph.json")


def is_stale(root: str, cache_file: str) -> bool:
    """缓存是否失效：版本不符，或比源码旧。

    只抽查源码文件，避免每次全量 stat 的成本太高。

    两个坑都踩过：

    1. 版本号写在 meta.json 里，不在 graph.json 里。之前读 graph.json 找它，
       导致缓存永远判过期，每次 trace 都白重建一遍图（实测慢 5 秒）。
    2. exts 里不能含 .json 和 .js 的产物目录。低码配置算源码，
       但 .codeatlas/out/dist 下的 json 不算。
    """
    if not os.path.isfile(cache_file):
        return True
    try:
        cache_mtime = os.path.getmtime(cache_file)
    except OSError:
        return True

    meta_file = os.path.join(os.path.dirname(cache_file), "meta.json")
    try:
        with open(meta_file, "r", encoding="utf-8") as fh:
            meta = json.load(fh)
    except (OSError, json.JSONDecodeError):
        return True
    if meta.get("parser_version") != PARSER_VERSION:
        return True

    exts = (".java", ".kt", ".vue", ".ts", ".tsx", ".jsx", ".xml", ".js")
    skip_dirs = {"node_modules", ".git", "target", "dist", "build",
                 ".codeatlas", "out", "out2", "bigout", "snapshots", "coverage"}
    checked = 0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in skip_dirs]
        for fn in filenames:
            if fn.endswith(".json"):
                if not _json_relevant(dirpath, root):
                    continue
            elif not fn.endswith(exts):
                continue
            checked += 1
            try:
                if os.path.getmtime(os.path.join(dirpath, fn)) > cache_mtime:
                    return True
            except OSError:
                continue
            if checked > 4000:
                return False
    return False


def _json_relevant(dirpath: str, root: str) -> bool:
    """只有低码配置和 codeatlas.json 参与新鲜度判断。

    普通的 package.json、tsconfig 每天都在变，算进来只会让缓存频繁失效。
    """
    rel = os.path.relpath(dirpath, root).replace("\\", "/")
    if rel.startswith(".codeatlas"):
        return False
    return "lowcode" in rel.lower() or os.path.isfile(os.path.join(dirpath, "codeatlas.json"))


def load_cached(root: str) -> tuple[Graph | None, dict]:
    p = cache_path(root)
    if not os.path.isfile(p):
        return None, {}
    try:
        with open(p, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, json.JSONDecodeError):
        return None, {}
    g = Graph()
    from .model import Edge, Evidence, Node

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
    meta_p = os.path.join(root, ".codeatlas", "meta.json")
    meta = {}
    if os.path.isfile(meta_p):
        try:
            with open(meta_p, "r", encoding="utf-8") as fh:
                meta = json.load(fh)
        except (OSError, json.JSONDecodeError):
            meta = {}
    return g, meta
