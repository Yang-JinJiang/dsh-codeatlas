"""从链路图构建本体（Ontology）。

"本体"在这里的含义是明确的三层：
  1. 概念层（TBox）：有哪些类型、类型之间允许什么关系、有什么约束。
  2. 实例层（ABox）：这个仓库里具体有哪些实体、它们之间的断言。
  3. 词汇层：每个概念的中文名、定义、以及它回答什么问题。

输出两种格式：
  - JSON-LD：程序友好，可直接喂给 agent / 图数据库 / RAG。
  - Turtle：人可读，可导入 Protégé、GraphDB、Neo4j-n10s 之类做推理。

关键设计：类与关系都是从**实际识别到的边**归纳出来的，不是预先写死一张大 schema。
这样不同项目产出的本体不一样，但骨架一致，可以直接对比。
"""

from __future__ import annotations

import json
import re
from collections import defaultdict

from .model import Graph, EDGE_CONTAINS

BASE = "https://codeatlas.local/onto#"

# 概念层：固定的上层骨架。这些是"任何业务系统都成立"的东西。
CONCEPTS: list[dict] = [
    {
        "id": "BusinessDomain",
        "zh": "业务域",
        "definition": "由目录与模块聚合出的业务边界，一个域内的高内聚代码集合。",
        "answers": "这块业务有哪几块？我该从哪块读起？",
        "parents": [],
    },
    {
        "id": "EntryPoint",
        "zh": "入口",
        "definition": "用户或外部系统能触达系统的地方：页面、HTTP 路由、低代码表单/流程。",
        "answers": "有哪些方式能进来？",
        "parents": [],
    },
    {
        "id": "UserInterface",
        "zh": "界面",
        "definition": "前端页面与组件，属于入口的下位概念。",
        "answers": "这个功能在哪个页面？",
        "parents": ["EntryPoint"],
    },
    {
        "id": "HttpEndpoint",
        "zh": "HTTP 接口",
        "definition": "后端暴露的 HTTP 路由，属于入口的下位概念。",
        "answers": "这个接口谁在调？",
        "parents": ["EntryPoint"],
    },
    {
        "id": "LowcodeAsset",
        "zh": "低代码资产",
        "definition": "由配置而非源码定义的界面与流程，属于入口的下位概念。",
        "answers": "这个功能是不是低代码配出来的？",
        "parents": ["EntryPoint"],
    },
    {
        "id": "Handler",
        "zh": "处理器",
        "definition": "承接入口请求的具体方法或节点。",
        "answers": "请求进来之后第一段逻辑在哪？",
        "parents": [],
    },
    {
        "id": "Service",
        "zh": "服务",
        "definition": "承载业务规则的类或组件。",
        "answers": "业务规则写在哪？",
        "parents": [],
    },
    {
        "id": "DataAccess",
        "zh": "数据访问",
        "definition": "与存储交互的层：Mapper、Repository、ORM 模型。",
        "answers": "哪里在读数据库？",
        "parents": [],
    },
    {
        "id": "DataEntity",
        "zh": "数据实体",
        "definition": "数据库表或集合。",
        "answers": "这条链路最终落到哪张表？",
        "parents": [],
    },
    {
        "id": "Dependency",
        "zh": "依赖",
        "definition": "节点之间的调用、注入、导入关系。",
        "answers": "改这个会波及谁？",
        "parents": [],
    },
]

# 关系层：固定骨架 + 语义说明
RELATIONS: list[dict] = [
    {
        "id": "triggers",
        "zh": "触发",
        "definition": "入口发起一次跨层调用（页面 -> 接口，或低代码动作 -> 接口）。",
        "domain": ["UserInterface", "LowcodeAsset"],
        "range": ["HttpEndpoint"],
    },
    {
        "id": "handledBy",
        "zh": "由谁处理",
        "definition": "路由由哪个处理器承接。",
        "domain": ["HttpEndpoint"],
        "range": ["Handler"],
    },
    {
        "id": "calls",
        "zh": "调用",
        "definition": "处理器或服务调用另一个方法。",
        "domain": ["Handler", "Service", "DataAccess"],
        "range": ["Handler", "Service", "DataAccess"],
    },
    {
        "id": "dependsOn",
        "zh": "依赖",
        "definition": "类型级别的注入或导入依赖。",
        "domain": ["Service", "Handler", "DataAccess"],
        "range": ["Service", "Handler", "DataAccess"],
    },
    {
        "id": "reads",
        "zh": "读取",
        "definition": "数据访问层读取某个数据实体。",
        "domain": ["DataAccess", "Handler", "Service"],
        "range": ["DataEntity"],
    },
    {
        "id": "writes",
        "zh": "写入",
        "definition": "数据访问层写入某个数据实体。",
        "domain": ["DataAccess", "Handler", "Service"],
        "range": ["DataEntity"],
    },
    {
        "id": "bindsTo",
        "zh": "绑定到",
        "definition": "低代码配置绑定到接口或数据实体。",
        "domain": ["LowcodeAsset"],
        "range": ["HttpEndpoint", "DataEntity"],
    },
    {
        "id": "belongsTo",
        "zh": "属于",
        "definition": "实体归属于某个业务域。",
        "domain": ["EntryPoint", "Handler", "Service", "DataAccess", "DataEntity"],
        "range": ["BusinessDomain"],
    },
    {
        "id": "renders",
        "zh": "渲染",
        "definition": "页面渲染组件。",
        "domain": ["UserInterface"],
        "range": ["UserInterface"],
    },
]

# 内部 kind -> 本体概念
KIND_TO_CONCEPT = {
    "page": "UserInterface",
    "component": "UserInterface",
    "api_call": "UserInterface",
    "route": "HttpEndpoint",
    "controller": "Handler",
    "method": "Handler",
    "service": "Service",
    "mapper": "DataAccess",
    "table": "DataEntity",
    "lowcode_form": "LowcodeAsset",
    "lowcode_flow": "LowcodeAsset",
    "lowcode_action": "LowcodeAsset",
}

# 内部边 kind -> 本体关系
EDGE_TO_RELATION = {
    "http_call": "triggers",
    "handles": "handledBy",
    "calls": "calls",
    "injects": "dependsOn",
    "imports": "dependsOn",
    "reads": "reads",
    "writes": "writes",
    "lowcode_bind": "bindsTo",
    "renders": "renders",
}

_ILLEGAL = re.compile(r"[^A-Za-z0-9_]")


def build_ontology(graph: Graph, repo_name: str = "repo") -> dict:
    """产出 { tbox, abox, glossary, coverage }。

    coverage 很重要：它诚实说明"哪些 kind 还没被本体覆盖"，
    避免本体看起来完整、实际上漏了一大块。
    """
    present_kinds = {n.kind for n in graph.nodes.values()}
    covered = {k for k in present_kinds if k in KIND_TO_CONCEPT}
    uncovered = sorted(present_kinds - covered - {"module"})

    # ABox：实体
    domains = defaultdict(list)
    for n in graph.nodes.values():
        if n.kind != "module":
            continue
        domains[n.name].append(n.id)

    individuals = []
    for n in graph.nodes.values():
        concept = KIND_TO_CONCEPT.get(n.kind)
        if concept is None:
            continue
        domains_list = _domains_of(graph, n.file)
        individuals.append({
            "@id": f"{BASE}entity/{_slug(n.id)}",
            "@type": concept,
            "label": n.name,
            "sourceFile": n.file,
            "sourceLine": n.line,
            "businessDomain": [f"{BASE}domain/{_slug(d)}" for d in domains_list],
            "attributes": {k: v for k, v in n.attrs.items() if not isinstance(v, (dict, list))},
        })

    # ABox：断言
    assertions = []
    for e in graph.edges.values():
        rel = EDGE_TO_RELATION.get(e.kind)
        if rel is None:
            continue
        assertions.append({
            "subject": f"{BASE}entity/{_slug(e.src)}",
            "predicate": f"{BASE}{rel}",
            "object": f"{BASE}entity/{_slug(e.dst)}",
            "confidence": e.confidence,
            "evidence": [ev.to_dict() for ev in e.evidence[:3]],
        })

    # TBox：只保留实际用到的概念，并标出哪些概念没用上（可能是没解析到，而非不存在）
    used_concepts = {i["@type"] for i in individuals}
    tbox_classes = []
    for c in CONCEPTS:
        tbox_classes.append({
            "@id": f"{BASE}{c['id']}",
            "@type": "owl:Class",
            "label": c["zh"],
            "definition": c["definition"],
            "answers": c["answers"],
            "subClassOf": [f"{BASE}{p}" for p in c["parents"]],
            "realized": c["id"] in used_concepts,
        })
    used_relations = {a["predicate"].rsplit("#", 1)[-1] for a in assertions}
    tbox_props = []
    for r in RELATIONS:
        tbox_props.append({
            "@id": f"{BASE}{r['id']}",
            "@type": "owl:ObjectProperty",
            "label": r["zh"],
            "definition": r["definition"],
            "domain": [f"{BASE}{x}" for x in r["domain"]],
            "range": [f"{BASE}{x}" for x in r["range"]],
            "realized": r["id"] in used_relations,
        })

    return {
        "@context": {
            "@vocab": BASE,
            "label": "http://www.w3.org/2000/01/rdf-schema#label",
            "owl": "http://www.w3.org/2002/07/owl#",
            "rdfs": "http://www.w3.org/2000/01/rdf-schema#",
        },
        "repo": repo_name,
        "tbox": {"classes": tbox_classes, "properties": tbox_props},
        "abox": {
            "domains": [
                {"@id": f"{BASE}domain/{_slug(d)}", "@type": "BusinessDomain", "label": d}
                for d in sorted(domains)
            ],
            "individuals": individuals,
            "assertions": assertions,
        },
        "glossary": _glossary(individuals, used_relations),
        "coverage": {
            "kinds_present": sorted(present_kinds),
            "kinds_mapped": sorted(covered),
            "kinds_unmapped": uncovered,
            "relations_present": sorted({e.kind for e in graph.edges.values()}),
            "relations_mapped": sorted(used_relations),
            "note": (
                "kinds_unmapped 里的类型尚未映射到本体概念，"
                "意味着这部分结构还没有语义解释，不要当作已理解。"
            ),
        },
    }


def to_turtle(onto: dict) -> str:
    """极简 Turtle 序列化，够 Protégé / rdflib 读。"""
    lines = [
        "@prefix ca: <https://codeatlas.local/onto#> .",
        "@prefix owl: <http://www.w3.org/2002/07/owl#> .",
        "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .",
        "@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .",
        "",
        "# ---------- TBox ----------",
    ]
    for c in onto["tbox"]["classes"]:
        name = c["@id"].rsplit("#", 1)[-1]
        parents = ", ".join(c["subClassOf"]) or "owl:Thing"
        lines.append(f"ca:{name} a owl:Class ;")
        lines.append(f'    rdfs:subClassOf {" ".join("<"+p+">" for p in c["subClassOf"]) or "owl:Thing"} ;')
        lines.append(f'    rdfs:label "{_esc(c["label"])}"@zh ;')
        lines.append(f'    rdfs:comment "{_esc(c["definition"])}"@zh .')
        if c.get("answers"):
            lines.append(f'    # answers: {c["answers"]}')
        lines.append("")
    for p in onto["tbox"]["properties"]:
        name = p["@id"].rsplit("#", 1)[-1]
        lines.append(f"ca:{name} a owl:ObjectProperty ;")
        lines.append(f'    rdfs:label "{_esc(p["label"])}"@zh ;')
        lines.append(f'    rdfs:comment "{_esc(p["definition"])}"@zh ;')
        if p["domain"]:
            lines.append("    rdfs:domain " + " , ".join(f"<{d}>" for d in p["domain"]) + " ;")
        if p["range"]:
            lines.append("    rdfs:range " + " , ".join(f"<{r}>" for r in p["range"]) + " ;")
        lines.append("")
    lines.append("# ---------- ABox ----------")
    by_subject: dict[str, list[dict]] = defaultdict(list)
    for a in onto["abox"]["assertions"]:
        by_subject[a["subject"]].append(a)
    for ind in onto["abox"]["individuals"]:
        sid = ind["@id"]
        lines.append(f"<{sid}> a ca:{ind['@type']} ;")
        lines.append(f'    rdfs:label "{_esc(ind["label"])}" ;')
        if ind["sourceFile"]:
            lines.append(f'    ca:sourceFile "{_esc(ind["sourceFile"])}" ;')
        for a in by_subject.get(sid, []):
            pred = a["predicate"].rsplit("#", 1)[-1]
            lines.append(f'    ca:{pred} <{a["object"]}> ; # confidence {a["confidence"]}')
        lines.append("    .")
    return "\n".join(lines)


def _domains_of(graph: Graph, file: str) -> list[str]:
    if not file:
        return []
    out = []
    for e in graph.edges.values():
        if e.kind == EDGE_CONTAINS and e.src.startswith("module:"):
            target = graph.get(e.dst)
            if target and target.file == file:
                src = graph.get(e.src)
                if src:
                    out.append(src.name)
    return out[:1]


def _glossary(individuals: list[dict], relations: set[str]) -> dict:
    """把实际出现的名字按类型聚成词表，这就是"这个项目里的业务名词"。"""
    by_type: dict[str, list[str]] = defaultdict(list)
    for i in individuals:
        by_type[i["@type"]].append(i["label"])
    return {
        "terms_by_concept": {k: sorted(set(v))[:80] for k, v in sorted(by_type.items())},
        "relations_used": sorted(relations),
    }


def _slug(s: str) -> str:
    return _ILLEGAL.sub("_", s)


def _esc(s: str) -> str:
    return s.replace("\\", "\\\\").replace('"', '\\"')
