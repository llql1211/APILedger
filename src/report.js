/**
 * APILedger - 报告前端逻辑
 *
 * 由 report.py 在生成报告时注入 report_template.html 的 <script> 块 (替换模板里的
 * JS 占位符), 生成的 HTML 仍是单文件自包含。模板只管 HTML/CSS 与数据占位, 本文件管:
 *   - 主题切换与 ECharts 主题注册
 *   - 汇总卡片 / 趋势 / 模型对比 / 构成堆叠 / 每日用量 / 每日均价 图表
 *   - 筛选、明细表排序与翻页
 *
 * 依赖同一 script 块内先声明的 DATA / CHART_COLORS / CHART_COLORS_DARK 与 echarts。
 * 校验: `node --check src/report.js` 查语法, `pixi run check-report` 跑数据口径。
 */

// ═══════════════════════════════════════════
// 主题 (浅色 / 暗色)
// ═══════════════════════════════════════════
// 图表文字与图例由 ECharts 画在 canvas 像素里, 浏览器/扩展的"强制暗色"只反色 DOM, 反色不到
// 画布 → 与其跟它对着干, 不如自带一套暗色配色。DOM 配色走 CSS 变量 (:root[data-theme="dark"]),
// 图表配色走这里的 PALETTE, 坐标轴/图例/tooltip 等通用样式由 registerTheme 提供。
// 注意: 主题在 echarts.init 时绑定, 切换主题必须销毁实例重建 (见 toggleTheme)。
const PALETTE = {
  light: {
    canvas: '#ffffff', series: CHART_COLORS,
    cost: '#1f538d', tokens: '#2fa572', avgLine: '#c0392b', call: '#8e44ad',
    bucket: { '缓存输入': '#16a085', '输入': '#1f538d', '输出': '#e8a838' },
    warn: '#e8a838', note: '#6b7280', tipMuted: '#d1d5db',
    label: 'inherit',          // 图内数值标注: 浅色沿用 ECharts 默认色, 观感不变
  },
  dark: {
    canvas: '#1b1f27', series: CHART_COLORS_DARK,
    cost: '#7fb3e0', tokens: '#3fbf8a', avgLine: '#e5736a', call: '#b07fd8',
    bucket: { '缓存输入': '#2ec4a6', '输入': '#7fb3e0', '输出': '#f0b445' },
    warn: '#f0b445', note: '#9ca3af', tipMuted: '#9ca3af',
    label: '#e5e7eb',          // 暗色必须显式给浅色: 默认色是深灰, 压在深底上看不见
  },
};
if (typeof echarts !== 'undefined' && echarts.registerTheme) {
  // 浅色也显式给画布底 (与卡片同色, 观感不变): 画布透明时, 一旦 DOM 被外部工具暗化就会压住图内文字
  echarts.registerTheme('apiLedgerLight', { backgroundColor: PALETTE.light.canvas });
  const AXIS_DARK = {
    axisLine: { lineStyle: { color: '#2c3340' } },
    axisTick: { lineStyle: { color: '#2c3340' } },
    axisLabel: { color: '#9ca3af' },
    splitLine: { lineStyle: { color: '#2c3340' } },
    nameTextStyle: { color: '#9ca3af' },
  };
  echarts.registerTheme('apiLedgerDark', {
    backgroundColor: PALETTE.dark.canvas,
    color: CHART_COLORS_DARK,          // 未显式指定颜色的系列兜底
    categoryAxis: AXIS_DARK, valueAxis: AXIS_DARK,
    legend: { textStyle: { color: '#e5e7eb' } },
    tooltip: {
      backgroundColor: 'rgba(24,28,34,0.95)', borderColor: '#2c3340',
      textStyle: { color: '#e5e7eb' },
    },
  });
}

const THEME_KEY = 'apiledger-theme';   // 手动选择存在这里 (与头部脚本同一个键)
let themeName = 'light';
let P = PALETTE.light;                 // 当前主题配色, 渲染函数统一从这里取色

function setTheme(name) {
  themeName = PALETTE[name] ? name : 'light';
  P = PALETTE[themeName];
  document.documentElement.dataset.theme = themeName;
  const btn = document.getElementById('btn-theme');
  if (btn) btn.textContent = themeName === 'dark' ? '☀️ 浅色' : '🌙 暗色';
}

function toggleTheme() {
  setTheme(themeName === 'dark' ? 'light' : 'dark');
  try { localStorage.setItem(THEME_KEY, themeName); } catch (e) { /* file:// 下可能不可写 */ }
  Object.keys(charts).forEach(id => disposeChart(id));
  renderCharts();
}

// ═══════════════════════════════════════════
// 状态
// ═══════════════════════════════════════════
const ROWS = DATA.records || [];
let filtered = ROWS;          // 当前筛选结果
let page = 1;
let sortKey = null;           // null = 默认复合排序 (平台→项目→日期)
let sortDir = -1;
let onlyUnsnapped = false;    // 明细表"只看未吸附"
let pageSize = 30;            // 明细表每页条数 (Infinity = 全部)

// 图表实例与指标状态
const charts = {};
const chartMetric = { stack: 'tokens', usage: 'tokens' };  // 可切换指标: 构成堆叠 / 每日用量
let trendGran = '日';

// 类型归并: 预设价格推断可能产生 "输入(缓存命中)" 等类型名, 统一归入三桶
// 数组顺序即堆叠顺序 (自下而上): 缓存输入 → 输入 → 输出; 匹配规则显式互斥, 与顺序无关
// 颜色不写死在这里, 取 P.bucket[key] (随主题变)
const TYPE_BUCKETS = [
  { key: '缓存输入', match: t => t.includes('缓存') },
  { key: '输入', match: t => !t.includes('缓存') && !t.includes('输出') },
  { key: '输出', match: t => t.includes('输出') },
];

// 类型 → 三桶下标; 匹配规则覆盖所有取值, 兜底归入"输入"桶
function bucketIndex(type) {
  const i = TYPE_BUCKETS.findIndex(b => b.match(String(type || '')));
  return i < 0 ? 1 : i;
}

// 类型 → 三桶名 (缓存输入 / 输入 / 输出)
function bucketType(type) { return TYPE_BUCKETS[bucketIndex(type)].key; }

// ═══════════════════════════════════════════
// 格式化工具
// ═══════════════════════════════════════════
function fmtNum(v) { return Number(v).toLocaleString('zh-CN', { maximumFractionDigits: 2 }); }
function fmtCost(v) { return '¥' + Number(v).toLocaleString('zh-CN', { minimumFractionDigits: 4, maximumFractionDigits: 4 }); }
function fmtCost2(v) { return '¥' + Number(v).toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 }); }
function fmtTokensM(v) { return (Number(v) / 1e6).toLocaleString('zh-CN', { minimumFractionDigits: 3, maximumFractionDigits: 3 }) + ' M'; }
// 表格之外的 tokens 展示统一用 M; 费用保留 4 位 (表格内明细用)
function fmtMetric(v, metric) { return metric === 'cost' ? fmtCost(v) : fmtTokensM(v); }

// 按次计量行 (网页搜索 / 网页抓取 / OCR ...): tokens 列是调用次数, unit_price 是元/次
function isCallRow(row) { return !!row && row.unit === 'call'; }

// 趋势图第三曲线: 所有按次计费项合计为一条线, 分类明细放 tooltip, 不再增加序列 / 坐标轴
const CALL_SERIES = '按次调用';

// 数轴美观刻度: interval 取 1/2/5×10^n 且 ≥ v/steps, max 为 interval 的整数倍且 ≥ v。
// 上限贴近最长条的值, 刻度尽量为整数 (如 v=45.2 → interval 10, max 50)
function niceAxis(v, steps = 9) {
  if (!(v > 0)) return { max: 1, interval: 1 };
  const raw = v / steps;
  const base = Math.pow(10, Math.floor(Math.log10(raw)));
  let interval = 10 * base;
  for (const m of [1, 2, 5]) {
    if (m * base >= raw) { interval = m * base; break; }
  }
  const max = Math.ceil((v - 1e-9) / interval) * interval;
  return { max: Number(max.toFixed(10)), interval };
}

// 单价吸附: 账单按请求取整导致计算单价微偏 (如 2.01), 与该账单日期生效的
// 官方价相对误差 ≤5% 时按官方价显示 (如 2.00)。原始值仍在数据库, 仅展示吸附。
// 同一模型不同时段价格不同 → 预设 PRICING 用 history 表达, 此处按日期解析;
// 不同平台同模型价格可能不同 → 价表按平台分组, 优先用记录所属平台的配置。
const PRICE_TABLE = DATA.pricing || {};

// 模型在某日期生效的官方价 {input_hit, input_miss, output}; 无价格表返回 null
function officialPrice(model, platform, dateStr) {
  const cfg = PRICE_TABLE[model];
  if (!cfg) return null;
  let sub;
  if (cfg.history || cfg.input_hit != null || cfg.input_miss != null || cfg.output != null) {
    sub = cfg;                                   // 兼容未按平台分组的内嵌数据
  } else {
    sub = cfg[platform];
    if (!sub) {                                  // 记录平台无价表 → 合并所有平台
      sub = {};
      for (const p of Object.keys(cfg)) {
        const s = cfg[p] || {};
        for (const k of ['input_hit', 'input_miss', 'output'])
          if (sub[k] == null && s[k] != null) sub[k] = s[k];
        if (s.history) sub.history = (sub.history || []).concat(s.history);
      }
    }
  }
  let cur = sub, best = null;
  for (const h of (sub.history || [])) {   // 自日期早向日期晚: 取 until ≥ 日期中最小的
    if (dateStr && String(dateStr) <= String(h.until) &&
        (!best || String(h.until) < String(best.until))) best = h;
  }
  if (best) cur = best;  // 落在历史时段内 → 用该时段价格 (与导入侧 type 反推同语义)
  const out = {};
  for (const k of ['input_hit', 'input_miss', 'output']) {
    if (cur[k] != null) out[k] = Number(cur[k]);
  }
  return Object.keys(out).length ? out : null;
}

// 单行单价吸附: 按行类型选对应官方价 (缓存输入→hit, 输出→output, 其余→miss)
// 返回 { value, snapped, hint }; 未吸附时 hint 说明原因, 展示层标 * 提示
function snapUnitPrice(row) {
  // 按次计费行没有 1M tokens 单价, 不参与吸附
  if (isCallRow(row)) return { value: Number(row.unit_price || 0), snapped: true, hint: '' };
  const v = Number(row.unit_price || 0);
  if (!v) return { value: v, snapped: false, hint: '' };
  const prices = officialPrice(row.model, row.platform, String(row.bill_start).slice(0, 10));
  if (!prices) return { value: v, snapped: false, hint: '该模型未配置官方价表' };
  const t = String(row.type || '');
  const official = prices[t.includes('缓存') ? 'input_hit'
                        : t.includes('输出') ? 'output' : 'input_miss'];
  if (official == null) return { value: v, snapped: false, hint: '官方价表缺少该类型单价' };
  if (Math.abs(v - official) <= official * 0.05) return { value: official, snapped: true, hint: '' };
  return { value: v, snapped: false, hint: `与官方价 ¥${official}/M 偏差超 5%, 未吸附` };
}

// 明细表单价单元格: 2 位小数; 吸附到预设价且预设价多于 2 位小数时按预设精度原样显示;
// 未吸附追加 * (悬停显示原因)
function priceCell(row) {
  if (isCallRow(row)) return '-';   // 按次计费: 不显示 1M tokens 单价
  if (!row.unit_price) return '-';
  const sp = snapUnitPrice(row);
  if (!sp.snapped)
    return '¥' + Number(sp.value).toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
         + `<span class="unsnap" title="${sp.hint}">*</span>`;
  const dec = (String(sp.value).split('.')[1] || '').length;
  return '¥' + Number(sp.value).toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: Math.max(2, dec) });
}

// 单价序列 (按时间先后记录的各档单价): 恒定 → "¥2"; 期间调价 → "¥2→¥5";
// 档位过多 (未吸附噪声) 时只标首尾, 避免 tooltip 过长
function fmtRateSeq(seq) {
  if (!seq || !seq.length) return '';
  const f = v => '¥' + Number(v).toLocaleString('zh-CN', { maximumFractionDigits: 4 });
  if (seq.length === 1) return f(seq[0]);
  if (seq.length <= 3) return seq.map(f).join('→');
  return f(seq[0]) + '→…→' + f(seq[seq.length - 1]);
}

// ═══════════════════════════════════════════
// 聚合工具 (对 filtered 实时计算)
// ═══════════════════════════════════════════
// 按某字段聚合: [{"name", "value"}], 按值降序
function groupSum(rows, field, valueKey) {
  const map = new Map();
  for (const r of rows) {
    const k = r[field] || '(空)';
    map.set(k, (map.get(k) || 0) + Number(r[valueKey] || 0));
  }
  return [...map.entries()]
    .map(([name, value]) => ({ name, value }))
    .sort((a, b) => b.value - a.value);
}

// 按日聚合: [{"period": "YYYY-MM-DD", "total": 值}], 按日期升序
function aggregateByDate(rows, valueKey) {
  const map = new Map();
  for (const r of rows) {
    const d = String(r.bill_start).slice(0, 10);
    if (!d) continue;
    map.set(d, (map.get(d) || 0) + Number(r[valueKey] || 0));
  }
  return [...map.entries()]
    .map(([period, total]) => ({ period, total }))
    .sort((a, b) => a.period.localeCompare(b.period));
}

// 按粒度聚合 (日/周/月)
// 按平台×模型分组, 类型归并到三桶 (缓存输入/输入/输出), 同时累计 tokens 与费用
// 排序固定按 token 消耗量取 Top-15, 切换 token/费用 指标不改变模型顺序
// priceCost: Σ(每行吸附后单价 × tokens), 供加权均价 (元/1M tokens)
// rowsArg 缺省用当前筛选结果 (filtered), 传入则按给定行计算 → 便于单测
function typeStackGroups(rowsArg) {
  const map = new Map();  // label -> { label, tokens: Map, cost: Map, tokenTotal, costTotal, priceCost, priceSeq }
  // 按日期升序: 单价序列要按时间先后记录各档价格 (恒定一档 / 调价多档)
  // 按次计费项没有 1M tokens 口径 → 不进入构成对比
  const rows = [...(rowsArg || filtered)]
    .filter(r => !isCallRow(r))
    .sort((a, b) => String(a.bill_start).localeCompare(String(b.bill_start)));
  for (const r of rows) {
    const label = r.platform ? `${r.platform} · ${r.model || '(空)'}` : (r.model || '(空)');
    let g = map.get(label);
    if (!g) {
      g = { label, tokens: new Map(), cost: new Map(), tokenTotal: 0, costTotal: 0,
            priceCost: 0, priceSeq: {}, unsnapped: 0 };
      map.set(label, g);
    }
    const tokens = Number(r.tokens || 0);
    const bucket = bucketType(r.type);
    g.tokens.set(bucket, (g.tokens.get(bucket) || 0) + tokens);
    g.cost.set(bucket, (g.cost.get(bucket) || 0) + Number(r.cost || 0));
    g.tokenTotal += tokens;
    g.costTotal += Number(r.cost || 0);
    const sp = snapUnitPrice(r);
    g.priceCost += sp.value * tokens;
    if (!sp.snapped) g.unsnapped += 1;
    if (sp.value > 0) {                  // 单价 0 (无价) 的行不进序列
      const seq = g.priceSeq[bucket] || (g.priceSeq[bucket] = []);
      if (seq.indexOf(sp.value) === -1) seq.push(sp.value);
    }
  }
  return [...map.values()]
    .filter(g => g.tokenTotal > 0 || g.costTotal > 0)
    .sort((a, b) => b.tokenTotal - a.tokenTotal)
    .slice(0, 15);
}

// 每日 × 平台·模型用量: [{ label, tokenTotal, costTotal, daily: Map(date -> {tokens, cost}) }]
// 口径与 typeStackGroups 一致 (排除按次计费行, 同模型跨平台分列); 模型顺序固定按 token
// 总量降序 —— 与「模型 Token / 费用构成对比」一致, 切到费用也不重排; Top-15 也按 token 取。
function dailyUsageGroups(rowsArg) {
  const map = new Map();
  const rows = [...(rowsArg || filtered)].filter(r => !isCallRow(r));
  for (const r of rows) {
    const d = String(r.bill_start).slice(0, 10);
    if (!d) continue;
    const label = r.platform ? `${r.platform} · ${r.model || '(空)'}` : (r.model || '(空)');
    let g = map.get(label);
    if (!g) {
      g = { label, tokenTotal: 0, costTotal: 0, daily: new Map() };
      map.set(label, g);
    }
    const tokens = Number(r.tokens || 0), cost = Number(r.cost || 0);
    g.tokenTotal += tokens;
    g.costTotal += cost;
    const day = g.daily.get(d) || { tokens: 0, cost: 0 };
    day.tokens += tokens;
    day.cost += cost;
    g.daily.set(d, day);
  }
  return [...map.values()]
    .filter(g => g.tokenTotal > 0 || g.costTotal > 0)
    .sort((a, b) => b.tokenTotal - a.tokenTotal || b.costTotal - a.costTotal)
    .slice(0, 15);
}

function periodKey(d, gran) {
  const p = n => String(n).padStart(2, '0');
  if (gran === '月') return d.getFullYear() + '-' + p(d.getMonth() + 1);
  if (gran === '周') {
    const y = d.getFullYear();
    const week = Math.ceil((d - new Date(y, 0, 1)) / 86400000 / 7);
    return y + '-W' + String(week).padStart(2, '0');
  }
  return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate());
}

function periodSum(rows, valueKey, gran) {
  const map = new Map();
  let minDate = '', maxDate = '';
  for (const r of rows) {
    const p = String(r.bill_start).slice(0, 10);
    if (!p) continue;
    const key = periodKey(new Date(p + 'T00:00:00'), gran);
    map.set(key, (map.get(key) || 0) + Number(r[valueKey] || 0));
    if (!minDate || p < minDate) minDate = p;
    if (!maxDate || p > maxDate) maxDate = p;
  }
  // 逐日推进补齐空缺时段 (无 API 使用的日/周/月计 0)
  // 注意: 起止必须用原始日期, 不能用时段键 (如 2026-W18 不是合法日期)
  if (!minDate) return { keys: [], values: [] };
  const start = new Date(minDate + 'T00:00:00');
  const end = new Date(maxDate + 'T00:00:00');
  const keys = [], values = [];
  for (let d = start; d <= end; d.setDate(d.getDate() + 1)) {
    const k = periodKey(d, gran);
    if (keys.length === 0 || keys[keys.length - 1] !== k) {
      keys.push(k);
      values.push(map.get(k) || 0);
    }
  }
  return { keys, values };
}

function disposeChart(id) {
  if (charts[id]) {
    try { charts[id].dispose(); } catch (e) { /* 忽略已释放实例 */ }
    delete charts[id];
  }
}

function showEmpty(el, msg) {
  disposeChart(el.id);
  el.dataset.hadContent = 1;
  el.innerHTML = '<div style="display:flex;align-items:center;justify-content:center;height:100%;color:var(--empty);font-size:13px;">' + msg + '</div>';
}

function getChart(id, el) {
  if (typeof echarts === 'undefined') return null;
  if (el.dataset.hadContent) {
    // 空态曾清空容器 (canvas 已销毁), 必须释放死实例并重建
    el.innerHTML = '';
    delete el.dataset.hadContent;
    disposeChart(id);
  }
  if (!charts[id]) charts[id] = echarts.init(el, 'apiLedger' + (themeName === 'dark' ? 'Dark' : 'Light'));
  return charts[id];
}

// ═══════════════════════════════════════════
// 汇总卡片 (随筛选联动)
// ═══════════════════════════════════════════
function renderSummary() {
  const totalCost = filtered.reduce((s, r) => s + Number(r.cost || 0), 0);
  // 总 Tokens 只含 token 计量行; 按次计费行的 tokens 列是调用次数
  const totalTokens = filtered.reduce((s, r) => s + (isCallRow(r) ? 0 : Number(r.tokens || 0)), 0);
  const models = new Set(filtered.filter(r => !isCallRow(r)).map(r => r.model).filter(Boolean));
  const platforms = new Set(filtered.map(r => r.platform).filter(Boolean));
  const dates = filtered.map(r => String(r.bill_start).slice(0, 10)).filter(Boolean).sort();

  document.getElementById('c-cost').textContent = fmtCost2(totalCost);
  document.getElementById('c-tokens').textContent = fmtTokensM(totalTokens);
  document.getElementById('c-records').textContent = fmtNum(filtered.length);
  document.getElementById('c-models').textContent = fmtNum(models.size);
  document.getElementById('c-platforms').textContent = fmtNum(platforms.size);
  // 筛选区第一行右侧: 日期范围 · 平台数 · 模型数 (已筛选提示)
  document.getElementById('date-hint').textContent =
    (dates.length ? dates[0] + ' ~ ' + dates[dates.length - 1] : '暂无数据') +
    ` · ${platforms.size} 个平台 · ${models.size} 个模型` +
    (filtered.length !== ROWS.length ? ` (已筛选 ${filtered.length} / 全部 ${ROWS.length} 条)` : '');
}

// ═══════════════════════════════════════════
// 趋势图: 费用柱 + Tokens 曲线 + 按次调用曲线 (日/周/月)
// ═══════════════════════════════════════════
function renderTrend() {
  const el = document.getElementById('chart-trend');
  if (!filtered.length) { showEmpty(el, '当前筛选无数据'); return; }
  const chart = getChart('trend', el);
  if (!chart) return;

  // 费用含全部行 (按次计费项也是真实支出); Tokens 与次数分别只统计各自计量行
  const tokenRows = filtered.filter(r => !isCallRow(r));
  const callRows = filtered.filter(isCallRow);
  const cost = periodSum(filtered, 'cost', trendGran);
  const tokens = periodSum(tokenRows, 'tokens', trendGran);
  const calls = periodSum(callRows, 'tokens', trendGran);

  // 按次调用的分类明细 (搜索 / 抓取 / OCR / 图片生成 ...) 只在 tooltip 展示, 不新增曲线或坐标轴
  // 同时记次数与金额: 生图这类「次数少但金额高」的项不会被次数曲线淹没
  const callBreakdown = new Map();   // 时段 → Map(类型 → {n, cost})
  for (const r of callRows) {
    const d = String(r.bill_start || '').slice(0, 10);
    if (!d) continue;
    const k = periodKey(new Date(d + 'T00:00:00'), trendGran);
    if (!callBreakdown.has(k)) callBreakdown.set(k, new Map());
    const sub = callBreakdown.get(k);
    const t = r.type || '(未分类)';
    const cur = sub.get(t) || { n: 0, cost: 0 };
    cur.n += Number(r.tokens || 0);
    cur.cost += Number(r.cost || 0);
    sub.set(t, cur);
  }

  // 三个序列的周期并集 (某个序列在周期内无数据时补 0)
  const keys = [...new Set([...cost.keys, ...tokens.keys, ...calls.keys])].sort();
  const toMap = s => new Map(s.keys.map((k, i) => [k, s.values[i]]));
  const costMap = toMap(cost), tokenMap = toMap(tokens), callMap = toMap(calls);
  const costVals = keys.map(k => costMap.get(k) || 0);
  const tokenVals = keys.map(k => tokenMap.get(k) || 0);
  // 次数曲线不用 0 填满无调用时段: 否则折线会在单点前后拉出巨大尖峰
  const callVals = keys.map(k => callMap.has(k) ? callMap.get(k) : null);
  const hasCalls = callRows.length > 0;
  const avg = costVals.length ? costVals.reduce((a, b) => a + b, 0) / costVals.length : 0;

  const series = [
    {
      name: '费用', type: 'bar', data: costVals, barMaxWidth: 28,
      itemStyle: { color: P.cost, borderRadius: [4, 4, 0, 0] },
      markLine: avg ? { data: [{ yAxis: avg }], silent: true, symbol: 'none',
        lineStyle: { type: 'dashed', color: P.avgLine }, label: { formatter: '均值' } } : undefined,
    },
    {
      name: 'Tokens', type: 'line', yAxisIndex: 1, data: tokenVals, smooth: true,
      itemStyle: { color: P.tokens }, areaStyle: { opacity: 0.08 },
    },
  ];
  const yAxis = [
    { type: 'value', name: '费用(¥)', axisLabel: { fontSize: 10 } },
    { type: 'value', name: 'Tokens(M)', splitLine: { show: false },
      axisLabel: { fontSize: 10, formatter: v => (v / 1e6).toLocaleString('zh-CN', { maximumFractionDigits: 3 }) } },
  ];
  if (hasCalls) {
    series.push({
      name: CALL_SERIES, type: 'line', yAxisIndex: 2, data: callVals,
      connectNulls: true, smooth: true, symbol: 'circle', symbolSize: 9, clip: false,
      lineStyle: { width: 2, color: P.call },
      itemStyle: { color: P.call },
    });
    yAxis.push({
      type: 'value', name: '次数', position: 'right', offset: 58,
      minInterval: 1, splitLine: { show: false },
      axisLabel: { fontSize: 10, formatter: v => Number(v).toLocaleString('zh-CN') },
    });
  }

  chart.setOption({
    tooltip: {
      trigger: 'axis',
      formatter: params => {
        let s = params[0].axisValue;
        for (const p of params) {
          if (p.value == null) continue;
          let v;
          if (p.seriesName === '费用') {
            v = fmtCost(p.value);
          } else if (p.seriesName === CALL_SERIES) {
            v = fmtNum(p.value) + ' 次';
            const sub = callBreakdown.get(p.axisValue);
            if (sub && sub.size > 1) {
              const parts = [...sub.entries()].sort((a, b) => b[1].n - a[1].n)
                .map(([t, x]) => t + ' ' + fmtNum(x.n) + ' 次' + (x.cost ? ' / ' + fmtCost(x.cost) : ''))
                .join(' · ');
              v += ` <span style="color:${P.note}">(${parts})</span>`;
            }
          } else {
            v = fmtTokensM(p.value);
          }
          s += '<br>' + p.marker + ' ' + p.seriesName + ': ' + v;
        }
        return s;
      },
    },
    legend: { top: 6, left: 'center' },
    grid: { left: 70, right: hasCalls ? 118 : 70, top: 55, bottom: 40 },
    xAxis: { type: 'category', data: keys, axisLabel: { rotate: 45, fontSize: 10 } },
    yAxis,
    series,
  }, true);
}

// ── 模型 Token / 费用对比: 全部模型, 每模型两根横向条 (上 Token 下费用),
// 横轴统一为占总量的百分比 (0-100%), 条右侧标注绝对值 ──
function renderModelBar() {
  const el = document.getElementById('chart-model');
  if (!filtered.length) { showEmpty(el, '当前筛选无数据'); return; }
  // 按次计费项不参与模型构成对比
  const tokenRows = filtered.filter(r => !isCallRow(r));
  if (!tokenRows.length) { showEmpty(el, '当前筛选无 Tokens 数据'); return; }
  const chart = getChart('model', el);
  if (!chart) return;
  // 每模型聚合 tokens + cost, 按 Token 总量降序
  const map = new Map();
  for (const r of tokenRows) {
    const k = r.model || '(空)';
    const g = map.get(k) || { tokens: 0, cost: 0 };
    g.tokens += Number(r.tokens || 0);
    g.cost += Number(r.cost || 0);
    map.set(k, g);
  }
  const groups = [...map.entries()]
    .map(([name, v]) => ({ name, ...v }))
    .sort((a, b) => b.tokens - a.tokens);
  const totalTokens = groups.reduce((s, g) => s + g.tokens, 0);
  const totalCost = groups.reduce((s, g) => s + g.cost, 0);
  // 类目轴 index 0 在最下方 → 反转使 Token 最多的模型在最上
  const rows = [...groups].reverse();
  chart.setOption({
    legend: { bottom: 0 },
    tooltip: {
      trigger: 'item', axisPointer: { type: 'shadow' },
      formatter: p => {
        const g = rows[p.dataIndex];
        if (!g) return '';
        const tp = totalTokens ? (g.tokens / totalTokens * 100).toFixed(2) : '0.00';
        const cp = totalCost ? (g.cost / totalCost * 100).toFixed(2) : '0.00';
        return '<b>' + g.name + '</b><br>'
             + 'Tokens: ' + fmtTokensM(g.tokens) + ' (' + tp + '%)<br>'
             + '费用: ' + fmtCost2(g.cost) + ' (' + cp + '%)';
      },
    },
    grid: { left: 130, right: 110, top: 20, bottom: 40 },
    // 横轴上限取最长条附近的整刻度, 不固定 0~100%
    xAxis: (() => {
      const maxPct = rows.reduce((m, g) =>
        Math.max(m, totalTokens ? g.tokens / totalTokens * 100 : 0,
                     totalCost ? g.cost / totalCost * 100 : 0), 0);
      const a = niceAxis(maxPct);
      return { type: 'value', max: a.max, interval: a.interval,
               axisLabel: { formatter: '{value}%', fontSize: 10 } };
    })(),
    yAxis: { type: 'category', data: rows.map(g => g.name), axisLabel: { fontSize: 10 } },
    series: [
      {
        name: 'Tokens', type: 'bar',
        data: rows.map(g => totalTokens ? g.tokens / totalTokens * 100 : 0),
        itemStyle: { color: P.tokens, borderRadius: [0, 4, 4, 0] },
        barMaxWidth: 12,
        label: { show: true, position: 'right', color: P.label,
                 formatter: p => fmtTokensM(rows[p.dataIndex].tokens), fontSize: 10 },
      },
      {
        name: '费用', type: 'bar',
        data: rows.map(g => totalCost ? g.cost / totalCost * 100 : 0),
        itemStyle: { color: P.cost, borderRadius: [0, 4, 4, 0] },
        barMaxWidth: 12,
        label: { show: true, position: 'right', color: P.label,
                 formatter: p => fmtCost2(rows[p.dataIndex].cost), fontSize: 10 },
      },
    ],
  }, true);
}

// ── 模型构成对比: 平台×模型 100% 堆叠条形图 ──
function renderStack() {
  const el = document.getElementById('chart-stack');
  const metric = chartMetric.stack;
  const groups = typeStackGroups();
  if (!groups.length) { showEmpty(el, '当前筛选无数据'); return; }
  const chart = getChart('stack', el);
  if (!chart) return;

  const bucketMap = metric === 'cost' ? 'cost' : 'tokens';
  const totalOf = g => metric === 'cost' ? g.costTotal : g.tokenTotal;
  // 均价 (元/1M tokens): Σ(每行吸附后单价 × tokens) / Σtokens, 按行日期取当期官方价,
  // 跨价格时段自然得到加权均价; 无官方价的行走原始单价 (等价于 费用/tokens)
  const avgRateText = g => {
    if (!g.tokenTotal) return '';
    const rate = g.priceCost / g.tokenTotal;
    return '¥' + rate.toLocaleString('zh-CN', { minimumFractionDigits: 3, maximumFractionDigits: 3 }) + '/M';
  };
  // 行内最顶端的非零段右侧显示均价标签 (只在该段处标注一次)
  const labelFor = (bucketIdx) => ({
    show: true, position: 'right', fontSize: 11, color: P.note,
    formatter: p => {
      const g = groups[groups.length - 1 - p.dataIndex];
      if (!g) return '';
      const vals = TYPE_BUCKETS.map(b => g[bucketMap].get(b.key) || 0);
      let topIdx = -1;
      for (let i = 0; i < vals.length; i++) if (vals[i] > 0) topIdx = i;
      return topIdx === bucketIdx ? avgRateText(g) : '';
    },
  });

  // 三段百分比堆叠 (每行合计 100)
  const series = TYPE_BUCKETS.map((b, i) => ({
    name: b.key, type: 'bar', stack: 'total', barMaxWidth: 22,
    data: groups.map(g => {
      const v = g[bucketMap].get(b.key) || 0;
      const total = totalOf(g);
      return total ? +(v * 100 / total).toFixed(2) : 0;
    }).reverse(),
    itemStyle: { color: P.bucket[b.key] },
    label: labelFor(i),
  }));
  const labels = groups.map(g => g.label).reverse();

  chart.setOption({
    tooltip: {
      trigger: 'axis', axisPointer: { type: 'shadow' },
      formatter: params => {
        let s = params[0].axisValue;
        for (const p of params) {
          // series data 已 reverse, 用反序索引取回原始分组
          const g = groups[groups.length - 1 - p.dataIndex];
          const abs = g ? (g[bucketMap].get(p.seriesName) || 0) : 0;
          s += '<br>' + p.marker + ' ' + p.seriesName + ': ' + fmtMetric(abs, metric) + ' (' + p.value + '%)';
          // 该类型的单价 (吸附后): 区间内恒定显示单值, 期间调价显示 "¥2→¥5"
          const rate = g ? fmtRateSeq(g.priceSeq[p.seriesName]) : '';
          if (rate) s += ' <span style="color:' + P.tipMuted + '">· 单价 ' + rate + '</span>';
        }
        // 末尾追加整行均价 (含未吸附行时说明数量)
        const g = groups[groups.length - 1 - params[0].dataIndex];
        if (!g) return s;
        let line = '<br><span style="color:' + P.tipMuted + '">均价: ' + avgRateText(g) + '</span>';
        if (g.unsnapped) {
          line += '<br><span style="color:' + P.warn + '">' + g.unsnapped + ' 行单价未匹配预设官方价 (标 *)</span>';
        }
        return s + line;
      },
    },
    legend: { bottom: 0 },
    grid: { left: 130, right: 120, top: 20, bottom: 40 },
    xAxis: { type: 'value', max: 100, axisLabel: { formatter: '{value}%', fontSize: 10 } },
    yAxis: { type: 'category', data: labels, axisLabel: { fontSize: 10 } },
    series,
  }, true);
}

// ── 每日模型用量变化趋势: 按日 × 模型堆叠柱形图 (Token / 费用切换) ──
// 堆叠顺序自下而上即 series 顺序 → Token 用量最多的模型在底层, 少的在上; 模型顺序
// 固定与「模型 Token / 费用构成对比」一致 (按总 Token 排), 切费用不重排。按次计费行不参与。
function renderUsageTrend() {
  const el = document.getElementById('chart-usage');
  const metric = chartMetric.usage;
  if (!filtered.length) { showEmpty(el, '当前筛选无数据'); return; }
  const tokenRows = filtered.filter(r => !isCallRow(r));
  if (!tokenRows.length) { showEmpty(el, '当前筛选无 Tokens 数据'); return; }
  const groups = dailyUsageGroups(tokenRows);
  if (!groups.length) { showEmpty(el, '当前筛选无数据'); return; }
  const chart = getChart('usage', el);
  if (!chart) return;

  // 日期取筛选范围内全部日期并逐日补齐 (与「使用趋势」同口径: 无使用的日期也占位)
  const dates = [];
  const all = [...new Set(tokenRows.map(r => String(r.bill_start).slice(0, 10)).filter(Boolean))].sort();
  if (all.length) {
    const end = new Date(all[all.length - 1] + 'T00:00:00');
    for (let d = new Date(all[0] + 'T00:00:00'); d <= end; d.setDate(d.getDate() + 1)) {
      dates.push(periodKey(d, '日'));
    }
  }
  const key = metric === 'cost' ? 'cost' : 'tokens';
  const series = groups.map((g, i) => ({
    name: g.label, type: 'bar', stack: 'usage', barMaxWidth: 36,
    data: dates.map(d => {
      const day = g.daily.get(d);
      return day ? Number(day[key]) : 0;
    }),
    itemStyle: { color: P.series[i % P.series.length] },
    emphasis: { focus: 'series' },
  }));
  // 图例平铺成若干行 (不翻页), 行数随容器宽度变化 → 据此预留底部空间, 否则会压住日期标签
  const legendRows = Math.ceil(groups.length /
    Math.max(1, Math.floor((el.clientWidth || 900) / 170)));

  chart.setOption({
    tooltip: {
      trigger: 'axis', axisPointer: { type: 'shadow' },
      formatter: params => {
        let s = params[0].axisValue;
        const shown = params.filter(p => Number(p.value) > 0);
        const total = shown.reduce((sum, p) => sum + Number(p.value), 0);
        for (const p of shown) {
          const pct = total ? (Number(p.value) / total * 100).toFixed(2) : '0.00';
          s += '<br>' + p.marker + ' ' + p.seriesName + ': ' + fmtMetric(p.value, metric)
             + ' <span style="color:' + P.tipMuted + '">(' + pct + '%)</span>';
        }
        s += '<br><span style="color:' + P.tipMuted + '">合计: ' + fmtMetric(total, metric) + '</span>';
        return s;
      },
    },
    legend: { bottom: 0, type: 'plain', itemGap: 10, textStyle: { fontSize: 11 } },
    // top 留出纵轴名称 (Tokens(M) / 费用(¥)) 的位置, 否则会被卡片标题压住;
    // bottom 先给 45° 日期标签留够高度, 再加图例行高, 避免两者重叠
    grid: { left: 70, right: 24, top: 46, bottom: 96 + legendRows * 22 },
    xAxis: { type: 'category', data: dates, axisLabel: { rotate: 45, fontSize: 10 } },
    yAxis: {
      type: 'value', name: metric === 'cost' ? '费用(¥)' : 'Tokens(M)',
      axisLabel: { fontSize: 10, formatter: v => metric === 'cost'
        ? Number(v).toLocaleString('zh-CN', { maximumFractionDigits: 2 })
        : (v / 1e6).toLocaleString('zh-CN', { maximumFractionDigits: 3 }) },
    },
    series,
  }, true);
}

// ── 各模型每日均价曲线: 每模型一条线, 逐日展开 renderStack 的均价 ──
// y = 当日 Σ(吸附后单价 × tokens) / Σtokens (元/1M tokens), 与「模型构成对比」
// 的均价同口径, 只是按日拆开; 无单价的记录 (单价 0) 分子分母都不计入, 避免
// 缺价被当成 0 拉低均价。同模型跨平台价格可能不同 → 该模型按 "平台 · 模型"
// 拆成多条线, 不混成一条; 当日该模型无记录则为空点 (线在此处断开)。
function renderAvgPrice() {
  const el = document.getElementById('chart-price');
  if (!filtered.length) { showEmpty(el, '当前筛选无数据'); return; }
  // 按次计费项是元/次, 与元/1M tokens 不同口径 → 不参与均价图
  const tokenRows = filtered.filter(r => !isCallRow(r));
  if (!tokenRows.length) { showEmpty(el, '当前筛选无 Tokens 数据'); return; }

  // 模型 → 平台集合: 仅当该模型出现多个平台时才在标签上带平台前缀
  const platforms = new Map();
  for (const r of tokenRows) {
    const m = r.model || '(空)';
    if (!platforms.has(m)) platforms.set(m, new Set());
    platforms.get(m).add(r.platform || '');
  }
  const labelOf = r => {
    const m = r.model || '(空)';
    return (platforms.get(m).size > 1 && r.platform) ? r.platform + ' · ' + m : m;
  };

  const dates = new Set();
  const seriesMap = new Map();   // label -> Map(日期 -> {num, den, buckets})
  for (const r of tokenRows) {
    const tokens = Number(r.tokens || 0);
    const d = String(r.bill_start).slice(0, 10);
    const price = snapUnitPrice(r).value;
    if (!d || !(tokens > 0) || !(price > 0)) continue;
    const label = labelOf(r);
    let byDate = seriesMap.get(label);
    if (!byDate) { byDate = new Map(); seriesMap.set(label, byDate); }
    // buckets: 与 TYPE_BUCKETS 同序的当日 token 量, 供 tooltip 展示各类型占比
    const g = byDate.get(d) || { num: 0, den: 0, buckets: [] };
    g.num += price * tokens;
    g.den += tokens;
    const bi = bucketIndex(r.type);
    g.buckets[bi] = (g.buckets[bi] || 0) + tokens;
    byDate.set(d, g);
    dates.add(d);
  }
  if (!dates.size) { showEmpty(el, '当前筛选无可计算单价的记录'); return; }

  const chart = getChart('price', el);
  if (!chart) return;
  const dateList = [...dates].sort();
  // 线序按 tokens 总量降序 (与图例及其余图表口径一致)
  const lines = [...seriesMap.entries()]
    .map(([name, byDate]) => ({ name, byDate,
      tokens: [...byDate.values()].reduce((s, g) => s + g.den, 0) }))
    .sort((a, b) => b.tokens - a.tokens);
  const fmtPrice3 = v => '¥' + Number(v).toLocaleString('zh-CN', { minimumFractionDigits: 3, maximumFractionDigits: 3 }) + '/M';
  // tooltip 追加行: 该模型当日的 token 类型占比 (%, 2 位小数); 与均价同口径, 只计有单价的 tokens
  const shareLine = g => {
    if (!g || !g.den) return '';
    const parts = TYPE_BUCKETS
      .map((b, i) => ({ key: b.key, n: g.buckets[i] || 0 }))
      .filter(x => x.n > 0)
      .map(x => x.key + ' ' + (x.n / g.den * 100).toFixed(2) + '%');
    return parts.length ? '<br><span style="color:' + P.tipMuted + ';">　' + parts.join(' · ') + '</span>' : '';
  };
  // 图例平铺成若干行 (不翻页), 行数随容器宽度变化 → 据此预留底部空间, 否则会压住日期标签
  const legendRows = Math.ceil(lines.length /
    Math.max(1, Math.floor((el.clientWidth || 900) / 170)));

  chart.setOption({
    tooltip: {
      trigger: 'axis',
      formatter: params => {
        const date = params[0].axisValue;
        let s = date;
        for (const p of params) {           // 当日无数据的线 (空点) 不列入
          if (p.value == null) continue;
          s += '<br>' + p.marker + ' ' + p.seriesName + ': ' + fmtPrice3(p.value);
          const byDate = seriesMap.get(p.seriesName);
          s += shareLine(byDate ? byDate.get(date) : null);
        }
        return s;
      },
    },
    // 图例平铺成多行; 文字色留给主题 (浅色深字 / 暗色浅字), 这里只管字号
    legend: { bottom: 0, type: 'plain', itemGap: 10, textStyle: { fontSize: 11 } },
    grid: { left: 70, right: 30, top: 46, bottom: 52 + legendRows * 22 },
    xAxis: { type: 'category', data: dateList, axisLabel: { rotate: 45, fontSize: 10 } },
    yAxis: { type: 'value', name: '均价(¥/M)',
             // 刻度去掉多余小数 (10 → "10", 0.5 → "0.5")
             axisLabel: { fontSize: 10,
               formatter: v => Number(v).toLocaleString('zh-CN', { maximumFractionDigits: 3 }) } },
    series: lines.map((l, i) => ({
      name: l.name, type: 'line', smooth: true, connectNulls: false,
      symbolSize: 5,
      itemStyle: { color: P.series[i % P.series.length] },
      data: dateList.map(d => {
        const g = l.byDate.get(d);
        return g && g.den ? +(g.num / g.den).toFixed(3) : null;
      }),
    })),
  }, true);
}

function renderCharts() {
  renderTrend();
  renderModelBar();
  renderStack();
  renderUsageTrend();
  renderAvgPrice();
}

// ═══════════════════════════════════════════
// 筛选
// ═══════════════════════════════════════════
function applyFilters() {
  const start = document.getElementById('f-start').value;
  const end = document.getElementById('f-end').value;
  const pf = document.getElementById('f-platform').value;
  const pjf = document.getElementById('f-project').value;
  const mf = document.getElementById('f-model').value;
  const tf = document.getElementById('f-type').value;
  const kw = document.getElementById('f-keyword').value.trim().toLowerCase();

  filtered = ROWS.filter(r => {
    if (start && r.bill_start.slice(0, 10) < start) return false;
    if (end && r.bill_start.slice(0, 10) > end) return false;
    if (pf && r.platform !== pf) return false;
    if (pjf && r.project !== pjf) return false;
    if (mf && r.model !== mf) return false;
    if (tf && r.type !== tf) return false;
    if (kw && !(r.model + r.project + r.platform + r.type).toLowerCase().includes(kw)) return false;
    return true;
  });
  page = 1;
  renderAll();
}

function resetFilters() {
  ['f-keyword'].forEach(id => document.getElementById(id).value = '');
  ['f-platform', 'f-project', 'f-model', 'f-type'].forEach(id => {
    const s = document.getElementById(id); s.selectedIndex = 0;
  });
  applyPreset('1m');  // 默认区间: 近1月
}

function buildOptions(selId, key) {
  const set = new Set(ROWS.map(r => r[key]).filter(Boolean));
  const sel = document.getElementById(selId);
  for (const v of [...set].sort((a, b) => String(a).localeCompare(String(b), 'zh-CN'))) {
    const opt = document.createElement('option');
    opt.value = v; opt.textContent = v;
    sel.appendChild(opt);
  }
}

// ═══════════════════════════════════════════
// 明细表: 默认复合排序 (平台→项目→日期) / 单列排序 / 翻页
// ═══════════════════════════════════════════
function sortedRows() {
  const rows = [...filtered];
  if (sortKey === null) {
    // 默认排序: 时间 → 平台 → 项目 → 模型 → 类型
    rows.sort((a, b) =>
      String(a.bill_start).localeCompare(String(b.bill_start)) ||
      String(a.platform).localeCompare(String(b.platform), 'zh-CN') ||
      String(a.project).localeCompare(String(b.project), 'zh-CN') ||
      String(a.model).localeCompare(String(b.model), 'zh-CN') ||
      String(a.type).localeCompare(String(b.type), 'zh-CN'));
    return rows;
  }
  rows.sort((a, b) => {
    const va = a[sortKey], vb = b[sortKey];
    if (typeof va === 'number' && typeof vb === 'number') return (va - vb) * sortDir;
    return String(va || '').localeCompare(String(vb || ''), 'zh-CN') * sortDir;
  });
  return rows;
}

function changePage(delta) {
  page += delta;
  renderTable();
}

function renderTable() {
  const rowsAll = sortedRows();
  // 只看未吸附: 与 * 标记同口径 (有单价且未匹配预设官方价), 仅作用于明细表
  const rows = onlyUnsnapped
    ? rowsAll.filter(r => !isCallRow(r) && r.unit_price && !snapUnitPrice(r).snapped)
    : rowsAll;
  const totalPages = pageSize === Infinity ? 1 : Math.max(1, Math.ceil(rows.length / pageSize));
  page = Math.max(1, Math.min(page, totalPages));
  document.getElementById('table-count').textContent =
    onlyUnsnapped ? `未吸附 ${rows.length} / 共 ${rowsAll.length} 条` : `共 ${rows.length} 条`;
  document.getElementById('page-info').textContent = `${page} / ${totalPages}`;
  document.getElementById('btn-prev').disabled = page <= 1;
  document.getElementById('btn-next').disabled = page >= totalPages;

  const start = pageSize === Infinity ? 0 : (page - 1) * pageSize;
  const slice = rows.slice(start, pageSize === Infinity ? undefined : start + pageSize);
  const tbody = document.getElementById('table-body');
  tbody.innerHTML = '';
  if (!slice.length) {
    const tr = document.createElement('tr');
    tr.innerHTML = '<td colspan="9" style="text-align:center;color:var(--empty);padding:24px;">无匹配数据</td>';
    tbody.appendChild(tr);
    return;
  }
  for (const r of slice) {
    const tr = document.createElement('tr');
    tr.innerHTML = `
      <td>${String(r.bill_start).slice(0, 16)}</td>
      <td>${r.platform}</td>
      <td>${r.project}</td>
      <td>${r.model}</td>
      <td>${r.type}</td>
      <td class="num">${fmtNum(r.tokens)}${isCallRow(r) ? ' 次' : ''}</td>
      <td class="num">${fmtCost(r.cost)}</td>
      <td class="num">${priceCell(r)}</td>
      <td class="muted-cell">${String(r.source_file || '').split(',').map(s => s.trim()).filter(Boolean).join(' ')}</td>`;
    tbody.appendChild(tr);
  }
}

// ═══════════════════════════════════════════
// 事件绑定
// ═══════════════════════════════════════════
// 表头排序
document.querySelectorAll('th[data-k]').forEach(th => {
  th.addEventListener('click', () => {
    const k = th.dataset.k;
    if (sortKey === k) sortDir *= -1;
    else { sortKey = k; sortDir = -1; }
    document.querySelectorAll('th .arrow').forEach(a => a.remove());
    const arrow = document.createElement('span');
    arrow.className = 'arrow';
    arrow.textContent = sortDir === -1 ? ' ↓' : ' ↑';
    th.appendChild(arrow);
    page = 1;
    renderTable();
  });
});

// 趋势粒度切换
document.querySelectorAll('#tabs-gran button').forEach(btn => {
  btn.addEventListener('click', () => {
    document.querySelectorAll('#tabs-gran button').forEach(b => b.classList.remove('active'));
    btn.classList.add('active');
    trendGran = btn.dataset.g;
    renderTrend();
  });
});

// 构成堆叠 / 每日用量指标切换 (Token / 费用)
[['tabs-stack', 'stack', renderStack], ['tabs-usage', 'usage', renderUsageTrend]].forEach(([tabsId, key, render]) => {
  document.querySelectorAll('#' + tabsId + ' button').forEach(btn => {
    btn.addEventListener('click', () => {
      document.querySelectorAll('#' + tabsId + ' button').forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      chartMetric[key] = btn.dataset.m;
      render();
    });
  });
});

// 明细表: 只看未吸附 (切换后重置到第一页)
document.getElementById('f-unsnapped').addEventListener('change', e => {
  onlyUnsnapped = e.target.checked;
  page = 1;
  renderTable();
});

// 明细表: 每页条数 ("全部" = 不分页)
document.getElementById('f-page-size').addEventListener('change', e => {
  pageSize = e.target.value === 'all' ? Infinity : Number(e.target.value);
  page = 1;
  renderTable();
});

// 快速区间预设: 以数据中最晚日期为基准向前推; 默认 近1月
function fmtDate(d) {
  const p = n => String(n).padStart(2, '0');
  return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate());
}

function maxBillDate() {
  return ROWS.reduce((m, r) => {
    const d = String(r.bill_start).slice(0, 10);
    return d > m ? d : m;
  }, '');
}

function markPreset(range) {
  document.querySelectorAll('#quick-presets .preset').forEach(b => {
    b.classList.toggle('active', b.dataset.range === range);
  });
}

function applyPreset(range) {
  if (range === 'all') {  // 全部: 清空日期区间
    document.getElementById('f-start').value = '';
    document.getElementById('f-end').value = '';
    markPreset(range);
    applyFilters();
    return;
  }
  const maxDate = maxBillDate();
  if (!maxDate) { markPreset(range); return; }
  const d = new Date(maxDate + 'T00:00:00');
  if (range === '7d') {
    d.setDate(d.getDate() - 7);
  } else {
    const months = { '1m': 1, '3m': 3, '6m': 6, '1y': 12 }[range] || 1;
    d.setMonth(d.getMonth() - months);
  }
  d.setDate(d.getDate() + 1);  // 补回端点, 区间恰好 N 天/月
  document.getElementById('f-start').value = fmtDate(d);
  document.getElementById('f-end').value = maxDate;
  markPreset(range);
  applyFilters();
}

document.querySelectorAll('#quick-presets .preset').forEach(btn => {
  btn.addEventListener('click', () => applyPreset(btn.dataset.range));
});

// 筛选: 下拉/日期即时生效, 关键词回车或点按钮
['f-start', 'f-end', 'f-platform', 'f-project', 'f-model', 'f-type'].forEach(id => {
  document.getElementById(id).addEventListener('change', () => {
    if (id === 'f-start' || id === 'f-end') markPreset(null);  // 手动改日期取消预设高亮
    applyFilters();
  });
});
document.getElementById('f-keyword').addEventListener('keydown', e => {
  if (e.key === 'Enter') applyFilters();
});
document.getElementById('btn-apply').addEventListener('click', applyFilters);
document.getElementById('btn-reset').addEventListener('click', resetFilters);

window.addEventListener('resize', () => {
  Object.values(charts).forEach(c => c.resize());
  renderUsageTrend(); // 图例换行数 / 底部留白随容器宽度变化, 需重算
  renderAvgPrice();
});

// ═══════════════════════════════════════════
// 初始化
// ═══════════════════════════════════════════
function renderAll() {
  renderSummary();
  renderCharts();
  renderTable();
}
buildOptions('f-platform', 'platform');
buildOptions('f-project', 'project');
buildOptions('f-model', 'model');
buildOptions('f-type', 'type');
// 主题: 头部脚本已按 (手动选择 → 系统偏好) 定好属性, 这里同步 JS 状态与按钮文案;
// 必须在首次渲染图表之前, 否则图表实例会按默认主题创建
setTheme(document.documentElement.dataset.theme);
document.getElementById('btn-theme').addEventListener('click', toggleTheme);
applyPreset('1m');  // 初始默认区间: 近1月

// ═══════════════════════════════════════════
// 测试钩子: 纯函数 (仅浏览器环境暴露)
// ═══════════════════════════════════════════
// 这些函数只依赖入参 (typeStackGroups 不传参时用当前筛选结果) 或 DATA 常量, 不碰 DOM,
// 供 tools/report_check 或后续单测直接取用, 避免只能整段脚本跑。
if (typeof window !== 'undefined') {
  window.__reportTest = {
    bucketIndex, bucketType, snapUnitPrice, officialPrice, isCallRow,
    groupSum, aggregateByDate, periodKey, periodSum, typeStackGroups, dailyUsageGroups,
    niceAxis, fmtRateSeq, priceCell,
    fmtNum, fmtCost, fmtCost2, fmtTokensM, fmtMetric,
  };
}
