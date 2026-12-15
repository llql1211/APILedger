# AGENTS.md — APILedger

命令行导入账单 → SQLite → 单文件 HTML 报告；源码平铺在 `src/`，不打包发布。通用约定（提交、Changelog、版本号等）见 `~/.dsh/AGENTS.md`。

## 约定

- 仓库有 `pixi.lock`：Python 一律 `pixi run python ...`
- 常用命令：`pixi run start`（增量导入）、`pixi run report`（仅重生成报告）、`pixi run rebuild`（全量重建）、`pixi run python -m pytest`、`pixi run check-report`
- `presets/` 属于代码、纳入 git；`data/`、`.cache/`、`tmp/` 不入库；`dev_notes/` 人工维护，勿改 `dev_notes/todo.md`

## 数据模型

- `api_records` 聚合表，唯一键 `(date, platform, project, model, type)`；`record_sources` 明细表再加 `source_file`
- 聚合值由明细重算；写入必须「删旧贡献 + 写新贡献」同事务，避免数据空洞
- 单价不入库，报告前端按 `费用/用量` 折算

## 重建

全量重建只在预设规则变更或数据损坏时需要，日常用 `pixi run start`；只改报告展示层用 `pixi run report`（按现有数据库重生成报告，不动库）。`pixi run rebuild`（= `python src/main.py --rebuild`）直接读 `data/archive/`、清库重导，不搬 `input/`、不弹浏览器。
