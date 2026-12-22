/**
 * APILedger - 报告图表 JS 校验
 *
 * 用途: 无需浏览器, 跑一遍 data/report.html 内嵌的图表脚本, 校验"数据口径 /
 *       tooltip 文案 / 空态"这类渲染出来看不出、只能靠肉眼的隐性问题。
 *       校验项全部是稳定不变量 (不写死布局数字):
 *         1. 所有图表容器都拿到了 ECharts option (脚本没崩、没改名)
 *         2. 浅色/暗色两套主题都注册了不透明画布背景, 且同一轮渲染里各图同主题
 *         3. 切到暗色后: 使用暗色画布 + 暗色系列配色, option 里不残留浅色硬编码
 *         4. 趋势图: 费用为柱状, Tokens 为曲线; 有按次计费行时多一条"按次调用"曲线
 *         5. 每日用量: 按日堆叠柱, 模型展示全部并按总 Token 排名 (前 N 名与构成对比一致, 多的在下),
 *            切费用不重排, 两种指标的堆叠合计均与明细一致; 图例悬停灰显联动不被 hoverLayer 优化关闭;
 *            每日平台用量同口径 (按平台汇总, Token/费用切换, 切费用不重排)
 *         6. 均价曲线每个点都等于当日该模型 费用/用量 折算均价, 且不含按次计费行
 *         7. 均价 tooltip 的类型占比合计 100.00% 且保留 2 位小数
 *         8. 各图表 tooltip 文案不含 undefined / NaN
 *         9. 项目排序图按 Token 降序、按次调用工具图按费用降序, 百分比口径正确
 *        10. 空态 (无筛选结果 / 金额全为 0 / 只有按次计费行) 不抛异常, 且给出对应的空态提示
 *        11. window.__reportTest 暴露的纯函数可直接调用且口径正确
 *            (报告脚本已外置到 src/report.js, 钩子让这些函数不必整段脚本跑)
 *
 * 用法: pixi run check-report
 *       node tools/report_check/check.mjs <report.html 路径>   (默认 data/report.html)
 *
 * 依赖: node >= 18 (DOM / ECharts 用最小桩件替代, 不联网)。报告需先由 main.py 生成。
 *
 * 输出: 逐项 ok / FAIL, 有问题时退出码 1, 找不到报告时退出码 2。
 *
 * 限制: 桩件不计算布局 —— **不能**发现排版问题 (图例换行、标签遮挡、刻度美观),
 *       那类问题只能在浏览器里看。本工具管的是"数据对不对", 不是"好不好看"。
 */

import fs from 'fs';

const REPORT_PATH = process.argv[2] || 'data/report.html';

if (!fs.existsSync(REPORT_PATH)) {
  console.error(`[ERROR] 找不到报告文件: ${REPORT_PATH}`);
  console.error('        先运行 pixi run python main.py 生成报告, 或传入报告路径');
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
  'chart-trend', 'chart-model', 'chart-stack', 'chart-usage', 'chart-platform-usage', 'chart-price',
  'chart-project', 'chart-call', 'chart-platform-bar',
];
// WorkBuddy 积分图表 (开关关闭时不创建, 开启时才纳入检查)
const CREDIT_CHART_IDS = ['chart-wb-rate', 'chart-wb-share'];
// 趋势图第三曲线名 (所有按次计费项合计; 分类明细在 tooltip), 与 src/report.js 保持一致
const CALL_SERIES = '按次调用';

// ═══════════════════════════════════════════
// 最小 DOM / ECharts 桩件
// ═══════════════════════════════════════════
// 元素按 id 复用 (与真实 DOM 一致), echarts.init 收到的元素带 id →
// 采集到的 option 能直接对应到图表, 不依赖渲染顺序。
function makeEnv() {
  const els = new Map();
  const options = {};
  const themes = {};   // registerTheme 注册的主题
  const inits = [];    // echarts.init 调用记录 { id, theme }
  const el = id => ({
    id, value: '', textContent: '', innerHTML: '', disabled: false, selectedIndex: 0,
    clientWidth: 1400, dataset: {}, style: {},
    classList: { toggle() {}, add() {}, remove() {} },
    appendChild() {}, addEventListener() {}, remove() {},
  });
  const getEl = id => { if (!els.has(id)) els.set(id, el(id)); return els.get(id); };

  global.document = {
    getElementById: getEl, querySelectorAll: () => [], createElement: () => el(''),
    documentElement: { dataset: {}, style: {} },   // 主题写在 <html data-theme> 上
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
  return { els, options, themes, inits, getEl, document: global.document, localStorage: global.localStorage };
}

// 跑一遍报告脚本, 末尾追加 tail (可访问脚本作用域内的 filtered / ROWS / renderCharts 等)
function runReport(env, tail) {
  return new Function(scriptBody + '\n' + tail)();
}

// ═══════════════════════════════════════════
// 断言
// ═══════════════════════════════════════════
let failed = 0;
function ok(cond, msg, details) {
  console.log((cond ? '     ok  ' : '   FAIL  ') + msg);
  if (!cond) {
    failed++;
    for (const d of (details || []).slice(0, 5)) console.log('           - ' + d);
  }
}

// ═══════════════════════════════════════════
// 1. 全量数据下渲染, 检查图表与数据口径
// ═══════════════════════════════════════════
console.log(`\n报告: ${REPORT_PATH}`);
console.log('\n── 渲染与数据口径 ──');

const env = makeEnv();
const { ROWS, PALETTE, WB_CREDITS_ENABLED: creditsOn, WB_CREDITS } = runReport(env,
  'const off = typeof WB_CREDITS_ENABLED !== "undefined" && WB_CREDITS_ENABLED;'
  + ' filtered = ROWS; renderCharts();'
  + ' return { ROWS, PALETTE, WB_CREDITS_ENABLED: off, WB_CREDITS: typeof WB_CREDITS !== "undefined" ? WB_CREDITS : [] };');
const ALL_CHART_IDS = creditsOn ? [...CHART_IDS, ...CREDIT_CHART_IDS] : CHART_IDS;
const hasCreditData = creditsOn
  && (WB_CREDITS || []).some(c => c.platform === 'Workbuddy' && Number(c.credits) > 0)
  && ROWS.some(r => r.platform === 'Workbuddy' && r.unit !== 'call' && Number(r.tokens) > 0);

const callRowsAll = ROWS.filter(r => r.unit === 'call');
const hasCallChart = callRowsAll.some(r => Number(r.tokens || 0) > 0 || Number(r.cost || 0) > 0);
const hasProjectChart = ROWS.some(r =>
  Number(r.cost || 0) > 0 || (r.unit !== 'call' && Number(r.tokens || 0) > 0));
// 按当前报告数据决定哪些图表应有内容 (按次调用 / 项目图在无对应数据时走空态)
const expectedCharts = CHART_IDS.filter(id => {
  if (id === 'chart-call') return hasCallChart;
  if (id === 'chart-project') return hasProjectChart;
  return true;
});
if (hasCreditData) expectedCharts.unshift(...CREDIT_CHART_IDS);

// 期望的分组口径 (与 report.js 的 projectGroups / callToolGroups 同口径, 用于校验渲染结果)
function projectTotals(rows) {
  const map = new Map();
  for (const r of rows) {
    const name = r.project || '(空)';
    const g = map.get(name) || { tokens: 0, cost: 0 };
    if (r.unit !== 'call') g.tokens += Number(r.tokens || 0);
    g.cost += Number(r.cost || 0);
    map.set(name, g);
  }
  return map;
}
function platformTotals(rows) {
  const map = new Map();
  for (const r of rows) {
    const name = r.platform || '(空)';
    const g = map.get(name) || { tokens: 0, cost: 0 };
    if (r.unit !== 'call') g.tokens += Number(r.tokens || 0);
    g.cost += Number(r.cost || 0);
    map.set(name, g);
  }
  return map;
}
function callToolTotals(rows) {
  const map = new Map();
  for (const r of rows.filter(x => x.unit === 'call')) {
    const name = r.type || r.model || '(空)';
    const g = map.get(name) || { count: 0, cost: 0 };
    g.count += Number(r.tokens || 0);
    g.cost += Number(r.cost || 0);
    map.set(name, g);
  }
  return map;
}
function descendingBy(rows, key) {
  return rows.every((row, i) => i === 0 || Number(rows[i - 1][key] || 0) >= Number(row[key] || 0));
}

if (!ROWS.length) {
  console.log('     --  报告内无记录, 跳过数据类检查 (只做空态检查)');
} else {
  for (const id of expectedCharts) {
    ok(!!env.options[id], `图表 ${id} 渲染出 option`);
  }

  // ── 画布必须有不透明背景: 图例/坐标轴文字画在 canvas 像素里, 浏览器/扩展的强制
  //    暗色只能反色 DOM → 透明画布会让变暗的 DOM 压住图内文字; 两套主题都要给画布底 ──
  const lum = hex => {                         // 相对亮度 (0 黑 ~ 1 白), 判断底色明暗
    const m = /^#([0-9a-f]{6})$/i.exec(String(hex));
    if (!m) return -1;
    const n = parseInt(m[1], 16);
    const ch = [n >> 16 & 255, n >> 8 & 255, n & 255].map(v => {
      v /= 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4);
    });
    return 0.2126 * ch[0] + 0.7152 * ch[1] + 0.0722 * ch[2];
  };
  const lightCfg = env.themes['apiLedgerLight'], darkCfg = env.themes['apiLedgerDark'];
  ok(!!(lightCfg && lightCfg.backgroundColor && darkCfg && darkCfg.backgroundColor),
     '浅色/暗色主题都注册了不透明画布背景 (暗色环境下图内文字不被压住)',
     [`已注册主题: ${Object.keys(env.themes).join(', ') || '无'}`]);
  ok(lum(lightCfg && lightCfg.backgroundColor) > 0.5 && lum(darkCfg && darkCfg.backgroundColor) < 0.2,
     '浅色主题画布底浅 / 暗色主题画布底深',
     [`浅色 ${lightCfg && lightCfg.backgroundColor} / 暗色 ${darkCfg && darkCfg.backgroundColor}`]);
  const mixed = env.inits.filter(i => i.theme !== 'apiLedgerLight').map(i => `${i.id}: ${i.theme}`);
  ok(env.inits.length > 0 && mixed.length === 0, '默认(浅色)渲染下所有图表都用浅色主题', mixed);

  // ── 图内数值标注色 (条形右侧的绝对值): 浅色沿用 ECharts 默认, 暗色必须显式给浅色 ──
  const lightLabels = ((env.options['chart-model'] || {}).series || []).map(s => s.label && s.label.color);
  ok(lightLabels.length > 0 && lightLabels.every(c => c === PALETTE.light.label),
     '浅色下数值标注沿用默认色 (加暗色不该改动浅色观感)', [`实际: ${lightLabels.join(', ')}`]);

  // ── 趋势图: 费用柱 + Tokens 曲线 (+ 有按次计费行时的按次调用曲线) ──
  const trendOpt = env.options['chart-trend'];
  if (!trendOpt) {
    ok(false, '趋势图未渲染, 无法校验序列类型');
  } else {
    const byName = n => (trendOpt.series || []).find(s => s.name === n);
    const costS = byName('费用'), tokenS = byName('Tokens');
    ok(!!(costS && costS.type === 'bar'), '趋势图费用为柱状图', [`实际: ${costS && costS.type}`]);
    ok(!!(tokenS && tokenS.type === 'line'), '趋势图 Tokens 为曲线', [`实际: ${tokenS && tokenS.type}`]);

    const sum = a => (a || []).reduce((s, v) => s + Number(v || 0), 0);
    const expectCost = ROWS.reduce((s, r) => s + Number(r.cost || 0), 0);
    const expectTokens = ROWS.filter(r => r.unit !== 'call')
      .reduce((s, r) => s + Number(r.tokens || 0), 0);
    ok(Math.abs(sum(costS.data) - expectCost) < 0.01,
       '趋势图费用柱合计 = 全部记录费用 (含按次计费项)',
       [`实际 ${sum(costS.data)} / 期望 ${expectCost}`]);
    ok(sum(tokenS.data) === expectTokens,
       '趋势图 Tokens 曲线合计 = token 计量行 (不含调用次数)',
       [`实际 ${sum(tokenS.data)} / 期望 ${expectTokens}`]);

    const callRows = ROWS.filter(r => r.unit === 'call');
    const callS = byName(CALL_SERIES);
    if (callRows.length) {
      const expectCalls = callRows.reduce((s, r) => s + Number(r.tokens || 0), 0);
      ok(!!(callS && callS.type === 'line' && callS.yAxisIndex === 2),
         '有按次计费记录时, 趋势图含独立调用曲线 (第三 Y 轴)',
         [`实际: ${JSON.stringify(callS && { type: callS.type, yAxisIndex: callS.yAxisIndex })}`]);
      ok(!!callS && sum(callS.data) === expectCalls,
         '按次调用曲线合计 = 全部按次计费项调用次数', [`实际 ${callS && sum(callS.data)} / 期望 ${expectCalls}`]);
      ok((trendOpt.yAxis || []).length === 3, '趋势图有三个 Y 轴 (费用 / Tokens / 次数)');
    } else {
      ok(!callS, '无按次计费记录时不添加空的调用曲线');
    }

  // 其他图表不应混入按次计费行: 至少模型对比的类目里不出现纯工具模型
    const callOnlyModels = new Set(
      callRows.map(r => r.model).filter(m => !ROWS.some(x => x.unit !== 'call' && x.model === m))
    );
    const modelCats = ((env.options['chart-model'] || {}).yAxis || {}).data || [];
    const leakedModels = modelCats.filter(m => callOnlyModels.has(m));
    ok(leakedModels.length === 0, '模型对比图不包含按次计费模型', leakedModels);
  }

  // ── 项目 Token / 费用排序: 固定按 Token 降序, 百分比口径正确 ──
  if (hasProjectChart) {
    const projOpt = env.options['chart-project'];
    const exp = projectTotals(ROWS);
    const names = [...exp.entries()]
      .filter(([, g]) => g.tokens > 0 || g.cost > 0).map(([n]) => n);
    const top = [...((projOpt || {}).yAxis || {}).data || []].reverse();
    ok(!!projOpt && top.length === names.length && names.every(n => top.includes(n)),
       '项目排序图包含全部有数据的项目', [`实际: ${top.join(', ')}`]);
    ok(descendingBy(top.map(n => exp.get(n) || {}), 'tokens'),
       '项目排序图按 Token 降序排列', [top.join(' > ')]);
    const pctBad = [];
    for (const s of (projOpt || {}).series || []) {
      const key = s.name === 'Tokens' ? 'tokens' : s.name === '费用' ? 'cost' : null;
      if (!key) continue;
      const total = names.reduce((a, n) => a + exp.get(n)[key], 0);
      ((projOpt || {}).yAxis || {}).data.forEach((name, i) => {
        const want = total ? exp.get(name)[key] / total * 100 : 0;
        if (Math.abs(Number(s.data[i] || 0) - want) > 0.01) {
          pctBad.push(`${name} ${s.name}: ${s.data[i]} / ${want.toFixed(2)}`);
        }
      });
    }
    ok(pctBad.length === 0, '项目排序图各项目占比 = 该项目占总量百分比', pctBad);
  }

  // ── 各平台 Token / 费用对比: 固定按 Token 降序, 百分比口径正确 ──
  const platOpt = env.options['chart-platform-bar'];
  const platExp = platformTotals(ROWS);
  const platNames = [...platExp.entries()]
    .filter(([, g]) => g.tokens > 0 || g.cost > 0).map(([n]) => n);
  const platTop = [...((platOpt || {}).yAxis || {}).data || []].reverse();
  ok(!!platOpt && platTop.length === platNames.length
     && platNames.every(n => platTop.includes(n)),
     '各平台对比图包含全部有数据的平台', [`实际: ${platTop.join(', ')}`]);
  ok(descendingBy(platTop.map(n => platExp.get(n) || {}), 'tokens'),
     '各平台对比图按 Token 降序排列', [platTop.join(' > ')]);
  const platPctBad = [];
  for (const s of (platOpt || {}).series || []) {
    const key = s.name === 'Tokens' ? 'tokens' : s.name === '费用' ? 'cost' : null;
    if (!key) continue;
    const total = platNames.reduce((a, n) => a + platExp.get(n)[key], 0);
    ((platOpt || {}).yAxis || {}).data.forEach((name, i) => {
      const want = total ? platExp.get(name)[key] / total * 100 : 0;
      if (Math.abs(Number(s.data[i] || 0) - want) > 0.01) {
        platPctBad.push(`${name} ${s.name}: ${s.data[i]} / ${want.toFixed(2)}`);
      }
    });
  }
  ok(platPctBad.length === 0, '各平台对比图各平台占比 = 该平台占总量百分比', platPctBad);

  // ── 按次调用工具 费用 / 次数排序: 只统计按次计费行, 固定按费用降序 ──
  if (hasCallChart) {
    const callOpt = env.options['chart-call'];
    const exp = callToolTotals(ROWS);
    const names = [...exp.entries()]
      .filter(([, g]) => g.count > 0 || g.cost > 0).map(([n]) => n);
    const top = [...((callOpt || {}).yAxis || {}).data || []].reverse();
    ok(!!callOpt && top.length === names.length && names.every(n => top.includes(n)),
       '按次调用工具图只包含按次计费类型', [`实际: ${top.join(', ')}`]);
    ok(descendingBy(top.map(n => exp.get(n) || {}), 'cost'),
       '按次调用工具图按费用降序排列', [top.join(' > ')]);
    const costS = ((callOpt || {}).series || []).find(s => s.name === '费用');
    const countS = ((callOpt || {}).series || []).find(s => s.name === '次数');
    ok(!!costS && !!countS, '按次调用工具图含费用与次数两个系列');
    const pctBad = [];
    for (const [s, key] of [[costS, 'cost'], [countS, 'count']]) {
      if (!s) continue;
      const total = names.reduce((a, n) => a + exp.get(n)[key], 0);
      ((callOpt || {}).yAxis || {}).data.forEach((name, i) => {
        const want = total ? exp.get(name)[key] / total * 100 : 0;
        if (Math.abs(Number(s.data[i] || 0) - want) > 0.01) {
          pctBad.push(`${name} ${s.name}: ${s.data[i]} / ${want.toFixed(2)}`);
        }
      });
    }
    ok(pctBad.length === 0, '按次调用工具图各工具占比 = 该工具占总量百分比', pctBad);
  }

  // ── 每日模型用量: 按日堆叠柱, 模型按总 Token 排名 (与构成对比一致, 多的在底层) ──
  const labelOf = r => r.platform ? `${r.platform} · ${r.model || '(空)'}` : (r.model || '(空)');
  const rowsByLabel = new Map();
  for (const r of ROWS.filter(x => x.unit !== 'call')) {
    if (!rowsByLabel.has(labelOf(r))) rowsByLabel.set(labelOf(r), []);
    rowsByLabel.get(labelOf(r)).push(r);
  }
  const usageOpt = env.options['chart-usage'];
  let usageLabels = [];
  if (!usageOpt) {
    ok(false, '每日模型用量图未渲染, 无法校验');
  } else {
    const sum = a => (a || []).reduce((s, v) => s + Number(v || 0), 0);
    ok((usageOpt.series || []).length > 0
       && usageOpt.series.every(s => s.type === 'bar' && s.stack === 'usage'),
       '每日模型用量为堆叠柱形图',
       [usageOpt.series.map(s => s.type + '/' + s.stack).join(', ')]);
    ok(usageOpt.hoverLayerThreshold === Infinity
       && usageOpt.series.every(s => s.emphasis && s.emphasis.focus === 'series'),
       '图例悬停时其他模型柱条始终灰显 (关闭 hoverLayer 优化)',
       [`hoverLayerThreshold: ${usageOpt.hoverLayerThreshold}`,
        `focus: ${usageOpt.series.map(s => s.emphasis && s.emphasis.focus).join(', ')}`]);
    ok(String(usageOpt.yAxis && usageOpt.yAxis.name).includes('Tokens'),
       '每日模型用量默认选中 Token', [`实际: ${usageOpt.yAxis && usageOpt.yAxis.name}`]);
    const totals = usageOpt.series.map(s => sum(s.data));
    ok(totals.every((v, i) => i === 0 || totals[i - 1] >= v),
       '模型按总 Token 降序堆叠 (用量最多的在底层)',
       [totals.map(v => Number(v).toFixed(2)).join(' ≥ ')]);
    const stackLabels = [...((env.options['chart-stack'] || {}).yAxis || {}).data || []].reverse();
    usageLabels = usageOpt.series.map(s => s.name);
    ok(usageLabels.length >= stackLabels.length
       && stackLabels.every((name, i) => usageLabels[i] === name),
       '每日用量展示全部模型, 前 N 名顺序与「模型 Token / 费用构成对比」一致 (按总 Token 排名)',
       [`每日用量: ${usageLabels.join(', ')}`, `构成对比: ${stackLabels.join(', ')}`]);
    const modelOk = usageOpt.series.every(s => {
      const want = sum((rowsByLabel.get(s.name) || []).map(r => r.tokens));
      return Math.abs(sum(s.data) - want) < 1e-6;
    });
    ok(modelOk, '每个模型的堆叠合计 = 该模型 token 行用量 (不含按次计费)');
    const labels = new Set(usageOpt.series.map(s => s.name));
    const dayBad = [];
    usageOpt.xAxis.data.forEach((d, i) => {
      const got = usageOpt.series.reduce((s, ser) => s + Number(ser.data[i] || 0), 0);
      const want = ROWS.filter(r => r.unit !== 'call' && labels.has(labelOf(r))
                  && String(r.bill_start).slice(0, 10) === d)
        .reduce((s, r) => s + Number(r.tokens || 0), 0);
      if (got !== want) dayBad.push(`${d}: ${got} / ${want}`);
    });
    ok(dayBad.length === 0, '每一日堆叠合计 = 当日 token 行用量', dayBad);
  }

  // 切到费用: 纵轴单位随之切换, 模型顺序/颜色保持总 Token 排名, 合计改为各模型费用
  const costEnv = makeEnv();
  runReport(costEnv,
    'filtered = ROWS; chartMetric.usage = "cost"; chartMetric.platformUsage = "cost";'
    + ' renderUsageTrend(); renderPlatformUsageTrend();');
  const costOpt = costEnv.options['chart-usage'];
  if (!costOpt) {
    ok(false, '切到费用后每日模型用量图未渲染, 无法校验');
  } else {
    const sum = a => (a || []).reduce((s, v) => s + Number(v || 0), 0);
    ok(String(costOpt.yAxis && costOpt.yAxis.name).includes('费用'),
       '切换到费用后纵轴单位改为费用(¥)', [`实际: ${costOpt.yAxis && costOpt.yAxis.name}`]);
    ok(costOpt.series.map(s => s.name).join('|') === usageLabels.join('|'),
       '费用口径下模型顺序不重排, 仍按总 Token 排名',
       [`Token: ${usageLabels.join(', ')}`, `费用: ${costOpt.series.map(s => s.name).join(', ')}`]);
    const modelOk = costOpt.series.every(s => {
      const want = sum((rowsByLabel.get(s.name) || []).map(r => r.cost));
      return Math.abs(sum(s.data) - want) < 0.01;
    });
    ok(modelOk, '费用口径下每个模型的堆叠合计 = 该模型费用 (不含按次计费)');
  }

  // ── 每日平台用量: 按日堆叠柱, 平台按总 Token 降序, 堆叠合计与明细一致 ──
  const platformOf = r => r.platform || '(空)';
  const rowsByPlatform = new Map();
  for (const r of ROWS.filter(x => x.unit !== 'call')) {
    if (!rowsByPlatform.has(platformOf(r))) rowsByPlatform.set(platformOf(r), []);
    rowsByPlatform.get(platformOf(r)).push(r);
  }
  const platformOpt = env.options['chart-platform-usage'];
  let platformLabels = [];
  if (!platformOpt) {
    ok(false, '每日平台用量图未渲染, 无法校验');
  } else {
    const sum = a => (a || []).reduce((s, v) => s + Number(v || 0), 0);
    ok((platformOpt.series || []).length > 0
       && platformOpt.series.every(s => s.type === 'bar' && s.stack === 'usage'),
       '每日平台用量为堆叠柱形图',
       [platformOpt.series.map(s => s.type + '/' + s.stack).join(', ')]);
    ok(String(platformOpt.yAxis && platformOpt.yAxis.name).includes('Tokens'),
       '每日平台用量默认选中 Token', [`实际: ${platformOpt.yAxis && platformOpt.yAxis.name}`]);
    const totals = platformOpt.series.map(s => sum(s.data));
    ok(totals.every((v, i) => i === 0 || totals[i - 1] >= v),
       '平台按总 Token 降序堆叠 (用量最多的在底层)',
       [totals.map(v => Number(v).toFixed(2)).join(' ≥ ')]);
    const wantPlatforms = [...rowsByPlatform.entries()]
      .map(([name, rows]) => ({ name,
        tokens: sum(rows.map(r => r.tokens)), cost: sum(rows.map(r => r.cost)) }))
      .filter(g => g.tokens > 0 || g.cost > 0)
      .sort((a, b) => b.tokens - a.tokens || b.cost - a.cost);
    platformLabels = platformOpt.series.map(s => s.name);
    ok(platformLabels.join('|') === wantPlatforms.map(g => g.name).join('|'),
       '每日平台用量按平台汇总且顺序固定按总 Token 排名',
       [`每日平台: ${platformLabels.join(', ')}`, `期望: ${wantPlatforms.map(g => g.name).join(', ')}`]);
    const platformOk = platformOpt.series.every(s => {
      const want = sum((rowsByPlatform.get(s.name) || []).map(r => r.tokens));
      return Math.abs(sum(s.data) - want) < 1e-6;
    });
    ok(platformOk, '每个平台的堆叠合计 = 该平台 token 行用量 (不含按次计费)');
    const labels = new Set(platformLabels);
    const dayBad = [];
    platformOpt.xAxis.data.forEach((d, i) => {
      const got = platformOpt.series.reduce((s, ser) => s + Number(ser.data[i] || 0), 0);
      const want = ROWS.filter(r => r.unit !== 'call' && labels.has(platformOf(r))
                  && String(r.bill_start).slice(0, 10) === d)
        .reduce((s, r) => s + Number(r.tokens || 0), 0);
      if (got !== want) dayBad.push(`${d}: ${got} / ${want}`);
    });
    ok(dayBad.length === 0, '每日平台图每一日堆叠合计 = 当日 token 行用量', dayBad);
  }

  const platformCostOpt = costEnv.options['chart-platform-usage'];
  if (!platformCostOpt) {
    ok(false, '切到费用后每日平台用量图未渲染, 无法校验');
  } else {
    const sum = a => (a || []).reduce((s, v) => s + Number(v || 0), 0);
    ok(String(platformCostOpt.yAxis && platformCostOpt.yAxis.name).includes('费用'),
       '切换到费用后每日平台图纵轴单位改为费用(¥)',
       [`实际: ${platformCostOpt.yAxis && platformCostOpt.yAxis.name}`]);
    ok(platformCostOpt.series.map(s => s.name).join('|') === platformLabels.join('|'),
       '费用口径下平台顺序不重排, 仍按总 Token 排名',
       [`Token: ${platformLabels.join(', ')}`,
        `费用: ${platformCostOpt.series.map(s => s.name).join(', ')}`]);
    const platformOk = platformCostOpt.series.every(s =>
      Math.abs(sum(s.data) - sum((rowsByPlatform.get(s.name) || []).map(r => r.cost))) < 0.01);
    ok(platformOk, '费用口径下每个平台的堆叠合计 = 该平台费用 (不含按次计费)');
  }

  // ── 均价曲线: 每个点必须是当日该模型 费用/tokens 的实时折算均价 ──
  const priceOpt = env.options['chart-price'];
  if (!priceOpt) {
    ok(false, '均价曲线未渲染, 无法校验');
  } else {
    // 序列名可能是 "模型" 或 "平台 · 模型" (同模型跨平台时拆线)
    const rawRows = (name, date) => {
      const sep = name.indexOf(' · ');
      const pf = sep < 0 ? null : name.slice(0, sep);
      const mdl = sep < 0 ? name : name.slice(sep + 3);
      return ROWS.filter(r =>
        String(r.bill_start).slice(0, 10) === date &&
        (r.model || '(空)') === mdl &&
        r.unit !== 'call' &&
        (!pf || (r.platform || '') === pf) &&
        Number(r.tokens) > 0 && Number(r.cost) > 0);
    };
    const bad = [];
    let points = 0;
    priceOpt.series.forEach(s => {
      s.data.forEach((v, i) => {
        if (v == null) return;
        points++;
        const date = priceOpt.xAxis.data[i];
        const rows = rawRows(s.name, date);
        if (!rows.length) { bad.push(`${s.name} ${date}: 找不到对应原始记录`); return; }
        const cost = rows.reduce((a, r) => a + Number(r.cost), 0);
        const tokens = rows.reduce((a, r) => a + Number(r.tokens), 0);
        const want = +(cost * 1_000_000 / tokens).toFixed(3);
        if (!Number.isFinite(v) || v <= 0 || Math.abs(v - want) > 0.01) {
          bad.push(`${s.name} ${date}: 均价 ${v} ≠ 费用/用量折算 ${want.toFixed(3)}`);
        }
      });
    });
    ok(bad.length === 0, `均价曲线 ${points} 个点均等于当日 费用/用量 折算均价`, bad);

    // ── tooltip 的类型占比: 合计 100.00%, 保留 2 位小数 ──
    const tip = priceOpt.tooltip.formatter;
    const shareBad = [];
    let tipRows = 0;
    for (let i = 0; i < priceOpt.xAxis.data.length; i++) {
      const date = priceOpt.xAxis.data[i];
      const params = priceOpt.series
        .map(s => ({ axisValue: date, seriesName: s.name, marker: '●', value: s.data[i] }))
        .filter(p => p.value != null);
      if (!params.length) continue;
      for (const line of tip(params).split('<br>').filter(l => l.includes('%'))) {
        tipRows++;
        const pcts = [...line.matchAll(/([\d.]+)%/g)].map(m => m[1]);
        const sum = pcts.reduce((a, p) => a + Number(p), 0);
        const twoDecimals = pcts.every(p => (p.split('.')[1] || '').length === 2);
        if (!twoDecimals || Math.abs(sum - 100) > 0.02) {
          shareBad.push(`${date}: 合计 ${sum.toFixed(2)}% | ${line.replace(/<[^>]+>/g, '')}`);
        }
      }
    }
    ok(shareBad.length === 0, `均价 tooltip 类型占比合计 100.00% / 2 位小数 (检查 ${tipRows} 行)`, shareBad);
  }

  // ── 各图表 tooltip 文案: 不出现 undefined / NaN ──
  const textBad = [];
  for (const id of ALL_CHART_IDS) {
    const opt = env.options[id];
    if (!opt || !opt.tooltip || typeof opt.tooltip.formatter !== 'function') continue;
    let samples = [];
    if (id === 'chart-price' || id === 'chart-wb-rate') {
      const i = Math.floor(opt.xAxis.data.length / 2);
      samples = [opt.series.map((s, si) => ({ axisValue: opt.xAxis.data[i], dataIndex: i,
        seriesIndex: si, seriesName: s.name, marker: '●', value: s.data[i] }))];
    } else if (id === 'chart-stack') {
      const i = Math.floor(opt.series[0].data.length / 2);
      samples = [opt.series.map(s => ({ axisValue: opt.yAxis.data[i], dataIndex: i, seriesName: s.name, marker: '■', value: s.data[i] }))];
    } else if (id === 'chart-usage' || id === 'chart-platform-usage') {
      const i = Math.floor(opt.xAxis.data.length / 2);
      samples = [opt.series.map(s => ({ axisValue: opt.xAxis.data[i], seriesName: s.name, marker: '■', value: s.data[i] }))];
    } else if (id === 'chart-trend') {
      const i = Math.floor(opt.xAxis.data.length / 2);
      samples = [opt.series.map(s => ({ axisValue: opt.xAxis.data[i], seriesName: s.name, marker: '●', value: s.data[i] }))];
    } else {
      samples = [opt.series.map((s, si) => ({ dataIndex: 0, seriesIndex: si, seriesName: s.name, marker: '■', value: s.data[0] }))];
    }
    for (const params of samples) {
      if (!params.length) continue;
      const out = String(opt.tooltip.formatter(params));
      if (/undefined|NaN/.test(out)) textBad.push(`${id}: ${out.slice(0, 120)}`);
    }
  }
  ok(textBad.length === 0, '各图表 tooltip 文案不含 undefined / NaN', textBad);

  // ── 构成对比 tooltip: 类型行末尾是自身加权均价 (2 位小数), 无底部整行均价 / 调价过程 ──
  const stackOpt = env.options['chart-stack'];
  if (stackOpt) {
    const i = Math.floor(stackOpt.series[0].data.length / 2);
    const params = stackOpt.series.map(s => ({ axisValue: stackOpt.yAxis.data[i], dataIndex: i,
      seriesName: s.name, marker: '■', value: s.data[i] }));
    const out = String(stackOpt.tooltip.formatter(params));
    const rates = out.match(/¥[\d,]+\.\d{2}\/M/g) || [];
    ok(rates.length > 0 && !out.includes('均价: ') && !out.includes('→')
       && !/undefined|NaN/.test(out),
       '构成对比 tooltip 类型行带 2 位小数均价, 无底部整行均价 / 调价过程',
       [`检查 ${rates.length} 行`, `输出: ${out.slice(0, 220)}`]);
  }
}

// ═══════════════════════════════════════════
// 2. 暗色主题: 切主题后重建实例, 用暗色画布与暗色系列配色
// ═══════════════════════════════════════════
console.log('\n── 暗色主题 ──');

// 浅色系列色不应出现在暗色 option 里 (漏改一处 = 暗色下某条线/某个标签糊在深底上)
// 五个图表都纳入检查: 新增图表漏接主题会在这里暴露
const LIGHT_ONLY = ['#ffffff', '#1a1a1a', '#1f538d', '#2fa572', '#c0392b', '#8e44ad'];
const darkEnv = makeEnv();
const darkRun = runReport(darkEnv,
  'filtered = ROWS; toggleTheme(); return { ROWS, CHART_COLORS, CHART_COLORS_DARK, PALETTE };');

if (!darkRun.ROWS.length) {
  console.log('     --  报告内无记录, 跳过暗色检查 (只做空态检查)');
} else {
  const darkThemed = darkEnv.inits.filter(i => i.theme === 'apiLedgerDark').map(i => i.id);
  ok(expectedCharts.every(id => darkThemed.includes(id)),
     '切到暗色后各图表都用暗色主题重建 (主题在 init 时绑定, 必须重建实例)',
     [`未重建: ${expectedCharts.filter(id => !darkThemed.includes(id)).join(', ') || '无'}`]);
  ok(darkEnv.document.documentElement.dataset.theme === 'dark', '主题选择写到 <html data-theme>');
  ok(darkEnv.localStorage.getItem('apiledger-theme') === 'dark', '主题选择被记住 (localStorage)');
  ok(String(darkEnv.getEl('btn-theme').textContent).includes('浅色'),
     '主题按钮文案切到"浅色" (点击可切回)', [`实际: ${darkEnv.getEl('btn-theme').textContent}`]);

  // 主题配色单一来源: ECharts 主题由注入的 PALETTE 派生 (report.py THEMES 生成)
  const darkTheme = darkEnv.themes.apiLedgerDark || {};
  ok(['categoryAxis', 'valueAxis', 'logAxis'].every(k => darkTheme[k]
        && darkTheme[k].axisLabel.color === darkRun.PALETTE.dark.muted
        && darkTheme[k].splitLine.lineStyle.color === darkRun.PALETTE.dark.muted),
     '暗色下线性/对数轴的轴文字与网格线同取 PALETTE.dark.muted',
     ['categoryAxis', 'valueAxis', 'logAxis'].map(k =>
       `${k}: ${JSON.stringify(darkTheme[k] && darkTheme[k].splitLine)}`));
  ok(Object.keys(darkEnv.themes.apiLedgerLight || {}).join(',') === 'backgroundColor',
     '浅色主题仍只覆盖画布底, 坐标轴等沿用 ECharts 默认配色');

  const dOpt = darkEnv.options['chart-price'];
  if (!dOpt) {
    ok(false, '暗色下均价曲线未渲染, 无法校验配色');
  } else {
    const used = dOpt.series.map(s => s.itemStyle && s.itemStyle.color);
    const want = used.map((_, i) => darkRun.CHART_COLORS_DARK[i % darkRun.CHART_COLORS_DARK.length]);
    ok(used.length > 0 && used.every((c, i) => c === want[i]),
       `暗色下均价曲线改用暗色系列配色 (${used.length} 条)`, [`实际: ${used.join(', ')}`]);
    const legColor = dOpt.legend && dOpt.legend.textStyle && dOpt.legend.textStyle.color;
    ok(!legColor, '图例文字色不写死 (交给主题, 否则暗色下深字压深底看不清)',
       [`legend.textStyle.color = ${legColor}`]);
    const darkLabels = ((darkEnv.options['chart-model'] || {}).series || []).map(s => s.label && s.label.color);
    ok(darkLabels.length > 0 && darkLabels.every(c => c === darkRun.PALETTE.dark.label),
       '暗色下数值标注改用浅色 (默认色压在深底上看不见)', [`实际: ${darkLabels.join(', ')}`]);
    if (hasCreditData) {
      const sOpt = darkEnv.options['chart-wb-share'];
      const shareLabels = ((sOpt || {}).series || []).map(s => s.label && s.label.color);
      ok(shareLabels.length > 0 && shareLabels.every(c => c === darkRun.PALETTE.dark.label),
         '暗色下积分占比图数值标注改用浅色', [`实际: ${shareLabels.join(', ')}`]);
      const rOpt = darkEnv.options['chart-wb-rate'];
      ok(!!rOpt && (rOpt.series || []).every(s => s.itemStyle && s.itemStyle.color
           && darkRun.CHART_COLORS_DARK.includes(s.itemStyle.color)),
         '暗色下积分汇率图使用暗色系列配色');
    }
    const leaked = [];
    for (const id of ALL_CHART_IDS) {
      const json = JSON.stringify(darkEnv.options[id] || {});
      for (const c of LIGHT_ONLY) if (json.includes(c)) leaked.push(`${id}: ${c}`);
    }
    ok(leaked.length === 0, '暗色 option 里不残留浅色硬编码', leaked);
  }
}

// ═══════════════════════════════════════════
// 3. 空态: 不抛异常, 且给出对应提示
// ═══════════════════════════════════════════
console.log('\n── 空态 ──');

const CASES = [
  { name: '筛选无结果', tail: 'filtered = []; renderCharts();',
    expect: { 'chart-price': '当前筛选无数据', 'chart-usage': '当前筛选无数据',
              'chart-platform-usage': '当前筛选无数据',
              'chart-project': '当前筛选无数据', 'chart-call': '当前筛选无数据',
              'chart-platform-bar': '当前筛选无数据' } },
  { name: '有记录但金额全为 0', tail: 'filtered = ROWS.map(r => ({ ...r, cost: 0 })); renderCharts();',
    expect: { 'chart-price': '当前筛选无可计算单价的记录' } },
  { name: '只有按次计费行', tail: 'filtered = ROWS.filter(r => r.unit === "call"); renderCharts();',
    expect: { 'chart-price': '当前筛选无 Tokens 数据', 'chart-usage': '当前筛选无 Tokens 数据',
              'chart-platform-usage': '当前筛选无 Tokens 数据' } },
  { name: '没有按次计费行', tail: 'filtered = ROWS.filter(r => r.unit !== "call"); renderCharts();',
    expect: { 'chart-call': '当前筛选无按次调用数据' } },
];

for (const c of CASES) {
  const e = makeEnv();
  try {
    runReport(e, c.tail);
    const bad = [];
    for (const [id, want] of Object.entries(c.expect)) {
      const el = e.els.get(id);
      if (!el || !String(el.innerHTML).includes(want)) bad.push(`${id}: ${el ? el.innerHTML : '无元素'}`);
    }
    ok(bad.length === 0, `空态「${c.name}」不抛异常且提示正确`, bad);
  } catch (err) {
    ok(false, `空态「${c.name}」抛出异常`, [String(err && err.message || err)]);
  }
}

// ═══════════════════════════════════════════
// 4. 纯函数钩子: window.__reportTest
// ═══════════════════════════════════════════
console.log('\n── 纯函数钩子 ──');

const hookEnv = makeEnv();
const { __reportTest: T } = runReport(hookEnv, 'return { __reportTest: window.__reportTest };');

ok(!!T, '报告脚本暴露 window.__reportTest');
if (T) {
  ok(T.bucketType('输入') === '输入' && T.bucketType('输入(缓存命中)') === '缓存输入'
     && T.bucketType('输出') === '输出' && T.bucketIndex('输出') === 2,
     'bucketType / bucketIndex 三桶归并正确');

  const daily = T.aggregateByDate([
    { bill_start: '2026-08-01 10:00:00', cost: 1 },
    { bill_start: '2026-08-01 23:00:00', cost: 2 },
    { bill_start: '2026-08-02 00:00:00', cost: 4 },
  ], 'cost');
  ok(daily.length === 2 && daily[0].period === '2026-08-01' && daily[0].total === 3,
     'aggregateByDate 按日求和并升序', [`实际: ${JSON.stringify(daily)}`]);

  const grouped = T.periodSum([
    { bill_start: '2026-08-01', cost: 1 },
    { bill_start: '2026-08-03', cost: 3 },
  ], 'cost', '日');
  ok(grouped.keys.join(',') === '2026-08-01,2026-08-02,2026-08-03'
     && grouped.values.join(',') === '1,0,3',
     'periodSum 补齐空缺时段 (无数据计 0)', [`实际: ${JSON.stringify(grouped)}`]);

  ok(T.effectiveUnitPrice({ tokens: 1000, cost: 3 }) === 3000
     && T.effectiveUnitPrice({ tokens: 0, cost: 3 }) === 0
     && T.priceCell({ tokens: 1000, cost: 3 }) === '¥3,000.00'
     && T.priceCell({ unit: 'call', tokens: 2, cost: 0.01 }) === '-',
     '单价按 费用/用量 实时折算, 按次计费行显示 -');

  ok(T.fmtPrice(3) === '¥3.00'
     && T.fmtPrice(2.0001) === '¥2.00'       // 折算噪声吸附到 2 位
     && T.fmtPrice(0.115) === '¥0.115'       // 真实三位单价保留 3 位
     && T.fmtPrice(0.114998) === '¥0.115'
     && T.fmtPrice(2.001265) === '¥2.00',
     '单价精度: 默认 2 位, 折算误差吸附, 0.115 保留 3 位',
     [`3 → ${T.fmtPrice(3)}`, `2.0001 → ${T.fmtPrice(2.0001)}`,
      `0.115 → ${T.fmtPrice(0.115)}`, `2.001265 → ${T.fmtPrice(2.001265)}`]);

  ok(T.fmtTokens(500) === '500'
     && T.fmtTokens(1500) === '1.5 K'
     && T.fmtTokens(1_500_000) === '1.500 M'
     && T.fmtTokens(0) === '0',
     'token 用量自适应单位: <1K 整数 / ≥1K 保留 1 位 / ≥1M 保留 3 位',
     [`500 → ${T.fmtTokens(500)}`, `1500 → ${T.fmtTokens(1500)}`,
      `1500000 → ${T.fmtTokens(1_500_000)}`]);

  const axisK = T.tokenAxis([500, 1500, 2300]);
  const axisM = T.tokenAxis([2_000_000, 3_000_000]);
  ok(axisK.name === 'Tokens(K)' && axisK.formatter(1500) === '1.5'
     && axisM.name === 'Tokens(M)' && axisM.formatter(2_500_000) === '2.5',
     'token 数轴单位随数据量级自适应, 轴名与刻度同口径',
     [`K: ${axisK.name} ${axisK.formatter(1500)}`, `M: ${axisM.name} ${axisM.formatter(2_500_000)}`]);

  const usageRows = [
    { bill_start: '2026-08-01', platform: 'P', model: 'A', tokens: 100, cost: 10 },
    { bill_start: '2026-08-02', platform: 'P', model: 'A', tokens: 200, cost: 20 },
    { bill_start: '2026-08-01', platform: 'P', model: 'B', tokens: 400, cost: 5 },
    { bill_start: '2026-08-01', platform: 'P', model: 'S', tokens: 2, cost: 99, unit: 'call' },
  ];
  const byTokens = T.dailyUsageGroups(usageRows);
  ok(byTokens.length === 2 && byTokens[0].label === 'P · B'
     && byTokens[1].daily.get('2026-08-02').tokens === 200
     && !byTokens.some(g => g.label.includes('S')),
     'dailyUsageGroups 按 token 降序、按日累计并排除按次计费行',
     [JSON.stringify(byTokens.map(g => ({ label: g.label, total: g.tokenTotal })))]);
  const sameOrder = T.dailyUsageGroups(usageRows.map(r =>
    ({ ...r, cost: r.model === 'A' ? 99 : 1 })));
  ok(sameOrder.length === 2 && sameOrder[0].label === 'P · B' && sameOrder[1].label === 'P · A',
     'dailyUsageGroups 顺序只按 token, 不随费用变化',
     [JSON.stringify(sameOrder.map(g => ({ label: g.label, total: g.tokenTotal,
       cost: g.costTotal })))]);
  const manyModels = Array.from({ length: 20 }, (_, i) => ({
    bill_start: '2026-08-01', platform: 'P', model: 'M' + i,
    tokens: 1000 - i, cost: 1,
  }));
  ok(T.dailyUsageGroups(manyModels).length === 20,
     'dailyUsageGroups 不截断为前 15 个模型',
     [`实际分组数: ${T.dailyUsageGroups(manyModels).length}`]);

  const byPlatform = T.dailyPlatformUsageGroups([
    { bill_start: '2026-08-01', platform: 'P', model: 'A', tokens: 100, cost: 10 },
    { bill_start: '2026-08-01', platform: 'Q', model: 'B', tokens: 400, cost: 5 },
    { bill_start: '2026-08-02', platform: 'P', model: 'A', tokens: 200, cost: 20 },
    { bill_start: '2026-08-01', platform: 'Q', model: 'S', tokens: 2, cost: 99, unit: 'call' },
  ]);
  ok(byPlatform.length === 2 && byPlatform[0].label === 'Q'
     && byPlatform[0].tokenTotal === 400 && byPlatform[0].costTotal === 5
     && byPlatform[1].label === 'P'
     && byPlatform[1].daily.get('2026-08-02').tokens === 200
     && byPlatform[1].costTotal === 30,
     'dailyPlatformUsageGroups 按平台汇总、按 token 降序并排除按次计费行',
     [JSON.stringify(byPlatform.map(g => ({ label: g.label, total: g.tokenTotal,
       cost: g.costTotal })))]);

  ok(T.isCallRow({ unit: 'call' }) === true && T.isCallRow({ unit: 'token' }) === false,
     'isCallRow 按 unit 识别按次计费行');

  const projGroups = T.projectGroups([
    { project: 'A', model: 'm', tokens: 100, cost: 1, unit: 'token' },
    { project: 'A', model: 's', tokens: 2, cost: 0.5, unit: 'call' },
    { project: 'B', model: 'm', tokens: 50, cost: 2, unit: 'token' },
  ]);
  const projA = projGroups.find(g => g.name === 'A');
  const projB = projGroups.find(g => g.name === 'B');
  ok(projGroups.length === 2 && projA && projA.tokens === 100 && projA.cost === 1.5
     && projB && projB.tokens === 50 && projB.cost === 2,
     'projectGroups: tokens 只统计 token 行, cost 含按次调用',
     [JSON.stringify(projGroups.map(g => ({ name: g.name, tokens: g.tokens, cost: g.cost })))]);

  const toolGroups = T.callToolGroups([
    { type: '网页搜索', model: 'tool-search', tokens: 3, cost: 0.03, unit: 'call' },
    { type: '网页搜索', model: 'server-tool-search', tokens: 2, cost: 0.02, unit: 'call' },
    { type: '网页搜索', model: 'm', tokens: 999, cost: 99, unit: 'token' },
    { type: 'OCR识别', model: 'tools-ocr', tokens: 1, cost: 0.0015, unit: 'call' },
  ]);
  const search = toolGroups.find(g => g.name === '网页搜索');
  ok(toolGroups.length === 2 && search && search.count === 5
     && Math.abs(search.cost - 0.05) < 1e-9 && search.models.size === 2
     && search.models.get('tool-search').count === 3,
     'callToolGroups: 只统计按次计费行, 按 type 汇总并保留模型明细',
     [JSON.stringify(toolGroups.map(g => ({ name: g.name, count: g.count, cost: g.cost })))]);

  // ── WorkBuddy 积分纯函数: 仅 WorkBuddy 范围 / 积分 0 断线 / 无积分模型不画线 ──
  if (creditsOn && T.creditRateLines && T.creditShareGroups) {
    const feeRows = [
      { bill_start: '2026-12-18', platform: 'Workbuddy', project: 'dsh', model: 'DS', tokens: 100, cost: 2, type: '输入', unit: 'token' },
      { bill_start: '2026-12-18', platform: 'Workbuddy', project: 'dsh', model: 'HY', tokens: 50, cost: 0, type: '输入', unit: 'token' },
      { bill_start: '2026-12-18', platform: 'Workbuddy', project: 'dsh', model: 'Free', tokens: 10, cost: 1, type: '输入', unit: 'token' },
      { bill_start: '2026-12-19', platform: 'Workbuddy', project: 'dsh', model: 'DS', tokens: 200, cost: 4, type: '输入', unit: 'token' },
      { bill_start: '2026-12-19', platform: 'Workbuddy', project: 'dsh', model: 'HY', tokens: 50, cost: 0, type: '输入', unit: 'token' },
      { bill_start: '2026-12-18', platform: 'Other', project: 'dsh', model: 'X', tokens: 999, cost: 99, type: '输入', unit: 'token' },
    ];
    const creditRows = [
      { date: '2026-12-18', platform: 'Workbuddy', project: 'dsh', model: 'DS', credits: 2 },
      { date: '2026-12-19', platform: 'Workbuddy', project: 'dsh', model: 'DS', credits: 0 },
      { date: '2026-12-19', platform: 'Workbuddy', project: 'dsh', model: 'HY', credits: 4 },
      { date: '2026-12-18', platform: 'Workbuddy', project: 'dsh', model: 'Free', credits: 0 },
      { date: '2026-12-18', platform: 'Other', project: 'dsh', model: 'Other', credits: 100 },
    ];
    const rate = T.creditRateLines(feeRows, creditRows);
    const ds = rate.lines.find(l => l.name === 'DS');
    const hy = rate.lines.find(l => l.name === 'HY');
    ok(rate.dates.join(',') === '2026-12-18,2026-12-19'
       && ds && ds.data[0] === 1 && ds.data[1] === null
       && hy && hy.data[0] === null && hy.data[1] === 0
       && !rate.lines.some(l => l.name === 'X' || l.name === 'Other' || l.name === 'Free')
       && rate.overall.data[0] === 1.5 && rate.overall.data[1] === 1,
       'creditRateLines: 仅 WorkBuddy、积分 0 断线、总计 = Σ费用/Σ积分',
       [JSON.stringify(rate)]);
    const share = T.creditShareGroups(feeRows, creditRows);
    const totalTok = share.reduce((s, g) => s + g.tokens, 0);
    const totalCr = share.reduce((s, g) => s + g.credits, 0);
    ok(totalTok === 410 && totalCr === 6
       && !share.some(g => g.name === 'X' || g.name === 'Other')
       && share[0].name === 'DS'
       && T.fmtCreditRate(0.5) === '0.50000' && T.fmtCreditRate(123.456) === '123.46',
       'creditShareGroups: WorkBuddy 范围、Token 降序、占比合计 100%',
       [JSON.stringify(share)]);
  }
}

console.log(failed ? `\n结果: ${failed} 项 FAIL\n` : '\n结果: 全部通过\n');
process.exit(failed ? 1 : 0);
