"""第二套 fixture 的回归：接口/实现分离、XML mapper、多路径映射、孤立 SQL。

这些是真实 Spring 项目里最常见的形态，也最容易在解析时出错。
"""
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PY = os.path.join(HERE, "..", "py")
FIXTURE = os.path.join(HERE, "fixture2")
OUT = os.path.join(HERE, "out2")
sys.stdout.reconfigure(encoding="utf-8")


def main():
    ok = True

    def check(cond, label):
        nonlocal ok
        print(("  OK   " if cond else "  FAIL ") + label)
        if not cond:
            ok = False

    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONPATH=PY)
    p = subprocess.run(
        [sys.executable, "-m", "codeatlas", "build", FIXTURE, "-o", OUT],
        capture_output=True, text=True, env=env, timeout=300, encoding="utf-8",
    )
    if p.returncode != 0:
        print("构建失败：\n" + p.stdout[-2000:] + p.stderr[-2000:])
        return 1

    g = json.load(open(os.path.join(OUT, "graph.json"), encoding="utf-8"))
    nodes = {n["id"]: n for n in g["nodes"]}
    edges = g["edges"]

    print("== 路由解析 ==")
    routes = {n["name"] for n in g["nodes"] if n["kind"] == "route"}
    check("GET /api/user/v1/list" in routes, "类级前缀 + 方法路径拼对了")
    check("GET /api/user/v1/{id}" in routes, "路径变量保留原样")
    check("POST /api/user/v1/create" in routes, "数组映射第一个路径")
    check("POST /api/user/v1/add" in routes, "数组映射第二个路径")

    print("\n== 接口 / 实现穿透 ==")
    impl = "java:Method:com.acme.user.service.impl.UserServiceImpl#findById/1"
    ctrl_call = [e for e in edges
                 if e["kind"] == "calls" and e["dst"] == impl]
    check(ctrl_call, "Controller 调用直接落到实现类（穿透了 UserService 接口）")
    if ctrl_call:
        check(ctrl_call[0]["confidence"] >= 0.85, "穿透边置信度足够高")
    injects = [e for e in edges if e["kind"] == "injects"
               and e["src"].endswith("UserController")
               and "UserServiceImpl" in e["dst"]]
    check(injects, "构造器注入被识别（没有 @Autowired 也要连上）")

    print("\n== XML Mapper ==")
    xml_reads = [e for e in edges
                 if e["kind"] == "reads" and e["dst"] == "table:sys_user"]
    check(xml_reads, "XML 里的 select 解析出 reads 边")
    if xml_reads:
        ev = xml_reads[0]["evidence"][0]
        check(ev["file"].endswith("UserMapper.xml"), "证据指向 XML 而不是 Java")
        check("selectById" in ev["rule"] or "selectPage" in ev["rule"], "证据带 statement id")

    xml_inserts = [e for e in edges
                   if e["kind"] == "writes" and e["dst"] == "table:sys_user"]
    check(xml_inserts, "XML 里的 insert 解析出 writes 边")

    print("\n== 拒绝推断 ==")
    un = [u for u in g["unresolved"] if "orphanSql" in str(u.get("dst"))]
    check(un, "XML 里孤立的 statement 被记为未解析（不静默丢弃）")
    if un:
        check("找不到对应方法" in un[0]["reason"], "未解析原因说明清楚")

    print("\n== trace 端到端 ==")
    t = subprocess.run(
        [sys.executable, "-m", "codeatlas", "trace", FIXTURE, "--target", "/api/user/v1/{id}"],
        capture_output=True, text=True, env=env, timeout=300, encoding="utf-8",
    )
    out = t.stdout
    for label, needle in [
        ("链路经过控制器", "UserController.detail"),
        ("链路穿透接口到实现", "UserServiceImpl.findById"),
        ("链路到达 mapper", "UserMapper.selectById"),
        ("链路落到表", "sys_user"),
        ("带 XML 行号证据", "UserMapper.xml"),
    ]:
        check(needle in out, label)

    print("\n" + ("全部通过" if ok else "存在失败项"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
