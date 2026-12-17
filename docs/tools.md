# 开发工具

## 校验报告图表（`check-report`）

`pixi run check-report` — 用 node 最小桩件跑一遍 `data/report.html` 内嵌的图表脚本，
校验数据口径 / tooltip 文案 / 空态：均价曲线的点是否等于当日 费用/用量 折算均价、
类型占比是否合计 100.00%、项目与按次调用工具排序图是否按固定指标降序、
tooltip 是否出现 `undefined`、空态是否抛异常。
报告需先生成，检查失败退出码为 1。

只检查「数据对不对」，**不检查排版**（图例换行、标签遮挡、刻度美观只能在浏览器里看）。
实现见 `tools/report_check/check.mjs` 与 `tools/report_check/README.md`。

## 测试

`pixi run python -m pytest` — 运行 `tests/` 下的 pytest 套件，覆盖数据库、导入、预设与报告生成。
