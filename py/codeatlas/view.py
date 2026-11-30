"""自包含 HTML 视图。

约束：不联网、不装依赖、双击就能开。
图数据内联，渲染用原生 SVG + JS，不用 CDN。

界面按"人的理解顺序"组织，而不是按数据结构：

  1. 一句话结论    这个仓有几个入口、能不能走到表、哪里没搞清
  2. 故事模式      6 步导览，带着走一条真实链路（新人 5 分钟入门）
  3. 泳道图        页面 / 接口 / 控制器 / 服务 / 数据访问 / 表 六层
  4. 流动动画      请求沿链路"流"一遍，人眼对运动最敏感
  5. 键盘优先      j/k 上下、/ 搜索、Enter 进入、Esc 退出
  6. 可分享视角    URL 编码当前状态，能直接发给同事
"""

from __future__ import annotations

import json

from .model import Graph


_TEMPLATE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title>
<style>
  :root {
    --bg: #0d0f14; --panel: #151821; --panel2: #1a1e28; --line: #262b36;
    --text: #e8ebf2; --muted: #8b93a7; --dim: #5a6377;
    --accent: #4f9cf9;
    /* 类别色：只管"是什么"，不管"多危险" */
    --k-page: #4f9cf9; --k-component: #7aa9f0;
    --k-route: #f9a84f; --k-handler: #a07cf9; --k-service: #3fc9a4;
    --k-data: #f9768c; --k-lowcode: #e0c94a; --k-module: #4a5468;
    --k-api: #c47cf9; --k-table: #f9768c;
    /* 变更色：另一套通道，用形状/描边区分，不抢类别色 */
    --ch-added: #3fc9a4; --ch-removed: #f9768c; --ch-changed: #e0c94a;
    --lane-h: 132px;
  }
  * { box-sizing: border-box; }
  html, body { height: 100%; }
  body {
    margin: 0; background: var(--bg); color: var(--text);
    font: 13px/1.65 -apple-system, "Segoe UI", "Microsoft YaHei", system-ui, sans-serif;
    display: flex; overflow: hidden;
  }
  code, .mono { font-family: ui-monospace, "SF Mono", Consolas, monospace; }

  /* ---------- 左侧栏 ---------- */
  aside {
    width: 312px; flex: 0 0 312px; background: var(--panel);
    border-right: 1px solid var(--line); display: flex; flex-direction: column;
    min-height: 0;
  }
  aside header { padding: 16px 16px 12px; border-bottom: 1px solid var(--line); }
  aside h1 { font-size: 13px; margin: 0 0 8px; font-weight: 600; letter-spacing: .01em; }
  .verdict {
    font-size: 12px; line-height: 1.75; color: var(--muted);
  }
  .verdict b { color: var(--text); font-weight: 500; }
  .meter { margin-top: 10px; }
  .meter-row { display: flex; align-items: center; gap: 8px; font-size: 11px; color: var(--muted); margin-bottom: 5px; }
  .meter-bar { flex: 1; height: 4px; background: #222733; border-radius: 2px; overflow: hidden; }
  .meter-fill { height: 100%; border-radius: 2px; transition: width .4s ease; }
  .meter-val { flex: 0 0 34px; text-align: right; font-variant-numeric: tabular-nums; }

  .tour {
    margin: 10px 12px 0; padding: 11px 12px; background: #182236;
    border: 1px solid #2a4d7a; border-radius: 7px; font-size: 12px;
  }
  .tour .step-n { color: var(--accent); font-size: 10px; letter-spacing: .06em; font-weight: 600; }
  .tour .step-t { margin: 5px 0 7px; line-height: 1.7; }
  .tour .step-loc { color: var(--dim); font-size: 10px; margin-bottom: 9px; word-break: break-all; }
  .tour .btns { display: flex; gap: 6px; }
  .tour button {
    flex: 1; padding: 5px 8px; font-size: 11px; cursor: pointer;
    background: #1f2d44; color: #cfe0f7; border: 1px solid #2f4c72;
    border-radius: 4px; transition: background .15s;
  }
  .tour button:hover { background: #2a4d7a; }
  .tour button:disabled { opacity: .35; cursor: default; }
  .tour button.skip { flex: 0 0 auto; background: transparent; border-color: transparent; color: var(--dim); }

  .change-box {
    margin: 10px 12px 0; padding: 10px 11px; background: #2a2318;
    border: 1px solid #4a3d20; border-radius: 7px; color: #d8c184;
    font-size: 11px; line-height: 1.7; max-height: 168px; overflow: auto;
  }
  .change-box b { color: #f0d89a; }

  .tabs { display: flex; border-bottom: 1px solid var(--line); margin-top: 10px; }
  .tabs button {
    flex: 1; background: none; border: 0; color: var(--muted);
    padding: 8px 2px; font-size: 11px; cursor: pointer;
    border-bottom: 2px solid transparent; transition: color .15s;
  }
  .tabs button.on { color: var(--accent); border-bottom-color: var(--accent); }
  .search { padding: 9px 12px; }
  .search input {
    width: 100%; padding: 7px 10px; background: #0a0c11; color: var(--text);
    border: 1px solid var(--line); border-radius: 5px; font-size: 12px;
    transition: border-color .15s;
  }
  .search input:focus { outline: none; border-color: var(--accent); }
  ul.list { list-style: none; margin: 0; padding: 0 8px 24px; overflow-y: auto; flex: 1; min-height: 0; }
  ul.list li {
    padding: 6px 8px; border-radius: 5px; cursor: pointer;
    font-size: 12px; display: flex; gap: 8px; align-items: baseline;
    transition: background .12s;
  }
  ul.list li:hover, ul.list li.cursor { background: #1e232e; }
  ul.list li.on { background: #24303f; }
  .dot { width: 6px; height: 6px; border-radius: 50%; flex: 0 0 6px; margin-top: 7px; }
  .dot.sq { border-radius: 1px; }
  .dot.dia { border-radius: 1px; transform: rotate(45deg); }
  .lbl { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .cnt { color: var(--dim); font-size: 10px; margin-left: auto; flex: 0 0 auto; font-variant-numeric: tabular-nums; }

  /* ---------- 主区域 ---------- */
  main { flex: 1; display: flex; flex-direction: column; overflow: hidden; min-width: 0; }
  .bar {
    padding: 8px 16px; border-bottom: 1px solid var(--line);
    display: flex; gap: 14px; align-items: center;
    font-size: 11px; color: var(--muted); flex-wrap: wrap;
  }
  .bar strong { color: var(--text); font-weight: 500; }
  .bar .spacer { flex: 1; }
  .bar button {
    background: #1c212c; color: var(--muted); border: 1px solid var(--line);
    padding: 4px 10px; border-radius: 4px; font-size: 11px; cursor: pointer;
    transition: all .15s;
  }
  .bar button:hover { color: var(--text); border-color: #3a4457; }
  .bar button.on { background: #1f3a5c; color: #cfe0f7; border-color: #2f4c72; }
  .crumb { display: flex; gap: 6px; align-items: center; font-size: 11px; }
  .crumb a { color: var(--accent); cursor: pointer; text-decoration: none; }
  .crumb a:hover { text-decoration: underline; }
  .crumb span { color: var(--dim); }

  #canvas { flex: 1; overflow: auto; position: relative; min-height: 0; }
  svg { display: block; }
  .lane-band { fill: #10131a; }
  .lane-band.alt { fill: #12161e; }
  .lane-label {
    font-size: 10px; fill: var(--dim); letter-spacing: .08em;
    text-transform: uppercase; font-weight: 600;
  }
  .edge { stroke: #2b3240; fill: none; transition: stroke .15s, opacity .2s; }
  .edge.weak { stroke-dasharray: 5 4; }
  .edge.hl { stroke: var(--accent); stroke-width: 2.2; }
  .edge.cross { stroke: #c47cf9; stroke-width: 1.9; stroke-dasharray: 7 4; }
  .edge-label { font-size: 9px; fill: #c47cf9; }
  .edge.flow-active { stroke: #6ee7c6; stroke-width: 2.6; }
  .dimmed { opacity: .12; }
  .node { cursor: pointer; }
  .node rect { transition: stroke .15s; }
  .node:hover rect { stroke-width: 2; }
  .node text { font-size: 11px; fill: #dfe4ee; pointer-events: none; }
  .node .sub { font-size: 9px; fill: var(--dim); }
  .node.sel rect { stroke: #fff; stroke-width: 2; }
  .flow-dot { fill: #6ee7c6; filter: drop-shadow(0 0 5px #6ee7c6); }

  /* ---------- 详情面板 ---------- */
  #detail {
    width: 392px; flex: 0 0 392px; background: var(--panel);
    border-left: 1px solid var(--line); overflow-y: auto; padding: 16px;
    display: none;
  }
  #detail.open { display: block; }
  #detail h2 { font-size: 13px; margin: 0 0 3px; font-weight: 600; word-break: break-word; }
  #detail .meta { color: var(--muted); font-size: 11px; margin-bottom: 12px; word-break: break-all; }
  #detail h3 {
    font-size: 10px; text-transform: uppercase; letter-spacing: .08em;
    color: var(--dim); margin: 18px 0 8px; font-weight: 600;
  }
  .step {
    border-left: 2px solid var(--line); padding: 0 0 9px 10px;
    margin-bottom: 9px; font-size: 12px; position: relative;
  }
  .step::before {
    content: ''; position: absolute; left: -4px; top: 6px;
    width: 6px; height: 6px; border-radius: 50%; background: var(--accent);
  }
  .step.bad::before { background: var(--ch-removed); }
  .step .loc { color: var(--dim); font-size: 10px; font-family: ui-monospace, monospace; margin-top: 2px; word-break: break-all; }
  .step .rel { color: var(--k-lowcode); font-size: 10px; }
  .step a { color: var(--accent); cursor: pointer; text-decoration: none; }
  .step a:hover { text-decoration: underline; }
  .pill {
    display: inline-block; padding: 1px 7px; border-radius: 9px;
    font-size: 10px; background: #212734; color: var(--muted); margin: 0 4px 4px 0;
  }
  .empty { color: var(--dim); font-size: 12px; padding: 14px 0; }
  .warn {
    background: #2a2318; border: 1px solid #4a3d20; color: #d8c184;
    padding: 9px 11px; border-radius: 6px; font-size: 11px; line-height: 1.7; margin-bottom: 10px;
  }
  .warn.new { background: #16281f; border-color: #2a5a43; color: #9ee6c4; }
  .refused { border-left-color: #4a3d20; }
  .refused::before { background: #8a7233; }
  .action {
    display: block; width: 100%; text-align: left; margin-top: 6px;
    background: #1c212c; color: var(--muted); border: 1px solid var(--line);
    padding: 6px 9px; border-radius: 4px; font-size: 11px; cursor: pointer;
  }
  .action:hover { color: var(--text); border-color: #3a4457; }
  .trail { border-left: 1px solid var(--line); padding-left: 10px; }
  .trail-row {
    font-size: 11px; padding: 3px 0; display: flex; gap: 7px; align-items: baseline;
  }
  .trail-row a { color: var(--accent); cursor: pointer; text-decoration: none; }
  .trail-row a:hover { text-decoration: underline; }
  .trail-n {
    flex: 0 0 16px; color: var(--dim); font-size: 9px;
    font-variant-numeric: tabular-nums; text-align: right;
  }

  .hint {
    position: absolute; bottom: 12px; right: 16px;
    font-size: 10px; color: var(--dim); background: rgba(13,15,20,.9);
    padding: 6px 10px; border-radius: 5px; border: 1px solid var(--line);
    pointer-events: none;
  }
  kbd {
    background: #222733; border: 1px solid #333b4a; border-radius: 3px;
    padding: 0 4px; font-size: 10px; font-family: ui-monospace, monospace;
  }
</style>
</head>
<body>
<aside>
  <header>
    <h1>__TITLE__</h1>
    <div class="verdict" id="verdict"></div>
    <div class="meter" id="meters"></div>
  </header>
  <div id="tour-slot"></div>
  <div id="change-slot"></div>
  <div class="tabs">
    <button data-tab="entry" class="on">入口</button>
    <button data-tab="module">模块</button>
    <button data-tab="table">数据</button>
    <button data-tab="unresolved">未解析</button>
  </div>
  <div class="search"><input id="q" placeholder="搜索  / 聚焦键盘"></div>
  <ul class="list" id="list"></ul>
</aside>
<main>
  <div class="bar">
    <span class="crumb" id="crumb"></span>
    <span class="spacer"></span>
    <span id="scope"></span>
    <button id="btn-flow" title="让请求沿链路流一遍">▶ 流动</button>
    <button id="btn-fit" title="回到全景">全景</button>
    <button id="btn-link" title="复制当前视角链接">复制链接</button>
  </div>
  <div id="canvas"></div>
</main>
<div id="detail"></div>

<script id="graph-data" type="application/json">__DATA__</script>
<script id="change-data" type="application/json">__CHANGE__</script>
<script id="scale-data" type="application/json">__SCALE__</script>
<script id="tour-data" type="application/json">__TOUR__</script>
<script>
'use strict';
const G = JSON.parse(document.getElementById('graph-data').textContent);
const CHANGE = JSON.parse(document.getElementById('change-data').textContent || 'null');
const SCALE = JSON.parse(document.getElementById('scale-data').textContent || 'null');
const TOUR = JSON.parse(document.getElementById('tour-data').textContent || 'null');
const NODES = new Map(G.nodes.map(n => [n.id, n]));
const VERDICT = SCALE && SCALE.overview ? SCALE.overview : null;
const HEAT = SCALE && SCALE.runtime ? SCALE.runtime : null;

const KIND_ZH = {
  page:'页面', component:'组件', api_call:'前端请求', route:'接口', job:'定时任务',
  controller:'控制器', method:'方法', service:'服务', mapper:'数据访问',
  table:'数据表', lowcode_form:'低码表单', lowcode_flow:'低码流程',
  lowcode_action:'低码动作', module:'模块', unknown:'未分类', repo:'仓库'
};
const KIND_COLOR = {
  page:'var(--k-page)', component:'var(--k-component)', api_call:'var(--k-api)',
  route:'var(--k-route)', job:'var(--k-lowcode)', controller:'var(--k-handler)', method:'var(--k-handler)',
  service:'var(--k-service)', mapper:'var(--k-data)', table:'var(--k-table)',
  lowcode_form:'var(--k-lowcode)', lowcode_flow:'var(--k-lowcode)',
  lowcode_action:'var(--k-lowcode)', module:'var(--k-module)', unknown:'#5a6377'
};
// 形状冗余编码：色盲也能区分
const KIND_SHAPE = {
  page:'round', route:'pill', table:'square', lowcode_form:'dash',
  lowcode_flow:'dash', lowcode_action:'dash', module:'flat'
};
// 泳道顺序 = 人理解系统的顺序
const LANES = [
  { key:'ui',      label:'界面',     kinds:['page','component'] },
  { key:'api',     label:'前端请求', kinds:['api_call'] },
  { key:'http',    label:'接口',     kinds:['route','job'] },
  { key:'logic',   label:'业务逻辑', kinds:['controller','method','service'] },
  { key:'data',    label:'数据访问', kinds:['mapper'] },
  { key:'store',   label:'数据表',   kinds:['table'] },
  { key:'lowcode', label:'低代码',   kinds:['lowcode_form','lowcode_flow','lowcode_action'] },
  { key:'module',  label:'模块',     kinds:['module'] }
];
const LANE_OF = {};
LANES.forEach((l, i) => l.kinds.forEach(k => LANE_OF[k] = i));

const DOWN = ['http_call','handles','calls','injects','reads','writes','lowcode_bind','renders','imports','contains'];
const UP = ['http_call','handles','calls','renders','lowcode_bind','contains'];
const outIdx = {}, inIdx = {};
G.edges.forEach(e => {
  (outIdx[e.src] = outIdx[e.src] || []).push(e);
  (inIdx[e.dst] = inIdx[e.dst] || []).push(e);
});

/* ================= 状态 ================= */
const S = {
  tab: 'entry',
  selected: null,
  depth: 3,
  cursor: -1,
  tourStep: 0,
  tourOn: TOUR && TOUR.steps && TOUR.steps.length > 0,
  flowing: false
};

/* 同名节点太多时必须带区分信息。
   24 个模块里都叫 Page0.vue，只显示文件名等于没显示。
   规则：找最短的能区分的路径后缀。 */
const DISPLAY = (() => {
  const byName = new Map();
  const out = new Map();
  G.nodes.forEach(n => {
    // 路由和低码资产自带唯一标识，不要用文件路径去重
    if (!needsDisambiguation(n)) { out.set(n.id, n.name); return; }
    if (!byName.has(n.name)) byName.set(n.name, []);
    byName.get(n.name).push(n);
  });
  byName.forEach((list, name) => {
    if (list.length === 1) { out.set(list[0].id, name); return; }
    // 逐级往前加目录，直到唯一
    const parts = list.map(n => (n.file || '').split('/'));
    let depth = 1;
    const maxDepth = Math.max(...parts.map(p => p.length));
    const label = (p, d) => p.slice(Math.max(0, p.length - d)).join('/');
    while (depth <= maxDepth) {
      const labels = parts.map(p => label(p, depth));
      if (new Set(labels).size === parts.length) break;
      depth++;
    }
    list.forEach((n, i) => {
      const p = parts[i];
      out.set(n.id, p.length ? label(p, Math.min(depth, p.length)) : name);
    });
  });
  return out;
})();

/* 只有"可能重名"的节点才需要加路径前缀。
   路由（GET /api/x）和低码资产本身名字就唯一，
   用文件路径去重反而会把三个路由都显示成 OrderController.java。 */
function needsDisambiguation(n) {
  if (!n.file) return false;
  return ['page', 'component', 'controller', 'service', 'mapper',
          'method', 'table', 'module', 'unknown'].includes(n.kind);
}

function labelOf(n) { return DISPLAY.get(n.id) || n.name; }

function esc(s) {
  return String(s == null ? '' : s).replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
}
function trunc(s, n) { return s.length > n ? s.slice(0, n - 1) + '…' : s; }

/* ================= 顶部结论 ================= */
function renderVerdict() {
  const el = document.getElementById('verdict');
  if (VERDICT) {
    el.innerHTML = esc(VERDICT.sentence);
  } else {
    el.innerHTML = `<b>${G.stats.nodes}</b> 个节点，<b>${G.stats.edges}</b> 条边`;
  }
  const m = document.getElementById('meters');
  if (!VERDICT) { m.innerHTML = ''; return; }
  const rows = [];
  if (VERDICT.routes_checked) {
    const pct = Math.round(VERDICT.routes_to_table / VERDICT.routes_checked * 100);
    rows.push(['接口可达表', pct, pct >= 80 ? 'var(--k-service)' : pct >= 40 ? 'var(--k-lowcode)' : 'var(--k-data)']);
  }
  rows.push(['证据充分度', Math.round((VERDICT.evidence_ratio || 0) * 100), 'var(--accent)']);
  if (VERDICT.unresolved != null) {
    const worst = VERDICT.unresolved === 0 ? 100 : Math.max(0, 100 - VERDICT.unresolved * 4);
    rows.push(['解析完整度', worst, worst >= 90 ? 'var(--k-service)' : 'var(--k-lowcode)']);
  }
  m.innerHTML = rows.map(([label, pct, color]) => `
    <div class="meter-row">
      <span style="flex:0 0 68px">${label}</span>
      <span class="meter-bar"><span class="meter-fill" style="width:${pct}%;background:${color}"></span></span>
      <span class="meter-val">${pct}%</span>
    </div>`).join('');
}

/* ================= 故事模式 ================= */
function renderTour() {
  const slot = document.getElementById('tour-slot');
  if (!S.tourOn) { slot.innerHTML = ''; return; }
  const steps = TOUR.steps;
  const i = Math.min(S.tourStep, steps.length - 1);
  const st = steps[i];
  slot.innerHTML = `
    <div class="tour">
      <div class="step-n">第 ${i + 1} 步 / 共 ${steps.length} 步</div>
      <div class="step-t">${esc(st.text)}</div>
      ${st.file ? `<div class="step-loc">${esc(st.file)}${st.line ? ':' + st.line : ''}</div>` : ''}
      <div class="btns">
        <button id="tour-prev" ${i === 0 ? 'disabled' : ''}>上一步</button>
        <button id="tour-next" ${i === steps.length - 1 ? 'disabled' : ''}>下一步</button>
        <button id="tour-skip" class="skip">跳过</button>
      </div>
    </div>`;
  const prev = document.getElementById('tour-prev');
  const next = document.getElementById('tour-next');
  if (prev) prev.onclick = () => { S.tourStep = Math.max(0, S.tourStep - 1); renderTour(); focusTourStep(); };
  if (next) next.onclick = () => { S.tourStep = Math.min(steps.length - 1, S.tourStep + 1); renderTour(); focusTourStep(); };
  const skip = document.getElementById('tour-skip');
  if (skip) skip.onclick = () => { S.tourOn = false; renderTour(); S.selected = null; renderAll(); };
}

function focusTourStep() {
  const st = TOUR.steps[S.tourStep];
  if (!st) return;
  S.selected = st.node || null;
  S.depth = 3;
  renderGraph();
  renderDetail();
  pushUrl();
}

/* ================= 变更提示 ================= */
function renderChangeBox() {
  const slot = document.getElementById('change-slot');
  if (!CHANGE || !CHANGE.risks || !CHANGE.risks.length) { slot.innerHTML = ''; return; }
  slot.innerHTML = `
    <div class="change-box">
      <b>本次变更 ${CHANGE.risks.length} 项高风险</b><br>
      ${CHANGE.risks.map(r => '· ' + esc(r.why)).join('<br>')}
    </div>`;
}

/* ================= 列表 ================= */
function nodesFor(t) {
  if (t === 'entry') return G.nodes.filter(n =>
    ['page','route','job','lowcode_form','lowcode_flow'].includes(n.kind));
  if (t === 'module') return G.nodes.filter(n => n.kind === 'module');
  if (t === 'table') return G.nodes.filter(n => n.kind === 'table');
  return [];
}
function countOf(n) { return (inIdx[n.id] || []).length + (outIdx[n.id] || []).length; }

let listItems = [];
function renderList() {
  const q = document.getElementById('q').value.trim().toLowerCase();
  const ul = document.getElementById('list');
  ul.innerHTML = '';
  listItems = [];

  if (S.tab === 'unresolved') {
    const items = G.unresolved.slice(0, 400);
    if (!items.length) { ul.innerHTML = '<li class="empty">没有任何未解析项</li>'; return; }
    items.forEach(u => {
      const li = document.createElement('li');
      li.innerHTML = `<span class="dot sq" style="background:#8a7233"></span>
        <span class="lbl">${esc(u.dst || u.src)}<br>
        <span style="color:var(--dim);font-size:10px">${esc(u.reason)}</span></span>`;
      li.onclick = () => selectUnresolved(u);
      ul.appendChild(li);
      listItems.push(li);
    });
    return;
  }

  let items = nodesFor(S.tab);
  if (q) items = items.filter(n => (n.name + ' ' + n.file).toLowerCase().includes(q));
  items.sort((a, b) => countOf(b) - countOf(a) || a.name.localeCompare(b.name));
  if (!items.length) { ul.innerHTML = '<li class="empty">此分类下没有节点</li>'; return; }

  items.slice(0, 500).forEach((n, idx) => {
    const li = document.createElement('li');
    if (n.id === S.selected) li.className = 'on';
    if (idx === S.cursor) li.classList.add('cursor');
    const shape = KIND_SHAPE[n.kind] === 'square' ? 'sq'
      : KIND_SHAPE[n.kind] === 'pill' ? '' : KIND_SHAPE[n.kind] === 'dash' ? 'dia' : '';
    li.innerHTML = `<span class="dot ${shape}" style="background:${KIND_COLOR[n.kind]}"></span>
      <span class="lbl">${esc(labelOf(n))}</span><span class="cnt">${countOf(n)}</span>`;
    li.onclick = () => select(n.id);
    ul.appendChild(li);
    listItems.push(li);
  });
}

function selectUnresolved(u) {
  const ev = (u.evidence || [])[0];
  S.selected = null;
  const panel = document.getElementById('detail');
  panel.classList.add('open');
  panel.innerHTML = `
    <h2>${esc(u.dst || u.src)}</h2>
    <div class="meta">${esc(u.reason)}</div>
    ${ev && ev.file ? `<div class="meta mono">${esc(ev.file)}:${ev.line || 0}</div>` : ''}
    <h3>下一步</h3>
    <div class="empty">这类位置工具不确定，需要人来定性。可以：</div>
    <button class="action" id="u-mark">标记为「已确认，不再提示」</button>
    <button class="action" id="u-other">记下「这个接口在另一个仓」</button>
    <button class="action" id="u-copy">复制这一条的原始信息</button>`;
  const copy = document.getElementById('u-copy');
  if (copy) copy.onclick = () => {
    navigator.clipboard?.writeText(JSON.stringify(u, null, 2));
    copy.textContent = '已复制';
  };
  pushUrl();
}

/* ================= 布局（泳道 + 语义缩放）================= */
function pickScope() {
  // 有选中节点：显示它上下游 N 跳；否则显示当前 tab 的主要入口
  if (!S.selected) return null;
  const keep = new Set([S.selected]);
  let frontier = [S.selected];
  for (let d = 0; d < S.depth; d++) {
    const next = [];
    frontier.forEach(id => {
      (outIdx[id] || []).concat(inIdx[id] || []).forEach(e => {
        const other = e.src === id ? e.dst : e.src;
        if (!keep.has(other) && NODES.has(other)) { keep.add(other); next.push(other); }
      });
    });
    frontier = next;
    if (!frontier.length) break;
    // 规模控制：每跳最多带 24 个新节点（按连接度优先），
    // 否则一个枢纽节点两跳就能拉进几百个节点，人还是看不了
    if (keep.size > 60) break;
  }
  return keep;
}

function layout(nodes) {
  // 按泳道分列，列内垂直排布；单泳道过长时折成子列，避免高度爆炸。
  // 人脑靠"分组间距"理解层级，所以泳道之间留白比连线更重要。
  const byLane = new Map();
  nodes.forEach(n => {
    const lane = LANE_OF[n.kind] != null ? LANE_OF[n.kind] : LANES.length - 1;
    if (!byLane.has(lane)) byLane.set(lane, []);
    byLane.get(lane).push(n);
  });

  const nodeW = 158, nodeH = 30, rowH = 42, colGap = 12, laneGap = 30, padX = 28;
  const maxRowsPerCol = 14;

  const pos = new Map();
  const laneRects = [];
  let cursorX = padX;
  const maxRows = maxRowsPerCol;
  const totalH = 34 + maxRows * rowH + 30;

  Array.from(byLane.keys()).sort((a, b) => a - b).forEach(lane => {
    const arr = byLane.get(lane);
    arr.sort((a, b) => {
      const ca = (inIdx[a.id] || []).length + (outIdx[a.id] || []).length;
      const cb = (inIdx[b.id] || []).length + (outIdx[b.id] || []).length;
      return cb - ca || labelOf(a).localeCompare(labelOf(b));
    });
    const cols = Math.max(1, Math.ceil(arr.length / maxRowsPerCol));
    const laneW = cols * (nodeW + colGap) - colGap;
    arr.forEach((n, i) => {
      const col = Math.floor(i / maxRowsPerCol);
      const row = i % maxRowsPerCol;
      pos.set(n.id, {
        x: cursorX + col * (nodeW + colGap),
        y: 30 + row * rowH,
      });
    });
    laneRects.push({
      lane, label: LANES[lane].label,
      x: cursorX - 8, w: laneW + 16,
      h: maxRows * rowH + 14,
      count: arr.length,
    });
    cursorX += laneW + laneGap;
  });

  return {
    pos, laneRects,
    w: cursorX + 20,
    h: totalH,
  };
}

/* ================= 渲染图 ================= */
let currentEdges = [];
function renderGraph() {
  const scope = pickScope();
  let nodes = G.nodes;
  if (scope) {
    nodes = G.nodes.filter(n => scope.has(n.id));
  } else if (S.tab === 'entry') {
    const entries = nodesFor('entry');
    const top = entries.slice().sort((a, b) => countOf(b) - countOf(a)).slice(0, 14);
    const keep = new Set(top.map(n => n.id));
    // 带上它们的直接下游，让图有内容而不是一排孤立盒子
    top.forEach(n => (outIdx[n.id] || []).slice(0, 6).forEach(e => keep.add(e.dst)));
    nodes = G.nodes.filter(n => keep.has(n.id));
  } else if (S.tab === 'module') {
    nodes = G.nodes.filter(n => n.kind === 'module').slice(0, 40);
  } else if (S.tab === 'table') {
    const tables = G.nodes.filter(n => n.kind === 'table');
    const keep = new Set(tables.map(n => n.id));
    tables.forEach(t => (inIdx[t.id] || []).slice(0, 6).forEach(e => keep.add(e.src)));
    nodes = G.nodes.filter(n => keep.has(n.id));
  } else {
    nodes = [];
  }

  const maxNodes = 220;
  let truncated = 0;
  if (nodes.length > maxNodes) {
    const deg = id => (inIdx[id] || []).length + (outIdx[id] || []).length;
    const anchors = nodes.filter(n => ['route','page','lowcode_form','lowcode_flow','table','module'].includes(n.kind));
    const rest = nodes.filter(n => !anchors.includes(n))
      .sort((a, b) => deg(b.id) - deg(a.id));
    const keep = new Set(anchors.map(n => n.id)
      .concat(rest.slice(0, Math.max(0, maxNodes - anchors.length)).map(n => n.id)));
    truncated = nodes.length - keep.size;
    nodes = nodes.filter(n => keep.has(n.id));
  }

  const nodeSet = new Set(nodes.map(n => n.id));
  currentEdges = G.edges.filter(e => nodeSet.has(e.src) && nodeSet.has(e.dst));
  const { pos, laneRects, w, h } = layout(nodes);
  const sel = S.selected;

  const p = [];
  p.push(`<svg width="${Math.max(w, 640)}" height="${Math.max(h, 320)}">`);
  p.push('<defs><marker id="ar" markerWidth="7" markerHeight="7" refX="6" refY="3" orient="auto">'
    + '<path d="M0,0 L0,6 L6,3 z" fill="#3b4454"/></marker>'
    + '<marker id="arhl" markerWidth="7" markerHeight="7" refX="6" refY="3" orient="auto">'
    + '<path d="M0,0 L0,6 L6,3 z" fill="#4f9cf9"/></marker></defs>');

  // 泳道背景
  laneRects.forEach((r, i) => {
    p.push(`<rect class="lane-band${i % 2 ? ' alt' : ''}" x="${r.x}" y="16" width="${r.w}" height="${r.h}" rx="6"/>`);
    p.push(`<text class="lane-label" x="${r.x + 8}" y="12">${esc(r.label)}${r.count ? ' · ' + r.count : ''}</text>`);
  });

  // 边
  currentEdges.forEach(e => {
    const a = pos.get(e.src), b = pos.get(e.dst);
    if (!a || !b) return;
    const x1 = a.x + 158, y1 = a.y + 14, x2 = b.x, y2 = b.y + 14;
    const mx = (x1 + x2) / 2;
    const isHl = sel && (e.src === sel || e.dst === sel);
    const isCross = !!(e.attrs && e.attrs.crossRepo);
    const cls = 'edge' + (e.confidence < 0.8 ? ' weak' : '') + (isHl ? ' hl' : '')
      + (isCross ? ' cross' : '')
      + (scope && !isHl ? ' dimmed' : '');
    const label = isCross
      ? `<text class="edge-label" x="${(x1 + x2) / 2}" y="${(y1 + y2) / 2 - 4}">${esc(e.attrs.from || '')}→${esc(e.attrs.to || '')}</text>`
      : '';
    p.push(`${label}<path class="${cls}" data-src="${esc(e.src)}" data-dst="${esc(e.dst)}"
      d="M${x1},${y1} C${mx},${y1} ${mx},${y2} ${x2},${y2}"
      marker-end="url(#${isHl ? 'arhl' : 'ar'})"><title>${esc(e.kind)} ${e.confidence.toFixed(2)}${isCross ? ' · 跨仓' : ''}</title></path>`);
  });

  // 节点
  nodes.forEach(n => {
    const pt = pos.get(n.id);
    const color = KIND_COLOR[n.kind] || '#5a6377';
    const cv = CHANGE && CHANGE.nodes ? CHANGE.nodes[n.id] : null;
    let stroke = color, dash = '', prefix = '';
    if (cv && cv.op === 'added') { stroke = 'var(--ch-added)'; prefix = '+ '; }
    else if (cv && cv.op === 'removed') { stroke = 'var(--ch-removed)'; dash = ' stroke-dasharray="4 3"'; prefix = '× '; }
    else if (cv && cv.op === 'changed') { stroke = 'var(--ch-changed)'; prefix = '~ '; }
    const isSel = n.id === sel;
    const dim = scope && !scope.has(n.id) ? ' dimmed' : '';
    const shape = KIND_SHAPE[n.kind];
    const rx = shape === 'pill' ? 14 : shape === 'square' ? 2 : shape === 'flat' ? 0 : 5;
    const dashKind = shape === 'dash' ? ' stroke-dasharray="5 3"' : '';
    const risk = cv && cv.risk ? ' ⚠' : '';
    // 热度：用背景填充深浅表达，不抢类别色和变更色的通道
    const heat = HEAT && HEAT[n.id] ? HEAT[n.id].level : null;
    let fill = isSel ? '#22303f' : '#171b24';
    if (!isSel && heat === 'hot') fill = '#2c2438';
    else if (!isSel && heat === 'cold') fill = '#14161c';
    p.push(`<g class="node${isSel ? ' sel' : ''}${dim}${heat ? ' heat-' + heat : ''}" data-id="${esc(n.id)}">
      <rect x="${pt.x}" y="${pt.y}" width="158" height="30" rx="${rx}"
        fill="${fill}" stroke="${stroke}" stroke-width="${isSel ? 2 : 1}"${dash}${dashKind}/>
      <text x="${pt.x + 9}" y="${pt.y + 19}">${esc(trunc(prefix + labelOf(n), 21))}${risk}</text>
      <title>${esc(n.name)} · ${KIND_ZH[n.kind] || n.kind}${n.file ? ' · ' + n.file + ':' + n.line : ''}${heat ? ' · 热度 ' + heat : ''}</title>
    </g>`);
  });

  p.push('</svg>');
  const canvas = document.getElementById('canvas');
  canvas.innerHTML = p.join('');
  canvas.querySelectorAll('.node').forEach(el => {
    el.onclick = () => select(el.dataset.id);
    el.ondblclick = () => { S.selected = el.dataset.id; S.depth = 6; renderAll(); };
  });

  document.getElementById('scope').innerHTML = scope
    ? `聚焦：<strong>${S.depth} 跳</strong>（${nodes.length} 节点）`
    : `视图：<strong>${S.tab === 'entry' ? '入口全景' : S.tab}</strong>（${nodes.length} 节点）`
      + (truncated ? `，省略 ${truncated} 个` : '');
  renderCrumb();
}

/* ================= 面包屑 ================= */
function renderCrumb() {
  const el = document.getElementById('crumb');
  if (!S.selected) { el.innerHTML = '<span>全部</span>'; return; }
  const n = NODES.get(S.selected);
  if (!n) { el.innerHTML = '<span>全部</span>'; return; }
  const parts = [];
  // 往上找一条到入口的路径，做成面包屑
  let cur = S.selected, guard = 0;
  const chain = [cur];
  while (guard++ < 6) {
    const ups = (inIdx[cur] || []).filter(e => UP.includes(e.kind));
    if (!ups.length) break;
    cur = ups[0].src;
    chain.unshift(cur);
  }
  chain.forEach((id, i) => {
    const nn = NODES.get(id);
    if (!nn) return;
    if (i) parts.push('<span>›</span>');
    parts.push(`<a data-nav="${esc(id)}">${esc(trunc(labelOf(nn), 24))}</a>`);
  });
  el.innerHTML = parts.join(' ');
  el.querySelectorAll('a').forEach(a => {
    a.onclick = () => select(a.dataset.nav);
  });
}

/* ================= 完整链路 ================= */
// 边优先级：越接近业务流程主干越靠前。
// 和 Python 端 trace.py 的 _priority 保持一致的思路：
// 先看能不能走到表，再看这条边属于哪一层。
const EDGE_PRIORITY = {
  http_call: 0, handles: 1, calls: 2, lowcode_bind: 3,
  contains: 3, injects: 4, reads: 5, writes: 5,
  renders: 7, imports: 8
};

function canReachTable(id, guard) {
  if ((guard || 0) > 8) return false;
  const n = NODES.get(id);
  if (n && n.kind === 'table') return true;
  return (outIdx[id] || []).some(e =>
    e.kind !== 'contains' && canReachTable(e.dst, (guard || 0) + 1));
}

function bestNext(id, seen) {
  const outs = (outIdx[id] || []).filter(e =>
    DOWN.includes(e.kind) && !seen.has(e.dst) && NODES.has(e.dst));
  if (!outs.length) return null;
  outs.sort((a, b) => {
    // 1) 能走到表的优先（这才是业务主干，不是渲染树）
    const ra = canReachTable(a.dst) ? 0 : 1;
    const rb = canReachTable(b.dst) ? 0 : 1;
    if (ra !== rb) return ra - rb;
    // 2) 边类型优先级
    const pa = EDGE_PRIORITY[a.kind] ?? 9;
    const pb = EDGE_PRIORITY[b.kind] ?? 9;
    if (pa !== pb) return pa - pb;
    // 3) 置信度
    return b.confidence - a.confidence;
  });
  return outs[0];
}

function fullTrail(id) {
  // 先往上找到入口（最多 6 层）
  const upChain = [id];
  let cur = id, guard = 0;
  while (guard++ < 6) {
    const ups = (inIdx[cur] || []).filter(e => UP.includes(e.kind) && e.kind !== 'contains');
    if (!ups.length) break;
    ups.sort((a, b) => b.confidence - a.confidence);
    cur = ups[0].src;
    if (upChain.includes(cur)) break;
    upChain.unshift(cur);
  }
  // 再从入口往下走主干到表
  const downChain = [];
  cur = upChain[0];
  const seen = new Set([cur]);
  for (let i = 0; i < 10; i++) {
    const pick = bestNext(cur, seen);
    if (!pick) break;
    downChain.push({ node: pick.dst, kind: pick.kind });
    seen.add(pick.dst);
    cur = pick.dst;
    const cn = NODES.get(cur);
    if (cn && cn.kind === 'table') break;
  }
  const head = upChain.map((n, i) => ({ node: n, kind: i === 0 ? 'entry' : '' }));
  return head.concat(downChain);
}

/* ================= 详情 ================= */
function renderDetail() {
  const panel = document.getElementById('detail');
  if (!S.selected) { panel.classList.remove('open'); return; }
  const n = NODES.get(S.selected);
  if (!n) { panel.classList.remove('open'); return; }
  panel.classList.add('open');

  const ups = (inIdx[n.id] || []).filter(e => UP.includes(e.kind));
  // 低代码的父子关系就是 contains，是真实的业务结构，不能过滤；
  // 只过滤文件/模块级的 contains（那些是目录结构，不是流程）
  const downs = (outIdx[n.id] || []).filter(e =>
    DOWN.includes(e.kind) && !(e.kind === 'contains' && /^(module|java|fe):/.test(e.src)));

  let html = `<h2>${esc(n.name)}</h2>
    <div class="meta">${KIND_ZH[n.kind] || n.kind}${n.file ? ' · <span class="mono">' + esc(n.file) + ':' + n.line + '</span>' : ''}</div>`;
  const cv = CHANGE && CHANGE.nodes ? CHANGE.nodes[n.id] : null;
  if (cv) {
    const label = cv.op === 'added' ? '本次新增' : cv.op === 'removed' ? '本次删除' : '本次有变化';
    html += `<div class="warn${cv.op === 'added' ? ' new' : ''}">${label}`
      + (cv.risk ? `<br>${esc(cv.risk)}` : '') + `</div>`;
  }

  const attrs = Object.entries(n.attrs || {}).filter(([k, v]) => v !== '' && v != null);
  const heat = HEAT && HEAT[n.id] ? HEAT[n.id] : null;
  if (heat) {
    const label = heat.level === 'hot' ? '高频' : heat.level === 'warm' ? '常用' : '低频';
    const bits = [];
    if (heat.calls != null) bits.push(`调用 ${heat.calls}`);
    if (heat.errorRate != null) bits.push(`错误率 ${heat.errorRate}`);
    if (heat.p95 != null) bits.push(`p95 ${heat.p95}ms`);
    const color = heat.level === 'hot' ? 'var(--k-data)' : heat.level === 'cold' ? 'var(--dim)' : 'var(--k-service)';
    html += `<div class="warn" style="border-color:#2f3a4d;background:#171c26;color:${color}">`
      + `运行时：${label}${bits.length ? ' · ' + esc(bits.join('，')) : ''}</div>`;
  }
  if (attrs.length) {
    html += `<h3>属性</h3>`;
    html += attrs.map(([k, v]) => `<span class="pill">${esc(k)}=${esc(v)}</span>`).join('');
  }

  html += `<h3>谁触发它（${ups.length}）</h3>`;
  html += ups.length ? ups.map(e => {
    const src = NODES.get(e.src);
    const ev = (e.evidence || [])[0];
    return `<div class="step"><a data-nav="${esc(e.src)}">${esc(src ? labelOf(src) : e.src)}</a>
      <span class="rel">${esc(e.kind)}</span>
      <div class="loc">${ev ? esc(ev.file) + ':' + ev.line : ''}</div></div>`;
  }).join('') : '<div class="empty">没有上游——这是入口，或者上游没解析到</div>';

  html += `<h3>它往下做什么（${downs.length}）</h3>`;
  html += downs.length ? downs.map(e => {
    const dst = NODES.get(e.dst);
    const ev = (e.evidence || [])[0];
    const weak = e.confidence < 0.8 ? ' <span class="pill">低置信</span>' : '';
    return `<div class="step"><a data-nav="${esc(e.dst)}">${esc(dst ? labelOf(dst) : e.dst)}</a>
      <span class="rel">${esc(e.kind)}</span>${weak}
      <div class="loc">${ev ? esc(ev.file) + ':' + ev.line : ''}${e.confidence < 1 ? ' · ' + esc((ev && ev.rule) || '') : ''}</div></div>`;
  }).join('') : '<div class="empty">没有下游</div>';

  // 完整链路：从入口一路到表的全路径，这是新人最需要看到的东西
  const trail = fullTrail(n.id);
  if (trail.length >= 3) {
    html += `<h3>完整链路（${trail.length} 步）</h3>`;
    html += `<div class="trail">` + trail.map((t, i) => {
      const nn = NODES.get(t.node);
      const indent = '　'.repeat(Math.min(i, 6));
      return `<div class="trail-row"><span class="trail-n">${i + 1}</span>
        <a data-nav="${esc(t.node)}">${esc(nn ? labelOf(nn) : t.node)}</a>
        <span class="rel">${esc(t.kind || '')}</span></div>`;
    }).join('') + `</div>`;
  }

  const refs = G.unresolved.filter(u => u.src === n.id);
  if (refs.length) {
    html += `<h3>这里拒绝推断（${refs.length}）</h3>
      <div class="warn">有线索但证据不足，工具选择不画。请人工确认。</div>`;
    html += refs.slice(0, 12).map(u => {
      const ev = (u.evidence || [])[0];
      return `<div class="step refused"><b>${esc(u.dst)}</b>
        <div class="loc">${esc(u.reason)}</div>
        <div class="loc">${ev ? esc(ev.file) + ':' + ev.line : ''}</div></div>`;
    }).join('');
  }

  panel.innerHTML = html;
  panel.querySelectorAll('a[data-nav]').forEach(a => {
    a.onclick = () => select(a.dataset.nav);
  });
}

/* ================= 选择 ================= */
function select(id) {
  S.selected = id;
  S.tab = S.tab;
  renderGraph();
  renderDetail();
  renderList();
  pushUrl();
}

function renderAll() {
  renderGraph();
  renderDetail();
  renderList();
  renderCrumb();
}

/* ================= 流动动画 ================= */
function animateFlow() {
  if (S.flowing) return;

  // 起点：优先当前选中，其次当前视图里第一个有下游的入口。
  // 全景模式下 selected 是空的，之前因此直接返回，点了没反应。
  let start = S.selected;
  if (!start) {
    const cands = G.nodes.filter(n =>
      ['page', 'route', 'lowcode_form', 'lowcode_flow'].includes(n.kind)
      && (outIdx[n.id] || []).some(e => DOWN.includes(e.kind)));
    if (cands.length) {
      cands.sort((a, b) => countOf(b) - countOf(a));
      start = cands[0].id;
    }
  }
  if (!start) return;

  // 从起点找一条到表的主干
  const path = [];
  let cur = start;
  const seen = new Set([cur]);
  for (let i = 0; i < 12; i++) {
    const pick = bestNext(cur, seen);
    if (!pick) break;
    path.push({ src: cur, dst: pick.dst });
    seen.add(pick.dst);
    cur = pick.dst;
    const cn = NODES.get(cur);
    if (cn && cn.kind === 'table') break;
  }
  if (!path.length) return;

  // 起点不在当前视图里就先切过去，否则动画跑在看不见的边上
  if (!document.querySelector(`#canvas .node[data-id="${CSS.escape(start)}"]`)) {
    S.selected = start;
    S.depth = 6;
    renderGraph();
    renderDetail();
  }

  S.flowing = true;
  const svg = document.querySelector('#canvas svg');
  if (!svg) { S.flowing = false; return; }
  const paths = Array.from(svg.querySelectorAll('.edge'));
  path.forEach(step => {
    paths.forEach(pth => {
      if (pth.dataset.src === step.src && pth.dataset.dst === step.dst) {
        pth.classList.add('flow-active');
      }
    });
  });

  let i = 0;
  const dot = document.createElementNS('http://www.w3.org/2000/svg', 'circle');
  dot.setAttribute('class', 'flow-dot');
  dot.setAttribute('r', '5');
  svg.appendChild(dot);

  const next = () => {
    if (i >= path.length) {
      dot.remove();
      paths.forEach(pth => pth.classList.remove('flow-active'));
      S.flowing = false;
      return;
    }
    const step = path[i];
    const el = paths.find(pth => pth.dataset.src === step.src && pth.dataset.dst === step.dst);
    if (!el) { i++; setTimeout(next, 60); return; }
    const len = el.getTotalLength();
    const t0 = performance.now();
    const dur = 620;
    const tick = (now) => {
      const k = Math.min(1, (now - t0) / dur);
      const pt = el.getPointAtLength(len * k);
      dot.setAttribute('cx', pt.x);
      dot.setAttribute('cy', pt.y);
      if (k < 1) requestAnimationFrame(tick);
      else { i++; setTimeout(next, 90); }
    };
    requestAnimationFrame(tick);
  };
  next();
}

/* ================= URL 状态 ================= */
let urlTimer = null;
function pushUrl() {
  clearTimeout(urlTimer);
  urlTimer = setTimeout(() => {
    const u = new URL(location.href);
    u.searchParams.delete('n');
    u.searchParams.delete('d');
    u.searchParams.delete('t');
    if (S.selected) u.searchParams.set('n', S.selected);
    if (S.depth !== 4) u.searchParams.set('d', String(S.depth));
    if (S.tab !== 'entry') u.searchParams.set('t', S.tab);
    history.replaceState(null, '', u.toString());
  }, 240);
}

function readUrl() {
  const u = new URL(location.href);
  const n = u.searchParams.get('n');
  if (n && NODES.has(n)) S.selected = n;
  const d = parseInt(u.searchParams.get('d') || '', 10);
  if (!isNaN(d)) S.depth = Math.max(1, Math.min(8, d));
  const t = u.searchParams.get('t');
  if (t && ['entry','module','table','unresolved'].includes(t)) S.tab = t;
}

/* ================= 键盘 ================= */
document.addEventListener('keydown', (e) => {
  const inInput = document.activeElement && document.activeElement.tagName === 'INPUT';
  if (e.key === 'Escape') {
    if (inInput) { document.activeElement.blur(); return; }
    if (S.selected) { S.selected = null; renderAll(); pushUrl(); }
    return;
  }
  if (inInput) return;

  if (e.key === '/') {
    e.preventDefault();
    document.getElementById('q').focus();
    return;
  }
  if (e.key === 'j' || e.key === 'ArrowDown') {
    e.preventDefault();
    S.cursor = Math.min(listItems.length - 1, S.cursor + 1);
    renderList();
    if (listItems[S.cursor]) listItems[S.cursor].scrollIntoView({ block: 'nearest' });
    return;
  }
  if (e.key === 'k' || e.key === 'ArrowUp') {
    e.preventDefault();
    S.cursor = Math.max(0, S.cursor - 1);
    renderList();
    if (listItems[S.cursor]) listItems[S.cursor].scrollIntoView({ block: 'nearest' });
    return;
  }
  if (e.key === 'Enter') {
    const li = listItems[S.cursor];
    if (li) li.click();
    return;
  }
  if (e.key === 'g') { S.selected = null; renderAll(); pushUrl(); return; }
  if (e.key === 'f') { animateFlow(); return; }
});

/* ================= 启动 ================= */
document.querySelectorAll('.tabs button').forEach(b => {
  b.onclick = () => {
    S.tab = b.dataset.tab;
    document.querySelectorAll('.tabs button').forEach(x => x.classList.toggle('on', x === b));
    S.selected = null;
    S.cursor = -1;
    if (S.tab === 'unresolved') {
      document.getElementById('canvas').innerHTML =
        '<div class="empty" style="padding:44px">切到右侧列表查看未解析项。'
        + '这些是「有线索但不该猜」的位置，通常需要人工补映射。</div>';
      renderList();
      renderCrumb();
      pushUrl();
      return;
    }
    renderAll();
    pushUrl();
  };
});
document.getElementById('q').oninput = () => { S.cursor = -1; renderList(); };
document.getElementById('btn-flow').onclick = () => animateFlow();
document.getElementById('btn-fit').onclick = () => { S.selected = null; S.depth = 4; renderAll(); pushUrl(); };
document.getElementById('btn-link').onclick = () => {
  const btn = document.getElementById('btn-link');
  navigator.clipboard?.writeText(location.href).then(() => {
    btn.textContent = '已复制';
    setTimeout(() => btn.textContent = '复制链接', 1400);
  }).catch(() => { btn.textContent = '复制失败'; setTimeout(() => btn.textContent = '复制链接', 1400); });
};

(function init() {
  readUrl();
  document.querySelectorAll('.tabs button').forEach(x =>
    x.classList.toggle('on', x.dataset.tab === S.tab));
  renderVerdict();
  renderChangeBox();
  renderTour();
  renderAll();
  // URL 里带了具体节点时，以用户的意图为准，不要被导览覆盖。
  // 之前这里无条件调 focusTourStep，导致分享出去的链接打开后跳回导览第一步。
  if (S.tourOn && !S.selected) {
    focusTourStep();
  }
})();
</script>
</body>
</html>
"""


def to_html(graph: Graph, title: str = "代码链路图", change: dict | None = None,
            scale: dict | None = None, tour: dict | None = None) -> str:
    data = graph.to_json(indent=0).replace("</", "<\\/")
    change_json = json.dumps(change, ensure_ascii=False).replace("</", "<\\/") if change else "null"
    scale_json = json.dumps(scale, ensure_ascii=False).replace("</", "<\\/") if scale else "null"
    tour_json = json.dumps(tour, ensure_ascii=False).replace("</", "<\\/") if tour else "null"
    return (
        _TEMPLATE.replace("__TITLE__", _escape(title))
        .replace("__DATA__", data)
        .replace("__CHANGE__", change_json)
        .replace("__SCALE__", scale_json)
        .replace("__TOUR__", tour_json)
    )


def _escape(s: str) -> str:
    return (s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))
