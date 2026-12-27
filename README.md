# APILedger

[导入规则与平台预设](docs/import-rules.md) | [HTML 报告功能](docs/report.md) | [数据库结构](docs/database.md) | [开发工具](docs/tools.md) | [更新日志](CHANGELOG.md)

API 账单数据管理与可视化工具：把各平台的 API 账单导入本地 SQLite 数据库，生成可离线查看的单文件 HTML 报告。

<p align="center">
  <a href="docs/images/report-overview.png"><img src="docs/images/report-overview.png" alt="通用账单报告预览" width="49%"></a>
  <a href="docs/images/workbuddy-report.png"><img src="docs/images/workbuddy-report.png" alt="WorkBuddy 积分专题报告预览" width="49%"></a>
</p>
<p align="center">左：通用账单报告 · 右：WorkBuddy 积分专题报告（示例数据，点击查看大图）</p>

## 特性

- 多平台账单自动识别：DeepSeek、Paratera、SiliconFlow、Reverix、WorkBuddy
- 重复导入、重叠账单替换 / 部分合并、自动归档
- 单文件 HTML 报告：按日期 / 平台 / 项目 / 模型 / 类型筛选，图表与明细联动，支持浅色 / 暗色主题
- WorkBuddy 积分专题报告：Token、等价花费与积分分析
- 数据全部保存在本地 `data/`，报告可复制分享、离线打开

## 快速开始

需要 Windows 和 [Pixi](https://pixi.sh)。

1. 将账单文件放入 `data/input/`。平台后台下载的原始导出文件可以直接放入，会自动识别、展开并重命名
2. 运行 `pixi run start`
3. 完成后自动生成并打开：
   - 通用账单报告：`data/report.html`
   - WorkBuddy 积分专题报告：`data/workbuddy_report.html`

之后直接双击这两个 HTML 文件即可随时查看。也可以指定账单路径，例如 `pixi run python src/main.py D:\Downloads\账单`。

### 支持的账单文件

| 平台 | 原始导出文件 |
| :--- | :--- |
| DeepSeek | `usage_data_*.zip` |
| Paratera | `明细账单_*.csv`（内容可能是 xlsx） |
| 硅基流动 | `bills_*.csv` |
| Reverix | `usage-logs.xlsx` |
| WorkBuddy | `workbuddy_bill_*.csv` |

也支持已重命名的 `.csv` / `.xlsx` 规范账单（`平台_YYYY-MM-DD_YYYY-MM-DD.csv`）。完整规则和字段说明见 [导入规则与平台预设](docs/import-rules.md)。

## 常用命令

| 命令 | 作用 |
| :--- | :--- |
| `pixi run start` | 导入 `data/input/` 中的新账单并生成报告 |
| `pixi run report` | 只重新生成报告（不导入账单、不修改数据库） |
| `pixi run rebuild` | 清空数据库并从 `data/archive/` 全量重建 |
| `pixi run python src/main.py --help` | 查看全部命令行参数（指定路径、`--dry-run`、`--no-open` 等） |

## 数据目录

`data/` 下保存你的账单和生成结果（不纳入版本控制）：

- `input/`：待导入的账单
- `archive/`：导入后的规范账单；`raw/`：展开前的原始文件
- `api_ledger.db`：账单数据库；`workbuddy_credit.db`：WorkBuddy 积分库
- `report.html` / `workbuddy_report.html`：两份 HTML 报告

## 开发

依赖、Pixi 任务与环境配置统一在 [pyproject.toml](pyproject.toml) 的 `[tool.pixi.*]` 中声明。源码平铺在 `src/`，平台预设位于 `presets/`，测试位于 `tests/`。

- 跑测试：`pixi run python -m pytest`
- 校验报告图表：`pixi run check-report`（通用报告）/ `pixi run check-workbuddy-report`（WorkBuddy 专题报告）
