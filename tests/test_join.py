"""跨仓合并：只连两边都明确声明的路由，不猜。

企业项目很少在一个仓里。这里造两个仓：
  svc-a 有 Feign 客户端，声明 POST /api/order/cancel
  svc-b 有对应 Controller
合并后必须出现跨仓边；再加一个只有单边的路径，必须不连。
"""
import json
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PY = os.path.join(HERE, "..", "py")
WORK = os.path.join(HERE, "tmp_join")
sys.stdout.reconfigure(encoding="utf-8")
ENV = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONPATH=PY)


def w(rel, text):
    path = os.path.join(WORK, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def build(repo):
    out = os.path.join(WORK, repo + "-out")
    p = subprocess.run(
        [sys.executable, "-m", "codeatlas", "build", os.path.join(WORK, repo), "-o", out],
        capture_output=True, text=True, env=ENV, timeout=180, encoding="utf-8",
    )
    return out, p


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

    w("svc-a/src/main/java/a/OrderClient.java", """
package a;
import org.springframework.cloud.openfeign.FeignClient;
import org.springframework.web.bind.annotation.*;
@FeignClient(name = "order")
public interface OrderClient {
  @PostMapping("/api/order/cancel")
  Object cancel(@RequestParam("id") Long id);

  @GetMapping("/api/order/nowhere")
  Object nowhere();
}
""")
    w("svc-b/src/main/java/b/OrderController.java", """
package b;
import org.springframework.web.bind.annotation.*;
@RestController
@RequestMapping("/api/order")
public class OrderController {
  @PostMapping("/cancel")
  public Object cancel(@RequestParam("id") Long id) { return null; }
}
""")

    out_a, pa = build("svc-a")
    out_b, pb = build("svc-b")
    check(pa.returncode == 0, "仓 A 构建成功", pa.stderr[-300:])
    check(pb.returncode == 0, "仓 B 构建成功", pb.stderr[-300:])

    merged = os.path.join(WORK, "merged")
    pj = subprocess.run(
        [sys.executable, "-m", "codeatlas", "join", out_a, out_b, "-o", merged],
        capture_output=True, text=True, env=ENV, timeout=180, encoding="utf-8",
    )
    check(pj.returncode == 0, "合并成功", pj.stdout[-400:] + pj.stderr[-300:])

    g = json.load(open(os.path.join(merged, "graph.json"), encoding="utf-8"))
    cross = [e for e in g["edges"] if e.get("attrs", {}).get("crossRepo")]
    check(len(cross) == 1, f"只连了一条确定的跨仓边（{len(cross)}）")
    if cross:
        attrs = cross[0]["attrs"]
        check(attrs.get("from") == "svc-a" and attrs.get("to") == "svc-b",
              "方向正确：调用方指向提供方", attrs)
        check("cancel" in cross[0]["dst"], "连到的是 cancel 接口", cross[0]["dst"])

    nodes = {n["id"] for n in g["nodes"]}
    check(any(i.startswith("svc-a::") for i in nodes), "节点带了仓前缀，避免同名覆盖")
    check(any(i.startswith("svc-b::") for i in nodes), "第二个仓也在图里")

    un = [u for u in g["unresolved"] if u.get("kind") == "cross-repo"]
    check(not any("nowhere" in str(u.get("dst")) for u in un),
          "对端不存在的路径不被误报成歧义", un[:2])

    html = os.path.join(merged, "index.html")
    check(os.path.isfile(html) and "跨仓" in open(html, encoding="utf-8").read(),
          "生成了跨仓视图")

    print("\n" + ("全部通过" if ok else "存在失败项"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
