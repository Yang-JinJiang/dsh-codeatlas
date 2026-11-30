"""生成一个接近真实规模的仓库，用来验证规模表现。

真实企业仓常见形态：
  - 200+ 个 Controller、Service、Mapper
  - 500+ 个接口
  - 100+ 张表
  - 前端 150+ 个页面

这里按这个比例生成，检查三件事：
  1. 构建是否在合理时间内完成
  2. HTML 是否有语义缩放（节点数被压到可读范围）
  3. 概览结论是否说得通
"""
import os
import shutil
import sys
import time

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bigrepo")
MODULES = 24          # 业务模块数
CLASSES_PER_MOD = 6   # 每模块的 controller/service/mapper 组数

sys.stdout.reconfigure(encoding="utf-8")


def w(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def main():
    if os.path.isdir(OUT):
        shutil.rmtree(OUT)

    tables = []
    for mi in range(MODULES):
        mod = f"mod{mi:02d}"
        pkg = f"com.corp.{mod}"
        base = os.path.join(OUT, "backend/src/main/java/com/corp", mod)

        for ci in range(CLASSES_PER_MOD):
            ent = f"Item{mi}_{ci}"
            table = f"t_{mod}_item{ci}"
            tables.append(table)

            # Mapper
            w(os.path.join(base, "mapper", f"{ent}Mapper.java"), f"""package {pkg}.mapper;

import org.apache.ibatis.annotations.*;

@Mapper
public interface {ent}Mapper {{
    @Select("select id, name from {table} where id = #{{id}}")
    Object selectById(Long id);

    @Update("update {table} set name = #{{name}} where id = #{{id}}")
    int updateName(Long id, String name);
}}
""")

            # Service
            w(os.path.join(base, "service", f"{ent}Service.java"), f"""package {pkg}.service;

import {pkg}.mapper.{ent}Mapper;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.stereotype.Service;

@Service
public class {ent}Service {{
    @Autowired
    private {ent}Mapper {ent[0].lower() + ent[1:]}Mapper;

    public Object load(Long id) {{
        return {ent[0].lower() + ent[1:]}Mapper.selectById(id);
    }}

    public void rename(Long id, String name) {{
        {ent[0].lower() + ent[1:]}Mapper.updateName(id, name);
    }}
}}
""")

            # Controller
            w(os.path.join(base, "controller", f"{ent}Controller.java"), f"""package {pkg}.controller;

import {pkg}.service.{ent}Service;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.web.bind.annotation.*;

@RestController
@RequestMapping("/api/{mod}/item{ci}")
public class {ent}Controller {{
    @Autowired
    private {ent}Service svc;

    @GetMapping("/detail")
    public Object detail(@RequestParam("id") Long id) {{
        return svc.load(id);
    }}

    @PostMapping("/rename")
    public Object rename(@RequestParam("id") Long id, @RequestParam("name") String name) {{
        svc.rename(id, name);
        return "ok";
    }}
}}
""")

        # 前端：每模块 6 个页面
        for pi in range(6):
            w(os.path.join(OUT, f"frontend/src/views/{mod}/Page{pi}.vue"), f"""<template>
  <div class="p{pi}"><el-button @click="load">加载</el-button></div>
</template>

<script setup>
import request from '@/utils/request'

async function load() {{
  await request({{ url: '/api/{mod}/item{pi}/detail', method: 'get' }})
}}
</script>
""")

    w(os.path.join(OUT, "frontend/src/utils/request.js"),
      "import axios from 'axios'\nexport default axios.create({ baseURL: '/' })\n")

    print(f"生成完成：{MODULES} 模块 × {CLASSES_PER_MOD} 组 = "
          f"{MODULES * CLASSES_PER_MOD} 个接口组，{len(tables)} 张表")
    return 0


if __name__ == "__main__":
    sys.exit(main())
