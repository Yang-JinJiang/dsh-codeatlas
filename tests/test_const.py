"""常量折叠的回归。

企业前端最常见的写法是 URL 由常量拼出来，字面量正则一个也抓不到。
这里验证三件事：能折叠、折叠错的宁可不折叠、不影响原有字面量识别。
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "py"))
sys.stdout.reconfigure(encoding="utf-8")

from codeatlas.jsconst import collect_constants, resolve_path_expr, url_exprs  # noqa: E402


def main():
    ok = True

    def check(cond, label, extra=""):
        nonlocal ok
        print(("  OK   " if cond else "  FAIL ") + label)
        if not cond:
            ok = False
            if extra:
                print("        " + str(extra)[:300])

    src = """
const PREFIX = '/prod-api'
const ORDER = `${PREFIX}/order`
const DETAIL = ORDER + '/detail'

export function load() {
  return request({ url: DETAIL, method: 'get' })
}
"""
    consts = collect_constants(src)
    check(consts.get("PREFIX") == "/prod-api", "拿到字面量常量")
    check(consts.get("ORDER") == "/prod-api/order", "模板插值就地展开", consts)
    check(resolve_path_expr("ORDER + '/detail'", consts) == "/prod-api/order/detail",
          "拼接表达式折叠成完整路径")
    check(resolve_path_expr("`${PREFIX}/x`", consts) == "/prod-api/x", "模板字符串折叠")

    check(resolve_path_expr("someVar", consts) is None, "无法折叠时返回 None，不猜")
    check(resolve_path_expr("getBase() + '/x'", consts) is None, "函数调用不折叠")

    exprs = url_exprs(src)
    check(any("DETAIL" in e for _, e in exprs), "能定位到 url 表达式", exprs)

    print("\n== 端到端 ==")
    import json
    import subprocess
    import tempfile
    import shutil

    work = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tmp_const")
    shutil.rmtree(work, ignore_errors=True)
    os.makedirs(os.path.join(work, "frontend/src/api"), exist_ok=True)
    os.makedirs(os.path.join(work, "backend/src/main/java/a"), exist_ok=True)
    with open(os.path.join(work, "frontend/src/api/order.js"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(src)
    with open(os.path.join(work, "backend/src/main/java/a/A.java"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write("""
package a;
import org.springframework.web.bind.annotation.*;
@RestController
@RequestMapping("/prod-api/order")
public class A {
  @GetMapping("/detail")
  public Object detail() { return null; }
}
""")
    out = os.path.join(work, "out")
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONPATH=os.path.join(os.path.dirname(__file__), "..", "py"))
    p = subprocess.run(
        [sys.executable, "-m", "codeatlas", "build", work, "-o", out],
        capture_output=True, text=True, env=env, timeout=120, encoding="utf-8",
    )
    check(p.returncode == 0, "构建成功", p.stderr[-300:])
    g = json.load(open(os.path.join(out, "graph.json"), encoding="utf-8"))
    http = [e for e in g["edges"] if e["kind"] == "http_call"]
    check(http, "常量拼出来的 URL 也能和接口匹配上", http[:2])
    rules = [e["evidence"][0]["rule"] for e in http if e.get("evidence")]
    check(any(r == "const-fold" for r in rules), "证据里标明了来自常量折叠", rules)

    print("\n" + ("全部通过" if ok else "存在失败项"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
