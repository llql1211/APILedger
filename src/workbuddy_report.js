/**
 * APILedger - WorkBuddy 专题报告前端逻辑
 *
 * 数据来自 DATA.records (仅 WorkBuddy token 行) 与 DATA.workbuddyCredits (按日聚合的积分行),
 * 两者按 (日期, 模型) 关联; 公共主题 / 格式化 / 图表辅助由 report_common.js 注入。
 *
 * 口径约定:
 *   - 有 Token 无积分记录 → 按免费处理 (积分 0, 积分单价 0);
 *   - 有积分无 Token 记录 → 数据异常 (计入总积分, 但不参与汇率 / 积分单价 / Token 构成计算);
 *   - 账单积分是整行合计, 不按 Token 类型拆分 → 明细表按各类型等价金额比例分摊积分
 *     (保留 2 位小数, 尾差按最大余数法补齐, 不写 "合计" 行);
 *     构成图的积分标签仍按模型合计显示。
 *
 * 校验: `node --check src/workbuddy_report.js` 查语法,
 *       `pixi run check-workbuddy-report` 校验数据口径。
 */

const ROWS = DATA.records || [];
const WB_PLATFORM = 'Workbuddy';
const WB_CREDITS = (DATA.workbuddyCredits && DATA.workbuddyCredits.records) || [];
let filtered = ROWS;
let filteredCredits = WB_CREDITS;
let page = 1;
let sortKey = null;           // null = 默认排序 (日期升序 → 模型 → 类型)
let sortDir = -1;
let pageSize = 30;

// 每日总用量粒度 (照搬通用报告使用趋势的 日 / 周 / 月 切换)
let wbGran = '日';
// 可切换指标状态: 模型构成 / 每日模型用量
const wbMetric = { stack: 'tokens', usage: 'tokens' };

// 明细表类型顺序 (数据异常在类型明细之后)
const WB_TYPE_ORDER = { '缓存输入': 0, '输入': 1, '输出': 2, '数据异常': 3 };

// ═══════════════════════════════════════════
// 基础工具
// ═══════════════════════════════════════════
function wbDate(v) { return String(v || '').slice(0, 10); }
function wbModel(r) { return r.model || '(空)'; }
function wbTypeRank(type) {
  return Object.prototype.hasOwnProperty.call(WB_TYPE_ORDER, type) ? WB_TYPE_ORDER[type] : 9;
}
// 积分单价 (积分 / 百万 tokens): 量级自适应小数位; <10 保留 2 位, ≥10 保留 1 位
function fmtCreditPrice(v) {
  const n = Number(v) || 0;
  const digits = Math.abs(n) < 10 ? 2 : 1;
  return n.toLocaleString('zh-CN', { minimumFractionDigits: digits, maximumFractionDigits: digits });
}
// 积分数量统一保留 2 位小数
function fmtCredits2(v) {
  const n = Number(v) || 0;
  return n.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}
// ￥/积分 汇率展示: 按量级保留 2~5 位小数 (避免 0.0000 或过长小数)
function fmtCreditRate(v) {
  const n = Number(v) || 0;
  if (!(n > 0)) return '0';
  if (n >= 100) return n.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  if (n >= 1) return n.toLocaleString('zh-CN', { minimumFractionDigits: 4, maximumFractionDigits: 4 });
  return n.toLocaleString('zh-CN', { minimumFractionDigits: 5, maximumFractionDigits: 5 });
}
// 汇率 tooltip: 统一保留 4 位小数
function fmtCreditRate4(v) { return (Number(v) || 0).toFixed(4); }
// 本报告的指标展示: 费用 → ¥, Token → 自适应单位, 积分 → 数值 + 单位
function wbFmtMetric(v, metric) {
  if (metric === 'credits') return fmtNum(v) + ' 积分';
  return fmtMetric(v, metric);
}
// 从最小 / 最大日期逐日补齐 (与图表的日轴一致)
function wbFillDates(dates) {
  const sorted = [...new Set((dates || []).filter(Boolean))].sort();
  if (!sorted.length) return [];
  const out = [];
  const end = new Date(sorted[sorted.length - 1] + 'T00:00:00');
  for (let d = new Date(sorted[0] + 'T00:00:00'); d <= end; d.setDate(d.getDate() + 1)) {
    const p = n => String(n).padStart(2, '0');
    out.push(d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate()));
  }
  return out;
}

// 日 / 周 / 月周期键与周期求和 (与通用报告的 periodKey / periodSum 同口径)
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

// ═══════════════════════════════════════════
// 聚合 (纯函数, 入参缺省用当前筛选结果)
// ═══════════════════════════════════════════
// 返回:
//   dates: 有 token 或积分记录的日期 (升序)
//   dayMap: date -> {date, tokens, cost, credits}
//   models: [{name, tokens, cost, credits, daily: Map(date->{tokens,cost,credits}),
//             types: Map(bucket->{tokens,cost}), colorIndex}] (按 Token 总量降序)
//   keys:   [{date, model, tokens, cost, credits, free, anomaly, types: Map}]
//   totals: {tokens, cost, credits, validCost, validCredits, anomalyKeys}
function wbAggregate(rowsArg, creditRowsArg) {
  const rows = (rowsArg || []).filter(
    r => !isCallRow(r) && (r.platform || '') === WB_PLATFORM);
  const creditRows = (creditRowsArg || []).filter(
    c => (c.platform || '') === WB_PLATFORM);
  const dayMap = new Map();
  const modelMap = new Map();
  const keyMap = new Map();
  const ensureDay = d => {
    let day = dayMap.get(d);
    if (!day) { day = { tokens: 0, cost: 0, credits: 0 }; dayMap.set(d, day); }
    return day;
  };
  const ensureModel = m => {
    let g = modelMap.get(m);
    if (!g) {
      g = { name: m, tokens: 0, cost: 0, credits: 0, daily: new Map(), types: new Map(), colorIndex: 0 };
      modelMap.set(m, g);
    }
    return g;
  };
  const ensureKey = (d, m) => {
    const k = JSON.stringify([d, m]);
    let key = keyMap.get(k);
    if (!key) {
      key = { date: d, model: m, tokens: 0, cost: 0, credits: 0, hasToken: false, hasCredit: false, types: new Map() };
      keyMap.set(k, key);
    }
    return key;
  };
  const ensureModelDay = (model, d) => {
    let day = model.daily.get(d);
    if (!day) { day = { tokens: 0, cost: 0, credits: 0 }; model.daily.set(d, day); }
    return day;
  };
  const addType = (types, bucket, tokens, cost) => {
    const b = types.get(bucket) || { tokens: 0, cost: 0 };
    b.tokens += tokens;
    b.cost += cost;
    types.set(bucket, b);
  };

  for (const r of rows) {
    const d = wbDate(r.bill_start);
    if (!d) continue;
    const m = wbModel(r);
    const tokens = Number(r.tokens || 0);
    const cost = Number(r.cost || 0);
    const day = ensureDay(d);
    day.tokens += tokens; day.cost += cost;
    const model = ensureModel(m);
    model.tokens += tokens; model.cost += cost;
    const md = ensureModelDay(model, d);
    md.tokens += tokens; md.cost += cost;
    const key = ensureKey(d, m);
    key.tokens += tokens; key.cost += cost; key.hasToken = true;
    const bucket = bucketType(r.type);
    addType(model.types, bucket, tokens, cost);
    addType(key.types, bucket, tokens, cost);
  }
  for (const c of creditRows) {
    const d = wbDate(c.date || c.bill_start);
    if (!d) continue;
    const m = wbModel(c);
    const credits = Number(c.credits || 0);
    const day = ensureDay(d);
    day.credits += credits;
    const model = ensureModel(m);
    model.credits += credits;
    ensureModelDay(model, d).credits += credits;
    const key = ensureKey(d, m);
    key.credits += credits; key.hasCredit = true;
  }

  // 有 Token 无积分: 按免费处理; 有积分无 Token: 数据异常
  const keys = [...keyMap.values()].map(k => ({
    ...k,
    free: k.tokens > 0 && !(k.credits > 0),
    anomaly: !(k.tokens > 0) && k.credits > 0,
  }));
  const dates = [...dayMap.keys()].sort();
  const models = [...modelMap.values()].sort((a, b) =>
    (b.tokens - a.tokens) || (b.credits - a.credits) ||
    String(a.name).localeCompare(String(b.name), 'zh-CN'));
  models.forEach((m, i) => { m.colorIndex = i; });

  const totals = {
    tokens: 0, cost: 0, credits: 0, validCost: 0, validCredits: 0, anomalyKeys: 0,
  };
  for (const m of models) {
    totals.tokens += m.tokens;
    totals.cost += m.cost;
    totals.credits += m.credits;
  }
  for (const k of keys) {
    if (k.tokens > 0 && k.credits > 0) {
      totals.validCost += k.cost;
      totals.validCredits += k.credits;
    }
    if (k.anomaly) totals.anomalyKeys++;
  }
  return { dates, dayMap, models, keys, totals };
}

// 指标对应的模型集合: Token / 等价花费只看有 token 的模型; 积分看有积分的模型
function wbModelsForMetric(agg, metric) {
  if (metric === 'credits') return agg.models.filter(g => g.credits > 0);
  return agg.models.filter(g => g.tokens > 0);
}

// 汇率 = 当日等价费用 ÷ 当日积分 (1 积分 = 多少 ¥)。
// 只有当日×模型同时有 Token 与积分才产生点; 免费 (无积分) 与数据异常 (有积分无 Token) 都不画点。
// 返回 { dates, lines: [{name, data, costs, credits, tokens}], overall, aggregate }
function wbCreditRateLines(rowsArg, creditRowsArg) {
  const agg = wbAggregate(rowsArg, creditRowsArg);
  const dates = agg.dates;
  const lines = [];
  for (const m of agg.models) {
    const costs = dates.map(d => (m.daily.get(d) || {}).cost || 0);
    const credits = dates.map(d => (m.daily.get(d) || {}).credits || 0);
    const tokens = dates.map(d => (m.daily.get(d) || {}).tokens || 0);
    const data = dates.map((_, i) =>
      tokens[i] > 0 && credits[i] > 0 ? costs[i] / credits[i] : null);
    if (!data.some(v => v != null)) continue;   // 免费 / 仅异常的模型没有汇率线
    lines.push({ name: m.name, costs, credits, tokens, data });
  }
  lines.sort((a, b) =>
    b.costs.reduce((s, v) => s + v, 0) - a.costs.reduce((s, v) => s + v, 0));
  // 总体线: 只汇总同时有 Token 与积分的日×模型 (Σ费用 / Σ积分, 不是各模型汇率平均)
  const overallCosts = dates.map(d => {
    let sum = 0;
    for (const m of agg.models) {
      const day = m.daily.get(d);
      if (day && day.tokens > 0 && day.credits > 0) sum += day.cost;
    }
    return sum;
  });
  const overallCredits = dates.map(d => {
    let sum = 0;
    for (const m of agg.models) {
      const day = m.daily.get(d);
      if (day && day.tokens > 0 && day.credits > 0) sum += day.credits;
    }
    return sum;
  });
  const overall = {
    name: 'WorkBuddy 总体', costs: overallCosts, credits: overallCredits,
    data: dates.map((_, i) => overallCredits[i] > 0
      ? overallCosts[i] / overallCredits[i] : null),
  };
  return { dates, lines, overall, aggregate: agg };
}

// 按等价金额比例分配积分 (以分为单位 + 最大余数法):
// 各类型分摊结果保留 2 位小数, 且合计恰好等于该日×模型总积分四舍五入到 2 位。
// 等价金额全为 0 时退回按 Token 数比例; Token 也全为 0 时均分。
function allocateCreditsByCost(typeRows, totalCredits) {
  const result = new Map();
  const targetCents = Math.max(0, Math.round(Number(totalCredits || 0) * 100));
  if (!typeRows.length) return result;
  let weights = typeRows.map(([, v]) => Number(v.cost || 0));
  let weightSum = weights.reduce((s, w) => s + w, 0);
  if (!(weightSum > 0)) {
    weights = typeRows.map(([, v]) => Number(v.tokens || 0));
    weightSum = weights.reduce((s, w) => s + w, 0);
  }
  if (!(weightSum > 0)) {
    weights = typeRows.map(() => 1);
    weightSum = weights.length;
  }
  const exact = weights.map(w => targetCents * w / weightSum);
  const cents = exact.map(x => Math.floor(x));
  let remainder = targetCents - cents.reduce((s, c) => s + c, 0);
  const order = exact.map((x, i) => ({ i, frac: x - Math.floor(x) }))
    .sort((a, b) => (b.frac - a.frac) || (a.i - b.i));
  for (let j = 0; remainder > 0 && j < order.length; j++, remainder--) {
    cents[order[j].i] += 1;
  }
  typeRows.forEach(([type], i) => result.set(type, cents[i] / 100));
  return result;
}

// 历史记录表格行: (日 × 模型 × 类型) 明细; 积分按等价金额比例分摊到各类型。
// 不再写 "合计" 行; 有积分无 Token 的日×模型仍单独列为 "数据异常" 行。
function wbHistoryRows(rowsArg, creditRowsArg) {
  const agg = wbAggregate(rowsArg, creditRowsArg);
  const keys = [...agg.keys].sort((a, b) =>
    String(a.date).localeCompare(String(b.date)) ||
    String(a.model).localeCompare(String(b.model), 'zh-CN'));
  const rows = [];
  for (const k of keys) {
    // 该模型当天的汇率: 1 积分 = 多少 ¥; 只对同时有 Token 与积分的组合有效
    const creditRate = k.tokens > 0 && k.credits > 0 ? k.cost / k.credits : null;
    const typeRows = [...k.types.entries()]
      .filter(([, v]) => v.tokens > 0 || v.cost > 0)
      .sort((a, b) => wbTypeRank(a[0]) - wbTypeRank(b[0]));
    if (k.tokens > 0) {
      const credits = k.credits > 0 ? k.credits : 0;   // 无积分记录 = 免费
      const alloc = allocateCreditsByCost(typeRows, credits);
      for (const [type, v] of typeRows) {
        const cr = alloc.get(type) || 0;
        rows.push({
          date: k.date, model: k.model, type,
          tokens: v.tokens, cost: v.cost,
          token_price: v.tokens > 0 ? v.cost * 1_000_000 / v.tokens : null,
          credits: cr,
          credit_price: v.tokens > 0 ? cr * 1_000_000 / v.tokens : null,
          credit_rate: creditRate,
          anomaly: false, free: k.free,
        });
      }
    } else if (k.anomaly) {
      rows.push({
        date: k.date, model: k.model, type: '数据异常',
        tokens: 0, cost: k.cost, token_price: null,
        credits: k.credits, credit_price: null,
        credit_rate: null,
        anomaly: true, free: false,
      });
    }
  }
  return rows;
}

// 历史记录汇率列的合并单元格: 把相邻的同一 模型×天 行分为一组。
// 返回与 rows 等长的 span 数组: 组首行 = 组内行数, 其余行 = 0 (由组首行 rowspan 覆盖)。
// 仅合并相邻行, 因此不改变用户用其它列排序后的行顺序。
function wbRateRowSpans(rowsArg) {
  const rows = rowsArg || [];
  const spans = new Array(rows.length).fill(0);
  for (let i = 0; i < rows.length;) {
    let j = i + 1;
    while (j < rows.length
      && rows[j].date === rows[i].date
      && rows[j].model === rows[i].model) j++;
    spans[i] = j - i;
    i = j;
  }
  return spans;
}

// 表格排序: null 值按 0 处理, 保证数字列可排序; 默认顺序由 wbHistoryRows 给定
function sortWbTableRows(rowsArg, keyArg, dirArg) {
  const key = keyArg === undefined ? sortKey : keyArg;
  const dir = dirArg === undefined ? sortDir : dirArg;
  const rows = [...(rowsArg || wbHistoryRows(filtered, filteredCredits))];
  if (key === null || key === undefined) return rows;
  const val = (r, k) => {
    if (k === 'token_price') return r.token_price == null ? 0 : r.token_price;
    if (k === 'credit_price') return r.credit_price == null ? 0 : r.credit_price;
    if (k === 'credit_rate') return r.credit_rate == null ? 0 : r.credit_rate;
    if (k === 'credits') return r.credits == null ? 0 : r.credits;
    return r[k];
  };
  rows.sort((a, b) => {
    const va = val(a, key), vb = val(b, key);
    let d;
    if (typeof va === 'number' && typeof vb === 'number') d = va - vb;
    else d = String(va == null ? '' : va).localeCompare(String(vb == null ? '' : vb), 'zh-CN');
    if (d !== 0) return d * dir;
    return String(a.date).localeCompare(String(b.date)) ||
      String(a.model).localeCompare(String(b.model), 'zh-CN') ||
      wbTypeRank(a.type) - wbTypeRank(b.type);
  });
  return rows;
}

// ═══════════════════════════════════════════
// 汇总卡片 / 异常提示
// ═══════════════════════════════════════════
function renderSummary(aggArg) {
  const agg = aggArg || wbAggregate(filtered, filteredCredits);
  const t = agg.totals;
  document.getElementById('c-tokens').textContent = fmtTokens(t.tokens);
  document.getElementById('c-credits').textContent = fmtNum(t.credits);
  document.getElementById('c-cost').textContent = fmtCost2(t.cost);
  document.getElementById('c-rate').textContent = t.validCredits > 0
    ? '¥' + fmtCreditRate(t.validCost / t.validCredits) + '/积分'
    : '-';
  document.getElementById('c-anomaly').textContent = t.anomalyKeys > 0
    ? t.anomalyKeys + ' 条' : '无';
  const dates = agg.dates;
  document.getElementById('date-hint').textContent =
    (dates.length ? dates[0] + ' ~ ' + dates[dates.length - 1] : '暂无数据') +
    ` · ${agg.models.length} 个模型` +
    (filtered.length !== ROWS.length ? ` (已筛选 ${filtered.length} / 全部 ${ROWS.length} 条 Token 记录)` : '');
  renderAnomalyBanner(agg);
}

function renderAnomalyBanner(aggArg) {
  const el = document.getElementById('wb-anomaly-banner');
  if (!el) return;
  const bad = (aggArg || wbAggregate(filtered, filteredCredits)).keys.filter(k => k.anomaly);
  if (!bad.length) {
    el.style.display = 'none';
    el.textContent = '';
    return;
  }
  el.style.display = 'block';
  el.textContent = '⚠ 数据异常（有积分无 Token，仅计入总积分）：'
    + bad.map(k => `${k.date} · ${k.model}（${fmtNum(k.credits)} 积分）`).join('；');
}

// ═══════════════════════════════════════════
// ① 每日总用量 (全宽): 参考通用报告「使用趋势」
//    等价花费柱状 + Tokens 曲线 + 积分曲线 (三个 Y 轴), 日 / 周 / 月粒度切换
// ═══════════════════════════════════════════
function renderWbDailyTotal(aggArg) {
  const el = document.getElementById('chart-wb-daily-total');
  if (!el) return;
  const agg = aggArg || wbAggregate(filtered, filteredCredits);
  if (!agg.dates.length) { showEmpty(el, '当前筛选无 WorkBuddy 数据'); return; }
  const tokenRows = filtered.filter(
    r => (r.platform || '') === WB_PLATFORM && !isCallRow(r));
  const creditRows = filteredCredits.filter(
    c => (c.platform || '') === WB_PLATFORM).map(c => ({
      bill_start: wbDate(c.date || c.bill_start),
      credits: Number(c.credits || 0),
    }));
  const cost = periodSum(tokenRows, 'cost', wbGran);
  const tokens = periodSum(tokenRows, 'tokens', wbGran);
  const credits = periodSum(creditRows, 'credits', wbGran);
  const keys = [...new Set([...cost.keys, ...tokens.keys, ...credits.keys])].sort();
  const toMap = s => new Map(s.keys.map((k, i) => [k, s.values[i]]));
  const costMap = toMap(cost), tokenMap = toMap(tokens), creditMap = toMap(credits);
  const costVals = keys.map(k => costMap.get(k) || 0);
  const tokenVals = keys.map(k => tokenMap.get(k) || 0);
  const creditVals = keys.map(k => creditMap.get(k) || 0);
  const chart = getChart('wbDailyTotal', el);
  if (!chart) return;
  const tokAxis = tokenAxis(tokenVals);
  chart.setOption({
    tooltip: {
      trigger: 'axis',
      formatter: params => {
        let s = params[0].axisValue;
        for (const p of params) {
          if (p.value == null) continue;
          let v;
          if (p.seriesName === '等价花费') v = fmtCost(p.value);
          else if (p.seriesName === '积分') v = fmtNum(p.value) + ' 积分';
          else v = fmtTokens(p.value);
          s += '<br>' + p.marker + ' ' + p.seriesName + ': ' + v;
        }
        return s;
      },
    },
    legend: { top: 6, left: 'center' },
    grid: { left: 70, right: 118, top: 55, bottom: 40 },
    xAxis: { type: 'category', data: keys, axisLabel: { rotate: 45, fontSize: 10 } },
    yAxis: [
      { type: 'value', name: '等价花费(¥)', axisLabel: { fontSize: 10 } },
      { type: 'value', name: tokAxis.name, splitLine: { show: false },
        axisLabel: { fontSize: 10, formatter: tokAxis.formatter } },
      { type: 'value', name: '积分', position: 'right', offset: 58, splitLine: { show: false },
        axisLabel: { fontSize: 10,
          formatter: v => Number(v).toLocaleString('zh-CN', { maximumFractionDigits: 2 }) } },
    ],
    series: [
      { name: '等价花费', type: 'bar', data: costVals, barMaxWidth: 28,
        itemStyle: { color: P.cost, borderRadius: [4, 4, 0, 0] } },
      { name: 'Tokens', type: 'line', yAxisIndex: 1, data: tokenVals, smooth: true,
        itemStyle: { color: P.tokens }, areaStyle: { opacity: 0.08 } },
      { name: '积分', type: 'line', yAxisIndex: 2, data: creditVals, connectNulls: true,
        smooth: true, symbol: 'circle', symbolSize: 9, clip: false,
        lineStyle: { width: 2, color: P.call }, itemStyle: { color: P.call } },
    ],
  }, true);
}

// ═══════════════════════════════════════════
// ② 模型总 Token / 等价花费 / 积分 (半宽)
// ═══════════════════════════════════════════
function renderWbModelTotal(aggArg) {
  const el = document.getElementById('chart-wb-model-total');
  if (!el) return;
  const agg = aggArg || wbAggregate(filtered, filteredCredits);
  if (!agg.models.length) { showEmpty(el, '当前筛选无 WorkBuddy 数据'); return; }
  const rows = [...agg.models].reverse();   // 类目轴 index 0 在最下方 → 反转使 Token 最多的在最上
  const t = agg.totals;
  fitChartHeight(el, 'wbModelTotal', rows.length);
  const chart = getChart('wbModelTotal', el);
  if (!chart) return;
  const pct = (v, total) => total ? (v / total * 100).toFixed(2) : '0.00';
  const modelNote = g => {
    if (g.tokens > 0 && !(g.credits > 0)) {
      return '<br><span style="color:' + P.note + '">积分：免费（无积分记录）</span>';
    }
    if (g.credits > 0 && !(g.tokens > 0)) {
      return '<br><span style="color:' + P.warn + '">数据异常：有积分无 Token</span>';
    }
    return '';
  };
  chart.setOption({
    legend: { bottom: 0 },
    tooltip: {
      trigger: 'item', axisPointer: { type: 'shadow' },
      formatter: p => {
        const g = rows[p.dataIndex];
        if (!g) return '';
        return '<b>' + g.name + '</b>' + modelNote(g)
          + '<br>Tokens: ' + fmtTokens(g.tokens) + ' (' + pct(g.tokens, t.tokens) + '%)'
          + '<br>等价花费: ' + fmtCost2(g.cost) + ' (' + pct(g.cost, t.cost) + '%)'
          + '<br>积分: ' + fmtNum(g.credits) + ' (' + pct(g.credits, t.credits) + '%)';
      },
    },
    grid: { left: 130, right: 110, top: 20, bottom: 40 },
    xAxis: (() => {
      const maxPct = rows.reduce((m, g) => Math.max(m,
        t.tokens ? g.tokens / t.tokens * 100 : 0,
        t.cost ? g.cost / t.cost * 100 : 0,
        t.credits ? g.credits / t.credits * 100 : 0), 0);
      const a = niceAxis(maxPct);
      return { type: 'value', max: a.max, interval: a.interval,
               axisLabel: { formatter: '{value}%', fontSize: 10 } };
    })(),
    yAxis: { type: 'category', data: rows.map(g => g.name), axisLabel: { fontSize: 10 } },
    series: [
      {
        name: 'Tokens', type: 'bar',
        data: rows.map(g => t.tokens ? g.tokens / t.tokens * 100 : 0),
        itemStyle: { color: P.tokens, borderRadius: [0, 4, 4, 0] },
        barMaxWidth: 10,
        label: { show: true, position: 'right', color: P.label,
                 formatter: p => fmtTokens(rows[p.dataIndex].tokens), fontSize: 10 },
      },
      {
        name: '等价花费', type: 'bar',
        data: rows.map(g => t.cost ? g.cost / t.cost * 100 : 0),
        itemStyle: { color: P.cost, borderRadius: [0, 4, 4, 0] },
        barMaxWidth: 10,
        label: { show: true, position: 'right', color: P.label,
                 formatter: p => fmtCost2(rows[p.dataIndex].cost), fontSize: 10 },
      },
      {
        name: '积分', type: 'bar',
        data: rows.map(g => t.credits ? g.credits / t.credits * 100 : 0),
        itemStyle: { color: P.call, borderRadius: [0, 4, 4, 0] },
        barMaxWidth: 10,
        label: { show: true, position: 'right', color: P.label, fontSize: 10,
                 formatter: p => {
                   const g = rows[p.dataIndex];
                   if (g.credits > 0) return fmtNum(g.credits);
                   return g.tokens > 0 ? '免费' : '0';
                 } },
      },
    ],
  }, true);
}

// ═══════════════════════════════════════════
// ③ 模型 Token / 费用 / 积分构成对比 (半宽)
// ═══════════════════════════════════════════
function renderWbModelComposition(aggArg) {
  const el = document.getElementById('chart-wb-model-composition');
  if (!el) return;
  const agg = aggArg || wbAggregate(filtered, filteredCredits);
  const metric = wbMetric.stack;
  const models = wbModelsForMetric(agg, metric);
  if (!models.length) {
    showEmpty(el, metric === 'credits' ? '当前筛选无积分数据' : '当前筛选无 Tokens 数据');
    return;
  }
  const rows = [...models].reverse();
  fitChartHeight(el, 'wbStack', rows.length);
  const chart = getChart('wbStack', el);
  if (!chart) return;

  // 积分不拆分到 Token 类型: 只按模型合计画单一系列 (构成即各模型占积分总量比例)
  if (metric === 'credits') {
    const total = models.reduce((s, g) => s + g.credits, 0);
    chart.setOption({
      legend: { bottom: 0 },
      tooltip: {
        trigger: 'item', axisPointer: { type: 'shadow' },
        formatter: p => {
          const g = rows[p.dataIndex];
          if (!g) return '';
          return '<b>' + g.name + '</b><br>积分: ' + fmtNum(g.credits)
            + ' (' + (total ? (g.credits / total * 100).toFixed(2) : '0.00') + '%)'
            + '<br><span style="color:' + P.tipMuted + '">积分按模型合计，账单不拆分到 Token 类型</span>';
        },
      },
      grid: { left: 130, right: 110, top: 20, bottom: 40 },
      xAxis: (() => {
        const maxPct = rows.reduce((m, g) =>
          Math.max(m, total ? g.credits / total * 100 : 0), 0);
        const a = niceAxis(maxPct);
        return { type: 'value', max: a.max, interval: a.interval,
                 axisLabel: { formatter: '{value}%', fontSize: 10 } };
      })(),
      yAxis: { type: 'category', data: rows.map(g => g.name), axisLabel: { fontSize: 10 } },
      series: [{
        name: '积分', type: 'bar',
        data: rows.map(g => total ? g.credits / total * 100 : 0),
        itemStyle: { color: P.call, borderRadius: [0, 4, 4, 0] },
        barMaxWidth: 12,
        label: { show: true, position: 'right', color: P.label,
                 formatter: p => fmtNum(rows[p.dataIndex].credits), fontSize: 10 },
      }],
    }, true);
    return;
  }

  const bucketMap = metric === 'cost' ? 'cost' : 'tokens';
  const totalOf = g => metric === 'cost' ? g.cost : g.tokens;
  const typeRateText = (g, type) => {
    const b = g && g.types.get(type);
    if (!b || !(b.tokens > 0)) return '';
    return '¥' + (b.cost * 1_000_000 / b.tokens).toLocaleString(
      'zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 }) + '/M';
  };
  const avgRateText = g => {
    if (!g || !(g.tokens > 0)) return '';
    return '¥' + (g.cost * 1_000_000 / g.tokens).toLocaleString(
      'zh-CN', { minimumFractionDigits: 3, maximumFractionDigits: 3 }) + '/M';
  };
  // 行内最顶端的非零段右侧显示模型整体均价 (¥/M)
  const labelFor = bucketIdx => ({
    show: true, position: 'right', fontSize: 11, color: P.note,
    formatter: p => {
      const g = rows[p.dataIndex];
      if (!g) return '';
      const vals = TYPE_BUCKETS.map(b => (g.types.get(b.key) || {})[bucketMap] || 0);
      let topIdx = -1;
      for (let i = 0; i < vals.length; i++) if (vals[i] > 0) topIdx = i;
      return topIdx === bucketIdx ? avgRateText(g) : '';
    },
  });
  const series = TYPE_BUCKETS.map((b, i) => ({
    name: b.key, type: 'bar', stack: 'total', barMaxWidth: 22,
    data: rows.map(g => {
      const v = (g.types.get(b.key) || {})[bucketMap] || 0;
      const total = totalOf(g);
      return total ? +(v * 100 / total).toFixed(2) : 0;
    }),
    itemStyle: { color: P.bucket[b.key] },
    label: labelFor(i),
  }));
  chart.setOption({
    tooltip: {
      trigger: 'axis', axisPointer: { type: 'shadow' },
      formatter: params => {
        let s = params[0].axisValue;
        for (const p of params) {
          const g = rows[p.dataIndex];
          const abs = g ? ((g.types.get(p.seriesName) || {})[bucketMap] || 0) : 0;
          s += '<br>' + p.marker + ' ' + p.seriesName + ': '
            + wbFmtMetric(abs, metric) + ' (' + p.value + '%)';
          const rate = typeRateText(g, p.seriesName);
          if (rate) s += ' <span style="color:' + P.tipMuted + '">· ' + rate + '</span>';
        }
        return s;
      },
    },
    legend: { bottom: 0 },
    grid: { left: 130, right: 120, top: 20, bottom: 40 },
    xAxis: { type: 'value', max: 100, axisLabel: { formatter: '{value}%', fontSize: 10 } },
    yAxis: { type: 'category', data: rows.map(g => g.name), axisLabel: { fontSize: 10 } },
    series,
  }, true);
}

// ═══════════════════════════════════════════
// ④ 各模型积分汇率变化趋势 (全宽)
// ═══════════════════════════════════════════
function renderWbCreditRate() {
  const el = document.getElementById('chart-wb-credit-rate');
  if (!el) return;
  const { dates, lines, overall } = wbCreditRateLines(filtered, filteredCredits);
  if (!dates.length || (!lines.length && !overall.data.some(v => v != null))) {
    showEmpty(el, '当前筛选无有效积分汇率（需同一日×模型同时有 Token 与积分）');
    return;
  }
  const chart = getChart('wbCreditRate', el);
  if (!chart) return;
  const all = [...lines, overall];
  const seriesMap = new Map(all.map(s => [s.name, s]));
  const legendRows = legendRowCount(all.map(s => s.name), el.clientWidth, 11);
  const dashFor = name => name === overall.name ? 'dashed' : 'solid';
  chart.setOption({
    tooltip: {
      trigger: 'axis',
      formatter: params => {
        let s = params[0].axisValue;
        for (const p of params) {
          if (p.value == null) continue;
          const l = seriesMap.get(p.seriesName);
          const i = p.dataIndex;
          s += '<br>' + p.marker + ' ' + p.seriesName + ': '
            + fmtCreditRate4(p.value) + ' ￥/积分';
          if (l) {
            s += '<br><span style="color:' + P.tipMuted + '">　'
              + fmtCost2(l.costs[i]) + ' / ' + fmtCredits2(l.credits[i]) + '积分</span>';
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

// ═══════════════════════════════════════════
// ⑤ 每日模型用量变化趋势 (全宽, Token / 等价花费 / 积分)
// ═══════════════════════════════════════════
function renderWbDailyUsage(aggArg) {
  const el = document.getElementById('chart-wb-daily-usage');
  if (!el) return;
  const agg = aggArg || wbAggregate(filtered, filteredCredits);
  const metric = wbMetric.usage;
  if (!agg.dates.length) { showEmpty(el, '当前筛选无 WorkBuddy 数据'); return; }
  const models = wbModelsForMetric(agg, metric);
  if (!models.length) {
    showEmpty(el, metric === 'credits' ? '当前筛选无积分数据' : '当前筛选无 Tokens 数据');
    return;
  }
  const dates = wbFillDates(agg.dates);
  const chart = getChart('wbDailyUsage', el);
  if (!chart) return;
  const key = metric;
  const series = models.map(g => {
    const color = P.series[g.colorIndex % P.series.length];
    return {
      name: g.name, type: 'bar', stack: 'usage', barMaxWidth: 36,
      data: dates.map(d => {
        const day = g.daily.get(d);
        return day ? Number(day[key] || 0) : 0;
      }),
      itemStyle: { color },
      emphasis: { focus: 'series' },
    };
  });
  const legendRows = legendRowCount(models.map(g => g.name), el.clientWidth, 11);
  const dayTotals = dates.map(d => models.reduce(
    (sum, g) => sum + ((g.daily.get(d) || {})[key] || 0), 0));
  const tokAxis = metric === 'tokens' ? tokenAxis(dayTotals) : null;
  const axisName = metric === 'tokens' ? tokAxis.name
    : metric === 'cost' ? '等价花费(¥)' : '积分';
  const axisFormatter = metric === 'tokens' ? tokAxis.formatter
    : v => Number(v).toLocaleString('zh-CN', { maximumFractionDigits: 2 });
  chart.setOption({
    tooltip: {
      trigger: 'axis', axisPointer: { type: 'shadow' },
      formatter: params => {
        let s = params[0].axisValue;
        const shown = params.filter(p => Number(p.value) > 0);
        const total = shown.reduce((sum, p) => sum + Number(p.value), 0);
        for (const p of shown) {
          const pct = total ? (Number(p.value) / total * 100).toFixed(2) : '0.00';
          s += '<br>' + p.marker + ' ' + p.seriesName + ': '
            + wbFmtMetric(p.value, metric)
            + ' <span style="color:' + P.tipMuted + '">(' + pct + '%)</span>';
        }
        s += '<br><span style="color:' + P.tipMuted + '">合计: '
          + wbFmtMetric(total, metric) + '</span>';
        return s;
      },
    },
    legend: { bottom: 0, type: 'plain', itemGap: 10, textStyle: { fontSize: 11 } },
    // 元素数随 日期×模型 变化, 关闭 hoverLayer 优化保证图例悬停灰显始终生效
    hoverLayerThreshold: Infinity,
    grid: { left: 70, right: 24, top: 46, bottom: 96 + legendRows * 24 },
    xAxis: { type: 'category', data: dates, axisLabel: { rotate: 45, fontSize: 10 } },
    yAxis: { type: 'value', name: axisName,
             axisLabel: { fontSize: 10, formatter: axisFormatter } },
    series,
  }, true);
}

function renderCharts() {
  renderWbDailyTotal();
  renderWbModelTotal();
  renderWbModelComposition();
  renderWbCreditRate();
  renderWbDailyUsage();
}

// ═══════════════════════════════════════════
// 筛选
// ═══════════════════════════════════════════
function applyFilters() {
  const start = document.getElementById('f-start').value;
  const end = document.getElementById('f-end').value;
  const pjf = document.getElementById('f-project').value;
  const mf = document.getElementById('f-model').value;
  const kw = document.getElementById('f-keyword').value.trim().toLowerCase();
  const matchKeyword = r => !kw
    || (String(r.model || '') + ' ' + String(r.project || '')).toLowerCase().includes(kw);

  filtered = ROWS.filter(r => {
    const d = wbDate(r.bill_start);
    if (start && d < start) return false;
    if (end && d > end) return false;
    if (pjf && r.project !== pjf) return false;
    if (mf && r.model !== mf) return false;
    if (!matchKeyword(r)) return false;
    return true;
  });
  filteredCredits = WB_CREDITS.filter(c => {
    const d = wbDate(c.date || c.bill_start);
    if (start && d < start) return false;
    if (end && d > end) return false;
    if (pjf && c.project !== pjf) return false;
    if (mf && c.model !== mf) return false;
    if (!matchKeyword(c)) return false;
    return true;
  });
  page = 1;
  renderAll();
}

function resetFilters() {
  document.getElementById('f-keyword').value = '';
  ['f-project', 'f-model'].forEach(id => {
    const s = document.getElementById(id); s.selectedIndex = 0;
  });
  applyPreset('1m');  // 默认区间: 近1月
}

function buildOptions(selId, values) {
  const set = new Set(values.filter(Boolean));
  const sel = document.getElementById(selId);
  for (const v of [...set].sort((a, b) => String(a).localeCompare(String(b), 'zh-CN'))) {
    const opt = document.createElement('option');
    opt.value = v; opt.textContent = v;
    sel.appendChild(opt);
  }
}

// ═══════════════════════════════════════════
// 历史记录表: 排序 / 翻页
// ═══════════════════════════════════════════
function changePage(delta) {
  page += delta;
  renderTable();
}

function renderTable() {
  const rows = sortWbTableRows(wbHistoryRows(filtered, filteredCredits));
  const totalPages = pageSize === Infinity ? 1 : Math.max(1, Math.ceil(rows.length / pageSize));
  page = Math.max(1, Math.min(page, totalPages));
  document.getElementById('table-count').textContent = `共 ${rows.length} 行`;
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
  const spans = wbRateRowSpans(slice);
  for (let i = 0; i < slice.length; i++) {
    const r = slice[i];
    const tr = document.createElement('tr');
    if (r.anomaly) tr.className = 'anomaly-row';
    const creditsText = r.credits == null ? '—' : fmtCredits2(r.credits);
    let rateCell = '';
    if (spans[i] > 0) {
      const hasRate = r.credit_rate != null;
      const rateText = hasRate ? '¥' + fmtCreditRate4(r.credit_rate) : '—';
      const rateTitle = hasRate
        ? '1积分=¥' + fmtCreditRate4(r.credit_rate)
        : r.anomaly ? '数据异常（有积分无 Token），无有效汇率'
          : r.free ? '免费模型，无有效汇率' : '无有效汇率';
      rateCell = `<td rowspan="${spans[i]}" class="num rate-cell${hasRate ? '' : ' muted-cell'}" title="${rateTitle}">${rateText}</td>`;
    }
    tr.innerHTML = `
      <td>${r.date}</td>
      <td>${r.model}</td>
      <td>${r.type}</td>
      <td class="num">${fmtNum(r.tokens)}</td>
      <td class="num">${fmtCost(r.cost)}</td>
      <td class="num">${r.token_price == null ? '—' : fmtPrice(r.token_price)}</td>
      <td class="num">${creditsText}</td>
      <td class="num">${r.credit_price == null ? '—' : fmtCreditPrice(r.credit_price)}</td>
      ${rateCell}`;
    tbody.appendChild(tr);
  }
}

function renderAll() {
  const agg = wbAggregate(filtered, filteredCredits);
  renderSummary(agg);
  renderWbDailyTotal(agg);
  renderWbModelTotal(agg);
  renderWbModelComposition(agg);
  renderWbCreditRate();
  renderWbDailyUsage(agg);
  renderTable();
}

// ═══════════════════════════════════════════
// 快速区间预设 (以数据中最晚日期为基准, 积分异常日期也计入)
// ═══════════════════════════════════════════
function fmtDate(d) {
  const p = n => String(n).padStart(2, '0');
  return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate());
}

function maxBillDate() {
  let m = '';
  for (const r of ROWS) {
    const d = wbDate(r.bill_start);
    if (d > m) m = d;
  }
  for (const c of WB_CREDITS) {
    const d = wbDate(c.date || c.bill_start);
    if (d > m) m = d;
  }
  return m;
}

function markPreset(range) {
  document.querySelectorAll('#quick-presets .preset').forEach(b => {
    b.classList.toggle('active', b.dataset.range === range);
  });
}

function applyPreset(range) {
  if (range === 'all') {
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

// ═══════════════════════════════════════════
// 事件绑定
// ═══════════════════════════════════════════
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

document.querySelectorAll('#tabs-wb-gran button').forEach(btn => {
  btn.addEventListener('click', () => {
    document.querySelectorAll('#tabs-wb-gran button').forEach(b => b.classList.remove('active'));
    btn.classList.add('active');
    wbGran = btn.dataset.g;
    renderWbDailyTotal();
  });
});

[['tabs-wb-stack', 'stack', renderWbModelComposition],
 ['tabs-wb-usage', 'usage', renderWbDailyUsage]].forEach(([tabsId, key, render]) => {
  document.querySelectorAll('#' + tabsId + ' button').forEach(btn => {
    btn.addEventListener('click', () => {
      document.querySelectorAll('#' + tabsId + ' button').forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      wbMetric[key] = btn.dataset.m;
      render();
    });
  });
});

document.getElementById('f-page-size').addEventListener('change', e => {
  pageSize = e.target.value === 'all' ? Infinity : Number(e.target.value);
  page = 1;
  renderTable();
});

document.querySelectorAll('#quick-presets .preset').forEach(btn => {
  btn.addEventListener('click', () => applyPreset(btn.dataset.range));
});

['f-start', 'f-end', 'f-project', 'f-model'].forEach(id => {
  document.getElementById(id).addEventListener('change', () => {
    if (id === 'f-start' || id === 'f-end') markPreset(null);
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
  renderWbCreditRate();    // 图例换行数 / 底部留白随容器宽度变化, 需重算
  renderWbDailyUsage();
});

// ═══════════════════════════════════════════
// 初始化
// ═══════════════════════════════════════════
buildOptions('f-project', [...ROWS.map(r => r.project), ...WB_CREDITS.map(c => c.project)]);
buildOptions('f-model', [...ROWS.map(r => r.model), ...WB_CREDITS.map(c => c.model)]);
setTheme(document.documentElement.dataset.theme);
document.getElementById('btn-theme').addEventListener('click', toggleTheme);
applyPreset('1m');  // 初始默认区间: 近1月

// ═══════════════════════════════════════════
// 测试钩子: 纯函数 (仅浏览器环境暴露)
// ═══════════════════════════════════════════
if (typeof window !== 'undefined') {
  window.__wbReportTest = {
    wbAggregate, wbModelsForMetric, wbCreditRateLines, wbHistoryRows, sortWbTableRows,
    allocateCreditsByCost, wbRateRowSpans, wbFillDates, periodKey, periodSum,
    fmtCreditPrice, fmtCredits2, fmtCreditRate4, wbFmtMetric, fmtTokens, fmtCreditRate, niceAxis,
  };
}
