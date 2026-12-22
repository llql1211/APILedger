/**
 * APILedger - 报告公共前端逻辑
 *
 * 通用报告 (report.js) 与 WorkBuddy 专题报告 (workbuddy_report.js) 共用:
 *   - 浅色 / 暗色主题注册与切换
 *   - 数字 / 金额 / Token 单位格式化
 *   - Token 类型三桶归并 (缓存输入 / 输入 / 输出)
 *   - ECharts 实例管理、空态、图表高度与图例行数估算
 *
 * 由 report.py 在生成报告时注入模板的公共脚本占位符。
 * 依赖同一 <script> 块内先声明的 PALETTE 与 echarts;
 * 页面脚本需提供 renderCharts (主题切换时按当前主题重建全部图表)。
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
const charts = {};                     // 图表实例 { chartId: echartsInstance }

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

// ═══════════════════════════════════════
// 格式化工具
// ═══════════════════════════════════════
function fmtNum(v) { return Number(v).toLocaleString('zh-CN', { maximumFractionDigits: 2 }); }
function fmtCost(v) { return '¥' + Number(v).toLocaleString('zh-CN', { minimumFractionDigits: 4, maximumFractionDigits: 4 }); }
function fmtCost2(v) { return '¥' + Number(v).toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 }); }

// token 用量自适应单位: ≥1M → M(3 位), ≥1K → K(1 位), 其余用整数。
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
// 图表/卡片中的指标展示: 费用用 ¥, 其余按 Token 自适应单位
function fmtMetric(v, metric) {
  if (metric === 'cost') return fmtCost(v);
  return fmtTokens(v);
}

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

// 数轴美观刻度: interval 取 1/2/5×10^n 且 ≥ v/steps, max 为 interval 的整数倍且 ≥ v。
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
function fmtPrice(v) {
  const n = Number(v) || 0;
  const r2 = Math.round(n * 100) / 100;
  const tol = Math.max(0.001, Math.abs(n) * 0.002);
  const digits = Math.abs(n - r2) <= tol ? 2 : 3;
  return '¥' + n.toLocaleString('zh-CN', { minimumFractionDigits: digits, maximumFractionDigits: digits });
}

// 明细表单价单元格: 实时计算 (金额/用量, 元/百万 tokens); 按次计费行仍显示 "-"
function priceCell(row) {
  if (isCallRow(row)) return '-';
  const v = effectiveUnitPrice(row);
  if (!v) return '-';
  return fmtPrice(v);
}

// ═══════════════════════════════════════
// 图表实例与布局辅助
// ═══════════════════════════════════════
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
const CHART_MIN_HEIGHT = 320;
// 模型对比图每个类目有两根条 (Tokens / 费用), 行距取大一些
const CHART_ROW_HEIGHT = 36;
const CHART_GRID_VPAD = 60;
function fitChartHeight(el, chartId, rowCount) {
  const h = Math.max(CHART_MIN_HEIGHT, rowCount * CHART_ROW_HEIGHT + CHART_GRID_VPAD);
  el.style.height = h + 'px';
  if (charts[chartId]) charts[chartId].resize();
}

// 估算平铺图例 (legend.type='plain') 在给定容器宽度下会占几行。
// ECharts 会按容器宽度自动换行, 行数估少了 → grid.bottom 不够 → 45° 日期标签被图例压住。
// 用 canvas 量文字真实宽度, 逐项模拟换行; 图标+文字间隔按 34px、项间距按 legend.itemGap(10) 计。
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
