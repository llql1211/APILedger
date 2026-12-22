/**
 * APILedger - WorkBuddy 专题报告图表 JS 校验
 *
 * 用途: 无需浏览器, 用最小 DOM / ECharts 桩件跑一遍 data/workbuddy_report.html
 *       内嵌脚本, 校验"数据口径 / 免费与异常处理 / 图表与明细表"这类渲染出来
 *       看不出、只能靠肉眼核对的隐性问题。
 *
 * 口径约定 (与 src/workbuddy_report.js 一致):
 *   - 有 Token 无积分记录 → 免费 (积分 0, 积分单价 0, 不产生汇率点);
 *   - 有积分无 Token 记录 → 数据异常 (计入总积分, 不参与汇率 / 积分单价 / Token 构成);
 *   - 积分是账单整行合计, 不拆分到 Token 类型 → 明细表类型行积分列 "—",
 *     只有 "合计" 行显示积分; 积分单价 = 积分 ÷ 日×模型总 Token。
 *
 * 用法: pixi run check-workbuddy-report
 *       node tools/report_check/check_workbuddy.mjs <workbuddy_report.html 路径>
 *
 * 依赖: node >= 18 (DOM / ECharts 用最小桩件替代, 不联网)。报告需先生成。
 * 找不到报告时退出码 2, 检查失败时退出码 1, 全部通过退出码 0。
 *
 * 限制: 桩件不做布局计算 —— 不能发现排版问题 (图例换行、标签遮挡、刻度美观),
 *       那类问题只能在浏览器里看。本工具管"数据对不对", 不是"好不好看"。
 */

import fs from 'fs';

const REPORT_PATH = process.argv[2] || 'data/workbuddy_report.html';

if (!fs.existsSync(REPORT_PATH)) {
  console.error(`[ERROR] 找不到报告文件: ${REPORT_PATH}`);
  console.error('        先运行 pixi run report (默认带 --workbuddy-report) 生成报告, 或传入报告路径');
  process.exit(2);
}

const html = fs.readFileSync(REPORT_PATH, 'utf-8');
const scriptStart = html.indexOf('const DATA = ');
if (scriptStart < 0) {
  console.error('[ERROR] 报告里找不到内嵌脚本 (缺 "const DATA = "), 报告可能已损坏');
  process.exit(2);
}
const scriptBody = html.slice(scriptStart, html.lastIndexOf('</script>')).trim();

const CHART_IDS = [
  'chart-wb-daily-total', 'chart-wb-model-total', 'chart-wb-model-composition',
  'chart-wb-credit-rate', 'chart-wb-daily-usage',
];

// ═══════════════════════════════════════
// 最小 DOM / ECharts 桩件
// ═══════════════════════════════════════
function makeEnv() {
  const els = new Map();
  const options = {};
  const themes = {};
  const inits = [];
  const el = id => ({
    id, value: '', textContent: '', innerHTML: '', disabled: false, selectedIndex: 0,
    clientWidth: 1400, dataset: {}, style: {}, className: '',
    classList: { toggle() {}, add() {}, remove() {} },
    appendChild() {}, addEventListener() {}, remove() {},
  });
  const getEl = id => { if (!els.has(id)) els.set(id, el(id)); return els.get(id); };
  global.document = {
    getElementById: getEl,
    querySelectorAll: () => [],
    createElement: () => el(''),
    documentElement: { dataset: {}, style: {} },
  };
  global.window = global;
  global.addEventListener = () => {};
  global.localStorage = {
    store: {},
    getItem(k) { return Object.prototype.hasOwnProperty.call(this.store, k) ? this.store[k] : null; },
    setItem(k, v) { this.store[k] = String(v); },
  };
  global.echarts = {
    registerTheme: (name, cfg) => { themes[name] = cfg; },
    init: (e, theme) => {
      inits.push({ id: e && e.id, theme });
      return {
        setOption: o => { if (e && e.id) options[e.id] = o; },
        dispose() {},
        resize() {},
      };
    },
  };
  return { els, options, themes, inits, getEl };
}

function runReport(env, tail) {
  return new Function(scriptBody + '\n' + tail)();
}

// ═══════════════════════════════════════
// 断言
// ═══════════════════════════════════════
let failed = 0;
function ok(cond, msg, details) {
  console.log((cond ? '     ok  ' : '   FAIL  ') + msg);
  if (!cond) {
    failed++;
    for (const d of (details || []).slice(0, 5)) console.log('           - ' + d);
  }
}
const sum = a => (a || []).reduce((s, v) => s + Number(v || 0), 0);
const approx = (a, b, eps = 1e-6) => Math.abs(Number(a) - Number(b)) <= eps;
const near = (a, b, eps = 0.01) => Math.abs(Number(a) - Number(b)) <= eps;

// ═══════════════════════════════════════
// 1. 全量数据渲染
// ═══════════════════════════════════════
console.log(`\n报告: ${REPORT_PATH}`);
console.log('\n── 渲染与数据口径 ──');

const env = makeEnv();
const { ROWS, WB_CREDITS, PALETTE, T } = runReport(env,
  'filtered = ROWS; filteredCredits = WB_CREDITS; renderCharts();'
  + ' return { ROWS, WB_CREDITS, PALETTE, T: window.__wbReportTest };');
ok(!!T && typeof T.wbAggregate === 'function' && typeof T.wbHistoryRows === 'function',
   '专题报告暴露纯函数测试钩子 window.__wbReportTest');

if (!T) {
  console.log(failed ? `\n结果: ${failed} 项 FAIL\n` : '\n结果: 全部通过\n');
  process.exit(failed ? 1 : 0);
}

const wbRows = ROWS.filter(r => r.unit !== 'call' && (r.platform || '') === 'Workbuddy');
const wbCreds = WB_CREDITS.filter(c => (c.platform || '') === 'Workbuddy');
const hasToken = wbRows.some(r => Number(r.tokens || 0) > 0);
const hasCredit = wbCreds.some(c => Number(c.credits || 0) > 0);

// 独立口径 (不复用报告里的聚合函数): 按 (日, 模型) 汇总
const keyOf = (d, m) => JSON.stringify([String(d).slice(0, 10), m || '(空)']);
const indep = new Map();
const ensureKey = k => {
  if (!indep.has(k)) indep.set(k, { date: JSON.parse(k)[0], model: JSON.parse(k)[1], tokens: 0, cost: 0, credits: 0 });
  return indep.get(k);
};
for (const r of wbRows) {
  if (!r.bill_start) continue;
  const k = ensureKey(keyOf(r.bill_start, r.model));
  k.tokens += Number(r.tokens || 0);
  k.cost += Number(r.cost || 0);
}
for (const c of wbCreds) {
  const d = c.date || c.bill_start;
  if (!d) continue;
  const k = ensureKey(keyOf(d, c.model));
  k.credits += Number(c.credits || 0);
}
const indepKeys = [...indep.values()];
const expect = {
  tokens: sum(wbRows.map(r => r.tokens)),
  cost: sum(wbRows.map(r => r.cost)),
  credits: sum(wbCreds.map(c => c.credits)),
  validCost: sum(indepKeys.filter(k => k.tokens > 0 && k.credits > 0).map(k => k.cost)),
  validCredits: sum(indepKeys.filter(k => k.tokens > 0 && k.credits > 0).map(k => k.credits)),
  anomalyKeys: indepKeys.filter(k => k.tokens <= 0 && k.credits > 0).length,
  freeKeys: indepKeys.filter(k => k.tokens > 0 && k.credits <= 0).length,
  hasValidRate: indepKeys.some(k => k.tokens > 0 && k.credits > 0),
};
const agg = T.wbAggregate(ROWS, WB_CREDITS);
ok(approx(agg.totals.tokens, expect.tokens)
   && near(agg.totals.cost, expect.cost, 1e-6)
   && near(agg.totals.credits, expect.credits, 1e-6),
   '聚合总计: 仅 WorkBuddy token 行与积分行, Token / 等价花费 / 积分合计一致',
   [`实际 ${JSON.stringify(agg.totals)} / 期望 ${JSON.stringify(expect)}`]);
ok(approx(agg.totals.validCost, expect.validCost) && approx(agg.totals.validCredits, expect.validCredits),
   '有效汇率分子分母只统计同时有 Token 与积分的日×模型 (免费与异常均排除)',
   [`实际 ${agg.totals.validCost}/${agg.totals.validCredits} / 期望 ${expect.validCost}/${expect.validCredits}`]);
ok(agg.totals.anomalyKeys === expect.anomalyKeys,
   '有积分无 Token 的日×模型计为数据异常', [`实际 ${agg.totals.anomalyKeys} / 期望 ${expect.anomalyKeys}`]);
ok(agg.keys.filter(k => k.free).length === expect.freeKeys,
   '有 Token 无积分的日×模型按免费处理', [`实际 ${agg.keys.filter(k => k.free).length} / 期望 ${expect.freeKeys}`]);

// 期望渲染出 option 的图表 (按当前数据形态决定哪些图不应是空态)
const expectedCharts = CHART_IDS.filter(id => {
  if (id === 'chart-wb-model-composition' || id === 'chart-wb-daily-usage') return hasToken;
  if (id === 'chart-wb-credit-rate') return expect.hasValidRate;
  return hasToken || hasCredit;
});
if (!hasToken && !hasCredit) {
  console.log('     --  报告内无 WorkBuddy 数据, 跳过图表数据类检查 (仅做空态与纯函数检查)');
} else {
  for (const id of expectedCharts) ok(!!env.options[id], `图表 ${id} 渲染出 option`);
  for (const id of CHART_IDS) {
    if (!expectedCharts.includes(id)) ok(!env.options[id], `无对应数据时图表 ${id} 走空态而非旧图`);
  }

  // ── 主题: 两套不透明画布背景, 默认全部用浅色主题 ──
  const lightCfg = env.themes['apiLedgerLight'];
  const darkCfg = env.themes['apiLedgerDark'];
  ok(!!(lightCfg && lightCfg.backgroundColor && darkCfg && darkCfg.backgroundColor),
     '浅色/暗色主题都注册了不透明画布背景');
  const mixed = env.inits.filter(i => i.theme !== 'apiLedgerLight').map(i => `${i.id}: ${i.theme}`);
  ok(env.inits.length > 0 && mixed.length === 0, '默认(浅色)渲染下所有图表都用浅色主题', mixed);

  // ── ① 每日总用量: 单序列柱状, 合计与总计一致, 逐日补齐 ──
  if (env.options['chart-wb-daily-total']) {
    const opt = env.options['chart-wb-daily-total'];
    ok(opt.series.length === 1 && opt.series[0].type === 'bar',
       '每日总用量为单序列柱状图');
    ok(approx(sum(opt.series[0].data), expect.tokens),
       '每日总用量默认 Token 合计 = 全部 token 行用量',
       [`实际 ${sum(opt.series[0].data)} / 期望 ${expect.tokens}`]);
    const dates = opt.xAxis.data;
    ok(dates.length > 0 && dates.every((d, i) => i === 0 || d > dates[i - 1]),
       '每日总用量日期升序且不重复');
    const dateSet = new Set(wbRows.map(r => String(r.bill_start).slice(0, 10))
      .concat(wbCreds.map(c => String(c.date || c.bill_start).slice(0, 10))));
    const first = [...dateSet].sort()[0], last = [...dateSet].sort().slice(-1)[0];
    const diffDays = Math.round((new Date(last + 'T00:00:00') - new Date(first + 'T00:00:00')) / 86400000) + 1;
    ok(dates.length === diffDays, '每日总用量逐日补齐 (最小~最大日期连续)', [`${dates.length} vs ${diffDays}`]);
  }
  // 切换到等价花费 / 积分
  for (const [metric, expected, label] of [
    ['cost', expect.cost, '等价花费'],
    ['credits', expect.credits, '积分'],
  ]) {
    const mEnv = makeEnv();
    runReport(mEnv,
      `filtered = ROWS; filteredCredits = WB_CREDITS; wbMetric.total = "${metric}"; renderWbDailyTotal(); return {};`);
    const opt = mEnv.options['chart-wb-daily-total'];
    const got = opt ? (opt.series[0].data || []) : [];
    ok(!!opt && (metric === 'credits' || near(sum(got), expected, 0.01))
       && (metric !== 'credits' || near(sum(got), expected, 1e-6)),
       `每日总用量切到${label}后合计 = 全部${label}`,
       [`实际 ${sum(got)} / 期望 ${expected}`]);
  }

  // ── ② 模型总 Token / 等价花费 / 积分对比: 三根百分比条 ──
  if (env.options['chart-wb-model-total']) {
    const opt = env.options['chart-wb-model-total'];
    const names = (opt.series || []).map(s => s.name);
    ok(names.join('|') === 'Tokens|等价花费|积分',
       '模型总对比含 Tokens / 等价花费 / 积分三个系列', [names.join('|')]);
    const wantModels = agg.models
      .filter(g => g.tokens > 0 || g.credits > 0)
      .map(g => g.name);
    const top = [...((opt.yAxis || {}).data || [])].reverse();
    ok(top.join('|') === wantModels.join('|'),
       '模型总对比包含全部有数据的模型, 并按 Token 总量降序',
       [`实际 ${top.join(', ')} / 期望 ${wantModels.join(', ')}`]);
    for (const [series, total, label] of [
      ['Tokens', expect.tokens, 'Token'],
      ['等价花费', expect.cost, '等价花费'],
      ['积分', expect.credits, '积分'],
    ]) {
      const s = (opt.series || []).find(x => x.name === series);
      ok(!!s && (total > 0 ? near(sum(s.data), 100, 0.01) : true),
         `${label} 系列按模型占总量百分比, 合计 100%`,
         [`实际 ${s && sum(s.data)}`]);
    }
  }

  // ── ③ 模型 Token / 费用构成对比 (默认 Token 类型) ──
  if (env.options['chart-wb-model-composition']) {
    const opt = env.options['chart-wb-model-composition'];
    const names = (opt.series || []).map(s => s.name);
    ok(names.join('|') === '缓存输入|输入|输出',
       'Token 构成对比按缓存输入 / 输入 / 输出三桶堆叠', [names.join('|')]);
    const bad = [];
    const cats = (opt.yAxis || {}).data || [];
    cats.forEach((name, i) => {
      const total = (opt.series || []).reduce((s, ser) => s + Number(ser.data[i] || 0), 0);
      if (Math.abs(total - 100) > 0.05) bad.push(`${name}: ${total}`);
    });
    ok(bad.length === 0, '每个模型的 Token 类型堆叠合计 = 100%', bad);
    const badAbs = [];
    cats.forEach((name, i) => {
      const want = agg.models.find(g => g.name === name);
      if (!want) { badAbs.push(`${name}: 找不到模型`); return; }
      // 只有有 token 的模型应进入 Token 构成图
      (opt.series || []).forEach(ser => {
        const typeTotal = want.types.get(ser.name) || { tokens: 0 };
        const share = want.tokens ? typeTotal.tokens / want.tokens * 100 : 0;
        if (Math.abs(Number(ser.data[i] || 0) - share) > 0.01) {
          badAbs.push(`${name}/${ser.name}: ${ser.data[i]} vs ${share.toFixed(2)}`);
        }
      });
    });
    ok(badAbs.length === 0, 'Token 构成各桶占比 = 该类型 Token ÷ 模型总 Token', badAbs);

    // 切到费用 / 积分
    const costEnv = makeEnv();
    runReport(costEnv,
      'filtered = ROWS; filteredCredits = WB_CREDITS; wbMetric.stack = "cost"; renderWbModelComposition(); return {};');
    const costOpt = costEnv.options['chart-wb-model-composition'];
    const costBad = [];
    if (costOpt) {
      ((costOpt.yAxis || {}).data || []).forEach((name, i) => {
        const total = (costOpt.series || []).reduce((s, ser) => s + Number(ser.data[i] || 0), 0);
        if (Math.abs(total - 100) > 0.05) costBad.push(`${name}: ${total}`);
      });
    }
    ok(!!costOpt && costBad.length === 0,
       '费用口径下每个模型的类型堆叠合计 = 100%', costBad);

    const creditEnv = makeEnv();
    runReport(creditEnv,
      'filtered = ROWS; filteredCredits = WB_CREDITS; wbMetric.stack = "credits"; renderWbModelComposition(); return {};');
    const creditOpt = creditEnv.options['chart-wb-model-composition'];
    if (hasCredit) {
      const names = ((creditOpt && creditOpt.series) || []).map(s => s.name);
      ok(!!creditOpt && names.join('|') === '积分'
         && near(sum(creditOpt.series[0].data), 100, 0.01),
         '积分构成按模型合计单系列显示 (不伪造 Token 类型拆分), 占比合计 100%',
         [names.join('|')]);
    } else {
      ok(!creditOpt, '无积分数据时积分构成走空态');
    }
  }

  // ── ④ 各模型积分汇率: 仅有效日×模型有值; 免费/异常不上图; 总体 = Σ费用/Σ积分 ──
  if (env.options['chart-wb-credit-rate']) {
    const opt = env.options['chart-wb-credit-rate'];
    const dates = (opt.xAxis || {}).data || [];
    const overall = (opt.series || []).find(s => s.name === 'WorkBuddy 总体');
    const modelSeries = (opt.series || []).filter(s => s.name !== 'WorkBuddy 总体');
    const rateBad = [];
    let validPts = 0;
    for (const s of modelSeries) {
      s.data.forEach((v, i) => {
        const date = dates[i];
        const key = indep.get(keyOf(date, s.name));
        const want = key && key.tokens > 0 && key.credits > 0 ? key.cost / key.credits : null;
        if (want == null) {
          if (v != null) rateBad.push(`${s.name} ${date}: 应为空点 (免费/异常), 实际 ${v}`);
        } else {
          validPts++;
          if (v == null || !near(v, want, 1e-9)) rateBad.push(`${s.name} ${date}: ${v} vs ${want}`);
        }
      });
    }
    ok(rateBad.length === 0,
       `各模型汇率点 (${validPts} 个) = 当日等价花费 ÷ 当日积分, 免费与数据异常不上图`, rateBad);
    const overallBad = [];
    if (overall) {
      overall.data.forEach((v, i) => {
        const date = dates[i];
        const ds = indepKeys.filter(k => k.date === date);
        const cost = sum(ds.filter(k => k.tokens > 0 && k.credits > 0).map(k => k.cost));
        const credits = sum(ds.filter(k => k.tokens > 0 && k.credits > 0).map(k => k.credits));
        const want = credits > 0 ? cost / credits : null;
        if (want == null) {
          if (v != null) overallBad.push(`${date}: 应为空点, 实际 ${v}`);
        } else if (v == null || !near(v, want, 1e-9)) {
          overallBad.push(`${date}: ${v} vs ${want}`);
        }
      });
    }
    ok(!!overall && overallBad.length === 0
       && String(overall && overall.lineStyle && overall.lineStyle.type) === 'dashed',
       '总体汇率虚线 = 有效日×模型的 Σ费用 ÷ Σ积分 (不是各模型汇率平均)', overallBad);
  }

  // ── ⑤ 每日模型用量: 按日×模型堆叠, 默认 Token, 可切等价花费 / 积分 ──
  if (env.options['chart-wb-daily-usage']) {
    const opt = env.options['chart-wb-daily-usage'];
    ok((opt.series || []).length > 0
       && opt.series.every(s => s.type === 'bar' && s.stack === 'usage'),
       '每日模型用量为堆叠柱形图');
    ok(approx(sum((opt.series || []).map(s => sum(s.data))), expect.tokens),
       '每日模型用量默认 Token 合计 = 全部 token 行用量',
       [`实际 ${sum((opt.series || []).map(s => sum(s.data)))} / 期望 ${expect.tokens}`]);
    const tokenSeries = (opt.series || []).map(s => s.name);
    const wantTokenModels = agg.models.filter(g => g.tokens > 0).map(g => g.name);
    ok(tokenSeries.join('|') === wantTokenModels.join('|'),
       '每日模型用量包含全部有 Token 的模型并按 Token 降序',
       [`实际 ${tokenSeries.join(', ')} / 期望 ${wantTokenModels.join(', ')}`]);

    const costEnv = makeEnv();
    runReport(costEnv,
      'filtered = ROWS; filteredCredits = WB_CREDITS; wbMetric.usage = "cost"; renderWbDailyUsage(); return {};');
    const costOpt = costEnv.options['chart-wb-daily-usage'];
    ok(!!costOpt && costOpt.series.map(s => s.name).join('|') === tokenSeries.join('|')
       && near(sum(costOpt.series.map(s => sum(s.data))), expect.cost, 0.01),
       '切到等价花费后模型顺序不变, 堆叠合计 = 全部等价花费',
       [`实际 ${costOpt && sum(costOpt.series.map(s => sum(s.data)))} / 期望 ${expect.cost}`]);

    const creditEnv = makeEnv();
    runReport(creditEnv,
      'filtered = ROWS; filteredCredits = WB_CREDITS; wbMetric.usage = "credits"; renderWbDailyUsage(); return {};');
    const creditOpt = creditEnv.options['chart-wb-daily-usage'];
    if (hasCredit) {
      const wantCreditModels = agg.models.filter(g => g.credits > 0).map(g => g.name);
      ok(!!creditOpt
         && creditOpt.series.map(s => s.name).join('|') === wantCreditModels.join('|')
         && near(sum(creditOpt.series.map(s => sum(s.data))), expect.credits, 1e-6),
         '切到积分后含全部有积分模型 (含异常), 堆叠合计 = 全部积分',
         [`实际 ${creditOpt && sum(creditOpt.series.map(s => sum(s.data)))} / 期望 ${expect.credits}`]);
    } else {
      ok(!creditOpt, '无积分数据时每日模型积分用量走空态');
    }
  }
}

// ── 明细表数据: 类型行 + 合计行, 积分不拆分到类型 ──
const history = T.wbHistoryRows(ROWS, WB_CREDITS);
const histBad = [];
const totalRows = history.filter(r => r.type === '合计');
for (const k of indepKeys) {
  const keyRows = history.filter(r => r.date === k.date && r.model === k.model);
  const totals = keyRows.filter(r => r.type === '合计');
  if (k.tokens > 0) {
    if (totals.length !== 1) { histBad.push(`${k.date} ${k.model}: 合计行数 ${totals.length}`); continue; }
    const tr = totals[0];
    const detailTokens = sum(keyRows.filter(r => r.type !== '合计').map(r => r.tokens));
    const detailCost = sum(keyRows.filter(r => r.type !== '合计').map(r => r.cost));
    if (detailTokens !== k.tokens) histBad.push(`${k.date} ${k.model}: 明细 tokens ${detailTokens} != ${k.tokens}`);
    if (!near(detailCost, k.cost, 1e-6)) histBad.push(`${k.date} ${k.model}: 明细 cost ${detailCost} != ${k.cost}`);
    if (tr.credits !== (k.credits > 0 ? k.credits : 0)) histBad.push(`${k.date} ${k.model}: 合计积分 ${tr.credits}`);
    if (tr.free !== (k.credits <= 0)) histBad.push(`${k.date} ${k.model}: 免费标记错误`);
    if (k.credits <= 0 && tr.credit_price !== 0) histBad.push(`${k.date} ${k.model}: 免费积分单价应为 0`);
    if (k.credits > 0 && !near(tr.credit_price, k.credits * 1e6 / k.tokens, 1e-6)) {
      histBad.push(`${k.date} ${k.model}: 积分单价 ${tr.credit_price}`);
    }
    if (keyRows.filter(r => r.type !== '合计').some(r => r.credits != null)) {
      histBad.push(`${k.date} ${k.model}: 类型明细行不应带积分`);
    }
  } else if (k.credits > 0) {
    const anomalyRows = keyRows.filter(r => r.type === '数据异常');
    if (anomalyRows.length !== 1) { histBad.push(`${k.date} ${k.model}: 数据异常行数 ${anomalyRows.length}`); continue; }
    const ar = anomalyRows[0];
    if (!ar.anomaly || ar.tokens !== 0 || ar.credit_price !== null || !approx(ar.credits, k.credits)) {
      histBad.push(`${k.date} ${k.model}: 数据异常行口径错误`);
    }
  } else {
    histBad.push(`${k.date} ${k.model}: 无 Token 且无正积分却有表格行`);
  }
}
ok(histBad.length === 0,
   `历史记录 ${history.length} 行 (${totalRows.length} 个合计): 类型明细 tokens/费用可拆分, 积分只在合计/异常行`,
   histBad);
ok(history.every(r => typeof r.date === 'string' && r.date.length === 10),
   '历史记录时间按天 (YYYY-MM-DD) 展示');
ok(history.every(r => ['缓存输入', '输入', '输出'].includes(r.type)
   || r.type === '合计' || r.type === '数据异常'),
   '历史记录类型为缓存输入 / 输入 / 输出 + 合计 / 数据异常');
const sortedByCostDesc = T.sortWbTableRows(history, 'cost', -1);
ok(sortedByCostDesc.every((r, i) => i === 0
   || Number(sortedByCostDesc[i - 1].cost || 0) >= Number(r.cost || 0)),
   '表格可按等价金额降序排序');
const sortedByDateDesc = T.sortWbTableRows(history, 'date', -1);
ok(sortedByDateDesc.every((r, i) => i === 0 || r.date <= sortedByDateDesc[i - 1].date),
   '表格可按日期降序排序');

// ── 免费 / 数据异常 / 范围: 手造数据的纯函数校验 ──
const rowsH = [
  { bill_start: '2026-12-18', platform: 'Workbuddy', project: 'dsh', model: 'DS', type: '输入', tokens: 100, cost: 2, unit: 'token' },
  { bill_start: '2026-12-19', platform: 'Workbuddy', project: 'dsh', model: 'DS', type: '输入', tokens: 100, cost: 3, unit: 'token' },
  { bill_start: '2026-12-18', platform: 'Workbuddy', project: 'dsh', model: 'Free', type: '输入', tokens: 50, cost: 1, unit: 'token' },
  { bill_start: '2026-12-18', platform: 'Workbuddy', project: 'dsh', model: 'Free', type: '缓存输入', tokens: 50, cost: 0.1, unit: 'token' },
  { bill_start: '2026-12-18', platform: 'Other', project: 'dsh', model: 'X', type: '输入', tokens: 999, cost: 99, unit: 'token' },
];
const credH = [
  { date: '2026-12-18', platform: 'Workbuddy', project: 'dsh', model: 'DS', credits: 2 },
  { date: '2026-12-19', platform: 'Workbuddy', project: 'dsh', model: 'DS', credits: 0 },
  { date: '2026-12-19', platform: 'Workbuddy', project: 'dsh', model: 'Anom', credits: 5 },
  { date: '2026-12-18', platform: 'Other', project: 'dsh', model: 'Anom', credits: 100 },
];
const aggH = T.wbAggregate(rowsH, credH);
ok(aggH.totals.tokens === 300 && approx(aggH.totals.cost, 6.1)
   && aggH.totals.credits === 7 && !aggH.models.some(g => g.name === 'X'),
   '手造数据: 仅 WorkBuddy 行参与; 无 Token 有积分的 Anom 积分计入总计, Other 平台排除',
   [JSON.stringify(aggH.totals)]);
ok(aggH.totals.validCost === 2 && aggH.totals.validCredits === 2
   && aggH.totals.anomalyKeys === 1,
   '手造数据: 有效汇率只含同时有 Token 与积分的 DS 12-18; 异常不计入',
   [JSON.stringify(aggH.totals)]);
ok(aggH.keys.filter(k => k.free).length === 2
   && aggH.keys.some(k => k.model === 'Free' && k.date === '2026-12-18' && k.free && k.credits === 0)
   && aggH.keys.some(k => k.model === 'Anom' && k.anomaly && k.tokens === 0),
   '手造数据: 有 Token 无积分 → 免费 (credits 0); 有积分无 Token → 数据异常');
const rateH = T.wbCreditRateLines(rowsH, credH);
const dsLine = rateH.lines.find(l => l.name === 'DS');
ok(rateH.lines.length === 1 && dsLine
   && dsLine.data[0] === 1 && dsLine.data[1] === null
   && !rateH.lines.some(l => l.name === 'Free' || l.name === 'Anom')
   && rateH.overall.data[0] === 1 && rateH.overall.data[1] === null,
   '手造数据: 免费与异常都不产生汇率点, 当日积分 0 断线, 总体只算有效键',
   [JSON.stringify(rateH)]);
const histH = T.wbHistoryRows(rowsH, credH);
const freeRow = histH.find(r => r.model === 'Free' && r.type === '合计');
const anomRow = histH.find(r => r.model === 'Anom' && r.type === '数据异常');
const dsDetail = histH.filter(r => r.model === 'DS' && r.date === '2026-12-18' && r.type === '输入');
const dsTotal = histH.find(r => r.model === 'DS' && r.date === '2026-12-18' && r.type === '合计');
ok(!!freeRow && freeRow.free && freeRow.credits === 0 && freeRow.credit_price === 0
   && !!anomRow && anomRow.anomaly && anomRow.credits === 5 && anomRow.credit_price === null
   && dsDetail.length === 1 && dsDetail[0].credits === null
   && !!dsTotal && dsTotal.credits === 2 && approx(dsTotal.credit_price, 20000)
   && !histH.some(r => r.model === 'X' || r.model === 'Anom' && r.credits === 100),
   '手造数据明细表: 免费合计积分为 0; 异常行单列; 类型行积分 —; 合计行积分单价 = 积分/M Token',
   [JSON.stringify({ freeRow, anomRow, dsTotal })]);

// ── 空态: 不抛异常, 给出提示 ──
const emptyEnv = makeEnv();
let emptyErr = null;
try {
  runReport(emptyEnv,
    'filtered = []; filteredCredits = []; renderAll(); return {};');
} catch (e) { emptyErr = e; }
ok(!emptyErr, '空数据下 renderAll 不抛异常', [emptyErr && String(emptyErr)]);
ok(emptyEnv.els.get('chart-wb-daily-total')
   && String(emptyEnv.els.get('chart-wb-daily-total').innerHTML).includes('无'),
   '空数据下图表显示空态提示而非残留旧图');

// ── 主题切换 ──
const darkEnv = makeEnv();
let themeErr = null;
try {
  runReport(darkEnv,
    'filtered = ROWS; filteredCredits = WB_CREDITS; toggleTheme(); return {};');
} catch (e) { themeErr = e; }
ok(!themeErr && darkEnv.inits.some(i => i.theme === 'apiLedgerDark'),
   '切换暗色主题后图表按暗色主题重建', [themeErr && String(themeErr)]);

console.log(failed ? `\n结果: ${failed} 项 FAIL\n` : '\n结果: 全部通过\n');
process.exit(failed ? 1 : 0);
