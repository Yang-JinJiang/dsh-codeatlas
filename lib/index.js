/**
 * dsh-codeatlas 宿主侧。
 *
 * 设计约束：
 * 1. 分析引擎是 Python（零依赖），所以这里只做进程桥，不重写一遍解析器。
 * 2. 所有注册都走 ctx.tools.register，卸载插件即自动撤销，不留幽灵监听。
 * 3. 工具描述写成"agent 改代码前真正会问的问题"，而不是 API 文档。
 */

import { spawn } from 'node:child_process'
import { existsSync } from 'node:fs'
import { join, resolve, isAbsolute } from 'node:path'
import { fileURLToPath } from 'node:url'

export const name = 'codeatlas'
export const inject = ['tools']

export interface Config {
  repoRoot?: string
  pythonPath?: string
  cacheDir?: string
}

/** 插件根目录，用来定位 py/ 下的引擎。 */
const PLUGIN_ROOT = resolve(fileURLToPath(new URL('.', import.meta.url)), '..')
const PY_ENTRY = join(PLUGIN_ROOT, 'py')

let log: (msg: string) => void = () => {}

function pyCandidates(configured?: string): string[] {
  if (configured) return [configured]
  return process.platform === 'win32'
    ? ['python', 'py', 'python3']
    : ['python3', 'python']
}

/**
 * 起一个短命进程跑引擎，收集 stdout。
 *
 * 刻意不常驻：图谱是静态产物，常驻进程只会带来状态不一致。
 * 缓存由 Python 侧的 .codeatlas/graph.json 负责，进程重启不影响结果。
 */
function runEngine(args: string[], pythonPath?: string): Promise<string> {
  const candidates = pyCandidates(pythonPath)

  const attempt = (i: number): Promise<string> =>
    new Promise((done, fail) => {
      if (i >= candidates.length) {
        fail(new Error(
          `找不到可用的 Python（已尝试 ${candidates.join(', ')}）。` +
          '请在插件配置里把 pythonPath 设为解释器绝对路径。',
        ))
        return
      }
      const child = spawn(candidates[i], ['-m', 'codeatlas', ...args], {
        cwd: PY_ENTRY,
        env: { ...process.env, PYTHONPATH: PY_ENTRY, PYTHONIOENCODING: 'utf-8' },
        windowsHide: true,
      })
      let out = ''
      let err = ''
      child.stdout.on('data', (c) => { out += String(c) })
      child.stderr.on('data', (c) => { err += String(c) })
      // 解释器不存在时是 'error' 事件，不是非零退出码
      child.on('error', () => { attempt(i + 1).then(done, fail) })
      child.on('close', (code) => {
        if (code === 0) done(out)
        else fail(new Error(`引擎退出码 ${code}\n${err || out}`.trim().slice(0, 4000)))
      })
    })

  return attempt(0)
}

function resolveRepo(given: string | undefined, config: Config): string {
  const raw = given || config.repoRoot || process.cwd()
  return isAbsolute(raw) ? raw : resolve(process.cwd(), raw)
}

const PATH_DESC = '仓库根目录绝对路径。省略则用插件配置的 repoRoot，再省略则用当前工作目录。'

/**
 * 工具定义表。集中声明便于核对，也避免八个工具各写一遍样板。
 *
 * parameters 用 DSH 的逐属性写法（每个属性用 required: true 标记必填），
 * 不用 JSON Schema 的 required 数组。
 */
const TOOLS = [
  {
    name: 'codeatlas_overview',
    description:
      '查看代码仓的跨层结构：有多少前端页面、后端接口、低代码资产、数据表，' +
      '以及前端请求到后端接口的匹配率。接手新项目或动手改代码前先调用这个建立全局认知。',
    parameters: {
      path: { type: 'string', description: PATH_DESC },
    },
    args: (a: Record<string, unknown>) => ['build', a.path as string, '--json'],
  },
  {
    name: 'codeatlas_trace',
    description:
      '追踪一条完整跨层链路：谁触发了它（页面 / 接口 / 低码流程），往下依次调用了什么，' +
      '最后落到哪张表。每一步都带 file:line 证据与置信度。修改任何逻辑前先看这个，避免改错层。',
    parameters: {
      target: { type: 'string', required: true, description: '接口路径、类名、方法名或低码资产名，支持模糊匹配' },
      withMermaid: { type: 'boolean', description: '是否附带 Mermaid 时序图' },
      path: { type: 'string', description: PATH_DESC },
    },
    args: (a: Record<string, unknown>) => {
      const out = ['trace', a.path as string, '--target', String(a.target)]
      if (a.withMermaid) out.push('--mermaid')
      return out
    },
  },
  {
    name: 'codeatlas_impact',
    description:
      '评估改动的影响面：这个节点被哪些入口和上游依赖。改公共方法、公共表、或准备重构之前必须调用。' +
      '特别注意：低代码流程经常出现在影响面里，但在源码里搜不到任何引用。',
    parameters: {
      target: { type: 'string', required: true, description: '节点名或节点 id' },
      depth: { type: 'number', description: '向上追溯深度，默认 6' },
      path: { type: 'string', description: PATH_DESC },
    },
    args: (a: Record<string, unknown>) => {
      const out = ['impact', a.path as string, '--target', String(a.target)]
      if (typeof a.depth === 'number') out.push('--depth', String(a.depth))
      return out
    },
  },
  {
    name: 'codeatlas_unresolved',
    description:
      '列出工具拒绝推断的位置：有线索但证据不足，所以不画边。这份清单既是人工补映射的待办，' +
      '也是判断"哪里还没被真正理解"的可靠指标。',
    parameters: {
      path: { type: 'string', description: PATH_DESC },
    },
    args: (a: Record<string, unknown>) => ['unresolved', a.path as string],
  },
  {
    name: 'codeatlas_ontology',
    description:
      '获取项目的本体：业务域、概念定义、实际出现的业务名词、实体间的关系断言。' +
      '用于统一术语，或回答"这个业务名词对应哪段代码"。',
    parameters: {
      format: { type: 'string', description: 'summary 给人和模型看，jsonld 给程序，turtle 给推理机' },
      path: { type: 'string', description: PATH_DESC },
    },
    args: (a: Record<string, unknown>) => [
      'ontology', a.path as string, '--format', String(a.format || 'summary'),
    ],
  },
  {
    name: 'codeatlas_mermaid',
    description:
      '生成可以直接贴进 PR 描述或设计文档的 Mermaid 图。' +
      '改完代码需要交一份"这段逻辑怎么走"的说明时用这个，不要手画。',
    parameters: {
      target: { type: 'string', description: '留空则输出整体结构缩略图' },
      kind: { type: 'string', description: 'sequence（单链路时序）或 flowchart（整体结构）' },
      path: { type: 'string', description: PATH_DESC },
    },
    args: (a: Record<string, unknown>) => {
      const out = ['mermaid', a.path as string]
      if (a.target) out.push('--target', String(a.target))
      out.push('--kind', String(a.kind || 'sequence'))
      return out
    },
  },
  {
    name: 'codeatlas_open',
    description: '生成并打开交互式 HTML 链路图。给人看的时候用，会直接拉起浏览器。',
    parameters: {
      path: { type: 'string', description: PATH_DESC },
    },
    args: (a: Record<string, unknown>) => ['open', a.path as string],
  },
  {
    name: 'codeatlas_rebuild',
    description: '代码改动后重建图谱。引擎会自己判断缓存是否过期，但显式重建更保险。',
    parameters: {
      path: { type: 'string', description: PATH_DESC },
    },
    args: (a: Record<string, unknown>) => ['build', a.path as string, '--json'],
  },
  {
    name: 'codeatlas_join',
    description:
      '把多个仓的图合并成跨仓链路图。先对各仓 build，再传输出目录。' +
      '只在两边都明确声明同一路径时才连边，其余不猜。',
    parameters: {
      outs: { type: 'string', description: '各仓输出目录，用英文逗号分隔' },
      out: { type: 'string', required: true, description: '合并结果目录' },
      path: { type: 'string', description: '未使用，保持参数一致' },
    },
    args: (a: Record<string, unknown>) => {
      const outs = String(a.outs || '').split(',').map((x) => x.trim()).filter(Boolean)
      return ['join', ...outs, '-o', String(a.out)]
    },
  },
  {
    name: 'codeatlas_onboard',
    description:
      '接手陌生仓库时第一个调用。返回入职导读：先看哪条链路、入口有哪些、谁在写表、哪里还没解析。' +
      '不要先通读源码。',
    parameters: {
      path: { type: 'string', description: PATH_DESC },
    },
    args: (a: Record<string, unknown>) => ['onboard', a.path as string],
  },
  {
    name: 'codeatlas_doctor',
    description:
      '架构体检。指出控制器直接调用 Mapper，以及没有页面或低代码调用的接口。改公共入口前调用。',
    parameters: {
      path: { type: 'string', description: PATH_DESC },
    },
    args: (a: Record<string, unknown>) => ['doctor', a.path as string],
  },
  {
    name: 'codeatlas_snapshot',
    description:
      '保存当前图谱快照。改代码之前调用一次（label 用 before），改完后再用 codeatlas_change 对比。' +
      '这一步让"这次改动到底影响了什么"变成可验证的事实，而不是凭印象。',
    parameters: {
      label: { type: 'string', description: '快照标签，建议 before 或需求名' },
      path: { type: 'string', description: PATH_DESC },
    },
    args: (a: Record<string, unknown>) => ['snapshot', a.path as string, '--label', String(a.label || 'before')],
  },
  {
    name: 'codeatlas_change',
    description:
      '对比改动前后的图谱，输出变更影响报告。会给出：新增/删除/字段变化的节点、' +
      '新增或消失的跨层调用、每条链路的形态前后对比、以及分级风险告警。' +
      '能识别 git diff 看不出来的问题：绕过中间层、表从只读变可写、低码流程新增绑定。',
    parameters: {
      baseRef: { type: 'string', description: 'git 引用，如 origin/main、HEAD~1' },
      baseSnapshot: { type: 'string', description: '快照标签，如 before' },
      uncommitted: { type: 'boolean', description: '只对比未提交改动（推断能力有限）' },
      format: { type: 'string', description: 'markdown 或 json' },
      path: { type: 'string', description: PATH_DESC },
    },
    args: (a: Record<string, unknown>) => {
      const out = ['change', a.path as string]
      if (a.baseRef) out.push('--base-ref', String(a.baseRef))
      if (a.baseSnapshot) out.push('--base-snapshot', String(a.baseSnapshot))
      if (a.uncommitted) out.push('--uncommitted')
      if (String(a.format || '') === 'json') out.push('--json')
      return out
    },
  },
] as const

export function apply(ctx: any, config: Config = {}) {
  log = (msg: string) => {
    try {
      ctx.logger?.info?.(msg)
    } catch {
      // 宿主没提供 logger 时静默，不能因为日志把工具注册搞挂
    }
  }

  for (const spec of TOOLS) {
    const runArgs = spec.args
    ctx.tools.register({
      name: spec.name,
      description: spec.description,
      parameters: spec.parameters,
      output: {
        schema: { type: 'string' },
        render: (_args: unknown, value: string) => [{ type: 'text', text: value }],
      },
      async execute(args: Record<string, unknown>) {
        const repo = resolveRepo(args.path as string | undefined, config)
        if (!existsSync(repo)) return `路径不存在：${repo}`
        try {
          const out = await runEngine(runArgs({ ...args, path: repo }), config.pythonPath)
          return out.trim() || '（引擎没有输出）'
        } catch (e) {
          const msg = e instanceof Error ? e.message : String(e)
          log(`[codeatlas] ${spec.name} 失败：${msg}`)
          return `执行失败：${msg}`
        }
      },
    })
  }

  log(`[codeatlas] 已注册 ${TOOLS.length} 个工具`)

  // 浏览器侧要读引擎产出的单文件 HTML。不同 rc 版本的 remote 注册面不一致，
  // 所以整段包在 try/catch 里：失败时浏览器侧退化成提示，
  // 而不是让整个插件加载失败。
  try {
    if (typeof ctx.remote?.register === 'function') {
      ctx.remote.register('codeatlas.readGraphHtml', {
        async handler(payload: { path?: string }) {
          const repo = resolveRepo(payload?.path, config)
          const htmlPath = join(repo, config.cacheDir || '.codeatlas', 'index.html')
          if (!existsSync(htmlPath)) return ''
          const { readFile } = await import('node:fs/promises')
          return readFile(htmlPath, 'utf8')
        },
      })
      log('[codeatlas] 已注册浏览器读取通道')
    }
  } catch (e) {
    log(`[codeatlas] 浏览器读取通道不可用（不影响工具）：${e instanceof Error ? e.message : e}`)
  }
}
