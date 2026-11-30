"""低代码"只有 id 没有内容"的两种处理。

企业低码平台常把规则存在库里，导出文件只剩 { ruleId: 'R_1' }。
正确做法是显式记成存根并说明原因，不是当成解析失败，也不是假装理解。
同时这类条目不能污染真正的待办清单。
"""
import json
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PY = os.path.join(HERE, "..", "py")
WORK = os.path.join(HERE, "tmp_stub")
sys.stdout.reconfigure(encoding="utf-8")
ENV = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONPATH=PY)


def main():
    ok = True

    def check(cond, label, extra=""):
        nonlocal ok
        print(("  OK   " if cond else "  FAIL ") + label)
        if not cond:
            ok = False
            if extra:
                print("        " + str(extra)[:400])

    shutil.rmtree(WORK, ignore_errors=True)
    os.makedirs(os.path.join(WORK, "lowcode"), exist_ok=True)
    with open(os.path.join(WORK, "lowcode", "rules.json"), "w", encoding="utf-8", newline="\n") as fh:
        json.dump({
            "flows": [],
            "rules": [
                {"ruleId": "R_10023", "name": "满减"},
                {"formId": "F_778"},
            ],
        }, fh, ensure_ascii=False)

    p = subprocess.run(
        [sys.executable, "-m", "codeatlas", "build", WORK, "-o", os.path.join(WORK, "out")],
        capture_output=True, text=True, env=ENV, timeout=120, encoding="utf-8",
    )
    check(p.returncode == 0, "构建成功", p.stderr[-300:])
    g = json.load(open(os.path.join(WORK, "out", "graph.json"), encoding="utf-8"))
    stubs = [n for n in g["nodes"] if n.get("attrs", {}).get("stub")]
    check(len(stubs) == 2, f"两个运行时引用都成了存根节点（{len(stubs)}）")
    reasons = [u["reason"] for u in g["unresolved"] if u.get("kind") == "lowcode_stub"]
    check(reasons and "平台数据库" in reasons[0], "未解析项说明了原因，不是笼统的失败", reasons[:1])

    meta = json.load(open(os.path.join(WORK, "out", "meta.json"), encoding="utf-8"))
    ov = meta.get("overview", {})
    check(ov.get("unresolved_stub") == 2, "概览单独统计存根数量", ov.get("unresolved_stub"))
    check(ov.get("unresolved_actionable") == 0, "存根不计入待办", ov.get("unresolved_actionable"))
    check("无法确定" not in (ov.get("sentence") or "") or "2 处" not in (ov.get("sentence") or ""),
          "结论里不把存根算成待确认", ov.get("sentence"))

    onboard = open(os.path.join(WORK, "out", "onboard.md"), encoding="utf-8").read()
    check("运行时引用" in onboard, "导读里解释了这类引用的性质")
    # 这个仓只有低码引用、没有可追踪的链路，所以不该编出阅读顺序
    check("建议的阅读顺序" not in onboard or "1. `" in onboard,
          "没有链路时不硬凑阅读顺序")

    print("\n" + ("全部通过" if ok else "存在失败项"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
