"""规模与新交互的回归。

真实仓库的规模会直接杀死可用性，所以这里不是测"功能对不对"，
而是测"在 2000 节点下还能不能用"：

  1. 构建时间可接受
  2. HTML 能打开，且节点数被压到可读范围（不是画 2000 个盒子）
  3. 概览结论说人话，不是一串统计
  4. 故事导览能生成，且步数合理
  5. 同名节点在列表中能区分（bigrepo 里 24 个 Page0.vue）
"""
import json
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
PY = os.path.join(HERE, "..", "py")
BIG = os.path.join(HERE, "bigrepo")
BIGOUT = os.path.join(HERE, "bigout")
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
                print("        " + str(extra)[:600])

    if not os.path.isdir(BIG):
        print("缺少 bigrepo，先运行 make_bigrepo.py")
        return 1

    print("== 1. 大规模构建 ==")
    t0 = time.time()
    p = subprocess.run(
        [sys.executable, "-m", "codeatlas", "build", BIG, "-o", BIGOUT],
        capture_output=True, text=True, env=ENV, timeout=600, encoding="utf-8",
    )
    elapsed = time.time() - t0
    check(p.returncode == 0, "构建成功", p.stderr[-800:])
    check(elapsed < 60, f"构建耗时可接受（{elapsed:.1f}s）")

    graph = json.load(open(os.path.join(BIGOUT, "graph.json"), encoding="utf-8"))
    stats = graph["stats"]
    check(stats["nodes"] > 1500, f"确实是大图（{stats['nodes']} 节点）")

    print("\n== 2. HTML 规模控制 ==")
    html_path = os.path.join(BIGOUT, "index.html")
    check(os.path.isfile(html_path), "index.html 生成")
    html = open(html_path, encoding="utf-8").read()
    check(len(html) < 6_000_000, f"HTML 体积可控（{len(html) / 1e6:.2f} MB）")
    # 图数据是内联的，但渲染逻辑必须做裁剪
    check("maxNodes" in html or "bestNext" in html, "包含裁剪/主干选择逻辑")
    check("maxRowsPerCol" in html, "泳道会折列，不会无限拉高")

    print("\n== 3. 概览结论说人话 ==")
    meta = json.load(open(os.path.join(BIGOUT, "meta.json"), encoding="utf-8"))
    ov = meta.get("overview") or {}
    sentence = ov.get("sentence", "")
    check(bool(sentence), "有结论句", json.dumps(ov, ensure_ascii=False)[:400])
    check("节点" not in sentence or "个接口" in sentence,
          f"结论不是统计堆砌：{sentence[:80]}")
    check(ov.get("routes", 0) > 0, f"识别出接口（{ov.get('routes')}）")
    check(ov.get("tables", 0) > 0, f"识别出表（{ov.get('tables')}）")
    check(ov.get("evidence_ratio", 0) > 0.5,
          f"证据充分度合理（{ov.get('evidence_ratio')}）")

    print("\n== 4. 故事导览 ==")
    tour = json.load(open(os.path.join(BIGOUT, "tour.json"), encoding="utf-8"))
    steps = tour.get("steps", [])
    check(3 <= len(steps) <= 9, f"步数在可读范围（{len(steps)} 步）")
    if steps:
        check(all("text" in s and s["text"] for s in steps), "每步都有说明文字")
        # 最后一步应该是一张表（导览要讲到落地）
        check(any("数据表" in s["text"] or "表 " in s["text"] or "写入" in s["text"]
                  or "落到" in s["text"] for s in steps),
              "导览讲到了数据落地")
        check(not any(s["text"] == steps[0]["text"] for s in steps[1:]),
              "没有完全重复的步骤")

    print("\n== 5. 同名节点可区分 ==")
    pages = [n for n in graph["nodes"] if n["kind"] == "page"]
    names = [n["name"] for n in pages]
    dup = len(names) - len(set(names))
    check(dup > 0, f"fixture 故意造了重名（{dup} 个重复）")
    check("needsDisambiguation" in html or "DISPLAY" in html,
          "前端有同名消歧逻辑")
    check("labelOf" in html, "渲染时用消歧后的名字")

    print("\n" + ("全部通过" if ok else "存在失败项"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
