"""运行时信号与覆盖率接入。

重点不是"能不能读"，而是"没有数据时不能装成有数据"。
所以这里既测有数据的路径，也测没数据时输出必须干净。
"""
import json
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PY = os.path.join(HERE, "..", "py")
WORK = os.path.join(HERE, "tmp_runtime")
sys.path.insert(0, PY)
sys.stdout.reconfigure(encoding="utf-8")
ENV = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONPATH=PY)

JAVA = """
package a;
import org.springframework.web.bind.annotation.*;
@RestController
@RequestMapping("/api/hot")
public class HotController {
  @GetMapping("/list")
  public Object list() { return null; }

  @GetMapping("/rare")
  public Object rare() { return null; }
}
"""

JACOCO = """<?xml version="1.0" encoding="UTF-8"?>
<report name="demo">
  <package name="a">
    <sourcefile name="HotController.java">
      <counter type="LINE" missed="3" covered="9"/>
    </sourcefile>
  </package>
</report>
"""


def run(*args):
    return subprocess.run(
        [sys.executable, "-m", "codeatlas", *args],
        capture_output=True, text=True, env=ENV, timeout=180, encoding="utf-8",
    )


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
    os.makedirs(os.path.join(WORK, "src/main/java/a"), exist_ok=True)
    with open(os.path.join(WORK, "src/main/java/a/HotController.java"), "w",
              encoding="utf-8", newline="\n") as fh:
        fh.write(JAVA)

    out = os.path.join(WORK, "out")
    p = run("build", WORK, "-o", out)
    check(p.returncode == 0, "构建成功", p.stderr[-300:])

    print("\n== 没有运行时数据时 ===")
    meta = json.load(open(os.path.join(out, "meta.json"), encoding="utf-8"))
    check(meta.get("has_runtime") is False, "标记为没有运行时数据")

    from codeatlas.model import graph_from_dict
    from codeatlas.runtime import cold_entries, coverage_by_file, heat_level, load_runtime, runtime_for

    with open(os.path.join(out, "graph.json"), encoding="utf-8") as fh:
        g = graph_from_dict(json.load(fh))
    check(len(g.nodes) > 0, "读回图数据")
    check(cold_entries(g, {}) == [], "没数据时不列冷接口（不把未知当没人用）")
    check(heat_level(None) == "unknown", "没指标时热度是 unknown")

    print("\n== 有运行时数据时 ===")
    os.makedirs(os.path.join(WORK, ".codeatlas"), exist_ok=True)
    with open(os.path.join(WORK, ".codeatlas", "runtime.json"), "w",
              encoding="utf-8", newline="\n") as fh:
        json.dump({
            "/api/hot/list": {"calls": 52000, "errorRate": "0.3%", "p95": 120},
            "/api/hot/rare": {"calls": 3},
        }, fh, ensure_ascii=False)

    rt = load_runtime(WORK)
    check(bool(rt), "读到 runtime.json")
    hot = [n for n in g.nodes.values() if n.name == "GET /api/hot/list"][0]
    rare = [n for n in g.nodes.values() if n.name == "GET /api/hot/rare"][0]
    check(heat_level(runtime_for(hot, rt)) == "hot", "高频接口判为 hot")
    check(heat_level(runtime_for(rare, rt)) == "cold", "低频接口判为 cold")
    cold = cold_entries(g, rt)
    check(len(cold) == 1 and "rare" in cold[0]["name"], "只列出真的冷接口", cold)

    print("\n== 覆盖率 ==")
    with open(os.path.join(WORK, "jacoco.xml"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(JACOCO)
    from codeatlas.runtime import coverage_by_file

    cov = coverage_by_file(WORK)
    check(cov.get("HotController.java") == 75.0, f"覆盖率算对（{cov.get('HotController.java')}）", cov)

    p2 = run("build", WORK, "-o", out)
    check(p2.returncode == 0, "二次构建成功", p2.stderr[-200:])
    meta2 = json.load(open(os.path.join(out, "meta.json"), encoding="utf-8"))
    check(meta2.get("has_runtime") is True, "重新构建后标记有运行时数据")
    check(meta2.get("coverage_files") == 1, f"识别到覆盖率文件（{meta2.get('coverage_files')}）")

    print("\n== 热度写进视图 ==")
    html = open(os.path.join(out, "index.html"), encoding="utf-8").read()
    check("runtime" in html and "hot" in html, "视图里带上了热度数据")
    check("heat" in html or "cold" in html, "视图渲染逻辑会用到热度")

    print("\n" + ("全部通过" if ok else "存在失败项"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
