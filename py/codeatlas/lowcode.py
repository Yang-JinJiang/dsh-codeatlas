"""低代码 / 配置化平台的适配层。

这里是整个工具里唯一"必须靠你的平台知识"的部分，所以设计成两层：

1. 声明式描述文件（推荐先走这条）
   在 <repo>/.codeatlas/lowcode/*.json 里写一个 descriptor，说明
   "表单名在 json 的哪个路径、字段列表在哪个路径、数据源表名在哪个路径"。
   不用写代码，平台升级了改 json 就行。

2. Python 适配器（需要更复杂的逻辑时）
   继承 LowcodeAdapter，实现 detect / extract，然后用 register_adapter 注册。

内置一个 GenericAdapter 做兜底：它按常见的键名猜（formName / fields / nodes /
tableName / apiUrl ...），但**只在证据足够时才出边**，否则一律记 unresolved。
这样即使你还没写 descriptor，也能先看到一部分结构，并且清楚哪些没认出来。
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from typing import Any

from .model import (
    CONF_EXACT,
    CONF_HEURISTIC,
    CONF_STRONG,
    EDGE_LOWCODE_BIND,
    EDGE_READS,
    EDGE_WRITES,
    EDGE_CONTAINS,
    Evidence,
    Graph,
    KIND_LOWCODE_ACTION,
    KIND_LOWCODE_FLOW,
    KIND_LOWCODE_FORM,
    KIND_ROUTE,
    KIND_TABLE,
)
from .scanner import Repo

# ---------------------------------------------------------------- 描述文件格式

DESCRIPTOR_EXAMPLE = {
    "_comment": "复制一份改名即可。路径用点号分隔，数组用 * 表示遍历。",
    "platform": "my-platform",
    "fileGlob": ["**/*.page.json", "**/*.flow.json"],
    "rootDetect": ["pages", "flows"],
    "entities": {
        "form": {
            "id": "pages.*.key",
            "name": "pages.*.title",
            "fields": "pages.*.children.*.field",
            "table": "pages.*.children.*.binding.tableName",
        },
        "flow": {
            "id": "flows.*.key",
            "name": "flows.*.name",
            "nodes": "flows.*.nodes.*",
            "nodeName": "name",
            "nodeKind": "type",
            "nodeApi": "props.url",
            "nodeTable": "props.table",
        },
        "action": {
            "id": "actions.*.id",
            "name": "actions.*.label",
            "api": "actions.*.request.url",
        },
    },
}


@dataclass
class LowcodeEntity:
    kind: str            # form / flow / action
    id: str
    name: str
    file: str
    line: int = 0
    table: str = ""
    api_path: str = ""
    api_method: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


# ---------------------------------------------------------------- 适配器接口

class LowcodeAdapter:
    """所有适配器的基类。detect 为真才会调用 extract。"""

    name = "base"

    def detect(self, rel: str, text: str) -> bool:
        raise NotImplementedError

    def extract(self, rel: str, text: str) -> list[LowcodeEntity]:
        raise NotImplementedError


_REGISTRY: list[LowcodeAdapter] = []


def register_adapter(adapter: LowcodeAdapter) -> None:
    _REGISTRY.append(adapter)


# ---------------------------------------------------------------- 通用兜底

# 表名类键
_TABLE_KEYS = ("tableName", "table", "entityName", "collectionName", "dbTable", "dataSourceTable")
# 表单类键
_FORM_KEYS = ("fields", "formItems", "components", "children", "schema", "widgets")
# 流程类键
_FLOW_KEYS = ("nodes", "steps", "tasks", "flowNodes", "activities")
# API 键
_API_KEYS = ("url", "apiUrl", "endpoint", "path", "requestUrl", "api")


class GenericAdapter(LowcodeAdapter):
    """按键名启发式识别。置信度一律 heuristic，宁缺毋滥。"""

    name = "generic"

    def detect(self, rel: str, text: str) -> bool:
        if not rel.lower().endswith(".json"):
            return False
        if len(text) > 4_000_000:
            return False
        try:
            data = json.loads(text)
        except (json.JSONDecodeError, ValueError):
            return False
        hits = 0
        for key in _TABLE_KEYS + _FORM_KEYS + _FLOW_KEYS:
            if f'"{key}"' in text:
                hits += 1
        return hits >= 2 and isinstance(data, (dict, list))

    def extract(self, rel: str, text: str) -> list[LowcodeEntity]:
        try:
            data = json.loads(text)
        except (json.JSONDecodeError, ValueError):
            return []
        out: list[LowcodeEntity] = []
        self._walk(data, rel, out, depth=0, path="")
        return out

    def _walk(self, node: Any, rel: str, out: list[LowcodeEntity], depth: int, path: str) -> None:
        if depth > 12:
            return
        if isinstance(node, dict):
            table = _first_key(node, _TABLE_KEYS)
            api = _first_key(node, _API_KEYS)
            has_form = any(k in node for k in ("fields", "formItems"))
            has_flow = any(k in node for k in ("nodes", "steps", "flowNodes"))
            if table:
                out.append(LowcodeEntity(
                    kind="table_ref", id=f"{rel}#{path}/table", name=str(table),
                    file=rel, table=str(table), extra={"path": path},
                ))
            if api and str(api).startswith(("/", "http")):
                out.append(LowcodeEntity(
                    kind="action", id=f"{rel}#{path}/api", name=str(node.get("name") or node.get("label") or api),
                    file=rel, api_path=str(api), extra={"path": path},
                ))
            if has_form:
                out.append(LowcodeEntity(
                    kind="form",
                    id=f"{rel}#{path}/form",
                    name=str(node.get("name") or node.get("title") or node.get("formName") or path or "form"),
                    file=rel, extra={"path": path, "fieldCount": len(node.get("fields") or node.get("formItems") or [])},
                ))
            if has_flow:
                flows = node.get("nodes") or node.get("steps") or node.get("flowNodes") or []
                out.append(LowcodeEntity(
                    kind="flow",
                    id=f"{rel}#{path}/flow",
                    name=str(node.get("name") or node.get("flowName") or path or "flow"),
                    file=rel, extra={"path": path, "nodeCount": len(flows) if isinstance(flows, list) else 0},
                ))
            for k, v in node.items():
                self._walk(v, rel, out, depth + 1, f"{path}/{k}" if path else k)
        elif isinstance(node, list):
            for i, v in enumerate(node[:3000]):
                self._walk(v, rel, out, depth + 1, f"{path}[{i}]")


def _first_key(node: dict, keys: tuple[str, ...]) -> str | None:
    for k in keys:
        v = node.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return None


# ---------------------------------------------------------------- 声明式描述

class DescriptorAdapter(LowcodeAdapter):
    """按 descriptor 里的点号路径抽取实体。

    关键点：`*` 一旦在 id 路径上确定了下标，后续 name/table/api 路径里的
    同名位置必须绑定到同一个下标，否则会串到别的页面/动作上去。
    """

    def __init__(self, descriptor: dict, source: str) -> None:
        self.d = descriptor
        self.source = source
        self.name = f"descriptor:{descriptor.get('platform', 'unknown')}"
        self.globs = descriptor.get("fileGlob") or ["**/*.json"]

    def detect(self, rel: str, text: str) -> bool:
        if not any(_glob_match(rel, g) for g in self.globs):
            return False
        try:
            json.loads(text)
        except (json.JSONDecodeError, ValueError):
            return False
        return True

    def extract(self, rel: str, text: str) -> list[LowcodeEntity]:
        try:
            data = json.loads(text)
        except (json.JSONDecodeError, ValueError):
            return []
        out: list[LowcodeEntity] = []
        entities = self.d.get("entities") or {}
        platform = self.d.get("platform", "")

        for kind, spec in entities.items():
            if not isinstance(spec, dict):
                continue
            id_path = spec.get("id", "")
            if not id_path:
                continue
            for ident, binding in _resolve_all(data, id_path):
                name = _scalar(_first_of(data, spec.get("name", ""), binding)) or str(ident)
                table = _scalar(_first_of(data, spec.get("table", ""), binding))
                api = _scalar(_first_of(data, spec.get("api", ""), binding))
                scope = _binding_text(binding)

                out.append(LowcodeEntity(
                    kind=kind, id=f"{rel}::{kind}::{scope}", name=str(name),
                    file=rel, table=table, api_path=api,
                    extra={"path": scope, "platform": platform},
                ))

                # 流程节点里的接口/表：每个节点独立成一条 action
                node_api = spec.get("nodeApi")
                if kind == "flow" and node_api:
                    for node, nbind in _resolve_all(data, node_api, binding):
                        if not isinstance(node, str) or not node:
                            continue
                        node_name = _scalar(_first_of(data, spec.get("nodeName", ""), nbind)) or node
                        node_table = _scalar(_first_of(data, spec.get("nodeTable", ""), nbind))
                        out.append(LowcodeEntity(
                            kind="action",
                            id=f"{rel}::node::{_binding_text(nbind)}",
                            name=f"{name} / {node_name}",
                            file=rel, table=node_table, api_path=node,
                            extra={"path": _binding_text(nbind), "platform": platform},
                        ))
        return out


def _scalar(v: Any) -> str:
    if isinstance(v, str):
        return v.strip()
    if isinstance(v, (int, float, bool)):
        return str(v)
    return ""


def _contain_in_file(graph: "Graph", file: str, entities: list[LowcodeEntity], conf: float) -> None:
    """同一文件内的父子关系：action 挂到它之前最近出现的 form/flow 下面。

    低码配置文件通常是一个文件描述一个表单或一条流程，节点顺序就是结构顺序，
    用"最近的前驱容器"比靠路径反推父 id 更稳，也对自定义 schema 更宽容。
    """
    container: str | None = None
    for ent in entities:
        if ent.kind in ("form", "flow"):
            container = ent.id
        elif ent.kind == "action" and container:
            if container in graph.nodes and ent.id in graph.nodes:
                graph.link(
                    container, ent.id, "contains", confidence=conf,
                    evidence=[Evidence(ent.file, ent.line, "lowcode-node-order", ent.name)],
                )


def _binding_text(binding: dict) -> str:
    """只把最后一级通配符的下标写进 id，路径太长不利于阅读。"""
    if not binding:
        return "root"
    last_key = list(binding.keys())[-1]
    v = binding[last_key]
    leaf = last_key.rsplit(".", 1)[-1]
    if isinstance(v, int):
        return f"{leaf}[{v}]"
    return f"{leaf}={v}"


def _resolve_all(data: Any, pattern: str, parent: dict | None = None) -> list[tuple[Any, dict]]:
    """解析点号路径，返回 [(值, 通配符绑定)]。

    parent 用于把上游已经确定的下标带进来，保证子路径落在同一个父节点内。
    """
    if not pattern:
        return []
    segs = pattern.split(".")
    # cur 里每个元素是 (节点, 该节点的 binding)
    cur: list[tuple[Any, dict]] = [(data, dict(parent or {}))]
    for i, seg in enumerate(segs):
        prefix = ".".join(segs[:i])
        nxt: list[tuple[Any, dict]] = []
        for node, b in cur:
            if seg == "*":
                if prefix in b:
                    bound = b[prefix]
                    if isinstance(bound, int):
                        if not isinstance(node, list) or bound >= len(node):
                            continue
                        nxt.append((node[bound], b))
                    else:
                        if not isinstance(node, dict) or bound not in node:
                            continue
                        nxt.append((node[bound], b))
                    continue
                # 未绑定时展开，并且给每个分支记下自己的下标
                if isinstance(node, list):
                    for j, v in enumerate(node[:500]):
                        nb = dict(b)
                        nb[prefix] = j
                        nxt.append((v, nb))
                elif isinstance(node, dict):
                    for k, v in list(node.items())[:500]:
                        nb = dict(b)
                        nb[prefix] = k
                        nxt.append((v, nb))
                continue
            if isinstance(node, dict) and seg in node:
                nxt.append((node[seg], b))
        cur = nxt
        if not cur:
            return []
    return cur


def _first_of(data: Any, pattern: str, binding: dict) -> Any:
    if not pattern:
        return None
    hits = _resolve_all(data, pattern, binding)
    for v, _ in hits:
        s = _scalar(v)
        if s:
            return s
    return None


def _glob_match(rel: str, pattern: str) -> bool:
    """极简 glob：支持 ** 与 *。"""
    rx = re.escape(pattern).replace(r"\*\*/", "(?:.*/)?").replace(r"\*\*", ".*").replace(r"\*", "[^/]*")
    return re.fullmatch(rx, rel) is not None


# ---------------------------------------------------------------- 装载与落图

def load_adapters(repo: Repo) -> list[LowcodeAdapter]:
    """从仓库的 .codeatlas/lowcode 或用户主目录装载描述文件。

    注意：描述文件放在被分析仓库里，和缓存目录同名但不同子目录。
    清理缓存时只删 .codeatlas 下的产物文件，不要删 lowcode/ 子目录。
    """
    adapters: list[LowcodeAdapter] = []
    dirs = [
        os.path.join(repo.root, ".codeatlas", "lowcode"),
        os.path.join(repo.root, "codeatlas.config", "lowcode"),
        os.path.join(os.path.expanduser("~"), ".codeatlas", "lowcode"),
    ]
    for d in dirs:
        if not os.path.isdir(d):
            continue
        for fn in sorted(os.listdir(d)):
            if not fn.endswith(".json"):
                continue
            p = os.path.join(d, fn)
            try:
                with open(p, "r", encoding="utf-8") as fh:
                    desc = json.load(fh)
            except (OSError, json.JSONDecodeError):
                continue
            adapters.append(DescriptorAdapter(desc, p))
    adapters.extend(_REGISTRY)
    return adapters


def parse_lowcode(repo: Repo, graph: Graph) -> dict:
    """扫描低码配置文件并落图。返回统计信息（含待匹配的接口绑定）。"""
    adapters = load_adapters(repo)
    explicit = [a for a in adapters if not isinstance(a, GenericAdapter)]
    generic = GenericAdapter()

    used: dict[str, int] = {}
    files_seen = 0
    pending: list[dict] = []
    stubs = 0
    for sf in repo.by_lang("json"):
        if "/node_modules/" in f"/{sf.rel}" or sf.size > 4_000_000:
            continue
        # 存根引用独立判断：不管这个文件有没有被适配器认领，
        # "只有 id 没有内容"这件事本身就该被记录下来。
        stubs += _emit_stub_refs(graph, sf, "stub-scan")
        hit = None
        for a in explicit:
            if a.detect(sf.rel, sf.text):
                hit = a
                break
        if hit is None:
            if generic.detect(sf.rel, sf.text):
                hit = generic
        if hit is None:
            continue
        files_seen += 1
        used[hit.name] = used.get(hit.name, 0) + 1
        ents = hit.extract(sf.rel, sf.text)
        conf = CONF_STRONG if hit.name.startswith("descriptor:") else CONF_HEURISTIC
        for ent in ents:
            _emit_entity(graph, ent, hit.name, pending)
        _contain_in_file(graph, sf.rel, ents, conf)

    return {
        "adapters_loaded": [a.name for a in adapters],
        "files_recognized": files_seen,
        "by_adapter": used,
        "pending_api_bindings": pending,
        "stub_refs": stubs,
        "note": "" if explicit else "尚未配置平台描述文件，当前仅按键名启发式识别，结果不完整",
    }


# 流程引擎把规则存在数据库里时，导出文件只剩下引用。
# 这些键名说明"这里本来应该有内容，但导出时没带出来"。
_STUB_HINT = re.compile(
    r'"(\w*(?:refId|ruleId|formId|flowId|processId|definitionId|modelId|'
    r'bpmnKey|deployId|versionId)\w*)"\s*:\s*"([^"]{1,80})"',
    re.I,
)


def _emit_stub_refs(graph: Graph, sf, adapter: str) -> int:
    """把"只有 id 没有内容"的低码引用标出来。

    企业低码平台的导出经常是这样：{ "ruleId": "R_10023" }，
    真正的判断逻辑在库里。工具不该把它当成解析失败，也不该假装理解它。
    正确做法是显式记成一个存根节点，并说明"逻辑不在这里"。
    """
    count = 0
    for m in _STUB_HINT.finditer(sf.text):
        key, value = m.group(1), m.group(2)
        if not value or value == "null":
            continue
        node_id = f"lowcode_stub:{sf.rel}::{key}={value}"
        graph.ensure(
            node_id, KIND_LOWCODE_FLOW, f"{key}={value}",
            file=sf.rel, line=sf.line_of(m.start()),
            attrs={"platform": adapter, "stub": True, "refKey": key, "refValue": value},
        )
        graph.unresolved.append({
            "src": sf.rel,
            "dst": f"{key}={value}",
            "kind": "lowcode_stub",
            "reason": "这是运行时引用，规则内容不在导出文件里（在平台数据库或引擎中）",
            "evidence": [{"file": sf.rel, "line": sf.line_of(m.start()), "rule": "lowcode-stub"}],
        })
        count += 1
    return count


def _emit_entity(graph: Graph, ent: LowcodeEntity, adapter: str, pending: list[dict]) -> None:
    conf = CONF_STRONG if adapter.startswith("descriptor:") else CONF_HEURISTIC
    if ent.kind == "form":
        graph.ensure(
            ent.id, KIND_LOWCODE_FORM, ent.name, file=ent.file,
            attrs={"platform": adapter, **ent.extra},
        )
        node_id = ent.id
    elif ent.kind == "flow":
        graph.ensure(
            ent.id, KIND_LOWCODE_FLOW, ent.name, file=ent.file,
            attrs={"platform": adapter, **ent.extra},
        )
        node_id = ent.id
    elif ent.kind == "action":
        graph.ensure(
            ent.id, KIND_LOWCODE_ACTION, ent.name, file=ent.file,
            attrs={"platform": adapter, "api": ent.api_path, **ent.extra},
        )
        node_id = ent.id
        if ent.api_path:
            pending.append({
                "node": ent.id, "path": ent.api_path,
                "method": ent.api_method or "ANY",
                "file": ent.file, "line": ent.line, "adapter": adapter,
            })
        if ent.table:
            t_id = f"table:{ent.table}"
            graph.ensure(t_id, KIND_TABLE, ent.table, attrs={"source": adapter})
            graph.link(
                node_id, t_id, EDGE_LOWCODE_BIND, confidence=conf,
                evidence=[Evidence(ent.file, ent.line, "lowcode-table", ent.table)],
            )
        return
    elif ent.kind == "table_ref":
        node_id = f"lowcode_table:{ent.file}#{ent.extra.get('path', '')}"
        graph.ensure(
            node_id, KIND_LOWCODE_ACTION, f"表引用 {ent.table}", file=ent.file,
            attrs={"platform": adapter, **ent.extra},
        )
        if ent.table:
            t_id = f"table:{ent.table}"
            graph.ensure(t_id, KIND_TABLE, ent.table, attrs={"source": adapter})
            graph.link(
                node_id, t_id, EDGE_LOWCODE_BIND, confidence=conf,
                evidence=[Evidence(ent.file, ent.line, "lowcode-table-ref", ent.table)],
            )
        return
    else:
        return

    if ent.table:
        t_id = f"table:{ent.table}"
        graph.ensure(t_id, KIND_TABLE, ent.table, attrs={"source": adapter})
        graph.link(
            node_id, t_id, EDGE_LOWCODE_BIND, confidence=conf,
            evidence=[Evidence(ent.file, ent.line, "lowcode-binding", ent.table)],
        )
