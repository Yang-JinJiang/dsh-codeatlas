"""变更影响分析（diff）。

解决的问题：一个需求改完之后，我不知道"都影响了哪些节点的哪些东西"，
"前后区别是什么"。这才是生产事故的主要来源——不是代码写错了，
而是改动的**关联性**没被看见。

做法和普通 git diff 有本质区别：

  普通 diff   比的是文本行。
  这里比的是**图**：节点级（新增/删除/字段变化）+ 边级（新增/删除/变化）
  + 置信度变化 + 跨层链路形态变化。

于是它能回答 git diff 答不了的问题：
  - 这个接口新多了一个上游（可能是低码流程），我原来不知道
  - 某条链路从"直接到表"变成"多绕了一层服务"
  - 某个表从只读变成可写
  - 某个前端页面不再调用这个接口了

三种基线来源，按可靠性排序：
  1. --base-ref <ref>   git 引用（最准，但需要 git）
  2. 快照文件           之前 build 保存的 graph.json（不需要 git）
  3. 未提交改动          只能告诉你"哪些文件变了"，推不出链路变化

没有 git 的机器上，第 2 种是主力用法：改动前先 snapshot，改完再 diff。
"""

from __future__ import annotations

import difflib
import json
import os
import subprocess
from collections import defaultdict

from .fitness import layer_violations
from .model import (
    EDGE_CALLS,
    EDGE_CONTAINS,
    EDGE_HTTP_CALL,
    EDGE_INJECTS,
    EDGE_INJECTS,
    EDGE_LOWCODE_BIND,
    EDGE_READS,
    EDGE_WRITES,
    Graph,
    KIND_TABLE,
)

# 边的身份键：同一条边换了置信度不算"新增"
EdgeKey = tuple[str, str, str]


# ---------------------------------------------------------------- 快照

def snapshot(result, label: str = "", out_dir: str | None = None) -> str:
    """把当前图存成带标签的快照，供之后 diff。返回快照路径。"""
    root = result.root
    base = out_dir or os.path.join(root, ".codeatlas")
    snap_dir = os.path.join(base, "snapshots")
    os.makedirs(snap_dir, exist_ok=True)
    name = label or "current"
    # 文件名只允许安全字符
    safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in name)
    path = os.path.join(snap_dir, f"{safe}.json")
    payload = {
        "label": name,
        "meta": result.meta,
        "graph": result.graph.to_dict(),
    }
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(payload, ensure_ascii=False, indent=1))
    # 顺手维护一个 latest 指针，方便 --base latest
    with open(os.path.join(snap_dir, "latest"), "w", encoding="utf-8") as fh:
        fh.write(safe)
    return path


def load_snapshot(path_or_label: str, root: str, out_dir: str | None = None) -> tuple[Graph, dict, str]:
    """从快照文件或标签加载基线图。

    查找顺序：绝对/相对文件路径 → 输出目录下的 snapshots → 仓库 .codeatlas/snapshots。
    输出目录要放在前面，因为 snapshot 可能用 -o 指到了别处。
    """
    path = path_or_label
    if not os.path.isfile(path):
        dirs = []
        if out_dir:
            dirs.append(os.path.join(out_dir, "snapshots"))
        dirs.append(os.path.join(root, ".codeatlas", "snapshots"))
        for snap_dir in dirs:
            if path_or_label in ("latest", "last"):
                ptr = os.path.join(snap_dir, "latest")
                if os.path.isfile(ptr):
                    with open(ptr, "r", encoding="utf-8") as fh:
                        label = fh.read().strip()
                    cand = os.path.join(snap_dir, f"{label}.json")
                    if os.path.isfile(cand):
                        path = cand
                        break
                continue
            cand = os.path.join(snap_dir, f"{path_or_label}.json")
            if os.path.isfile(cand):
                path = cand
                break
    if not os.path.isfile(path):
        raise FileNotFoundError(f"找不到快照：{path_or_label}")
    with open(path, "r", encoding="utf-8") as fh:
        payload = json.load(fh)
    g = graph_from_dict(payload.get("graph", {}))
    return g, payload.get("meta", {}), payload.get("label", path_or_label)


def graph_from_dict(data: dict) -> Graph:
    """兼容旧调用点。实现在 model.py，图的反序列化属于模型的职责。"""
    from .model import graph_from_dict as _impl

    return _impl(data)


# ---------------------------------------------------------------- git 基线

def git_available(root: str) -> bool:
    try:
        p = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            cwd=root, capture_output=True, text=True, timeout=20,
        )
        return p.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def git_changed_files(root: str, base_ref: str) -> list[dict]:
    """改了哪些文件。返回 [{status, path}]，status 取 A/M/D/R。"""
    try:
        p = subprocess.run(
            ["git", "diff", "--name-status", "--find-renames", f"{base_ref}...HEAD"],
            cwd=root, capture_output=True, text=True, timeout=60,
        )
        if p.returncode != 0:
            p = subprocess.run(
                ["git", "diff", "--name-status", base_ref],
                cwd=root, capture_output=True, text=True, timeout=60,
            )
    except (OSError, subprocess.SubprocessError):
        return []
    out: list[dict] = []
    for line in p.stdout.splitlines():
        bits = line.split("\t")
        if len(bits) < 2:
            continue
        status = bits[0][0].upper()
        if status == "R" and len(bits) >= 3:
            out.append({"status": "R", "path": bits[2], "from": bits[1]})
        else:
            out.append({"status": status, "path": bits[-1]})
    return out


def git_worktree_changes(root: str) -> list[dict]:
    """未提交改动（含未跟踪文件）。"""
    try:
        p = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=root, capture_output=True, text=True, timeout=60,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    out: list[dict] = []
    for line in p.stdout.splitlines():
        if len(line) < 4:
            continue
        code, path = line[:2], line[3:].strip()
        if code.strip() in ("??",):
            out.append({"status": "A", "path": path})
        elif "D" in code:
            out.append({"status": "D", "path": path})
        elif "R" in code:
            out.append({"status": "R", "path": path})
        else:
            out.append({"status": "M", "path": path})
    return out


def build_at_ref(root: str, ref: str, out_dir: str) -> tuple[Graph, dict]:
    """把仓库导出到临时目录并构建，得到历史版本的图。

    用 `git archive` 而不是 `git worktree`：后者会在仓库里留下额外工作区，
    容易干扰 IDE 和用户的 git 状态。
    """
    import shutil
    import tarfile
    import tempfile

    from .pipeline import build

    tmp = tempfile.mkdtemp(prefix="codeatlas-base-")
    try:
        archive = os.path.join(tmp, "src.tar")
        with open(archive, "wb") as fh:
            p = subprocess.run(
                ["git", "archive", "--format=tar", ref],
                cwd=root, stdout=fh, stderr=subprocess.PIPE, timeout=300,
            )
        if p.returncode != 0:
            raise RuntimeError(f"git archive 失败：{p.stderr.decode('utf-8', 'ignore')[:500]}")
        src = os.path.join(tmp, "src")
        os.makedirs(src, exist_ok=True)
        with tarfile.open(archive) as tf:
            tf.extractall(src)
        res = build(src, os.path.join(tmp, "out"))
        return res.graph, res.meta
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------- 文件级关联

def _norm(rel: str) -> str:
    return rel.replace("\\", "/").lstrip("./")


def file_to_nodes(graph: Graph) -> dict[str, list[str]]:
    idx: dict[str, list[str]] = defaultdict(list)
    for n in graph.nodes.values():
        if n.file:
            idx[_norm(n.file)].append(n.id)
    return idx


def _match_changed(changed: list[dict], graph: Graph) -> dict[str, list[str]]:
    """把改动文件映射到图节点。重命名时把旧路径也映射上。"""
    idx = file_to_nodes(graph)
    out: dict[str, list[str]] = {}
    for c in changed:
        keys = [_norm(c["path"])]
        if c.get("from"):
            keys.append(_norm(c["from"]))
        hit: list[str] = []
        for k in keys:
            hit.extend(idx.get(k, []))
            # 目录被改（如整个模块移动）时按前缀兜底
            if not hit:
                for f, ids in idx.items():
                    if f.startswith(k.rstrip("/") + "/"):
                        hit.extend(ids)
        if hit:
            out[c["path"]] = sorted(set(hit))
    return out


def _sources_for(changed: list[dict], base: Graph, cur: Graph) -> list[str]:
    """把改动文件映射到"源节点"：新增的取新图，删除的取旧图，其它优先新图。"""
    out: list[str] = []
    for graph, only_status in ((cur, {"A", "M", "R", None}), (base, {"D"})):
        sub = [c for c in changed if c["status"] in only_status or c["status"] not in ("A", "D", "R")]
        m = _match_changed(sub, graph)
        for ids in m.values():
            out.extend(ids)
    return sorted(set(out))


# ---------------------------------------------------------------- 图 diff

def diff_graphs(base: Graph, cur: Graph) -> dict:
    added_nodes = [n for nid, n in cur.nodes.items() if nid not in base.nodes]
    removed_nodes = [n for nid, n in base.nodes.items() if nid not in cur.nodes]

    changed_nodes = []
    for nid, n in cur.nodes.items():
        old = base.nodes.get(nid)
        if old is None:
            continue
        deltas = _attr_delta(old.attrs, n.attrs)
        if old.name != n.name:
            deltas["name"] = [old.name, n.name]
        if old.kind != n.kind:
            deltas["kind"] = [old.kind, n.kind]
        if deltas:
            changed_nodes.append({"id": nid, "node": n, "deltas": deltas})

    base_edges = {k: e for k, e in base.edges.items()}
    cur_edges = {k: e for k, e in cur.edges.items()}
    added_edges = [e for k, e in cur_edges.items() if k not in base_edges]
    removed_edges = [e for k, e in base_edges.items() if k not in cur_edges]
    changed_edges = []
    for k, e in cur_edges.items():
        old = base_edges.get(k)
        if old is None:
            continue
        if abs(old.confidence - e.confidence) > 1e-6 or old.attrs != e.attrs:
            changed_edges.append({
                "edge": e,
                "old_confidence": old.confidence,
                "new_confidence": e.confidence,
                "attr_changed": old.attrs != e.attrs,
            })

    added_unres = [_u for _u in cur.unresolved if _u not in base.unresolved]
    resolved_unres = [_u for _u in base.unresolved if _u not in cur.unresolved]

    return {
        "nodes": {
            "added": added_nodes,
            "removed": removed_nodes,
            "changed": changed_nodes,
        },
        "edges": {
            "added": added_edges,
            "removed": removed_edges,
            "changed": changed_edges,
        },
        "unresolved": {"added": added_unres, "resolved": resolved_unres},
        "counts": {
            "nodes_added": len(added_nodes),
            "nodes_removed": len(removed_nodes),
            "nodes_changed": len(changed_nodes),
            "edges_added": len(added_edges),
            "edges_removed": len(removed_edges),
            "edges_changed": len(changed_edges),
            "unresolved_added": len(added_unres),
        },
    }


def _attr_delta(old: dict, new: dict) -> dict:
    out: dict = {}
    for k in set(old) | set(new):
        ov, nv = old.get(k), new.get(k)
        if ov != nv:
            out[k] = [ov, nv]
    return out


# ---------------------------------------------------------------- 链路级对比

def _chains_through(graph: Graph, sources: list[str], hops: int = 8) -> dict[str, list[str]]:
    """每个源节点往上找到的入口链路（用节点名做键，便于跨版本比较）。"""
    from .trace import Tracer

    t = Tracer(graph)
    out: dict[str, list[str]] = {}
    for s in sources:
        for path in t.entries_for(s, max_depth=hops)[:6]:
            key = " → ".join(_name(graph, x) for x in path)
            out[key] = path
    return out


def _name(graph: Graph, nid: str) -> str:
    n = graph.get(nid)
    return n.name if n else nid


def compare_chains(base: Graph, cur: Graph, sources: list[str]) -> dict:
    """对比"经过这些改动节点的链路"在两个版本里的形态。

    用确定性的最短路径，不用带截断的 DFS：
    之前用 entries_for 有 6 条上限，采样顺序一变就会凭空产生"消失的路径"，
    那种误报比不报更糟——会让人以为删了东西。

    输出三类稳定信号：
      1. 哪些入口能到达改动节点（前后集合差）
      2. 同一个入口到同一个改动节点，中间经过的节点是否变了
      3. 最短路径长度是否变化
    """
    entry_kinds = {"page", "route", "lowcode_form", "lowcode_flow"}

    def entries_to(g: Graph, target: str) -> dict[str, list[str]]:
        """入口 -> 到 target 的最短路径（含两端）。只保留真正的入口。"""
        from collections import deque

        rev: dict[str, list[str]] = defaultdict(list)
        for e in g.edges.values():
            if _skip_for_chain(e):
                continue
            rev[e.dst].append(e.src)

        out: dict[str, list[str]] = {}
        seen = {target}
        q = deque([(target, [target])])
        while q:
            node, path = q.popleft()
            if len(path) > 12:
                continue
            for parent in rev.get(node, []):
                if parent in seen:
                    continue
                seen.add(parent)
                new_path = path + [parent]
                pn = g.get(parent)
                if pn is not None and pn.kind in entry_kinds:
                    out[pn.name] = list(reversed(new_path))
                else:
                    q.append((parent, new_path))
        return out

    per_source: list[dict] = []
    for s in sources[:120]:
        if s not in base.nodes and s not in cur.nodes:
            continue
        b_entries = entries_to(base, s) if s in base.nodes else {}
        c_entries = entries_to(cur, s) if s in cur.nodes else {}
        added = sorted(set(c_entries) - set(b_entries))
        removed = sorted(set(b_entries) - set(c_entries))
        shape = []
        for name in sorted(set(b_entries) & set(c_entries)):
            b_names = [n.name if (n := base.get(x)) else x for x in b_entries[name]]
            c_names = [n.name if (n := cur.get(x)) else x for x in c_entries[name]]
            if b_names != c_names:
                shape.append({
                    "entry": name,
                    "before": b_names,
                    "after": c_names,
                })
        node = cur.get(s) or base.get(s)
        if added or removed or shape:
            per_source.append({
                "source": node.name if node else s,
                "source_id": s,
                "entries_added": added,
                "entries_removed": removed,
                "shape_changes": shape,
            })

    return {
        "per_source": per_source,
        "before_total": sum(1 for s in sources if s in base.nodes),
        "after_total": sum(1 for s in sources if s in cur.nodes),
    }


def _skip_for_chain(e) -> bool:
    """文件/模块级包含与依赖不是业务链路。"""
    if e.kind == EDGE_CONTAINS and e.src.startswith(("module:", "java:")):
        return True
    return e.kind.startswith("depends:")


def _step_shape(graph: Graph, path: list[str]) -> list[str]:
    """一条链路的"形状"：节点名 + 节点类型，忽略行号。"""
    out = []
    for nid in path:
        n = graph.get(nid)
        if n is None:
            out.append(nid)
        else:
            out.append(f"{n.name}[{n.kind}]")
    return out


def detect_bypasses(base: Graph, cur: Graph) -> list[dict]:
    """检出"绕过中间层"——这类变化最危险，也最容易被 git diff 掩盖。

    判据：改动前从 A 到 C 的最短路径经过 B（A→…→B→…→C），
    改动后 A 能到 C 但路径里没有 B 了，且 B 是带逻辑的节点（service/controller/mapper）。

    早期实现只算两跳可达性，导致"A→B→C→D 里 B 被绕过"这种要隔三层的情况漏检。
    这里改成完整最短路径比较：对每个源节点算出到所有可达节点的最短路径，
    再逐节点比对"旧路径上的中间环节是否还在这条路上"。
    """
    logic_kinds = {"service", "controller", "mapper"}
    rels = (EDGE_CALLS, EDGE_INJECTS, EDGE_HTTP_CALL, EDGE_LOWCODE_BIND)

    def shortest_paths(g: Graph, src: str, max_depth: int = 10) -> dict[str, list[str]]:
        """BFS，返回 节点 -> 从 src 到它的最短路径（含两端）。"""
        from collections import deque

        out: dict[str, list[str]] = {}
        q = deque([(src, [src])])
        seen = {src}
        while q:
            node, path = q.popleft()
            if len(path) > max_depth:
                continue
            for e in g.out_edges(node, rels):
                if e.dst in seen:
                    continue
                seen.add(e.dst)
                np = path + [e.dst]
                out[e.dst] = np
                q.append((e.dst, np))
        return out

    hits: list[dict] = []
    # 只比两边都存在的源节点，避免把"全新功能"误判成绕过
    for src_id in set(base.nodes) & set(cur.nodes):
        pre = shortest_paths(base, src_id)
        post = shortest_paths(cur, src_id)
        if not pre or not post:
            continue

        # 按"被绕过的中间节点"聚合，同一个 B 可能影响多个终点
        bypassed: dict[str, list[str]] = defaultdict(list)
        for dst, old_path in pre.items():
            if dst not in post:
                continue  # 到不了的不算绕过，算断链（另有告警）
            new_path = post[dst]
            # 旧路径上的中间环节（不含两端）
            old_mids = old_path[1:-1]
            if not old_mids:
                continue
            for mid in old_mids:
                if mid in new_path:
                    continue
                mn = base.get(mid)
                if mn is None or mn.kind not in logic_kinds:
                    continue
                bypassed[mid].append(dst)

        for mid, dsts in bypassed.items():
            mn = base.get(mid)
            if mn is None:
                continue
            src_node = base.get(src_id)
            # 取一个终点做示例，把前后路径都带上，便于人核对
            example = dsts[0]
            hits.append({
                "source": src_node.name if src_node else src_id,
                "bypassed": mn.name,
                "bypassed_kind": mn.kind,
                "now_direct_to": [
                    (cur.get(x) or base.get(x)).name
                    for x in dsts[:6] if (cur.get(x) or base.get(x))
                ],
                "affected": len(dsts),
                "path_before": [base.get(x).name if base.get(x) else x
                                for x in pre[example]],
                "path_after": [cur.get(x).name if cur.get(x) else x
                               for x in post[example]],
                "evidence": {
                    "file": mn.file,
                    "line": mn.line,
                },
            })
    return hits


# ---------------------------------------------------------------- 下游影响

def downstream_impact(cur: Graph, sources: list[str], depth: int = 4) -> list[dict]:
    """改动节点往下游能影响多远：哪些入口、哪些表、哪些低码资产会被波及。"""
    from .trace import Tracer

    t = Tracer(cur)
    seen: set[str] = set()
    for s in sources:
        seen.add(s)
        seen.update(t.impact(s, depth=depth))

    buckets: dict[str, list[dict]] = defaultdict(list)
    for nid in sorted(seen):
        n = cur.get(nid)
        if n is None:
            continue
        label = "entry" if n.kind in ("route", "page", "lowcode_form", "lowcode_flow") else (
            "data" if n.kind == KIND_TABLE else "logic"
        )
        buckets[label].append({
            "id": nid, "name": n.name, "kind": n.kind,
            "file": n.file, "line": n.line,
        })
    return [{"bucket": k, "items": v} for k, v in sorted(buckets.items())]


# ---------------------------------------------------------------- 风险判定

_READ_ONLY_HINT = ("select", "query", "find", "get", "list", "count", "load")
_WRITE_HINT = ("insert", "update", "delete", "save", "create", "remove", "batch")


def _looks_write(name: str) -> bool:
    low = name.lower()
    return any(h in low for h in _WRITE_HINT)


def assess_risk(diff: dict, chains: dict, cur: Graph, base: Graph,
                runtime: dict | None = None) -> list[dict]:
    """把 diff 里值得警惕的模式挑出来。

    规则都不猜——每条都基于具体的边或属性变化，并给出原因。
    需要 base 图是因为"绕过中间层"这类判定必须看跨版本的可达性变化。
    runtime 是可选的运行时指标；没有就把风险判成与热度无关，而不是假设它不重要。
    """
    risks: list[dict] = []
    node_name = lambda nid: (cur.get(nid).name if cur.get(nid) else nid)  # noqa: E731

    from .runtime import heat_level, runtime_for

    runtime = runtime or {}

    def heat_note(node) -> str:
        """把热度写进说明。没有数据就不加这句，绝不假设。"""
        level = heat_level(runtime_for(node, runtime))
        if level == "hot":
            return " 运行时数据表明这是高频接口，改动影响面大。"
        if level == "warm":
            return " 运行时数据表明这是常用接口。"
        if level == "cold":
            return " 运行时数据表明调用量很低，影响面有限。"
        return ""

    # 1. 新增上游：一个已存在的接口/方法突然多了一个调用方
    for e in diff["edges"]["added"]:
        dst = cur.get(e.dst)
        if dst is None:
            continue
        if dst.kind in ("route", "method", "table") and e.kind in (
            EDGE_HTTP_CALL, EDGE_CALLS, EDGE_LOWCODE_BIND, EDGE_READS, EDGE_WRITES,
        ):
            risks.append({
                "level": "high" if e.kind in (EDGE_WRITES, EDGE_LOWCODE_BIND) else "medium",
                "why": f"新增调用方：{node_name(e.src)} → {dst.name}",
                "detail": f"关系 {e.kind}，置信度 {e.confidence:.2f}。"
                          f"如果 {dst.name} 是共享接口或共享表，其他业务路径的行为可能随之改变。"
                          + heat_note(dst),
                "evidence": [ev.to_dict() for ev in e.evidence[:2]],
            })

    # 2. 表从只读变成可写（最典型的静默事故来源）
    for ch in diff["edges"]["changed"]:
        e = ch["edge"]
        risks.append({
            "level": "medium",
            "why": f"关系强度变化：{node_name(e.src)} → {node_name(e.dst)}",
            "detail": f"{ch['old_confidence']:.2f} → {ch['new_confidence']:.2f}，"
                      f"说明解析依据变了（可能是代码写法改变导致推断路径不同）。",
            "evidence": [ev.to_dict() for ev in e.evidence[:2]],
        })

    # 3. 新增写表
    for e in diff["edges"]["added"]:
        if e.kind == EDGE_WRITES and e.dst.startswith("table:"):
            risks.append({
                "level": "high",
                "why": f"新增数据写入：{node_name(e.src)} 开始写 {node_name(e.dst)}",
                "detail": "这张表此前不在这个方法的写入路径上。"
                          "检查是否有事务、幂等、以及依赖这张表的下游报表/同步任务。",
                "evidence": [ev.to_dict() for ev in e.evidence[:2]],
            })

    # 4. 绕过中间层：最危险的一类，git diff 里看不出来
    for b in detect_bypasses(base, cur):
        before = " → ".join(b.get("path_before", []))
        after = " → ".join(b.get("path_after", []))
        detail = (
            f"{b['bypassed']}（{b['bypassed_kind']}）里的校验、权限、事务边界、日志"
            f"现在会被跳过。这是生产事故最常见的形态：功能看起来正常，但缺了一层保护。\n\n"
            f"前：{before}\n后：{after}"
        )
        if b.get("affected", 1) > 1:
            detail += f"\n\n同一个中间层被绕过，影响 {b['affected']} 个下游节点。"
        risks.append({
            "level": "high",
            "why": f"绕过中间层：{b['source']} 不再经 {b['bypassed']}",
            "detail": detail,
            "evidence": [b["evidence"]] if b["evidence"].get("file") else [],
        })

    # 5. 原有入口不再到达某个节点：可能是断链
    for item in chains.get("per_source", []):
        if item.get("entries_removed"):
            risks.append({
                "level": "high",
                "why": f"{item['source']} 不再从这些入口可达：{', '.join(item['entries_removed'][:3])}",
                "detail": "改动后这条路径断了。如果是功能下线则正常；"
                          "如果是意外，说明有调用方在跑一段已经到不了的逻辑。",
                "evidence": [],
            })

    # 6. 路径中间节点改变：说明分层结构变了。这是最该被看见的一类
    for item in chains.get("per_source", []):
        for ch in item.get("shape_changes", [])[:3]:
            before, after = ch["before"], ch["after"]
            if before == after:
                continue
            dropped = [n for n in before if n not in after]
            added = [n for n in after if n not in before]
            if not dropped and not added:
                continue
            detail = f"前：{' → '.join(before)}\n后：{' → '.join(after)}"
            if dropped:
                detail += (
                    f"\n\n消失的中间环节：{', '.join(dropped)}。"
                    f"如果那一层负责校验、权限、事务或日志，这些行为现在被静默跳过了。"
                )
            if added:
                detail += f"\n新增环节：{', '.join(added)}。确认新层的职责边界。"
            risks.append({
                "level": "high" if dropped else "medium",
                "why": f"分层结构改变（从 {ch['entry']} 到 {item['source']}）",
                "detail": detail,
                "evidence": [],
            })

    # 5. 新增低码绑定：源码里看不见的调用方
    for e in diff["edges"]["added"]:
        if e.kind == EDGE_LOWCODE_BIND:
            risks.append({
                "level": "high",
                "why": f"低代码新绑定了后端接口：{node_name(e.dst)}",
                "detail": "这条调用关系不在源码里，代码搜索找不到。"
                          "改这个接口前必须确认低码流程的入参和幂等。",
                "evidence": [ev.to_dict() for ev in e.evidence[:2]],
            })

    # 6. 删除节点但仍有引用（悬空）
    removed_ids = {n.id for n in diff["nodes"]["removed"]}
    if removed_ids:
        orphans = [
            e for e in diff["edges"]["changed"]
            if e["edge"].dst in removed_ids or e["edge"].src in removed_ids
        ]
        if orphans:
            risks.append({
                "level": "high",
                "why": f"{len(removed_ids)} 个节点被删除，但仍有关联边变化",
                "detail": "删除后可能留下调用空指针或 404。检查清单里的每个节点。",
                "evidence": [],
            })

    # 7. 权限/校验类方法被改（按命名识别，仅作提示）
    for n in diff["nodes"]["removed"] + [c["node"] for c in diff["nodes"]["changed"]]:
        low = n.name.lower()
        if any(h in low for h in ("auth", "permission", "token", "validate", "check")):
            risks.append({
                "level": "high",
                "why": f"安全相关节点发生变化：{n.name}",
                "detail": "这类方法被删改时，需要确认所有上游都仍受保护。",
                "evidence": [],
            })

    previous = {item["why"] for item in layer_violations(base)}
    for item in layer_violations(cur):
        if item["why"] in previous:
            continue
        risks.append({
            "level": "high",
            "why": f"新增分层破坏：{item['why']}",
            "detail": item["detail"],
            "evidence": [{"file": item["file"], "line": item["line"], "rule": item["rule"]}],
        })

    # 跨仓调用断开：改了一个仓的接口，另一个仓的调用方会直接 404。
    # git diff 永远看不到这个，因为两个仓是分开提交的。
    for e in diff["edges"].get("removed", []):
        cross = e.get("attrs", {}).get("crossRepo") if isinstance(e, dict) else (e.attrs or {}).get("crossRepo")
        if not cross:
            continue
        src_id = e["src"] if isinstance(e, dict) else e.src
        dst_id = e["dst"] if isinstance(e, dict) else e.dst
        raw_ev = e.get("evidence", []) if isinstance(e, dict) else e.evidence
        risks.append({
            "level": "high",
            "why": f"跨仓调用断开：{node_name(src_id)} → {node_name(dst_id)}",
            "detail": "这条边连的是另一个仓的接口。对方仓的调用方不会在本次提交里出现，"
                      "上线顺序不对就会 404。确认对端是否同步改或保持兼容。",
            "evidence": [
                ev if isinstance(ev, dict) else ev.to_dict()
                for ev in (raw_ev or [])[:2]
            ],
        })

    seen: set[str] = set()
    uniq: list[dict] = []
    for r in risks:
        if r["why"] in seen:
            continue
        seen.add(r["why"])
        uniq.append(r)
    return uniq


# ---------------------------------------------------------------- 报告
def render_report(diff: dict, chains: dict, risks: list[dict],
                  sources: list[str], cur: Graph, base_label: str) -> str:
    L: list[str] = []
    c = diff["counts"]

    L.append(f"# 变更影响报告（对比 {base_label}）")
    L.append("")
    L.append(f"图层面：节点 +{c['nodes_added']} / -{c['nodes_removed']} / ~{c['nodes_changed']}"
             f"　边 +{c['edges_added']} / -{c['edges_removed']} / ~{c['edges_changed']}"
             f"　未解析 +{c['unresolved_added']}")
    L.append("")

    high = [r for r in risks if r["level"] == "high"]
    if high:
        L.append(f"## ⚠ 高风险（{len(high)}）")
        L.append("")
        for r in high:
            L.append(f"- **{r['why']}**")
            L.append(f"  - {r['detail']}")
            for ev in r.get("evidence", [])[:1]:
                if ev.get("file"):
                    L.append(f"  - `{ev['file']}:{ev['line']}`")
        L.append("")
    med = [r for r in risks if r["level"] == "medium"]
    if med:
        L.append(f"## 需确认（{len(med)}）")
        L.append("")
        for r in med:
            L.append(f"- {r['why']}　—　{r['detail']}")
        L.append("")

    L.append("## 链路形态变化")
    L.append("")
    L.append(f"- 改动涉及的节点，在旧版本中存在 {chains['before_total']} 个 / 新版本 {chains['after_total']} 个")
    per = chains.get("per_source", [])
    if not per:
        L.append("- 没有入口能到达这些节点（可能是新增的孤立功能，或上游没解析到）")
    for item in per[:12]:
        L.append("")
        L.append(f"### {item['source']}")
        if item["entries_added"]:
            L.append(f"- **新增可达入口**：{', '.join(item['entries_added'][:6])}")
        if item["entries_removed"]:
            L.append(f"- **不再可达的入口**（确认是有意下线，而不是断链）：{', '.join(item['entries_removed'][:6])}")
        for ch in item["shape_changes"][:3]:
            L.append(f"- 路径改变（从 {ch['entry']} 进来）：")
            L.append(f"  - 前：{' → '.join(ch['before'])}")
            L.append(f"  - 后：{' → '.join(ch['after'])}")
    L.append("")

    L.append("## 受影响的节点")
    L.append("")
    if diff["nodes"]["added"]:
        L.append(f"新增（{len(diff['nodes']['added'])}）：")
        for n in diff["nodes"]["added"][:20]:
            L.append(f"  + {n.name} [{n.kind}] `{n.file}:{n.line}`")
    if diff["nodes"]["removed"]:
        L.append(f"删除（{len(diff['nodes']['removed'])}）：")
        for n in diff["nodes"]["removed"][:20]:
            L.append(f"  - {n.name} [{n.kind}] `{n.file}:{n.line}`")
    if diff["nodes"]["changed"]:
        L.append(f"字段变化（{len(diff['nodes']['changed'])}）：")
        for item in diff["nodes"]["changed"][:20]:
            n = item["node"]
            L.append(f"  ~ {n.name} [{n.kind}] `{n.file}:{n.line}`")
            for k, (ov, nv) in list(item["deltas"].items())[:4]:
                L.append(f"      {k}: {ov!r} → {nv!r}")
    L.append("")

    if diff["unresolved"]["added"]:
        L.append("## 新出现的未解析项")
        L.append("")
        L.append("这些是改动后新增的「有线索但不敢下结论」的位置，通常意味着新代码的写法在结构上无法被确定地解析：")
        L.append("")
        for u in diff["unresolved"]["added"][:15]:
            ev = (u.get("evidence") or [{}])[0]
            loc = f"  (`{ev.get('file')}:{ev.get('line')}`)" if ev.get("file") else ""
            L.append(f"- `{u.get('dst') or u.get('src')}` — {u.get('reason')}{loc}")
        L.append("")

    if diff["unresolved"]["resolved"]:
        L.append(f"## 已解决的历史未解析项（{len(diff['unresolved']['resolved'])}）")
        L.append("")

    L.append("## 建议的验证点")
    L.append("")
    for r in high[:5]:
        L.append(f"- 针对「{r['why']}」补一条能失败的检查")
    if any(item.get("entries_added") for item in per):
        L.append("- 新增可达入口至少各跑一次冒烟")
    if diff["unresolved"]["added"]:
        L.append("- 新增未解析项对应的地方，人工确认一次调用关系")
    L.append("")

    return "\n".join(L)
