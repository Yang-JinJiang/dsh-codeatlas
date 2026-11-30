# dsh-codeatlas

[![tests](https://github.com/Yang-JinJiang/dsh-codeatlas/actions/workflows/tests.yml/badge.svg)](https://github.com/Yang-JinJiang/dsh-codeatlas/actions/workflows/tests.yml)
[![license: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![python: 3.9+](https://img.shields.io/badge/python-3.9%2B-blue.svg)]()

把代码仓的**跨层链路**和**变更影响**变成四样东西：

| 产物 | 给谁 | 用途 |
|------|------|------|
| 单文件 HTML 交互图 | 人 | 新人 5 分钟看懂"页面 → 接口 → 服务 → 表"，还能看到低代码流程和本次改动 |
| 变更影响报告 | 人 + agent | 改完代码后告诉你影响了哪些节点、链路形态怎么变、哪里有风险 |
| 10 个 agent 工具 + Skill | agent | 改前查链路、改后查影响面，交付时附一张能贴进 PR 的图 |
| 本体（JSON-LD / Turtle） | 推理机 / RAG | 业务概念、实体、关系断言，可直接导入图数据库 |

设计上只有一条硬规则：**每条边都必须带 file:line 证据，证据不足就不画。**
一条错误的链路比一条缺失的链路危害大得多——前者会让人做出错误的判断。

---

## 最核心的能力：变更影响分析

这是**唯一能防住生产事故**的部分，因为 git diff 答不了这个问题。

```sh
python -m codeatlas snapshot D:\项目 before    # 改之前
# ……让 AI 改代码……
python -m codeatlas change   D:\项目 --base-snapshot before
```

它输出的是**图的 diff**，不是文本的 diff：

```
⚠ 分层结构改变（从 POST /api/order/cancel 到 StockMapper.releaseByOrder）
  前：POST /api/order/cancel → OrderController.cancel → StockService.release → StockMapper.releaseByOrder
  后：POST /api/order/cancel → OrderController.cancel → OrderService.cancel  → StockMapper.releaseByOrder

消失的中间环节：StockService.release。
如果那一层负责校验、权限、事务或日志，这些行为现在被静默跳过了。
```

**这类问题功能测试一定通过**——结果看起来是对的，只是少了一层保护。
线上在特定条件下才出事，而且极难定位。这就是"分析不到关联性"的真实代价。

它能检出而 git diff 检不出的信号：

| 信号 | 为什么 diff 看不见 |
|------|------------------|
| 绕过中间层 | 文本上只是删一行加一行 |
| 表从只读变可写 | 需要知道这条路径之前有没有写 |
| 接口突然多了新上游 | 判断不了"这是共享接口" |
| 低码流程新绑定接口 | 绑定关系在配置里，源码搜不到 |
| 入口再也到不了某节点 | 需要跨层可达性计算 |
| 新出现的未解析项 | 说明新代码的写法绕过了可确定解析 |

支持三种基线：`--base-ref`（git 引用，最准）、`--base-snapshot`（不需要 git）、
`--uncommitted`（只有文件级线索，推断能力有限）。

---

## 为什么是 Python 引擎 + Node 外壳

解析器用 Python 写，零第三方依赖，只需要 Python 3.9+。
不需要 node、不需要 npm install、不需要联网、不需要把源码传到任何地方。

DSH 插件（`lib/index.js`）只是一层进程桥：注册工具 → 起一个短命 Python 进程 → 收集输出。
这样同一套引擎可以同时服务三个入口：

```
                  ┌──────────────────┐
   DSH 插件 ──────┤                  │
   MCP 客户端 ────┤  codeatlas 引擎  ├──> graph.json / index.html / ontology
   CLI ───────────┤  （纯 Python）    │
                  └──────────────────┘
```

---

## 安装

### 作为 DSH 插件

```sh
dsh plugin --profile web add ./dsh-codeatlas
dsh web --dump-config        # 确认出现 id: codeatlas 这一行
dsh web                      # 重启后生效
```

默认配置在 `cordis.patch.yml`：

| 字段 | 说明 |
|------|------|
| `repoRoot` | 默认分析目标。留空则每次由工具参数 `path` 指定 |
| `pythonPath` | Python 解释器绝对路径。留空则依次尝试 `python3` / `python` |
| `cacheDir` | 缓存目录名，默认 `.codeatlas` |

你的 profile 里的 `cordis.patch.yml` 可以按 id 覆盖这些值，不需要改这个包。

### 作为 MCP Server（任何 agent 都能用）

```json
{
  "mcpServers": {
    "codeatlas": {
      "command": "python",
      "args": ["-m", "codeatlas", "serve", "D:/work/my-repo"],
      "env": { "PYTHONPATH": "D:/path/to/dsh-codeatlas/py" }
    }
  }
}
```

stdio、JSON-RPC 2.0、零依赖。MCP 协议自己实现，不依赖官方 SDK——内网机器不一定装得上依赖。

### 只用 CLI

```sh
export PYTHONPATH=/path/to/dsh-codeatlas/py
python -m codeatlas build  /path/to/repo          # 生成全部产物
python -m codeatlas open   /path/to/repo          # 生成并打开浏览器
python -m codeatlas trace  /path/to/repo --target "POST /api/order/create" --mermaid
python -m codeatlas impact /path/to/repo --target OrderService
python -m codeatlas ontology /path/to/repo --format turtle
python -m codeatlas unresolved /path/to/repo

# 变更影响分析
python -m codeatlas snapshot /path/to/repo before
python -m codeatlas change   /path/to/repo --base-snapshot before
python -m codeatlas change   /path/to/repo --base-ref origin/main
python -m codeatlas change   /path/to/repo --base-snapshot before --json
python -m codeatlas gate    /path/to/repo --base-snapshot before
```

跨仓：

```sh
python -m codeatlas build repo-a -o out-a
python -m codeatlas build repo-b -o out-b
python -m codeatlas join  out-a out-b -o merged
```

只在两边都明确声明了同一路径时才连（A 的 Feign 声明了某接口，B 的 Controller 暴露了它）。
跨仓边在图上用紫色虚线标出，变更报告会把「跨仓调用断开」标成高风险。

仓库根可以放 `codeatlas.json`：

```json
{ "apiPrefixes": ["/prod-api"], "ignore": ["generated"] }
```

`server.servlet.context-path` 和唯一的 axios `baseURL` 会自动加进匹配。构造器注入、Lombok 的 `RequiredArgsConstructor`、Feign 接口、Vue `import()` 路由也会进图。

---

## 支持范围（诚实版）

| 层 | 已支持 | 说明 |
|----|--------|------|
| 前端 | Vue / TS / JS / TSX | 识别 fetch、axios、`request({url, method})`、`@/` 与 `~/` 别名导入、组件渲染 |
| 后端 | Java / Spring Boot | `@RestController`、各类 `@XxxMapping`、`@Autowired` 注入、方法调用链 |
| 数据 | MyBatis 注解 + XML | `@Select/@Insert/@Update/@Delete` 与 `<mapper>` XML 里的表名 |
| 低代码 | 声明式描述文件 | **必须自己配**，见下节 |
| 其它语言 | 未支持 | Kotlin 只做基础识别 |

**不做的**：动态派发、反射、AOP 代理、运行时才决定的 route（比如从数据库读的路由表）。
这些要么靠运行时 trace（SkyWalking / OTel）补，要么接受它留在未解析清单里。

---

## 接入你的低代码平台

这是唯一必须人工输入的部分，因为平台元数据不在源码里。

在仓库根目录建 `.codeatlas/lowcode/<平台名>.json`：

```json
{
  "platform": "acme-internal-lc",
  "fileGlob": ["lowcode/**/*.json"],
  "entities": {
    "form": {
      "id": "pages.*.key",
      "name": "pages.*.title",
      "table": "pages.*.children.*.binding.tableName"
    },
    "action": {
      "id": "pages.*.actions.*.id",
      "label": "pages.*.actions.*.label",
      "api": "pages.*.actions.*.request.url"
    },
    "flow": {
      "id": "flows.*.key",
      "name": "flows.*.name",
      "nodeApi": "flows.*.nodes.*.props.url",
      "nodeName": "flows.*.nodes.*.name",
      "nodeTable": "flows.*.nodes.*.props.table"
    }
  }
}
```

规则：

- 路径用点号分隔，`*` 遍历数组或对象。
- **`*` 下标会跨路径绑定**。`pages.*.key` 确定了下标 0 之后，`pages.*.children.*.tableName` 只在这个页面内找，不会串到别的页面。
- 字段名可以随便起（`label` 也行），只有 `id` / `name` / `table` / `api` / `nodeApi` / `nodeName` / `nodeTable` / `fileGlob` / `platform` 有特殊含义。
- 找不到的路径就留空，不要编造。缺的东西会出现在 `unresolved` 里，这比编一个更诚实。

没有描述文件时，引擎会退化成按键名启发式识别（`tableName` / `fields` / `nodes` 之类），**结果不完整且置信度低**，只适合先看一眼结构。

---

## 界面按"人的理解顺序"组织

打开 `index.html`，从上到下就是一条认知路径：

**1. 一句话结论**（替代"37 节点 68 边"这种统计）

> 2 个页面、3 个接口、2 个低代码资产、3 张表。3 个接口都能从入口一路走到表；另有 1 处无法确定，需人工确认。

配三个进度条：接口可达表 / 证据充分度 / 解析完整度。单个数字比一堆统计更能让人理解现状。

**2. 故事模式**（新人 5 分钟入门）

自动从真实链路里挑一条最有代表性的（跨层最多、最好经过低代码），切成 6~8 步：

```
第 1 步 / 共 8 步
退款审批流 是低代码平台配出来的，逻辑不在源码里，所以读代码是找不到的。
lowcode/refund.page.json
[上一步] [下一步] [跳过，直接看全图]
```

导览是**自动生成**的，不是手写——所以代码改了它永远不会过期。一致性比精致更重要。

**3. 泳道图**

按 `界面 → 前端请求 → 接口 → 业务逻辑 → 数据访问 → 数据表 → 低代码` 分列。
人脑靠"分组间距"理解层级，不靠连线。单列过长时自动折成子列，不会无限拉高。

**4. 流动动画**

点 `▶ 流动`，一个光点从入口沿主干跑到表上，每步高亮对应的边。
人眼对运动的敏感度比静态高一个数量级——3 秒动画比静态图看十遍更有效。

**5. 完整链路**

点任意节点，右侧除了"谁触发它 / 它往下做什么"，还会给出**从入口到表的完整路径**（默认 7 步左右）。这是新人最需要的东西：不是眼前这三个盒子，而是这条路从哪儿来、到哪儿去。

**6. 键盘优先**

| 键 | 作用 |
|----|------|
| `j` / `k` | 上下移动列表 |
| `Enter` | 进入选中项 |
| `/` | 聚焦搜索 |
| `Esc` | 退出当前焦点 |
| `g` | 回到全景 |
| `f` | 播放流动动画 |

**7. 可分享的视角**

所有状态编码进 URL（`?n=<节点>&d=<深度>&t=<页签>`）。点"复制链接"就能把当前视角发给同事——这是协作的硬需求，之前只能截图。

### 名字消歧

真实仓库里 24 个模块中都有 `Page0.vue`。同名节点会自动带最短的能区分的路径前缀
（`mod00/Page0.vue` vs `mod01/Page0.vue`）；路由和低码资产本身名字唯一，不会被加前缀。

```
<repo>/.codeatlas/
├── index.html          单文件交互图，双击即可打开，不联网（跑过 change 后带变更标记）
├── graph.json          完整图数据（节点 / 边 / 证据 / 未解析）
├── ontology.jsonld     本体，程序友好
├── ontology.ttl        本体，Protégé / rdflib 可直接加载
├── flows.md            每个接口一条 Mermaid 时序图 + 步骤表，可贴 PR
├── change-report.md    变更影响报告（跑过 change 后生成）
├── change.json         变更数据（HTML 视图用）
├── snapshots/          快照，供之后 diff
└── meta.json           构建统计
```

`index.html` 有四个视图，对应新人理解的顺序：

1. **入口** — 所有页面 / 接口 / 低码资产，按连接数排序
2. **模块** — 目录级依赖
3. **数据** — 所有表，以及谁在读谁在写
4. **未解析** — 拒绝推断的位置，**这份清单最值得看**

点任意节点，右侧显示：谁触发它、它往下做什么（带 file:line）、
**从入口到表的完整链路**，以及它身上还有哪些拒绝推断。

---

## 规模

在 577 个文件 / 2019 个节点 / 3457 条边的生成仓上实测：

| 指标 | 结果 |
|------|------|
| 全量构建 | 9.4 秒 |
| HTML 体积 | 1.8 MB（图数据内联，离线可用） |
| 单视图渲染节点 | ≤ 220（超出部分明确标注"省略 N 个"） |
| 布局高度 | 652px（横向滚动，不纵向拉长） |

三个手段让它在真实规模上还能看：

1. **语义缩放** — 按规模自动选层级：>600 节点只画模块，>120 画到类，更小才画方法
2. **主干优先** — `bestNext` 优先选"能走到表"的边，而不是渲染树或 import
3. **预算裁剪** — 入口和表永远保留（理解全局的锚点），其余按连接度裁剪

**诚实的限制**：5000 节点以上，1.8MB 的内联 HTML 首次打开会有 2~3 秒白屏。
我没有做流式加载或分片，因为那会引入服务器依赖，破坏"双击就开"这个前提。
如果这个规模对你是常态，应该改成"模块级静态 HTML + 需要时再生成子图"。

---

## 未解析清单怎么用

这不是"工具缺陷列表"，而是"认知盲区列表"。按原因分类处理：

| 原因 | 含义 | 处理方式 |
|------|------|---------|
| `后端没有匹配的路由` | 低码配置引用了不存在的接口 | **真实隐患**，报给负责人 |
| `路径命中但方法不符` | 前端 POST 后端只收 GET | 很可能是线上 405 的来源 |
| `命中 N 个候选路由，拒绝猜测` | 同名重载或路径冲突 | 人工确认后补描述文件或改代码 |
| `相对导入指向的文件不在扫描范围内` | 多仓 / 私有包 | 把另一个仓也加进来分析 |

---

## 本体（Ontology）

本体的三层含义在这里是明确的：

- **TBox（概念层）**：固定的上层骨架——业务域 / 入口 / 处理器 / 服务 / 数据访问 / 数据实体，
  以及它们之间允许的关系（触发 / 处理 / 调用 / 依赖 / 读 / 写 / 绑定）。
- **ABox（实例层）**：从实际代码里抽出来的实体与断言，每条断言都带置信度和证据。
- **glossary（词汇层）**：这个项目里真实出现的业务名词，按概念分类。

关键设计：`realized` 字段说明"这个概念在当前项目里真的出现了吗"，
`coverage.kinds_unmapped` 说明"哪些结构还没有语义解释"。
**本体不会假装完整**——它明确告诉你还差什么。

---

## 验证

```sh
cd tests
python test_e2e.py      # MCP 协议 + 10 个工具 + 产物完整性
python test_backend.py  # 接口/实现穿透、XML mapper、多路径映射
python test_change.py   # 变更影响分析（含"绕过中间层"检出）
python test_bypass.py   # 跨层绕过的深度判定（含隔三层的情况）
python make_bigrepo.py  # 生成 2000 节点的测试仓
python test_scale.py    # 大规模下的可用性（构建耗时、渲染裁剪、结论可读性）
```

五套都是端到端：构建 fixture → 调用真实 CLI/MCP → 断言输出。

两个特别值得说的：

- `test_bypass.py` 用内存图构造 7 种场景，包括"隔四层的绕过"和"断链不算绕过"，
  专门防止"只看两跳"这个 bug 复发。
- `test_scale.py` 会真的生成 2000 节点仓库并构建，验证 HTML 在真实规模下
  仍然裁剪到可读范围、结论仍然是人话。

### CI

`.github/workflows/tests.yml` 在 **Python 3.9 / 3.11 / 3.13 × Ubuntu / Windows**
六种组合上跑全部五套。

矩阵里保留 3.9 是因为 README 声称支持——**声称支持就要真的测**。
CI 也刻意不安装任何第三方依赖：这个工具卖点之一就是零依赖，
如果哪天 CI 因为缺包失败，说明有人引入了依赖，应该被发现。

---

## 目录结构

```
dsh-codeatlas/
├── py/codeatlas/          分析引擎（零第三方依赖）
│   ├── model.py           图模型：节点、边、证据、置信度
│   ├── scanner.py         文件扫描与忽略规则
│   ├── java.py            Java/Spring 解析（含接口穿透、MyBatis XML）
│   ├── frontend.py        Vue/TS 解析（含别名导入、函数级关联）
│   ├── lowcode.py         低代码适配（声明式描述文件）
│   ├── resolver.py        跨层匹配：前端请求 ↔ 后端路由
│   ├── trace.py           链路追踪、Mermaid 导出
│   ├── change.py          变更影响分析、绕过中间层检出
│   ├── ontology.py        本体生成（JSON-LD / Turtle）
│   ├── scale.py           大规模可读性：语义缩放、聚合、结论生成
│   ├── tour.py            故事模式：自动生成 6~8 步导览
│   ├── view.py            自包含 HTML 视图
│   ├── mcp.py             MCP 服务器（stdio，零依赖）
│   └── pipeline.py        编排：扫描 → 解析 → 匹配 → 落盘
├── lib/                   DSH 插件（宿主侧工具 + 浏览器侧组件）
├── skills/codeatlas/      Skill：约束 agent 的做事方法
└── tests/                 5 套端到端回归 + 2 个 fixture + 大规模生成器
```

<!-- 目录结构由人工维护。增删模块时请同步更新，否则 README 会骗人。 -->

---

## 已知限制

- **路径变量**：`/api/order/{id}` 与 `/api/order/1` 会被归一到同一模板，但
  `/api/order/${a}/${b}` 这种嵌套变量在极端情况下可能过度归一。
- **同名方法重载**：按参数个数区分（`#name/1`），同名同参的极端情况会合并——
  但会被明确报告为未解析项，不会静默丢弃。
- **低代码执行顺序**：只按配置文件里的节点顺序，不反映引擎真实调度顺序。
  真实顺序需要运行时 trace。
- **跨仓**：单次只分析一个仓库根。多仓需要分别构建，目前不做跨仓 join。
- **动画只沿主干**：流动动画走的是"能到达表"的那条路，不是真实执行顺序。
  有分支/循环的地方，静态图无法还原，需要运行时 trace。
- **不做的事**：自由拖拽的力导向图、3D 渲染、实时协同编辑。
  这些增加认知负担或成本，不增加信息。
