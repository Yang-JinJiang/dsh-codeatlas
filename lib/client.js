/**
 * dsh-codeatlas 浏览器侧。
 *
 * 加载器把 lib/client.js 当经典脚本取下来执行，只注册工厂；
 * 真正的模块体（含副作用）在 materialize 时才跑。
 * 所以这里不能出现 import/JSX，模块体必须整体包在 factory 里。
 *
 * 组件职责很窄：拿引擎产出的单文件 HTML，塞进 iframe 展示。
 * 不在这里重画一遍图——引擎那边已经画好了，两套渲染只会产生不一致的视觉。
 *
 * 注意：这段在真实 DSH 里未经本机验证（开发机上没有安装 dsh）。
 * 所有依赖宿主的能力都做了守卫，取不到时退化成提示文案，而不是抛错。
 */
window.__ModuleLoader__.load({
  id: 'dsh-codeatlas',

  factory(require) {
    const inject = ['slots']

    const STYLE_FRAME = {
      width: '100%',
      height: '100%',
      minHeight: '420px',
      border: '1px solid #2a2f3a',
      borderRadius: '6px',
      background: '#0f1117',
    }

    const STYLE_NOTE = {
      padding: '16px',
      color: '#8b93a7',
      fontSize: '12px',
      lineHeight: '1.7',
      border: '1px solid #2a2f3a',
      borderRadius: '6px',
      background: '#0f1117',
    }

    function createView(ctx) {
      // React 由宿主提供，通过模块表取。取不到就不注册 UI，避免整个插件加载失败。
      let React
      try {
        React = require('react')
      } catch {
        return null
      }
      const { useEffect, useState } = React
      const h = React.createElement

      function AtlasView(props) {
        const repoRoot = (props && (props.repoRoot || (props.host && props.host.repoRoot))) || ''
        const [html, setHtml] = useState('')
        const [state, setState] = useState(repoRoot ? 'loading' : 'idle')

        useEffect(() => {
          if (!repoRoot || !ctx.remote || typeof ctx.remote.call !== 'function') {
            setState(repoRoot ? 'unavailable' : 'idle')
            return undefined
          }
          let alive = true
          setState('loading')
          ctx.remote
            .call('codeatlas.readGraphHtml', { path: repoRoot })
            .then((result) => {
              if (!alive) return
              if (typeof result === 'string' && result) {
                setHtml(result)
                setState('ready')
              } else {
                setState('empty')
              }
            })
            .catch(() => {
              if (alive) setState('unavailable')
            })
          return () => {
            alive = false
          }
        }, [repoRoot])

        if (state === 'ready') {
          return h('iframe', {
            srcDoc: html,
            style: STYLE_FRAME,
            sandbox: 'allow-scripts',
            title: 'codeatlas',
          })
        }

        const messages = {
          idle: '还没有指定仓库。先让 agent 用 codeatlas_overview 指定一个路径。',
          loading: '正在载入链路图…',
          empty: '这个仓库还没有生成图谱。让 agent 调用 codeatlas_overview 即可生成。',
          unavailable: '无法读取图谱文件。可以改用 codeatlas_open 直接在浏览器里打开。',
        }
        return h('div', { style: STYLE_NOTE }, messages[state] || messages.idle)
      }

      return AtlasView
    }

    function apply(ctx) {
      const View = createView(ctx)
      if (!View) return

      // 右侧边栏加一个 tab 体。key 即 tab 类型 id，
      // 先等着槽位被声明再注册，避免注册到还没建立的槽上。
      ctx.slots.inject('sidebar.right.pane.tab', () => {
        ctx.slots.register(
          { name: 'sidebar.right.pane.tab', key: 'codeatlas', order: 40 },
          View,
        )
      })
    }

    return { name: 'codeatlas-client', inject, apply }
  },
})
