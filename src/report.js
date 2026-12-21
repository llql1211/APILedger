/**
 * APILedger - 报告前端逻辑
 *
 * 由 report.py 在生成报告时注入 report_template.html 的 <script> 块 (替换模板里的
 * JS 占位符), 生成的 HTML 仍是单文件自包含。模板只管 HTML/CSS 与数据占位, 本文件管:
 *   - 主题切换与 ECharts 主题注册
 *   - 汇总卡片 / 趋势 / 模型对比 / 项目排序 / 按次调用工具排序 / 构成堆叠 /
 *     每日用量 / 每日平台用量 / 每日均价 图表
 *   - 筛选、明细表排序与翻页
 *
 * 依赖同一 script 块内先声明的 DATA / PALETTE 与 echarts (配色由 report.py 注入)。
 * 校验: `node --check src/report.js` 查语法, `pixi run check-report` 跑数据口径。
 */

// ═══════════════════════════════════════════
// 主题 (浅色 / 暗色)
// ═══════════════════════════════════════════
// 图表文字与图例由 ECharts 画在 canvas 像素里, 浏览器/扩展的"强制暗色"只反色 DOM, 反色不到
// 画布 → 与其跟它对着干, 不如自带一套暗色配色。DOM 配色走 CSS 变量 (:root[data-theme="dark"]),
// 图表配色走注入的 PALETTE: 两者色值都来自 report.py 的 THEMES 单一来源 (本文件不硬编码颜色),
// 坐标轴/图例/tooltip 等通用样式由 registerTheme 从 PALETTE 派生。
// 注意: 主题在 echarts.init 时绑定, 切换主题必须销毁实例重建 (见 toggleTheme)。
if (typeof echarts !== 'undefined' && echarts.registerTheme) {
  // 浅色沿用 ECharts 默认坐标轴/图例/tooltip 配色 (保持原观感), 只显式给画布底
  // (与卡片同色): 画布透明时, 一旦 DOM 被外部工具暗化就会压住图内文字
  echarts.registerTheme('apiLedgerLight', { backgroundColor: PALETTE.light.canvas });
  const DARK_PALETTE = PALETTE.dark;
  const AXIS_DARK = {
    axisLine: { lineStyle: { color: DARK_PALETTE.border } },
    axisTick: { lineStyle: { color: DARK_PALETTE.border } },
    axisLabel: { color: DARK_PALETTE.muted },
    // 网格线与坐标轴文字同色 (顶部/底部日期文字颜色), 线性轴与对数轴保持一致
    splitLine: { lineStyle: { color: DARK_PALETTE.muted } },
    nameTextStyle: { color: DARK_PALETTE.muted },
  };
  echarts.registerTheme('apiLedgerDark', {
    backgroundColor: DARK_PALETTE.canvas,
    color: DARK_PALETTE.series,        // 未显式指定颜色的系列兜底
    // logAxis 与 valueAxis 分开注册: 否则对数轴回退到 ECharts 默认浅色主题 (白网格线)
    categoryAxis: AXIS_DARK, valueAxis: AXIS_DARK, logAxis: AXIS_DARK,
    legend: { textStyle: { color: DARK_PALETTE.text } },
    tooltip: {
      backgroundColor: DARK_PALETTE.tooltipBg, borderColor: DARK_PALETTE.border,
      textStyle: { color: DARK_PALETTE.text },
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
// WorkBuddy 独立积分库数据 (来自 DATA.workbuddyCredits; 默认关闭, 不读积分库)
const WB_CREDITS_ENABLED = !!(DATA.workbuddyCredits && DATA.workbuddyCredits.enabled);
const WB_CREDITS = WB_CREDITS_ENABLED ? (DATA.workbuddyCredits.records || []) : [];
let filteredCredits = WB_CREDITS;  // 当前筛选后的积分行 (不参与类型筛选)
let creditFeeRows = ROWS;          // 费用分子: 当前筛选但不含类型筛选
let page = 1;
let sortKey = null;           // null = 默认复合排序 (平台→项目→日期)
let sortDir = -1;
let pageSize = 30;            // 明细表每页条数 (Infinity = 全部)

// 图表实例与指标状态
const charts = {};
const chartMetric = { stack: 'tokens', usage: 'tokens', platformUsage: 'tokens' };  // 可切换指标: 构成堆叠 / 每日用量
let trendGran = '日';
let priceAxisScale = 'value';  // 均价图纵轴刻度: value 线性 (默认, 读数更准) / log 对数 (看相对变化)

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

// token 用量自适应单位 (参考 DSH-Cost 的 compactTokens): ≥1M → M(3 位), ≥1K → K(1 位),
// 其余用整数。不再一律折算成 M + 3 位小数, 小用量不会塌成 "0.000 M"。
const TOKEN_UNITS = [
  { min: 1e6, div: 1e6, suffix: 'M', decimals: 3 },
  { min: 1e3, div: 1e3, suffix: 'K', decimals: 1 },
  { min: 0, div: 1, suffix: '', decimals: 0 },
];
function tokenUnit(v) {
  const n = Math.abs(Number(v) || 0);
  return TOKEN_UNITS.find(u => n >= u.min) || TOKEN_UNITS[TOKEN_UNITS.length - 1];
}
function fmtTokens(v) {
  const u = tokenUnit(v);
  const n = Number(v) / u.div;
  const text = u.suffix
    ? n.toLocaleString('zh-CN', { minimumFractionDigits: u.decimals, maximumFractionDigits: u.decimals })
    : fmtNum(n);
  return text + (u.suffix ? ' ' + u.suffix : '');
}
// 数轴单位随数据量级自适应: 名称与刻度用同一个单位, 避免 tooltip 写 "500" 而数轴写 "0.0005 M"
function tokenAxis(values) {
  let max = 0;
  for (const v of values) {
    const n = Math.abs(Number(v) || 0);
    if (n > max) max = n;
  }
  const u = tokenUnit(max);
  return {
    name: 'Tokens' + (u.suffix ? '(' + u.suffix + ')' : ''),
    formatter: x => (Number(x) / u.div).toLocaleString('zh-CN', { maximumFractionDigits: u.decimals }),
  };
}
// 图表/卡片中的 tokens 展示自适应单位; 费用仍保留 4 位 (表格内明细用)
function fmtMetric(v, metric) { return metric === 'cost' ? fmtCost(v) : fmtTokens(v); }

// 按次计量行 (网页搜索 / 网页抓取 / OCR / 生图 ...): tokens 列是调用次数或张数
function isCallRow(row) { return !!row && row.unit === 'call'; }

// 实时单价 = 金额 / 用量; token 行换算成 元/百万 tokens, call 行是 元/次(张)。
// 单价不入库, 全部按当前行的 cost / tokens 现算 (无用量时为 0)。
function effectiveUnitPrice(row) {
  const tokens = Number(row && row.tokens || 0);
  if (!(tokens > 0)) return 0;
  const cost = Number(row && row.cost || 0);
  return isCallRow(row) ? cost / tokens : cost * 1_000_000 / tokens;
}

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

// 单价展示精度: 默认 2 位小数, 折算产生的微小误差自动吸附 (2.0001 → ¥2.00);
// 只有第 3 位小数确实是有效数字时才保留 3 位 (0.115 → ¥0.115)。
// 金额/用量折算的误差随价格量级放大, 容差取价格的 0.2% (下限 0.001),
// 保证小额三位单价不被吞掉、大额单价的千分位噪声不误显示为有效数字。
function fmtPrice(v) {
  const n = Number(v) || 0;
  const r2 = Math.round(n * 100) / 100;
  const tol = Math.max(0.001, Math.abs(n) * 0.002);
  const digits = Math.abs(n - r2) <= tol ? 2 : 3;
  return '¥' + n.toLocaleString('zh-CN', { minimumFractionDigits: digits, maximumFractionDigits: digits });
}

// ￥/积分 汇率展示: 按量级保留 2~5 位小数 (避免 0.0000 或过长小数)
function fmtCreditRate(v) {
  const n = Number(v) || 0;
  if (!(n > 0)) return '0';
  if (n >= 100) return n.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  if (n >= 1) return n.toLocaleString('zh-CN', { minimumFractionDigits: 4, maximumFractionDigits: 4 });
  return n.toLocaleString('zh-CN', { minimumFractionDigits: 5, maximumFractionDigits: 5 });
}

// 明细表单价单元格: 实时计算 (金额/用量, 元/百万 tokens); 按次计费行仍显示 "-"
function priceCell(row) {
  if (isCallRow(row)) return '-';
  const v = effectiveUnitPrice(row);
  if (!v) return '-';
  return fmtPrice(v);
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

// 按平台×模型分组, 类型归并到三桶 (缓存输入/输入/输出), 同时累计 tokens 与费用
// 排序固定按 token 消耗量取 Top-15, 切换 token/费用 指标不改变模型顺序
// priceCost: Σ(每行实时单价 × tokens) = Σ费用 × 1e6, 供加权均价 (元/1M tokens)
// 不逐明细记录价格档位 (无需按日期排序); 均价一律由聚合后的费用/用量折算
// rowsArg 缺省用当前筛选结果 (filtered), 传入则按给定行计算 → 便于单测
function typeStackGroups(rowsArg) {
  const map = new Map();  // label -> { label, tokens: Map, cost: Map, tokenTotal, costTotal, priceCost }
  // 按次计费项没有 1M tokens 口径 → 不进入构成对比
  const rows = (rowsArg || filtered).filter(r => !isCallRow(r));
  for (const r of rows) {
    const label = r.platform ? `${r.platform} · ${r.model || '(空)'}` : (r.model || '(空)');
    let g = map.get(label);
    if (!g) {
      g = { label, tokens: new Map(), cost: new Map(), tokenTotal: 0, costTotal: 0, priceCost: 0 };
      map.set(label, g);
    }
    const tokens = Number(r.tokens || 0);
    const bucket = bucketType(r.type);
    g.tokens.set(bucket, (g.tokens.get(bucket) || 0) + tokens);
    g.cost.set(bucket, (g.cost.get(bucket) || 0) + Number(r.cost || 0));
    g.tokenTotal += tokens;
    g.costTotal += Number(r.cost || 0);
    g.priceCost += effectiveUnitPrice(r) * tokens;
  }
  return [...map.values()]
    .filter(g => g.tokenTotal > 0 || g.costTotal > 0)
    .sort((a, b) => b.tokenTotal - a.tokenTotal)
    .slice(0, 15);
}

// 每日 × 分组用量: [{ label, tokenTotal, costTotal, daily: Map(date -> {tokens, cost}) }]
// 口径与 typeStackGroups 一致 (排除按次计费行); 顺序固定按 token 总量降序, 切到费用也不重排;
// Top-15 也按 token 取。labelOf 决定按什么分组 (平台·模型 / 平台)。
function dailyUsageGroupsBy(rowsArg, labelOf) {
  const map = new Map();
  const rows = [...(rowsArg || filtered)].filter(r => !isCallRow(r));
  for (const r of rows) {
    const d = String(r.bill_start).slice(0, 10);
    if (!d) continue;
    const label = labelOf(r);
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

// 每日 × 平台·模型用量 (用于「每日模型用量变化趋势」), 同模型跨平台分列
function dailyUsageGroups(rowsArg) {
  return dailyUsageGroupsBy(rowsArg, r =>
    r.platform ? `${r.platform} · ${r.model || '(空)'}` : (r.model || '(空)'));
}

// 每日 × 平台用量 (用于「每日平台用量变化趋势」), 按平台汇总全部模型
function dailyPlatformUsageGroups(rowsArg) {
  return dailyUsageGroupsBy(rowsArg, r => r.platform || '(空)');
}

// 按项目聚合: tokens 只统计 token 计量行, cost 含全部行 (按次调用也是项目支出)。
// 返回 [{ name, tokens, cost }], 未排序; 由渲染函数按当前排序指标排序。
function projectGroups(rowsArg) {
  const map = new Map();
  for (const r of (rowsArg || filtered)) {
    const name = r.project || '(空)';
    let g = map.get(name);
    if (!g) {
      g = { name, tokens: 0, cost: 0 };
      map.set(name, g);
    }
    if (!isCallRow(r)) g.tokens += Number(r.tokens || 0);
    g.cost += Number(r.cost || 0);
  }
  return [...map.values()].filter(g => g.tokens > 0 || g.cost > 0);
}

// 按平台聚合: tokens 只统计 token 计量行, cost 含全部行 (按次调用也是平台支出)。
function platformGroups(rowsArg) {
  const map = new Map();
  for (const r of (rowsArg || filtered)) {
    const name = r.platform || '(空)';
    let g = map.get(name);
    if (!g) {
      g = { name, tokens: 0, cost: 0 };
      map.set(name, g);
    }
    if (!isCallRow(r)) g.tokens += Number(r.tokens || 0);
    g.cost += Number(r.cost || 0);
  }
  return [...map.values()].filter(g => g.tokens > 0 || g.cost > 0);
}

// ── WorkBuddy 积分相关纯函数 ──
// 范围: 仅 WorkBuddy 平台; 费用分子来自 api_records (等价账单, token 行),
// 积分分母来自独立积分库 (网页用量明细, 按日聚合)。
// 不参与类型筛选 (调用方传入的 rows 已排除类型筛选, 这里再按平台过滤)。
function workbuddyTokenRows(rowsArg) {
  return (rowsArg || creditFeeRows).filter(
    r => (r.platform || '') === 'Workbuddy' && !isCallRow(r));
}

function workbuddyCreditRows(rowsArg) {
  return (rowsArg || filteredCredits).filter(
    c => (c.platform || '') === 'Workbuddy');
}

// 汇率 = 当日等价费用 ÷ 当日网页积分 (仅积分 > 0 的日×模型产生点, 否则 null 断线)
// 返回 { dates, lines: [{ name, data, costs, credits }], overall }
function creditRateLines(tokenRowsArg, creditRowsArg) {
  const tokenRows = workbuddyTokenRows(tokenRowsArg);
  const creditRows = workbuddyCreditRows(creditRowsArg);
  const dateSet = new Set();
  const costBy = new Map();      // model -> Map(date -> cost)
  const creditsBy = new Map();   // model -> Map(date -> credits)
  for (const r of tokenRows) {
    const d = String(r.bill_start || r.date || '').slice(0, 10);
    if (!d) continue;
    const m = r.model || '(空)';
    if (!costBy.has(m)) costBy.set(m, new Map());
    const byDate = costBy.get(m);
    byDate.set(d, (byDate.get(d) || 0) + Number(r.cost || 0));
    dateSet.add(d);
  }
  for (const c of creditRows) {
    const d = String(c.date || c.bill_start || '').slice(0, 10);
    if (!d) continue;
    const m = c.model || '(空)';
    if (!creditsBy.has(m)) creditsBy.set(m, new Map());
    const byDate = creditsBy.get(m);
    byDate.set(d, (byDate.get(d) || 0) + Number(c.credits || 0));
    dateSet.add(d);
  }
  const dates = [...dateSet].sort();
  const modelNames = new Set([...costBy.keys(), ...creditsBy.keys()]);
  const lines = [];
  for (const name of modelNames) {
    const costs = dates.map(d => (costBy.get(name) || new Map()).get(d) || 0);
    const credits = dates.map(d => (creditsBy.get(name) || new Map()).get(d) || 0);
    if (!credits.some(v => v > 0)) continue;   // 无积分模型不产生汇率线
    lines.push({
      name, costs, credits,
      data: dates.map((_, i) => credits[i] > 0 ? costs[i] / credits[i] : null),
    });
  }
  lines.sort((a, b) => {
    const ca = a.costs.reduce((s, v) => s + v, 0);
    const cb = b.costs.reduce((s, v) => s + v, 0);
    return cb - ca;
  });
  // WorkBuddy 总体线: Σ费用 / Σ积分 (不是各模型汇率平均)
  const overallCosts = dates.map(d => {
    let sum = 0;
    for (const m of modelNames) sum += (costBy.get(m) || new Map()).get(d) || 0;
    return sum;
  });
  const overallCredits = dates.map(d => {
    let sum = 0;
    for (const m of modelNames) sum += (creditsBy.get(m) || new Map()).get(d) || 0;
    return sum;
  });
  const overall = {
    name: 'WorkBuddy 总体', costs: overallCosts, credits: overallCredits,
    data: dates.map((_, i) => overallCredits[i] > 0
      ? overallCosts[i] / overallCredits[i] : null),
  };
  return { dates, lines, overall };
}

// 各模型 Token / 积分占比 (WorkBuddy 范围内), 按 Token 降序
function creditShareGroups(tokenRowsArg, creditRowsArg) {
  const tokenRows = workbuddyTokenRows(tokenRowsArg);
  const creditRows = workbuddyCreditRows(creditRowsArg);
  const map = new Map();
  const get = (project, name) => {
    const k = JSON.stringify([project || '', name || '(空)']);
    if (!map.has(k)) map.set(k, { key: k, name: name || '(空)', label: '', tokens: 0, credits: 0 });
    return map.get(k);
  };
  for (const r of tokenRows) get(r.project, r.model).tokens += Number(r.tokens || 0);
  for (const c of creditRows) get(c.project, c.model).credits += Number(c.credits || 0);
  // 展示名: 有相同模型名子集 (如 F 与 F-子集同时出现) 时带项目前缀区分, 否则只用模型名
  const names = [...new Set([...map.values()].map(g => g.name))];
  for (const g of map.values()) {
    const project = JSON.parse(g.key)[0];
    const clash = names.some(n => n !== g.name && (n.includes(g.name) || g.name.includes(n))) && project;
    g.label = clash ? project + ' · ' + g.name : g.name;
  }
  return [...map.values()]
    .filter(g => g.tokens > 0 || g.credits > 0)
    .sort((a, b) => (b.tokens - a.tokens) || (b.credits - a.credits));
}

// 按按次调用工具 (type) 聚合: 次数 = tokens 列 (按次计费行存的是次数), 费用 = cost。
// models 记录各工具模型明细, 供 tooltip 展示; 返回未排序的分组。
function callToolGroups(rowsArg) {
  const map = new Map();
  for (const r of (rowsArg || filtered).filter(isCallRow)) {
    const name = r.type || r.model || '(空)';
    let g = map.get(name);
    if (!g) {
      g = { name, count: 0, cost: 0, models: new Map() };
      map.set(name, g);
    }
    const n = Number(r.tokens || 0);
    const cost = Number(r.cost || 0);
    g.count += n;
    g.cost += cost;
    const model = r.model || '(空)';
    const m = g.models.get(model) || { count: 0, cost: 0 };
    m.count += n;
    m.cost += cost;
    g.models.set(model, m);
  }
  return [...map.values()].filter(g => g.count > 0 || g.cost > 0);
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
  el.style.height = '';   // 恢复 .chart 默认高度, 避免沿用上一次动态高度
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

// 横向条形图的类目行数随筛选变化: 以 .chart 默认高度为下限, 按行数向下拉伸。
// 两个类目图 (模型对比 / 构成对比) 的 grid 上下留白都是 60px (top 20 + bottom 40)。
const CHART_MIN_HEIGHT = 320;
// 模型对比图每个类目有两根条 (Tokens / 费用), 行距取大一些
const CHART_ROW_HEIGHT = 36;
const CHART_GRID_VPAD = 60;
function fitChartHeight(el, chartId, rowCount) {
  const h = Math.max(CHART_MIN_HEIGHT, rowCount * CHART_ROW_HEIGHT + CHART_GRID_VPAD);
  el.style.height = h + 'px';
  if (charts[chartId]) charts[chartId].resize();
}

// 模型对比 / 构成对比在图表网格中同一行, 两张图取相同的类目行数(较大值)定高,
// 避免右侧图把卡片撑高后, 左侧图仍按较少的模型行数挤在上半部分。
function pairedClassRowCount() {
  const tokenRows = filtered.filter(r => !isCallRow(r));
  const modelCount = new Set(tokenRows.map(r => r.model || '(空)')).size;
  return Math.max(modelCount, typeStackGroups().length);
}

// 项目排序 / 按次调用工具并排成一行, 取两者类目行数的较大值定高。
function pairedProjectCallRowCount() {
  return Math.max(projectGroups().length, callToolGroups().length);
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
  document.getElementById('c-tokens').textContent = fmtTokens(totalTokens);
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
  const series = [
    {
      name: '费用', type: 'bar', data: costVals, barMaxWidth: 28,
      itemStyle: { color: P.cost, borderRadius: [4, 4, 0, 0] },
    },
    {
      name: 'Tokens', type: 'line', yAxisIndex: 1, data: tokenVals, smooth: true,
      itemStyle: { color: P.tokens }, areaStyle: { opacity: 0.08 },
    },
  ];
  const tokAxis = tokenAxis(tokenVals.filter(v => v != null));
  const yAxis = [
    { type: 'value', name: '费用(¥)', axisLabel: { fontSize: 10 } },
    { type: 'value', name: tokAxis.name, splitLine: { show: false },
      axisLabel: { fontSize: 10, formatter: tokAxis.formatter } },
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
            v = fmtTokens(p.value);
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
function renderModelBar(pairedRows) {
  const el = document.getElementById('chart-model');
  if (!filtered.length) { showEmpty(el, '当前筛选无数据'); return; }
  // 按次计费项不参与模型构成对比
  const tokenRows = filtered.filter(r => !isCallRow(r));
  if (!tokenRows.length) { showEmpty(el, '当前筛选无 Tokens 数据'); return; }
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
  fitChartHeight(el, 'model', Math.max(rows.length, pairedRows || 0));
  const chart = getChart('model', el);
  if (!chart) return;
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
             + 'Tokens: ' + fmtTokens(g.tokens) + ' (' + tp + '%)<br>'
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
                 formatter: p => fmtTokens(rows[p.dataIndex].tokens), fontSize: 10 },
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

// ── 项目 Token / 费用排序: 每项目两根横向条 (上 Token 下费用), 横轴为占总量百分比;
// 项目固定按 Token 总量降序 (与模型对比图口径一致) ──
function renderProjectBar(pairedRows) {
  const el = document.getElementById('chart-project');
  if (!filtered.length) { showEmpty(el, '当前筛选无数据'); return; }
  const groups = projectGroups();
  if (!groups.length) { showEmpty(el, '当前筛选无数据'); return; }
  groups.sort((a, b) => (b.tokens - a.tokens) || (b.cost - a.cost));
  const totalTokens = groups.reduce((s, g) => s + g.tokens, 0);
  const totalCost = groups.reduce((s, g) => s + g.cost, 0);
  // 类目轴 index 0 在最下方 → 反转使排序最前的项目在最上
  const rows = [...groups].reverse();
  fitChartHeight(el, 'project', Math.max(rows.length, pairedRows || 0));
  const chart = getChart('project', el);
  if (!chart) return;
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
             + 'Tokens: ' + fmtTokens(g.tokens) + ' (' + tp + '%)<br>'
             + '费用: ' + fmtCost2(g.cost) + ' (' + cp + '%)';
      },
    },
    grid: { left: 130, right: 110, top: 20, bottom: 40 },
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
                 formatter: p => fmtTokens(rows[p.dataIndex].tokens), fontSize: 10 },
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

// ── 各平台 Token / 费用对比: 每平台两根横向条 (上 Token 下费用), 横轴为占总量百分比;
// 平台固定按 Token 总量降序; Token 只统计 token 计量行, 费用含按次调用 ──
function renderPlatformBar(pairedRows) {
  const el = document.getElementById('chart-platform-bar');
  if (!filtered.length) { showEmpty(el, '当前筛选无数据'); return; }
  const groups = platformGroups();
  if (!groups.length) { showEmpty(el, '当前筛选无数据'); return; }
  groups.sort((a, b) => (b.tokens - a.tokens) || (b.cost - a.cost));
  const totalTokens = groups.reduce((s, g) => s + g.tokens, 0);
  const totalCost = groups.reduce((s, g) => s + g.cost, 0);
  // 类目轴 index 0 在最下方 → 反转使 Token 最多的平台在最上
  const rows = [...groups].reverse();
  fitChartHeight(el, 'platformBar', Math.max(rows.length, pairedRows || 0));
  const chart = getChart('platformBar', el);
  if (!chart) return;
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
             + 'Tokens: ' + fmtTokens(g.tokens) + ' (' + tp + '%)<br>'
             + '费用: ' + fmtCost2(g.cost) + ' (' + cp + '%)';
      },
    },
    grid: { left: 130, right: 110, top: 20, bottom: 40 },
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
                 formatter: p => fmtTokens(rows[p.dataIndex].tokens), fontSize: 10 },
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

// ── 按次调用工具 费用 / 次数排序: 每工具两根横向条 (上费用下次数), 横轴为占总量百分比;
// 工具按 type (网页搜索 / 网页抓取 / OCR识别 / 图片生成) 汇总, 固定按费用降序 ──
function renderCallBar(pairedRows) {
  const el = document.getElementById('chart-call');
  if (!filtered.length) { showEmpty(el, '当前筛选无数据'); return; }
  const groups = callToolGroups();
  if (!groups.length) { showEmpty(el, '当前筛选无按次调用数据'); return; }
  groups.sort((a, b) => (b.cost - a.cost) || (b.count - a.count));
  const totalCount = groups.reduce((s, g) => s + g.count, 0);
  const totalCost = groups.reduce((s, g) => s + g.cost, 0);
  const rows = [...groups].reverse();
  fitChartHeight(el, 'call', Math.max(rows.length, pairedRows || 0));
  const chart = getChart('call', el);
  if (!chart) return;
  chart.setOption({
    legend: { bottom: 0 },
    tooltip: {
      trigger: 'item', axisPointer: { type: 'shadow' },
      formatter: p => {
        const g = rows[p.dataIndex];
        if (!g) return '';
        const cp = totalCost ? (g.cost / totalCost * 100).toFixed(2) : '0.00';
        const np = totalCount ? (g.count / totalCount * 100).toFixed(2) : '0.00';
        let s = '<b>' + g.name + '</b><br>'
              + '费用: ' + fmtCost(g.cost) + ' (' + cp + '%)<br>'
              + '次数: ' + fmtNum(g.count) + ' 次 (' + np + '%)';
        if (g.models.size > 1) {
          const parts = [...g.models.entries()]
            .sort((a, b) => b[1].count - a[1].count)
            .map(([m, x]) => m + ' ' + fmtNum(x.count) + ' 次'
              + (x.cost ? ' / ' + fmtCost(x.cost) : ''));
          s += '<br><span style="color:' + P.tipMuted + '">' + parts.join(' · ') + '</span>';
        }
        return s;
      },
    },
    grid: { left: 130, right: 120, top: 20, bottom: 40 },
    xAxis: (() => {
      const maxPct = rows.reduce((m, g) =>
        Math.max(m, totalCost ? g.cost / totalCost * 100 : 0,
                     totalCount ? g.count / totalCount * 100 : 0), 0);
      const a = niceAxis(maxPct);
      return { type: 'value', max: a.max, interval: a.interval,
               axisLabel: { formatter: '{value}%', fontSize: 10 } };
    })(),
    yAxis: { type: 'category', data: rows.map(g => g.name), axisLabel: { fontSize: 10 } },
    series: [
      {
        name: '费用', type: 'bar',
        data: rows.map(g => totalCost ? g.cost / totalCost * 100 : 0),
        itemStyle: { color: P.cost, borderRadius: [0, 4, 4, 0] },
        barMaxWidth: 12,
        label: { show: true, position: 'right', color: P.label,
                 formatter: p => fmtCost(rows[p.dataIndex].cost), fontSize: 10 },
      },
      {
        name: '次数', type: 'bar',
        data: rows.map(g => totalCount ? g.count / totalCount * 100 : 0),
        itemStyle: { color: P.call, borderRadius: [0, 4, 4, 0] },
        barMaxWidth: 12,
        label: { show: true, position: 'right', color: P.label,
                 formatter: p => fmtNum(rows[p.dataIndex].count) + ' 次', fontSize: 10 },
      },
    ],
  }, true);
}

// ── 模型构成对比: 平台×模型 100% 堆叠条形图 ──
function renderStack(pairedRows) {
  const el = document.getElementById('chart-stack');
  const metric = chartMetric.stack;
  const groups = typeStackGroups();
  if (!groups.length) { showEmpty(el, '当前筛选无数据'); return; }
  fitChartHeight(el, 'stack', Math.max(groups.length, pairedRows || 0));
  const chart = getChart('stack', el);
  if (!chart) return;

  const bucketMap = metric === 'cost' ? 'cost' : 'tokens';
  const totalOf = g => metric === 'cost' ? g.costTotal : g.tokenTotal;
  // 均价 (元/1M tokens): Σ(每行实时单价 × tokens) / Σtokens = 总费用 × 1e6 / 总 tokens,
  // 无用量或金额为 0 的行不参与均价计算
  const avgRateText = g => {
    if (!g.tokenTotal) return '';
    const rate = g.priceCost / g.tokenTotal;
    return '¥' + rate.toLocaleString('zh-CN', { minimumFractionDigits: 3, maximumFractionDigits: 3 }) + '/M';
  };
  // 单类型加权均价: 该类型 Σ费用 / Σtokens × 1e6, 保留 2 位小数。用聚合后的费用与用量,
  // 不按明细逐档展示单价变化 ("¥2→¥5"); 无用量时不显示。
  const typeRateText = (g, type) => {
    if (!g) return '';
    const tokens = g.tokens.get(type) || 0;
    if (!(tokens > 0)) return '';
    const rate = (g.cost.get(type) || 0) * 1_000_000 / tokens;
    return '¥' + rate.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 }) + '/M';
  };
  // 行内最顶端的非零段右侧显示模型整体均价标签 (只在该段处标注一次)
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
          const rate = typeRateText(g, p.seriesName);
          if (rate) s += ' <span style="color:' + P.tipMuted + '">· ' + rate + '</span>';
        }
        return s;
      },
    },
    legend: { bottom: 0 },
    grid: { left: 130, right: 120, top: 20, bottom: 40 },
    xAxis: { type: 'value', max: 100, axisLabel: { formatter: '{value}%', fontSize: 10 } },
    yAxis: { type: 'category', data: labels, axisLabel: { fontSize: 10 } },
    series,
  }, true);
}

// 估算平铺图例 (legend.type='plain') 在给定容器宽度下会占几行。
// ECharts 会按容器宽度自动换行, 行数估少了 → grid.bottom 不够 → 45° 日期标签被图例压住。
// 用 canvas 量文字真实宽度 (模型名长短差异很大, 固定按 170px/项估会严重低估),
// 逐项模拟换行; 图标+文字间隔按 34px、项间距按 legend.itemGap(10) 计。
function legendRowCount(names, width, fontSize) {
  const fs = fontSize || 11;
  const available = Math.max(1, (width || 900) - 16);   // 留一点边距, 宁可多估一行
  let ctx = null;
  try {
    const cv = document.createElement('canvas');
    ctx = cv.getContext && cv.getContext('2d');
    if (ctx) ctx.font = fs + 'px "Microsoft YaHei", "PingFang SC", sans-serif';
  } catch (e) { ctx = null; }
  const textWidth = name => ctx
    ? ctx.measureText(String(name)).width
    : String(name).length * fs * 0.8;
  let rows = 1, used = 0;
  for (const name of names) {
    const iw = textWidth(name) + 34;
    const add = used ? 10 + iw : iw;
    if (used && used + add > available) { rows++; used = iw; }
    else used += add;
  }
  return rows;
}

// ── 每日用量变化趋势: 按日 × 分组堆叠柱形图 (Token / 费用切换) ──
// 堆叠顺序自下而上即 series 顺序 → Token 用量最多的分组在底层, 少的在上; 分组顺序固定
// 按总 Token 排, 切费用不重排。按次计费行不参与。
function renderDailyUsage(elId, chartId, metricKey, groupsFn) {
  const el = document.getElementById(elId);
  const metric = chartMetric[metricKey];
  if (!filtered.length) { showEmpty(el, '当前筛选无数据'); return; }
  const tokenRows = filtered.filter(r => !isCallRow(r));
  if (!tokenRows.length) { showEmpty(el, '当前筛选无 Tokens 数据'); return; }
  const groups = groupsFn(tokenRows);
  if (!groups.length) { showEmpty(el, '当前筛选无数据'); return; }
  const chart = getChart(chartId, el);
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
  const legendRows = legendRowCount(groups.map(g => g.label), el.clientWidth, 11);
  // Token 纵轴单位按「当日全部模型合计」的最大用量自适应, 与 tooltip 的 fmtTokens 同口径
  const dayTotals = dates.map(d => groups.reduce(
    (sum, g) => sum + ((g.daily.get(d) || {}).tokens || 0), 0));
  const tokAxis = tokenAxis(dayTotals);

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
    // ECharts 默认在图形元素超过 hoverLayerThreshold (3000) 时启用 hoverLayer 优化,
    // 并跳过图例悬停联动 → 元素数随 日期×模型 变化, 导致悬停模型名时其他柱有时不灰显。
    // 关闭该优化, 让 emphasis.focus='series' 的图例悬停灰显始终生效。
    hoverLayerThreshold: Infinity,
    // top 留出纵轴名称 (Tokens(K/M) / 费用(¥)) 的位置, 否则会被卡片标题压住;
    // bottom 先给 45° 的 YYYY-MM-DD 日期标签留够高度 (≈90px), 再加图例行高与间隙, 避免两者重叠
    grid: { left: 70, right: 24, top: 46, bottom: 96 + legendRows * 24 },
    xAxis: { type: 'category', data: dates, axisLabel: { rotate: 45, fontSize: 10 } },
    yAxis: {
      type: 'value', name: metric === 'cost' ? '费用(¥)' : tokAxis.name,
      axisLabel: { fontSize: 10, formatter: v => metric === 'cost'
        ? Number(v).toLocaleString('zh-CN', { maximumFractionDigits: 2 })
        : tokAxis.formatter(v) },
    },
    series,
  }, true);
}

// 每日模型用量变化趋势 / 每日平台用量变化趋势
function renderUsageTrend() {
  renderDailyUsage('chart-usage', 'usage', 'usage', dailyUsageGroups);
}
function renderPlatformUsageTrend() {
  renderDailyUsage('chart-platform-usage', 'platformUsage', 'platformUsage', dailyPlatformUsageGroups);
}

// ── 各模型每日均价曲线: 每模型一条线, 逐日展开 renderStack 的均价 ──
// y = 当日 Σ(实时单价 × tokens) / Σtokens = 当日总费用 × 1e6 / 总 tokens (元/1M tokens),
// 与「模型构成对比」的均价同口径, 只是按日拆开; 金额为 0 的记录分子分母都不计入。
// 同模型跨平台价格可能不同 → 该模型按 "平台 · 模型" 拆成多条线, 不混成一条;
// 当日该模型无记录则为空点 (线在此处断开)。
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
    const price = effectiveUnitPrice(r);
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
  const legendRows = legendRowCount(lines.map(l => l.name), el.clientWidth, 11);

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
    // bottom 必须先给 45° 的 YYYY-MM-DD 日期标签留够高度 (≈90px), 再加图例行高与间隙;
    // 之前只留 52px, 斜标签会伸进图例区域造成重叠
    grid: { left: 70, right: 30, top: 46, bottom: 96 + legendRows * 24 },
    xAxis: { type: 'category', data: dateList, axisLabel: { rotate: 45, fontSize: 10 } },
    // 纵轴刻度可在「线性 / 对数」间切换 (图上方 tab): 线性读数更准 (默认);
    // 对数对相对变化更敏感, 适合价格跨多个数量级时。
    // 注意对数轴不接受 0 → 数据保留 6 位小数, 避免极小均价被 toFixed(3) 抹成 0 而丢点。
    yAxis: { type: priceAxisScale, name: '均价(¥/M)',
             // 刻度去掉多余小数 (10 → "10", 0.5 → "0.5")
             axisLabel: { fontSize: 10,
               formatter: v => Number(v).toLocaleString('zh-CN', { maximumFractionDigits: 3 }) } },
    series: lines.map((l, i) => ({
      name: l.name, type: 'line', smooth: true, connectNulls: false,
      symbolSize: 5,
      itemStyle: { color: P.series[i % P.series.length] },
      data: dateList.map(d => {
        const g = l.byDate.get(d);
        return g && g.den ? +(g.num / g.den).toFixed(6) : null;
      }),
    })),
  }, true);
}

function renderCharts() {
  const pairedRows = pairedClassRowCount();
  const pairedProjectCallRows = pairedProjectCallRowCount();
  renderTrend();
  renderModelBar(pairedRows);
  renderProjectBar(pairedProjectCallRows);
  renderCallBar(pairedProjectCallRows);
  renderPlatformBar();
  renderStack(pairedRows);
  renderWbCreditRate();
  renderUsageTrend();
  renderWbCreditShare();
  renderPlatformUsageTrend();
  renderAvgPrice();
}

// ── WorkBuddy 积分汇率变化趋势 (￥/积分, 按日 × 模型) ──
// 仅 WorkBuddy 平台, 不参与类型筛选; 只读积分库里已开启的数据 (关闭时不创建图)
function renderWbCreditRate() {
  if (!WB_CREDITS_ENABLED) return;
  const el = document.getElementById('chart-wb-rate');
  if (!el) return;
  const { dates, lines, overall } = creditRateLines(creditFeeRows, filteredCredits);
  if (!dates.length || (!lines.length && !overall.data.some(v => v != null))) {
    showEmpty(el, '当前筛选无 WorkBuddy 积分数据');
    return;
  }
  const chart = getChart('wbRate', el);
  if (!chart) return;
  const all = [...lines, overall];
  const seriesMap = new Map(all.map(s => [s.name, s]));
  const legendRows = legendRowCount(all.map(s => s.name), el.clientWidth, 11);
  const dashFor = name => name === overall.name ? 'dashed' : 'solid';
  chart.setOption({
    tooltip: {
      trigger: 'axis',
      formatter: params => {
        const date = params[0].axisValue;
        let s = date;
        for (const p of params) {
          if (p.value == null) continue;
          const l = seriesMap.get(p.seriesName);
          const i = p.dataIndex;
          s += '<br>' + p.marker + ' ' + p.seriesName + ': ¥'
             + fmtCreditRate(p.value) + '/积分';
          if (l) {
            s += '<br><span style="color:' + P.tipMuted + '">　= '
               + fmtCost2(l.costs[i]) + ' ÷ ' + fmtNum(l.credits[i]) + ' 积分</span>';
          }
        }
        return s;
      },
    },
    legend: { bottom: 0, type: 'plain', itemGap: 10, textStyle: { fontSize: 11 } },
    grid: { left: 70, right: 30, top: 46, bottom: 96 + legendRows * 24 },
    xAxis: { type: 'category', data: dates, axisLabel: { rotate: 45, fontSize: 10 } },
    yAxis: { type: 'value', name: '汇率(¥/积分)', min: 0,
             axisLabel: { fontSize: 10,
               formatter: v => v >= 1
                 ? Number(v).toLocaleString('zh-CN', { maximumFractionDigits: 4 })
                 : v.toFixed(4) } },
    series: all.map((l, i) => ({
      name: l.name, type: 'line', smooth: true, connectNulls: false,
      symbolSize: 5,
      itemStyle: { color: P.series[i % P.series.length] },
      lineStyle: { type: dashFor(l.name) },
      data: l.data,
    })),
  }, true);
}

// ── 各模型 Token / 积分占比 (WorkBuddy 范围内, 横向双条百分比) ──
function renderWbCreditShare() {
  if (!WB_CREDITS_ENABLED) return;
  const el = document.getElementById('chart-wb-share');
  if (!el) return;
  const groups = creditShareGroups(creditFeeRows, filteredCredits);
  if (!groups.length) { showEmpty(el, '当前筛选无 WorkBuddy 数据'); return; }
  const totalTokens = groups.reduce((s, g) => s + g.tokens, 0);
  const totalCredits = groups.reduce((s, g) => s + g.credits, 0);
  const rows = [...groups].reverse();   // 类目轴 index 0 在最下方 → 反转使 Token 最多的在最上
  fitChartHeight(el, 'wbShare', rows.length);
  const chart = getChart('wbShare', el);
  if (!chart) return;
  chart.setOption({
    legend: { bottom: 0 },
    tooltip: {
      trigger: 'item', axisPointer: { type: 'shadow' },
      formatter: p => {
        const g = rows[p.dataIndex];
        if (!g) return '';
        const tp = totalTokens ? (g.tokens / totalTokens * 100).toFixed(2) : '0.00';
        const cp = totalCredits ? (g.credits / totalCredits * 100).toFixed(2) : '0.00';
        return '<b>' + g.label + '</b><br>'
             + 'Tokens: ' + fmtTokens(g.tokens) + ' (' + tp + '%)<br>'
             + '积分: ' + fmtNum(g.credits) + ' (' + cp + '%)';
      },
    },
    // 类目名为模型名 (可能很长), 左留白按最长名称估算, 避免被裁切
    grid: { left: Math.min(240, 40 + Math.max(...rows.map(g => String(g.label).length)) * 7 + 16),
            right: 80, top: 24, bottom: 40 },
    xAxis: (() => {
      const maxPct = rows.reduce((m, g) =>
        Math.max(m, totalTokens ? g.tokens / totalTokens * 100 : 0,
                     totalCredits ? g.credits / totalCredits * 100 : 0), 0);
      const a = niceAxis(maxPct);
      return { type: 'value', max: a.max, interval: a.interval,
               axisLabel: { formatter: '{value}%', fontSize: 10 } };
    })(),
    yAxis: { type: 'category', data: rows.map(g => g.label), axisLabel: { fontSize: 10 } },
    series: [
      {
        name: 'Tokens', type: 'bar',
        data: rows.map(g => totalTokens ? g.tokens / totalTokens * 100 : 0),
        itemStyle: { color: P.tokens, borderRadius: [0, 4, 4, 0] },
        barMaxWidth: 12,
        label: { show: true, position: 'right', color: P.label,
                 formatter: p => fmtTokens(rows[p.dataIndex].tokens), fontSize: 10 },
      },
      {
        name: '积分', type: 'bar',
        data: rows.map(g => totalCredits ? g.credits / totalCredits * 100 : 0),
        itemStyle: { color: P.cost, borderRadius: [0, 4, 4, 0] },
        barMaxWidth: 12,
        label: { show: true, position: 'right', color: P.label,
                 formatter: p => fmtNum(rows[p.dataIndex].credits), fontSize: 10 },
      },
    ],
  }, true);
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

  const matchRow = (r, withType) => {
    if (start && r.bill_start.slice(0, 10) < start) return false;
    if (end && r.bill_start.slice(0, 10) > end) return false;
    if (pf && r.platform !== pf) return false;
    if (pjf && r.project !== pjf) return false;
    if (mf && r.model !== mf) return false;
    if (withType && tf && r.type !== tf) return false;
    if (kw && !(r.model + r.project + r.platform + r.type).toLowerCase().includes(kw)) return false;
    return true;
  };
  // 费用分子 (WorkBuddy 汇率/占比): 不参与类型筛选
  creditFeeRows = ROWS.filter(r => matchRow(r, false));
  // 积分分母: 同一套筛选口径, 但积分行没有 type 字段 → 关键词只匹配 model/project/platform
  filteredCredits = WB_CREDITS.filter(c => {
    const d = String(c.date || '').slice(0, 10);
    if (start && d < start) return false;
    if (end && d > end) return false;
    if (pf && c.platform !== pf) return false;
    if (pjf && c.project !== pjf) return false;
    if (mf && c.model !== mf) return false;
    if (kw && !((c.model || '') + (c.project || '') + (c.platform || '')).toLowerCase().includes(kw)) return false;
    return true;
  });
  filtered = ROWS.filter(r => matchRow(r, true));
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
    if (sortKey === 'unit_price')
      return (effectiveUnitPrice(a) - effectiveUnitPrice(b)) * sortDir;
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
  const rows = sortedRows();
  const totalPages = pageSize === Infinity ? 1 : Math.max(1, Math.ceil(rows.length / pageSize));
  page = Math.max(1, Math.min(page, totalPages));
  document.getElementById('table-count').textContent = `共 ${rows.length} 条`;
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
[['tabs-stack', 'stack', renderStack], ['tabs-usage', 'usage', renderUsageTrend],
 ['tabs-platform-usage', 'platformUsage', renderPlatformUsageTrend]].forEach(([tabsId, key, render]) => {
  document.querySelectorAll('#' + tabsId + ' button').forEach(btn => {
    btn.addEventListener('click', () => {
      document.querySelectorAll('#' + tabsId + ' button').forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      chartMetric[key] = btn.dataset.m;
      render();
    });
  });
});

// 均价图纵轴刻度切换 (线性 / 对数)
document.querySelectorAll('#tabs-price button').forEach(btn => {
  btn.addEventListener('click', () => {
    document.querySelectorAll('#tabs-price button').forEach(b => b.classList.remove('active'));
    btn.classList.add('active');
    priceAxisScale = btn.dataset.s;
    renderAvgPrice();
  });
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
  renderPlatformUsageTrend();
  renderAvgPrice();
  renderWbCreditRate();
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
// WorkBuddy 积分图表开关: 关闭时移除对应卡片 (不留空态区块);
// 开启时显示卡片 (占比图放在「各平台对比」右侧的空位, 汇率图整行)
if (WB_CREDITS_ENABLED) {
  document.querySelectorAll('[data-wb-credits]').forEach(box => { box.style.display = ''; });
} else {
  document.querySelectorAll('[data-wb-credits]').forEach(box => box.remove());
}
applyPreset('1m');  // 初始默认区间: 近1月

// ═══════════════════════════════════════════
// 测试钩子: 纯函数 (仅浏览器环境暴露)
// ═══════════════════════════════════════════
// 这些函数只依赖入参 (typeStackGroups 不传参时用当前筛选结果) 或 DATA 常量, 不碰 DOM,
// 供 tools/report_check 或后续单测直接取用, 避免只能整段脚本跑。
if (typeof window !== 'undefined') {
  window.__reportTest = {
    bucketIndex, bucketType, isCallRow, effectiveUnitPrice,
    groupSum, aggregateByDate, periodKey, periodSum, typeStackGroups, dailyUsageGroups,
    dailyPlatformUsageGroups,
    projectGroups, callToolGroups, platformGroups,
    niceAxis, fmtPrice, priceCell,
    fmtNum, fmtCost, fmtCost2, fmtTokens, fmtMetric, tokenUnit, tokenAxis,
    fmtCreditRate, workbuddyTokenRows, workbuddyCreditRows,
    creditRateLines, creditShareGroups,
  };
}
