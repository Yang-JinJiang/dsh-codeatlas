"""Go 服务的链路解析。

企业里新服务越来越多是 Go 写的，老系统是 Java。
只解析一半，跨语言那段就永远是断的。
"""
import json
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PY = os.path.join(HERE, "..", "py")
WORK = os.path.join(HERE, "tmp_go")
sys.stdout.reconfigure(encoding="utf-8")
ENV = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONPATH=PY)

GO = '''package main

import "github.com/gin-gonic/gin"

type OrderRepo struct {
\tdb string
}

func (r *OrderRepo) FindByID(id int) string {
\trows := r.db + "select id from t_order where id = ?"
\treturn rows
}

func (r *OrderRepo) Save(o string) error {
\tr.db = "insert into t_order (id) values (1)"
\treturn nil
}

type OrderHandler struct {
\trepo *OrderRepo
}

func (h *OrderHandler) Detail(c *gin.Context) {
\th.repo.FindByID(1)
}

func (h *OrderHandler) Create(c *gin.Context) {
\th.repo.Save("x")
}

func main() {
\tr := gin.Default()
\tapi := r.Group("/api/v1")
\tapi.GET("/order/detail", h.Detail)
\tapi.POST("/order/create", h.Create)
\tr.Run()
}
'''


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
    os.makedirs(os.path.join(WORK, "svc"), exist_ok=True)
    with open(os.path.join(WORK, "svc", "main.go"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(GO)

    out = os.path.join(WORK, "out")
    p = subprocess.run(
        [sys.executable, "-m", "codeatlas", "build", WORK, "-o", out],
        capture_output=True, text=True, env=ENV, timeout=180, encoding="utf-8",
    )
    check(p.returncode == 0, "构建成功", p.stderr[-400:])

    g = json.load(open(os.path.join(out, "graph.json"), encoding="utf-8"))
    routes = {n["name"] for n in g["nodes"] if n["kind"] == "route"}
    check("GET /api/v1/order/detail" in routes, f"组前缀拼对了（{sorted(routes)}）")
    check("POST /api/v1/order/create" in routes, "POST 路由也在")

    handlers = [e for e in g["edges"] if e["kind"] == "handles"]
    check(handlers, "路由连到了 handler")
    if handlers:
        dsts = {e["dst"] for e in handlers}
        check(any("Detail" in d for d in dsts), f"连到了 Detail（{sorted(dsts)}）")

    calls = [e for e in g["edges"] if e["kind"] == "calls"]
    check(any("FindByID" in e["dst"] for e in calls), "handler 调到了 repo 方法", [e["dst"] for e in calls][:4])

    reads = [e for e in g["edges"] if e["kind"] == "reads" and e["dst"] == "table:t_order"]
    writes = [e for e in g["edges"] if e["kind"] == "writes" and e["dst"] == "table:t_order"]
    check(reads, "SQL select 解析出读表")
    check(writes, "SQL insert 解析出写表")

    types = {n["name"] for n in g["nodes"] if n["kind"] in ("controller", "service")}
    check("OrderHandler" in types, f"handler 类型被识别（{sorted(types)}）")

    summary = subprocess.run(
        [sys.executable, "-m", "codeatlas", "trace", WORK, "--target", "/api/v1/order/detail"],
        capture_output=True, text=True, env=ENV, timeout=120, encoding="utf-8",
    )
    check("OrderHandler.Detail" in summary.stdout, "trace 能追到 Go handler", summary.stdout[:300])
    check("t_order" in summary.stdout, "trace 落到表")

    print("\n" + ("全部通过" if ok else "存在失败项"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
