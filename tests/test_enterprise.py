"""企业项目里最常见、demo 里最容易漏的三件事：网关前缀、Vue 路由、CI 门禁。"""
import json
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PY = os.path.join(HERE, "..", "py")
WORK = os.path.join(HERE, "tmp_ent")
sys.stdout.reconfigure(encoding="utf-8")
ENV = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONPATH=PY)


def w(rel, text):
    path = os.path.join(WORK, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def main():
    ok = True

    def check(cond, label, extra=""):
        nonlocal ok
        print(("  OK   " if cond else "  FAIL ") + label)
        if not cond:
            ok = False
            if extra:
                print("        " + str(extra)[:500])

    if os.path.isdir(WORK):
        shutil.rmtree(WORK, ignore_errors=True)
    w("codeatlas.json", json.dumps({"apiPrefixes": ["/prod-api"], "ignore": ["generated"]}))
    w("backend/src/main/resources/application.yml",
      "server:\n  servlet:\n    context-path: /prod-api\n")
    w("backend/src/main/java/com/acme/web/OrderApi.java", """
package com.acme.web;
import org.springframework.web.bind.annotation.*;
import org.springframework.security.access.prepost.PreAuthorize;
import org.springframework.scheduling.annotation.Scheduled;
@RestController
@RequestMapping("/order")
public class OrderApi {
    @PreAuthorize("hasRole('ADMIN')")
    @GetMapping("/detail")
    public Object detail() { return null; }

    @Scheduled(cron = "0 0 * * * ?")
    public void sweep() {}
}
""")
    w("frontend/src/utils/request.js",
      "import axios from 'axios'\nexport default axios.create({ baseURL: '/prod-api' })\n")
    w("frontend/src/api/order.js", """
import request from '@/utils/request'
export function getDetail() {
  return request({ url: '/order/detail', method: 'get' })
}
""")
    w("frontend/src/router/index.js", """
export default [
  { path: '/order/detail', component: () => import('@/views/OrderDetail.vue') },
]
""")
    w("frontend/src/views/OrderDetail.vue", """
<template><div @click="load">x</div></template>
<script setup>
import { getDetail } from '@/api/order'
function load() { return getDetail() }
</script>
""")
    w("generated/noise.js", "export const x = 1\n")

    out = os.path.join(WORK, "out")
    p = subprocess.run(
        [sys.executable, "-m", "codeatlas", "build", WORK, "-o", out],
        capture_output=True, text=True, env=ENV, timeout=120, encoding="utf-8",
    )
    check(p.returncode == 0, "构建成功", p.stderr[-400:])
    g = json.load(open(os.path.join(out, "graph.json"), encoding="utf-8"))
    routes = [n["name"] for n in g["nodes"] if n["kind"] == "route"]
    check(any("/prod-api/order/detail" in n for n in routes), "context-path 拼进了路由", routes)
    http = [e for e in g["edges"] if e["kind"] == "http_call"]
    check(http, "带网关前缀的前端请求匹配上了后端", http[:2])
    pages = [n for n in g["nodes"] if n["name"] == "OrderDetail.vue"]
    check(pages and pages[0]["attrs"].get("route") == "/order/detail",
          "Vue 路由挂到了页面上", pages[0]["attrs"] if pages else None)
    files = [n["file"] for n in g["nodes"]]
    check(not any(f.startswith("generated/") for f in files), "ignore 生效，生成目录没进图")
    detail = [n for n in g["nodes"] if n["name"] == "OrderApi.detail"]
    check(detail and "ADMIN" in str(detail[0]["attrs"].get("auth", "")),
          "权限注解挂到了方法上", detail[0]["attrs"] if detail else None)
    jobs = [n for n in g["nodes"] if n["kind"] == "job"]
    check(any("sweep" in n["name"] for n in jobs), "定时任务成为入口", [n["name"] for n in jobs])

    w("backend/src/main/java/com/acme/web/Order.java", """
package com.acme.web;
import com.baomidou.mybatisplus.annotation.TableName;
@TableName("t_order")
public class Order {}
""")
    w("backend/src/main/java/com/acme/web/OrderPlusMapper.java", """
package com.acme.web;
import com.baomidou.mybatisplus.core.mapper.BaseMapper;
public interface OrderPlusMapper extends BaseMapper<Order> {}
""")
    w("backend/src/main/java/com/acme/web/OrderPlusService.java", """
package com.acme.web;
import org.springframework.stereotype.Service;
import org.springframework.beans.factory.annotation.Autowired;
@Service
public class OrderPlusService {
    @Autowired
    private OrderPlusMapper orderPlusMapper;
    public Object load(Long id) { return orderPlusMapper.selectById(id); }
}
""")
    p = subprocess.run(
        [sys.executable, "-m", "codeatlas", "build", WORK, "-o", out],
        capture_output=True, text=True, env=ENV, timeout=120, encoding="utf-8",
    )
    check(p.returncode == 0, "二次构建成功", p.stderr[-300:])
    g = json.load(open(os.path.join(out, "graph.json"), encoding="utf-8"))
    writes = [e for e in g["edges"] if e["kind"] == "reads" and e["dst"] == "table:t_order"
              and "selectById" in e["src"]]
    check(writes, "BaseMapper.selectById 连到了 t_order", [e["src"] for e in g["edges"] if "selectById" in e["src"]][:4])
    calls = [e for e in g["edges"] if e["kind"] == "calls" and "selectById" in e["dst"]]
    check(calls, "业务方法能调到未声明的 selectById")

    w("backend/src/main/java/com/acme/web/OrderRepo.java", """
package com.acme.web;
import org.springframework.data.jpa.repository.JpaRepository;
public interface OrderRepo extends JpaRepository<Order, Long> {}
""")
    w("backend/src/main/java/com/acme/web/BadController.java", """
package com.acme.web;
import org.springframework.web.bind.annotation.*;
import org.springframework.beans.factory.annotation.Autowired;
@RestController
public class BadController {
    @Autowired
    private OrderPlusMapper orderPlusMapper;
    @GetMapping("/bad")
    public Object bad(Long id) { return orderPlusMapper.selectById(id); }
}
""")
    p = subprocess.run(
        [sys.executable, "-m", "codeatlas", "build", WORK, "-o", out],
        capture_output=True, text=True, env=ENV, timeout=120, encoding="utf-8",
    )
    check(p.returncode == 0, "三次构建成功", p.stderr[-300:])
    g = json.load(open(os.path.join(out, "graph.json"), encoding="utf-8"))
    saves = [e for e in g["edges"] if e["kind"] == "writes" and e["src"].endswith("OrderRepo#save/1")]
    check(saves, "JpaRepository.save 连到了表", [e["src"] for e in g["edges"] if "OrderRepo" in e["src"]][:6])
    doc = subprocess.run(
        [sys.executable, "-m", "codeatlas", "doctor", WORK, "-o", out],
        capture_output=True, text=True, env=ENV, timeout=120, encoding="utf-8",
    )
    check(doc.returncode == 0 and "直接调用了" in doc.stdout, "体检指出控制器直连 Mapper", doc.stdout[-400:])

    print("\n== 门禁 ==")
    snap = subprocess.run(
        [sys.executable, "-m", "codeatlas", "snapshot", WORK, "--label", "base", "-o", out],
        capture_output=True, text=True, env=ENV, timeout=120, encoding="utf-8",
    )
    check(snap.returncode == 0, "快照成功", snap.stderr[-300:])
    quiet = subprocess.run(
        [sys.executable, "-m", "codeatlas", "gate", WORK, "--base-snapshot", "base", "-o", out],
        capture_output=True, text=True, env=ENV, timeout=180, encoding="utf-8",
    )
    check(quiet.returncode == 0, "无变化时门禁通过", quiet.stdout[-300:] + quiet.stderr[-200:])

    print("\n" + ("全部通过" if ok else "存在失败项"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
