"""变更影响分析的回归。

这个能力的价值全在"能不能稳定复现真实差异"。所以测试不是断言文案，
而是断言三类必须被检出的信号：

  1. 表从只读变可写
  2. 绕过中间层（原有经过 X 的路径变成直达）
  3. 新增入口可达性（原来进不来的入口现在能进来）

以及一个反例：无改动时必须报告"没有变化"，不能凭空造出差异。
"""
import json
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PY = os.path.join(HERE, "..", "py")
SRC = os.path.join(HERE, "fixture")
WORK = os.path.join(HERE, "tmp_change")
OUT = os.path.join(WORK, "out")
sys.stdout.reconfigure(encoding="utf-8")

ENV = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONPATH=PY)


def run(*args, cwd=None):
    p = subprocess.run(
        [sys.executable, "-m", "codeatlas", *args],
        capture_output=True, text=True, env=ENV, timeout=300, encoding="utf-8",
        cwd=cwd or PY,
    )
    return p


def main():
    ok = True

    def check(cond, label, extra=""):
        nonlocal ok
        print(("  OK   " if cond else "  FAIL ") + label)
        if not cond:
            ok = False
            if extra:
                print("        " + extra.replace("\n", "\n        ")[:900])

    # 准备一份可改的工作副本，别动原始 fixture
    # Windows 上 rmtree 后目录可能残留句柄，用 retry 兜一下
    if os.path.isdir(WORK):
        for _ in range(5):
            try:
                shutil.rmtree(WORK)
                break
            except OSError:
                import time
                time.sleep(0.2)
    shutil.copytree(SRC, WORK, dirs_exist_ok=True)

    print("== 1. 建立基线 ==")
    p = run("snapshot", WORK, "--label", "before", "-o", OUT)
    check(p.returncode == 0 and "快照已保存" in p.stdout, "快照创建成功", p.stderr)

    print("\n== 2. 无改动时不应报差异 ==")
    p = run("change", WORK, "--base-snapshot", "before", "-o", OUT, "--json")
    check(p.returncode == 0, "change 能正常运行", p.stderr)
    try:
        d = json.loads(p.stdout)
    except json.JSONDecodeError:
        d = {}
    c = d.get("counts", {})
    check(c.get("nodes_added") == 0 and c.get("edges_added") == 0,
          "无改动时节点/边增量为 0", json.dumps(c, ensure_ascii=False))
    check(not d.get("risks"), "无改动时不产生风险项",
          json.dumps(d.get("risks"), ensure_ascii=False)[:400])

    print("\n== 3. 模拟一个真实需求改动 ==")
    svc = os.path.join(WORK, "backend/src/main/java/com/acme/order/service/OrderService.java")
    mapper = os.path.join(WORK, "backend/src/main/java/com/acme/order/mapper/OrderMapper.java")

    src = open(svc, encoding="utf-8").read()
    # 关键变化：取消订单时不再经 StockService.release，改成直调 StockMapper
    # 这正是"绕过中间层"的典型形态：功能照跑，但丢掉了一层职责
    before = "    public void cancel(Long id) {\n        orderMapper.updateStatus(id, \"CANCELLED\");\n    }"
    after = (
        "    public void cancel(Long id) {\n"
        "        orderMapper.updateStatus(id, \"CANCELLED\");\n"
        "        stockMapper.releaseByOrder(id);\n"
        "    }"
    )
    if before not in src:
        print("  FAIL 测试准备失败：找不到 cancel 方法原文")
        return 1
    src = src.replace(before, after)
    open(svc, "w", encoding="utf-8", newline="\n").write(src)

    # 同时把 Controller 里对 StockService 的调用去掉，模拟"改直连"
    ctrl = os.path.join(
        WORK, "backend/src/main/java/com/acme/order/controller/OrderController.java")
    csrc = open(ctrl, encoding="utf-8").read()
    csrc = csrc.replace("        stockService.release(id);\n", "")
    open(ctrl, "w", encoding="utf-8", newline="\n").write(csrc)

    m = open(mapper, encoding="utf-8").read()
    m = m.replace(
        "    @Update(\"update t_order set status = #{status} where id = #{id}\")\n"
        "    int updateStatus(Long id, String status);",
        "    @Update(\"update t_order set status = #{status} where id = #{id}\")\n"
        "    int updateStatus(Long id, String status);\n\n"
        "    @Update(\"update t_order set refunded = 1 where id = #{id}\")\n"
        "    int markRefunded(Long id);",
    )
    open(mapper, "w", encoding="utf-8", newline="\n").write(m)

    # 再加一个新前端页面调用一个已有接口（新增入口可达性）
    newview = os.path.join(WORK, "frontend/src/views/order/OrderRefund.vue")
    open(newview, "w", encoding="utf-8", newline="\n").write(
        "<template>\n  <div>refund</div>\n</template>\n\n"
        "<script setup>\n"
        "import { cancelOrder } from '@/api/order'\n"
        "async function submit(id) { await cancelOrder(id) }\n"
        "</script>\n"
    )

    print("\n== 4. 检出结构变化 ==")
    p = run("change", WORK, "--base-snapshot", "before", "-o", OUT, "--json")
    check(p.returncode == 0, "change 运行成功", p.stderr[:800])
    d = json.loads(p.stdout)
    c = d.get("counts", {})

    check(c.get("nodes_added", 0) >= 2, f"检出新增节点（{c.get('nodes_added')}）")
    check(c.get("edges_added", 0) >= 2, f"检出新增边（{c.get('edges_added')}）")

    added_names = {n["name"] for n in d.get("nodes", {}).get("added", [])}
    check("OrderMapper.markRefunded" in added_names, "新增的 Mapper 方法被检出")
    check("OrderRefund.vue" in added_names, "新增的前端页面被检出")

    print("\n== 5. 风险识别 ==")
    risks = d.get("risks", [])
    whys = " ".join(r["why"] for r in risks)
    check(risks, f"产生风险项（{len(risks)}）")
    check("写入" in whys or "writes" in whys, "检出新增数据写入")
    check(
        "分层结构改变" in whys or "绕过" in whys or "不再经" in whys,
        "检出分层/绕过问题",
        whys[:600],
    )
    highs = [r for r in risks if r["level"] == "high"]
    check(len(highs) >= 1, f"存在高风险项（{len(highs)}）")

    print("\n== 6. 链路前后对比 ==")
    chains = d.get("chains", {})
    per = chains.get("per_source", [])
    check(per, "有链路级对比结果")
    blob = json.dumps(per, ensure_ascii=False)
    check("StockService" in blob, "对比里出现被绕过的中间层 StockService", blob[:600])
    shape = [s for item in per for s in item.get("shape_changes", [])]
    check(shape, "至少有一条路径的形态变化")
    if shape:
        s = shape[0]
        check(s["before"] != s["after"], "形态变化的前后确实不同")
        check("OrderController.cancel" in " ".join(s["before"]), "前态含控制器")

    print("\n== 7. Markdown 报告可读性 ==")
    p = run("change", WORK, "--base-snapshot", "before", "-o", OUT)
    md = p.stdout
    check("变更影响报告" in md, "报告标题")
    check("高风险" in md, "有高风险分区")
    check("前：" in md and "后：" in md, "给出前后对比")
    check("建议的验证点" in md, "给出验证建议")
    check("java:Method" not in md, "不把内部 id 泄漏到人看的报告里")

    print("\n" + ("全部通过" if ok else "存在失败项"))
    return 0 if ok else 1


if __name__ == "__main__":
    try:
        code = main()
    finally:
        pass
    sys.exit(code)
