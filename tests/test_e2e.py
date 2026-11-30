"""端到端验证：MCP 协议握手 + 工具调用 + HTML 产物完整性。"""

import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PY = os.path.join(HERE, "..", "py")
FIXTURE = os.path.join(HERE, "fixture")
sys.stdout.reconfigure(encoding="utf-8")


def run_mcp(messages):
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONPATH=PY)
    payload = "\n".join(json.dumps(m, ensure_ascii=False) for m in messages) + "\n"
    p = subprocess.run(
        [sys.executable, "-m", "codeatlas", "serve", FIXTURE],
        input=payload, capture_output=True, text=True, env=env, timeout=180,
        encoding="utf-8",
    )
    out = []
    for line in p.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        out.append(json.loads(line))
    return out, p.stderr


def main():
    # 先显式构建到 tests/out，避免依赖上一次运行留下的产物
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONPATH=PY)
    out_dir = os.path.join(HERE, "out")
    build_proc = subprocess.run(
        [sys.executable, "-m", "codeatlas", "build", FIXTURE, "-o", out_dir],
        capture_output=True, text=True, env=env, timeout=300, encoding="utf-8",
    )
    if build_proc.returncode != 0:
        print("构建失败：")
        print(build_proc.stdout[-3000:])
        print(build_proc.stderr[-3000:])
        return 1

    msgs = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize",
         "params": {"protocolVersion": "2025-06-18", "capabilities": {}}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
         "params": {"name": "codeatlas_overview", "arguments": {}}},
        {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
         "params": {"name": "codeatlas_trace",
                    "arguments": {"target": "POST /api/order/create", "with_mermaid": True}}},
        {"jsonrpc": "2.0", "id": 5, "method": "tools/call",
         "params": {"name": "codeatlas_impact", "arguments": {"target": "OrderMapper.updateStatus"}}},
        {"jsonrpc": "2.0", "id": 6, "method": "tools/call",
         "params": {"name": "codeatlas_ontology", "arguments": {"format": "summary"}}},
        {"jsonrpc": "2.0", "id": 7, "method": "tools/call",
         "params": {"name": "codeatlas_unresolved", "arguments": {}}},
        {"jsonrpc": "2.0", "id": 8, "method": "tools/call",
         "params": {"name": "codeatlas_search", "arguments": {"query": "Order"}}},
        {"jsonrpc": "2.0", "id": 9, "method": "tools/call",
         "params": {"name": "codeatlas_onboard", "arguments": {}}},
        {"jsonrpc": "2.0", "id": 10, "method": "tools/call",
         "params": {"name": "codeatlas_doctor", "arguments": {}}},
    ]
    resps, err = run_mcp(msgs)
    by_id = {r.get("id"): r for r in resps}

    ok = True

    def check(cond, label):
        nonlocal ok
        print(("  OK   " if cond else "  FAIL ") + label)
        if not cond:
            ok = False

    print("== MCP 协议 ==")
    check(by_id.get(1, {}).get("result", {}).get("serverInfo", {}).get("name") == "codeatlas",
          "initialize 握手")
    tools = by_id.get(2, {}).get("result", {}).get("tools", [])
    check(len(tools) == 13, f"tools/list 返回 13 个工具（实际 {len(tools)}）")
    names = {t["name"] for t in tools}
    for required in ("codeatlas_trace", "codeatlas_impact", "codeatlas_ontology",
                     "codeatlas_unresolved", "codeatlas_flow_mermaid",
                     "codeatlas_snapshot", "codeatlas_change",
                     "codeatlas_onboard", "codeatlas_doctor", "codeatlas_join"):
        check(required in names, f"工具存在：{required}")

    def text_of(i):
        r = by_id.get(i, {})
        content = r.get("result", {}).get("content", [])
        return content[0]["text"] if content else ""

    print("\n== 工具输出 ==")
    ov = text_of(3)
    check("仓库概览" in ov, "overview 有标题")
    check("接口" in ov, "overview 含接口统计")
    tr = text_of(4)
    check("往下执行的步骤" in tr, "trace 有步骤段")
    check("t_order" in tr, "trace 一路走到 t_order 表")
    check("sequenceDiagram" in tr, "trace 附带 Mermaid 时序图")
    check("backend/src/main/java" in tr, "trace 带 file:line 证据")
    check("交给人看的说明" in tr, "trace 附带可直接贴进 PR 的说明")
    im = text_of(5)
    check("影响面" in im and "lowcode" in im.lower(), "impact 找到低码上游")
    on = text_of(6)
    check("本体摘要" in on and "低代码资产" in on, "ontology 摘要含低代码概念")
    un = text_of(7)
    check("未解析" in un or "没有未解析" in un, "unresolved 有输出")
    se = text_of(8)
    check("OrderService" in se or "OrderMapper" in se, "search 命中 Order*")
    ob = text_of(9)
    check("入职导读" in ob and "先看这一条" in ob, "onboard 给出第一条链路")
    doc = text_of(10)
    check("架构体检" in doc, "doctor 有体检报告")

    print("\n== HTML 产物 ==")
    html_path = os.path.join(HERE, "out", "index.html")
    if os.path.isfile(html_path):
        html = open(html_path, encoding="utf-8").read()
        check("<svg" not in html[:200], "HTML 不是预渲染 SVG（渲染在浏览器里）")
        check("graph-data" in html, "图数据内联")
        check("__DATA__" not in html, "模板占位符已替换")
        check(len(html) > 20000, f"HTML 体积合理（{len(html)}）")
        check("低码表单" in html or "lowcode_form" in html, "HTML 含低码类型")
    else:
        check(False, "outputs/index.html 存在")

    print("\n== 其他产物 ==")
    for fn in ("graph.json", "ontology.jsonld", "ontology.ttl", "flows.md", "meta.json"):
        p = os.path.join(HERE, "out", fn)
        check(os.path.isfile(p) and os.path.getsize(p) > 100, f"{fn} 已生成且非空")

    onboard = os.path.join(HERE, "out", "onboard.md")
    text = open(onboard, encoding="utf-8").read()
    check(os.path.isfile(onboard) and "入职导读" in text, "onboard.md 已生成")
    check("建议的阅读顺序" in text, "导读给出按执行顺序的阅读清单")

    ttl = open(os.path.join(HERE, "out", "ontology.ttl"), encoding="utf-8").read()
    check("owl:Class" in ttl, "Turtle 含类定义")
    check("ca:writes" in ttl, "Turtle 含 writes 关系实例")

    if err.strip():
        print("\n[stderr]", err.strip()[:800])

    print("\n" + ("全部通过" if ok else "存在失败项"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
