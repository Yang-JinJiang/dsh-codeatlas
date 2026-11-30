"""运行时信号的接入点。

静态图能回答"谁调用它"，但不能回答"它到底有多热"。
改一个每天十万次调用的公共方法，和改一个没人用的死方法，风险差一个数量级。

这里不猜。只读仓库里可能存在的两类文件：
  .codeatlas/runtime.json      调用量、错误率、平均耗时（需要外部采集）
  jacoco.xml / coverage.xml    测试覆盖（CI 里天然产出）

没这些文件就什么都不输出，而不是假装有。
"""

from __future__ import annotations

import json
import os
import xml.etree.ElementTree as ET

from .model import Graph, KIND_ROUTE


def load_runtime(root: str) -> dict:
    path = os.path.join(root, ".codeatlas", "runtime.json")
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def runtime_for(node, runtime: dict) -> dict | None:
    """给一个节点找它的运行时指标。优先按接口路径，其次按方法名。"""
    if not runtime:
        return None
    path = str(node.attrs.get("path") or "")
    if path and isinstance(runtime.get(path), dict):
        return runtime[path]
    name = node.name.split(".")[-1]
    if isinstance(runtime.get(name), dict):
        return runtime[name]
    return None


def heat_level(metrics: dict | None) -> str:
    """把调用量分成三档。用数量级而不是精确值——精确值在这个场景没有意义。"""
    if not metrics:
        return "unknown"
    calls = metrics.get("calls") or metrics.get("count") or 0
    try:
        calls = int(calls)
    except (TypeError, ValueError):
        return "unknown"
    if calls >= 10_000:
        return "hot"
    if calls >= 1_000:
        return "warm"
    return "cold"


def coverage_by_file(root: str) -> dict[str, float]:
    """读覆盖率报告，按文件名返回行覆盖率。

    只认 JaCoCo 和 Cobertura 两种格式。别的格式不猜。
    """
    out: dict[str, float] = {}
    candidates = (
        "jacoco.xml",
        "coverage.xml",
        "target/site/jacoco/jacoco.xml",
        "build/reports/jacoco/test/jacocoTestReport.xml",
        "build/reports/jacoco/jacocoTestReport/jacocoTestReport.xml",
    )
    for rel in candidates:
        path = os.path.join(root, rel)
        if os.path.isfile(path):
            out.update(_parse(path))
    return out


def _parse(path: str) -> dict[str, float]:
    out: dict[str, float] = {}
    try:
        tree = ET.parse(path)
    except (ET.ParseError, OSError):
        return out
    root = tree.getroot()

    def line_pct(elem) -> float:
        missed = covered = 0
        for c in elem.findall("counter"):
            if c.get("type") == "LINE":
                try:
                    missed = int(c.get("missed", 0))
                    covered = int(c.get("covered", 0))
                except (TypeError, ValueError):
                    pass
        total = missed + covered
        return (covered / total * 100.0) if total else 0.0

    # JaCoCo
    for pkg in root.findall(".//package"):
        for sf in pkg.findall("sourcefile"):
            name = sf.get("name") or ""
            if name:
                out[name] = round(line_pct(sf), 1)
    # Cobertura
    for cls in root.findall(".//class"):
        filename = cls.get("filename") or ""
        if filename:
            out.setdefault(os.path.basename(filename), round(line_pct(cls), 1))
    return out


def cold_entries(graph: Graph, runtime: dict) -> list[dict]:
    """调用量很低的接口。可能是备用接口，也可能是该下线的。

    只列有数据且确实冷的，不把"没数据"当成"没人用"。
    """
    out: list[dict] = []
    for node in graph.nodes.values():
        if node.kind != KIND_ROUTE:
            continue
        metrics = runtime_for(node, runtime)
        if heat_level(metrics) != "cold":
            continue
        out.append({
            "name": node.name,
            "file": node.file,
            "line": node.line,
            "metrics": metrics,
        })
    out.sort(key=lambda item: str(item["name"]))
    return out


def describe(metrics: dict | None) -> str:
    """一行可读的运行时描述，没有数据时返回空串。"""
    if not metrics:
        return ""
    bits = []
    calls = metrics.get("calls") or metrics.get("count")
    if calls is not None:
        bits.append(f"调用 {calls}")
    err = metrics.get("errorRate")
    if err is not None:
        bits.append(f"错误率 {err}")
    p95 = metrics.get("p95")
    if p95 is not None:
        bits.append(f"p95 {p95}ms")
    return "，".join(bits)
