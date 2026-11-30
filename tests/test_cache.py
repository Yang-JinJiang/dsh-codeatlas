"""缓存必须真的被复用。

这条曾经出过严重问题：版本号写在 meta.json，判断却去读 graph.json，
结果缓存永远判过期，每次 trace 都重建整张图（2000 节点上慢 20 倍）。
这类退化不会让测试报错，只会让工具变慢，所以必须显式测。
"""
import json
import os
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
PY = os.path.join(HERE, "..", "py")
WORK = os.path.join(HERE, "tmp_cache")
sys.stdout.reconfigure(encoding="utf-8")
ENV = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONPATH=PY)


def build():
    return subprocess.run(
        [sys.executable, "-m", "codeatlas", "build", WORK, "-o", os.path.join(WORK, "out")],
        capture_output=True, text=True, env=ENV, timeout=300, encoding="utf-8",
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
    os.makedirs(os.path.join(WORK, "backend/src/main/java/a"), exist_ok=True)
    with open(os.path.join(WORK, "backend/src/main/java/a/A.java"), "w",
              encoding="utf-8", newline="\n") as fh:
        fh.write("""
package a;
import org.springframework.web.bind.annotation.*;
@RestController
public class A {
  @GetMapping("/ping")
  public Object ping() { return null; }
}
""")

    first = build()
    check(first.returncode == 0, "首次构建成功", first.stderr[-300:])

    stale_probe = """
import sys, json
sys.path.insert(0, r'{py}')
from codeatlas.pipeline import is_stale
print(json.dumps({{"stale": is_stale(r'{root}', r'{cache}')}}))
""".format(py=PY, root=WORK, cache=os.path.join(WORK, "out", "graph.json"))

    probe = subprocess.run(
        [sys.executable, "-c", stale_probe],
        capture_output=True, text=True, env=ENV, timeout=120, encoding="utf-8",
    )
    check(probe.returncode == 0, "能判断缓存新鲜度", probe.stderr[-300:])
    try:
        state = json.loads(probe.stdout.strip().splitlines()[-1])
    except (json.JSONDecodeError, IndexError):
        state = {}
    check(state.get("stale") is False, "刚构建完，缓存应判定为新鲜", state)

    second = build()
    check(second.returncode == 0, "从缓存可重建", second.stderr[-200:])

    # 改源码后必须判过期
    time.sleep(0.05)
    with open(os.path.join(WORK, "backend/src/main/java/a/A.java"), "a",
              encoding="utf-8", newline="\n") as fh:
        fh.write("\n// touched\n")
    probe2 = subprocess.run(
        [sys.executable, "-c", stale_probe],
        capture_output=True, text=True, env=ENV, timeout=120, encoding="utf-8",
    )
    try:
        state2 = json.loads(probe2.stdout.strip().splitlines()[-1])
    except (json.JSONDecodeError, IndexError):
        state2 = {}
    check(state2.get("stale") is True, "源码改动后必须判过期", state2)

    print("\n" + ("全部通过" if ok else "存在失败项"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
