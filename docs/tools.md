# 开发工具

## 校验报告图表（`check-report`）

`pixi run check-report` — 用 node 最小桩件跑一遍 `data/report.html` 内嵌的图表脚本，
校验数据口径 / tooltip 文案 / 空态：均价曲线的点是否等于当日 费用/用量 折算均价、
类型占比是否合计 100.00%、项目与按次调用工具排序图是否按固定指标降序、
tooltip 是否出现 `undefined`、空态是否抛异常。
报告需先生成，检查失败退出码为 1。

只检查「数据对不对」，**不检查排版**（图例换行、标签遮挡、刻度美观只能在浏览器里看）。
实现见 `tools/report_check/check.mjs` 与 `tools/report_check/README.md`。

## 校验 WorkBuddy 专题报告（`check-workbuddy-report`）

`pixi run check-workbuddy-report` — 用同一套最小桩件跑一遍 `data/workbuddy_report.html`
内嵌脚本，校验 WorkBuddy 专题统计口径：有 Token 无积分按免费、有积分无 Token 按数据异常、
积分不拆分到 Token 类型、汇率只计算同时有 Token 与积分的日×模型、总体汇率 = Σ费用/Σ积分、
历史记录合计行与积分单价、空态与主题切换。专题报告需先生成（`pixi run report` 默认会生成）。
实现见 `tools/report_check/check_workbuddy.mjs`。

## 测试

`pixi run python -m pytest` — 运行 `tests/` 下的 pytest 套件，覆盖数据库、导入、预设与报告生成。
