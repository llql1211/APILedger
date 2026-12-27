# report_check — 报告图表 JS 校验

## 用途

报告里的图表逻辑（聚合口径、免费 / 数据异常处理、实时单价折算、tooltip 文案、空态）全在前端 JS，生成报告时注入模板。pytest 只能断言 HTML 里有这些 id / 函数，真实逻辑过去只能靠打开浏览器肉眼核对。
本目录在 node 里用最小桩件跑一遍报告内嵌脚本，把这部分变成可重复的检查，并且不联网、不需要浏览器。

## 脚本与运行

```bash
# 通用账单报告 data/report.html
pixi run check-report
# 或指定路径
node tools/report_check/check.mjs data/report.html

# WorkBuddy 专题报告 data/workbuddy_report.html
pixi run check-workbuddy-report
node tools/report_check/check_workbuddy.mjs data/workbuddy_report.html
```

报告需先生成（`pixi run python src/main.py`；本机 `pixi run report` 默认同时生成两份）。
找不到报告时退出码 2，检查失败时退出码 1，全部通过退出码 0。

## 依赖

- `node >= 18`（见 `pyproject.toml` 的 `[tool.pixi.dependencies]`）
- 不联网、不需要浏览器：DOM 与 ECharts 用桩件替代

## 检查项

只断言稳定不变量，不写死布局数字。

### `check.mjs`（通用报告）

1. 九张基础图表容器都拿到了 ECharts option（脚本没崩、函数没改名）
2. 浅色 / 暗色两套主题都注册了不透明画布背景，且默认渲染下各图同用浅色主题
3. 切到暗色后各图用暗色主题重建，主题选择落到 `<html data-theme>` 并写进 `localStorage`；均价曲线改用暗色系列配色、图例文字色不写死、option 里不残留浅色硬编码
4. 趋势图费用为柱状、Tokens 为曲线；存在按次计费记录时多一条「按次调用」曲线（第三 Y 轴；分类明细在 tooltip），费用柱合计仍包含按次计费费用、Tokens 合计不混入调用次数
5. 每日模型用量为堆叠柱，模型固定按总 Token 排名（与「模型 Token / 费用构成对比」一致，最多的在底层），切费用不重排；两种指标下每个模型 / 每一日的堆叠合计都与明细一致
6. 均价曲线每个点都等于当日该模型的 费用/用量 折算均价（元/百万 tokens），且不混入按次计费行；tooltip 的类型占比合计 100.00% 且保留 2 位小数
7. 各图表 tooltip 文案不含 `undefined` / `NaN`；构成对比 tooltip 的类型行带 2 位小数自身均价
8. 空态（筛选无结果 / 金额全为 0 / 只有按次计费行）不抛异常，且给出对应空态提示
9. 项目排序图按 Token 降序；按次调用工具图只统计 `unit=call` 行、按费用降序，百分比口径与明细一致
10. `window.__reportTest` 暴露的纯函数（`bucketType` / `aggregateByDate` / `periodSum` / `dailyUsageGroups` / `projectGroups` / `callToolGroups` / `effectiveUnitPrice` / `isCallRow` 等）可直接调用且口径正确；其中 `fmtTokens` / `tokenAxis` 校验 token 用量的自适应单位（<1K 整数 / ≥1K 保留 1 位 K / ≥1M 保留 3 位 M），数轴名称与刻度同口径

### `check_workbuddy.mjs`（WorkBuddy 专题报告）

1. 五张图表容器都拿到了 ECharts option（无对应数据的图表走空态）
2. 浅色 / 暗色两套主题都注册了不透明画布背景，默认全部用浅色主题；暗色切换后按暗色主题重建
3. 汇总口径：只统计 WorkBuddy 的 token 行与积分行；总 Token / 总等效花费 / 总积分与明细一致
4. 有效汇率分子分母只统计同时有 Token 与积分的日×模型；有 Token 无积分按免费（不产生汇率点），有积分无 Token 按数据异常（计入总积分但不参与汇率 / 积分单价 / Token 构成）
5. 每日总用量：照搬通用报告「使用趋势」——等价花费柱状 + Tokens 曲线 + 积分曲线（三个 Y 轴），日 / 周 / 月粒度切换；各系列合计与明细一致
6. 模型总对比：Tokens / 等价花费 / 积分三根百分比条，包含全部有数据的模型并按 Token 降序
7. 构成对比：Token / 费用按缓存输入 / 输入 / 输出三桶 100% 堆叠；切到积分时按模型合计单系列显示（不伪造类型拆分），占比合计 100%
8. 汇率图：每个模型点 = 当日等价花费 ÷ 当日积分，仅有效日×模型有值；免费 / 数据异常不上图；总体虚线 = 有效日×模型的 Σ费用 ÷ Σ积分，不是各模型汇率平均；tooltip 精简为「模型名: 4 位小数 ￥/积分」与「¥费用 / 积分数」两行
9. 每日模型用量：按日 × 模型堆叠柱，默认 Token、可切等价花费 / 积分；Token 口径顺序按 Token 总量降序；积分口径包含全部有积分模型（含异常），堆叠合计与明细一致
10. 历史记录：时间按天（`YYYY-MM-DD`），默认按日期由早到晚排序；无「合计」行，类型为缓存输入 / 输入 / 输出（数据异常单独一行）；积分按等价金额比例分摊到类型、保留 2 位小数，最大余数法补齐尾差，使各类型分摊合计 = 日×模型总积分四舍五入到 2 位；免费类型行积分为 0、积分单价为 0，数据异常行积分单价为 `—`；积分单价 = 类型分摊积分 ÷ 类型 Token，展示时 `<10` 保留 2 位、其余 1 位；支持按日期 / 等价金额 / 汇率排序；末列「汇率(1积分=¥)」按「模型×天」连续行合并，组首行 rowspan = 组内行数，免费与数据异常为 `—`
11. `window.__wbReportTest` 暴露的纯函数（`wbAggregate` / `wbCreditRateLines` / `wbHistoryRows` / `allocateCreditsByCost` / `sortWbTableRows` 等）直接用手造数据校验免费 / 数据异常 / 仅 WorkBuddy 范围 / 总体汇率 / 积分分摊与尾差口径
12. 空数据下 `renderAll` 不抛异常且图表显示空态提示

## 限制

- **不检查排版**：桩件不做布局计算，图例换行、标签遮挡、刻度美观这类问题它看不见，只能在浏览器里看。本工具管「数据对不对」，不管「好不好看」。
- 依赖报告脚本作用域内的变量名（通用报告：`filtered` / `ROWS` / `renderCharts` / `toggleTheme`；专题报告：`filtered` / `filteredCredits` / `WB_CREDITS` / `wbMetric` 等）。这些名字被改会直接报错（会响），但改动语义时需同步看这里。
- 桩件的 `localStorage` / `<html data-theme>` 只是内存对象，**不检查真实配色观感**：暗色下对比度够不够、颜色好不好看，仍然只能在浏览器里看。
- 只覆盖「有数据」与「空态」两端，不覆盖极端数据形态（如单点序列、跨年区间）。
