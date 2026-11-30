"""分层破坏必须被点名，而且不能把正常的 Service 调用报进去。"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "py"))
sys.stdout.reconfigure(encoding="utf-8")

from codeatlas.fitness import layer_violations  # noqa: E402
from codeatlas.model import CONF_STRONG, EDGE_CALLS, Edge, Graph, Node  # noqa: E402


def graph_with(src_kind, dst_kind):
    g = Graph()
    g.add_node(Node(id="java:Type:a.Src", kind=src_kind, name="Src"))
    g.add_node(Node(id="java:Type:a.Dst", kind=dst_kind, name="Dst"))
    g.add_node(Node(
        id="java:Method:a.Src#go/0", kind="method", name="Src.go",
        attrs={"owner": "a.Src"},
    ))
    g.add_node(Node(
        id="java:Method:a.Dst#selectById/1", kind="method", name="Dst.selectById",
        attrs={"owner": "a.Dst"},
    ))
    g.add_edge(Edge(
        src="java:Method:a.Src#go/0", dst="java:Method:a.Dst#selectById/1",
        kind=EDGE_CALLS, confidence=CONF_STRONG,
    ))
    return g


def main():
    ok = True

    def check(cond, label, extra=""):
        nonlocal ok
        print(("  OK   " if cond else "  FAIL ") + label)
        if not cond:
            ok = False
            if extra:
                print("        " + str(extra)[:300])

    bad = layer_violations(graph_with("controller", "mapper"))
    check(len(bad) == 1 and "直接调用" in bad[0]["why"], "控制器直连 Mapper 被报出")
    good = layer_violations(graph_with("service", "mapper"))
    check(good == [], "服务层调用 Mapper 不报")

    from codeatlas.change import assess_risk
    risks = assess_risk(
        {"edges": {"added": [], "changed": []}, "nodes": {"removed": [], "changed": []},
         "unresolved": {"added": []}},
        {"per_source": []},
        graph_with("controller", "mapper"),
        Graph(),
    )
    check(any("新增分层破坏" in r["why"] for r in risks),
          "变更报告会把新的分层破坏标成高风险")

    from codeatlas.model import EDGE_HTTP_CALL
    from codeatlas.model import Edge as E2
    base = graph_with("service", "mapper")
    cur = graph_with("service", "mapper")
    cur.add_edge(E2(src="java:Method:a.Src#go/0", dst="java:Method:a.Dst#selectById/1",
                    kind=EDGE_HTTP_CALL, confidence=1.0,
                    attrs={"crossRepo": True, "from": "svc-a", "to": "svc-b"}))
    diff = {
        "edges": {"added": [], "removed": [
            {"src": "java:Method:a.Src#go/0", "dst": "java:Method:a.Dst#selectById/1",
             "kind": EDGE_HTTP_CALL, "confidence": 1.0,
             "attrs": {"crossRepo": True}, "evidence": []},
        ], "changed": []},
        "nodes": {"removed": [], "changed": []},
        "unresolved": {"added": []},
    }
    cross_risks = assess_risk(diff, {"per_source": []}, cur, base)
    check(any("跨仓调用断开" in r["why"] for r in cross_risks),
          "跨仓边消失会标成高风险", [r["why"] for r in cross_risks])
    print("\n" + ("全部通过" if ok else "存在失败项"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
