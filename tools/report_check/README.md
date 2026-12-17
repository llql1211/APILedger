# report_check — 报告图表 JS 校验

## 用途

报告 `data/report.html` 里的图表逻辑（聚合口径、实时单价折算、tooltip 文案、空态）全在前端 JS
（源码在 `src/report.js`，生成报告时注入模板），pytest 只能断言"HTML 里有这个 id"，
真实逻辑过去只能靠打开浏览器肉眼核对。
本工具在 node 里用最小桩件跑一遍报告内嵌脚本，把这部分变成可重复的检查。

## 运行

```bash
pixi run check-report
# 或指定报告路径
node tools/report_check/check.mjs data/report.html
```

报告需先生成（`pixi run python main.py`，或用 `--no-open` 不弹浏览器）。
找不到报告时退出码 2，检查失败时退出码 1，全部通过退出码 0。

## 依赖

- `node >= 18`（见 `pixi.toml` 的 `nodejs`）
- 不联网、不需要浏览器：DOM 与 ECharts 用桩件替代

## 检查项

只断言稳定不变量，不写死布局数字：

1. 七个图表容器都拿到了 ECharts option（脚本没崩、函数没改名）
2. 浅色 / 暗色两套主题都注册了不透明画布背景，且默认渲染下各图同用浅色主题 ——
   图内文字画在 canvas 像素里，透明画布遇上浏览器强制暗色会被压住看不清
3. 切到暗色后各图用暗色主题重建（主题在 `init` 时绑定，必须销毁重建）、主题选择落到
   `<html data-theme>` 并写进 `localStorage`；均价曲线改用暗色系列配色、图例文字色不写死、
   option 里不残留浅色硬编码
4. 趋势图费用为柱状、Tokens 为曲线；存在按次计费记录（搜索 / 抓取 / OCR）时，多一条
   「按次调用」曲线（第三 Y 轴；分类明细在 tooltip），且费用柱合计仍包含按次计费费用、Tokens 合计不混入调用次数
5. 每日模型用量为堆叠柱，模型固定按总 Token 排名（与「模型 Token / 费用构成对比」一致，
   最多的在底层），切费用不重排；两种指标下每个模型/每一日的堆叠合计都与明细一致
6. 均价曲线每个点都等于当日该模型的 费用/用量 折算均价（元/百万 tokens），且不混入按次计费行 ——
   均价口径错了会在这里暴露
7. 均价 tooltip 的类型占比合计 100.00% 且保留 2 位小数
8. 各图表 tooltip 文案不含 `undefined` / `NaN`；构成对比 tooltip 的类型行带 2 位小数自身均价，无底部整行均价与调价过程
9. 空态（筛选无结果 / 金额全为 0 / 只有按次计费行）不抛异常，且给出对应空态提示
10. 项目排序图按 Token 降序；按次调用工具图只统计 `unit=call` 行、按费用降序，百分比口径与明细一致
11. `window.__reportTest` 暴露的纯函数（`bucketType` / `aggregateByDate` / `periodSum` /
   `dailyUsageGroups` / `projectGroups` / `callToolGroups` / `effectiveUnitPrice` / `isCallRow` 等）可直接调用且口径正确 —— 报告脚本已外置到 `src/report.js`，
   后续单测可直接用这个钩子；其中 fmtTokens / tokenAxis 校验 token 用量的自适应单位（<1K 整数 / ≥1K 保留 1 位 K / ≥1M 保留 3 位 M），数轴名称与刻度同口径

## 限制

- **不检查排版**：桩件不做布局计算，图例换行、标签遮挡、刻度美观这类问题它看不见，
  只能在浏览器里看。本工具管"数据对不对"，不管"好不好看"。
- 依赖报告脚本作用域内的变量名（`filtered` / `ROWS` / `renderCharts` / `toggleTheme`）。
  这些名字被改会直接报错（会响），但改动 `renderCharts` 的语义时需同步看这里。
- 桩件的 `localStorage` / `<html data-theme>` 只是内存对象，**不检查真实配色观感**：
  暗色下对比度够不够、颜色好不好看，仍然只能在浏览器里看。
- 只覆盖"有数据"与"空态"两端，不覆盖极端数据形态（如单点序列、跨年区间）。
