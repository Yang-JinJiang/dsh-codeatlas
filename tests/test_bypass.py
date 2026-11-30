"""专测"绕过中间层"的完整路径判定。

之前的实现只看两跳可达性，导致这种情形漏检：
  改前 A → B → C → D
  改后 A → C → D          （B 被绕过，但 B 与 D 之间隔了两层）

这个测试用内存图直接构造，不依赖 fixture，跑得快也不会被别的改动影响。
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "py"))
sys.stdout.reconfigure(encoding="utf-8")

from codeatlas.change import detect_bypasses  # noqa: E402
from codeatlas.model import (  # noqa: E402
    CONF_STRONG, EDGE_CALLS, Edge, Graph, Node,
)


def build_graph(edges):
    g = Graph()
    kinds = {
        "A": "controller", "B": "service", "C": "service", "D": "mapper",
        "E": "service", "T": "table",
    }
    for nid, kind in kinds.items():
        g.add_node(Node(id=nid, kind=kind, name=nid, file=f"{nid}.java", line=1))
    for src, dst in edges:
        g.add_edge(Edge(src=src, dst=dst, kind=EDGE_CALLS, confidence=CONF_STRONG))
    return g


def main():
    ok = True

    def check(cond, label, extra=""):
        nonlocal ok
        print(("  OK   " if cond else "  FAIL ") + label)
        if not cond:
            ok = False
            if extra:
                print("        " + str(extra)[:500])

    print("== 1. 直接中间层被绕过（两跳）==")
    base = build_graph([("A", "B"), ("B", "T")])
    cur = build_graph([("A", "T")])
    hits = detect_bypasses(base, cur)
    check(len(hits) == 1, f"检出 1 处（实际 {len(hits)}）")
    if hits:
        check(hits[0]["bypassed"] == "B", "被绕过的是 B")
        check(hits[0]["path_before"] == ["A", "B", "T"], "带上了改前路径",
              hits[0]["path_before"])
        check(hits[0]["path_after"] == ["A", "T"], "带上了改后路径",
              hits[0]["path_after"])

    print("\n== 2. 隔三层的绕过（旧实现会漏）==")
    # 改前 A→B→C→D，改后 A→C→D：B 与 D 隔了两层
    base = build_graph([("A", "B"), ("B", "C"), ("C", "D")])
    cur = build_graph([("A", "C"), ("C", "D")])
    hits = detect_bypasses(base, cur)
    names = {h["bypassed"] for h in hits}
    check("B" in names, f"检出 B 被绕过（实际 {names}）")

    print("\n== 3. 隔四层的绕过 ==")
    base = build_graph([("A", "B"), ("B", "C"), ("C", "D"), ("D", "T")])
    cur = build_graph([("A", "C"), ("C", "D"), ("D", "T")])
    hits = detect_bypasses(base, cur)
    check(any(h["bypassed"] == "B" for h in hits), "检出隔三层以上的绕过")

    print("\n== 4. 只是新增了一条捷径，原路径还在 ==")
    # A→B→T 保留，同时新增 A→T。B 仍在到 T 的一条路径上，但最短路径变了。
    # 这种情况应当报"出现捷径"，因为行为确实变了（B 可能被跳过）
    base = build_graph([("A", "B"), ("B", "T")])
    cur = build_graph([("A", "B"), ("B", "T"), ("A", "T")])
    hits = detect_bypasses(base, cur)
    check(bool(hits), "新增捷径时有提示（最短路径不再经过 B）",
          [h["bypassed"] for h in hits])

    print("\n== 5. 无变化时不应报警 ==")
    base = build_graph([("A", "B"), ("B", "C"), ("C", "T")])
    cur = build_graph([("A", "B"), ("B", "C"), ("C", "T")])
    hits = detect_bypasses(base, cur)
    check(not hits, f"无变化时不报（实际 {len(hits)}）")

    print("\n== 6. 纯传递性节点不应报 ==")
    # 两个节点都是 table，不是逻辑层，不该报
    base = build_graph([("A", "T")])
    cur = build_graph([("A", "T")])
    hits = detect_bypasses(base, cur)
    check(not hits, "无变化时不因为类型误报")

    print("\n== 7. 断链不算绕过 ==")
    # 改后 A 根本到不了 T，这是断链，应由别的告警负责
    base = build_graph([("A", "B"), ("B", "T")])
    cur = build_graph([("A", "B")])
    hits = detect_bypasses(base, cur)
    check(not hits, f"断链不误报成绕过（实际 {[h['bypassed'] for h in hits]}）")

    print("\n" + ("全部通过" if ok else "存在失败项"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
