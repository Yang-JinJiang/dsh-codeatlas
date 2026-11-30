"""Python 后端解析（FastAPI / Flask / Django）。"""
import json
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PY = os.path.join(HERE, "..", "py")
WORK = os.path.join(HERE, "tmp_py")
sys.stdout.reconfigure(encoding="utf-8")
ENV = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONPATH=PY)

API = '''from fastapi import APIRouter
from .repo import OrderRepo

router = APIRouter(prefix="/api/v1")


@router.get("/order/detail")
async def order_detail(order_id: int):
    repo = OrderRepo()
    return repo.find_by_id(order_id)


@router.post("/order/create")
async def order_create(payload: dict):
    repo = OrderRepo()
    repo.save(payload)
    return {"ok": True}
'''

REPO = '''class OrderRepo:
    def find_by_id(self, order_id):
        sql = "select id, status from t_order where id = :id"
        return sql

    def save(self, payload):
        sql = "insert into t_order (id, status) values (:id, :status)"
        return sql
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
    os.makedirs(os.path.join(WORK, "app"), exist_ok=True)
    with open(os.path.join(WORK, "app", "api.py"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(API)
    with open(os.path.join(WORK, "app", "repo.py"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(REPO)

    out = os.path.join(WORK, "out")
    p = subprocess.run(
        [sys.executable, "-m", "codeatlas", "build", WORK, "-o", out],
        capture_output=True, text=True, env=ENV, timeout=180, encoding="utf-8",
    )
    check(p.returncode == 0, "构建成功", p.stderr[-400:])

    g = json.load(open(os.path.join(out, "graph.json"), encoding="utf-8"))
    routes = {n["name"] for n in g["nodes"] if n["kind"] == "route"}
    check("GET /api/v1/order/detail" in routes, f"APIRouter 前缀拼对了（{sorted(routes)}）")
    check("POST /api/v1/order/create" in routes, "POST 也在")

    handles = [e for e in g["edges"] if e["kind"] == "handles"]
    check(handles, "路由连到了处理函数")
    if handles:
        check(any("order_detail" in e["dst"] for e in handles),
              f"连到了 order_detail（{[e['dst'] for e in handles]}）")

    calls = [e for e in g["edges"] if e["kind"] == "calls"]
    check(any("find_by_id" in e["dst"] for e in calls),
          "处理函数调到了 repo 方法", [e["dst"] for e in calls][:4])

    reads = [e for e in g["edges"] if e["kind"] == "reads" and e["dst"] == "table:t_order"]
    writes = [e for e in g["edges"] if e["kind"] == "writes" and e["dst"] == "table:t_order"]
    check(reads, "select 解析出读表")
    check(writes, "insert 解析出写表")

    # 测试文件不该被当成服务入口
    with open(os.path.join(WORK, "app", "test_api.py"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write('''
from fastapi import APIRouter
router = APIRouter()


@router.get("/internal/test-only")
def boom():
    return 1
''')
    p2 = subprocess.run(
        [sys.executable, "-m", "codeatlas", "build", WORK, "-o", out],
        capture_output=True, text=True, env=ENV, timeout=180, encoding="utf-8",
    )
    check(p2.returncode == 0, "二次构建成功", p2.stderr[-200:])
    g2 = json.load(open(os.path.join(out, "graph.json"), encoding="utf-8"))
    names = {n["name"] for n in g2["nodes"] if n["kind"] == "route"}
    check("/internal/test-only" not in " ".join(names), "测试文件的路由不算入口", sorted(names))

    print("\n" + ("全部通过" if ok else "存在失败项"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
