# APILedger

API 账单数据管理与可视化工具（命令行导入 + 自包含 HTML 报告）。

## 使用说明

1. **准备账单**：将 API 平台的账单文件放入 `data/input/`，或直接在命令行指定文件 / 目录路径
   - 支持已重命名的 `.csv` / `.xlsx`（`平台_YYYY-MM-DD_YYYY-MM-DD.csv`）
   - 也支持平台后台直接下载的原始文件：Paratera 的 `明细账单_..._按扣费周期.csv`（实际可能是 xlsx）、DeepSeek 的 `usage_data_YYYY-MM-DD_YYYY-MM-DD.zip`、硅基流动的 `bills_..._<14位时间戳>_<14位时间戳>.csv`、Reverix 的 `usage-logs.xlsx`、Workbuddy 的 `workbuddy_bill_<月份>_<时间戳>.csv`
   - 原始文件由预设自动展开、选出正确的 CSV 并重命名，再进入正常导入流程
2. **运行主程序**：`pixi run start`（等价于 `pixi run python src/main.py --workbuddy-report`）
   - 默认自动扫描并导入 `input/` 中的所有账单文件；也可以传入一个或多个文件 / 目录路径，如 `pixi run python src/main.py D:\Downloads\账单`
   - **新账单替换旧账单**：同平台、文件名日期区段重叠的旧账单被替换 / 部分重叠按 key 合并；不重叠的互补累加
   - 导入完成自动生成通用报告 `data/report.html`；`pixi run start` 默认另生成 WorkBuddy 专题报告 `data/workbuddy_report.html`，并一起打开
3. **自动归档**：处理后的规范文件保存到 `data/archive/`；展开前的原始下载文件（zip / 中文导出名）保存到 `data/raw/` 留档
   - `data/input/` 中的文件导入后移走
   - 命令行指定的外部路径默认复制归档、保留原文件；加 `--delete-source` 在导入成功后删除原位置文件
   - 导入失败的文件不归档：`data/input/` 中的文件留在原处，指定路径的原文件保持原位；`--rebuild` 中失败的归档文件退回 `data/input/`
4. **随时查看报告**：双击 `data/report.html`（通用账单报告）或 `data/workbuddy_report.html`（WorkBuddy 积分专题报告）即可（单文件自包含，可复制分享，离线可用）

账单必须能匹配 `presets/` 下某个平台预设，否则导入会被拒绝并提示编写预设。详细规则见 [导入规则与平台预设](docs/import-rules.md)。

## 命令行参数

| 参数 | 作用 |
| :--- | :--- |
| （无参数） | 导入全部文件；同平台日期重叠的旧账单被替换 / 部分重叠按 key 合并 |
| `[路径 ...]` | 指定账单文件或目录（可多个）；省略时扫描 `data/input/`。目录只扫描一层 |
| `--delete-source` | 指定路径导入成功后删除原位置文件；默认保留。`data/input/` 中的文件始终归档移走 |
| `--legacy` | 回退到旧的冲突裁决流程（逐条询问覆盖 / 跳过） |
| `--force` | 冲突全部覆盖，不询问（**仅 `--legacy` 下生效**） |
| `--yes` | 冲突全部跳过，不询问（**仅 `--legacy` 下生效**，适合脚本） |
| `--dry-run` | 仅检测，列出将被替换 / 合并的旧账单，不写入数据库也不归档文件 |
| `--replace-lower` | 部分重叠时也以新账单为准（用于明确的向下修正） |
| `--no-report` | 只导入，不生成报告 |
| `--report-only` | 只根据现有数据库重新生成报告，不导入账单、不重建数据库 |
| `--rebuild` | 原地全量重建数据库：清空数据库后直接读取 `data/archive/` 重导，成功文件原地保留、失败文件退回 `data/input/`；完成后生成报告并打开浏览器 |
| `--no-open` | 生成报告但不弹出浏览器 |
| `--workbuddy-report` | 同时生成 WorkBuddy 积分专题报告 `data/workbuddy_report.html`（默认关闭；`pixi run start` / `report` / `rebuild` 任务默认带上）；旧参数 `--show-workbuddy-credits` 保留为兼容别名 |

## HTML 报告概览

生成两份单文件自包含 HTML（echarts 内联、离线可用、浅色 / 暗色主题）：

- **通用账单报告** `data/report.html`：全部平台按 RMB 结算口径，页头显示账单最后更新时间；包含随筛选联动的汇总卡片、九张基础图表（使用趋势 / 模型 Token·费用对比 / 构成对比 / 项目 Token·费用排序 / 按次调用工具 费用·次数排序 / 各平台 Token·费用对比 / 每日模型用量变化 / 每日平台用量变化 / 模型均价变化）和「历史记录」明细表；**完全不含积分内容，不读取积分库**。
- **WorkBuddy 专题报告** `data/workbuddy_report.html`（开启 `--workbuddy-report` 时生成）：页头显示账单最后更新时间；每日总 Token / 等价花费 / 积分，模型总 Token / 等价花费 / 积分，模型 Token / 费用 / 积分构成，各模型积分汇率变化趋势，每日模型用量变化趋势，以及按日 × 模型的明细表（含单价、积分单价与按模型×天合并的汇率列）。

所有单价按 `费用 / 用量` 实时折算展示，不入库。详见 [HTML 报告功能](docs/report.md)。

## 文档

- [文档索引](docs/README.md)
- [导入规则与平台预设](docs/import-rules.md)
- [HTML 报告功能](docs/report.md)
- [数据库结构](docs/database.md)
- [开发工具](docs/tools.md)
- [变更日志](CHANGELOG.md)

## 目录结构

```text
APILedger/
├── src/                        # 全部 Python 源码 (平铺, 无包层级)
│   ├── paths.py                # 路径解析
│   ├── main.py                 # 程序入口 (导入替换 → 生成报告 → 弹出浏览器)
│   ├── models.py               # 标准字段定义
│   ├── presets.py              # 平台预设引擎
│   ├── report.py               # HTML 报告生成器 (数据提取 + 模板渲染)
│   ├── report_template.html    # 报告 HTML 模板
│   ├── report.js               # 通用报告前端逻辑 (图表/筛选/表格)
│   ├── report_common.js        # 两份报告共用前端逻辑 (主题/格式化/图表辅助)
│   ├── workbuddy_report.js     # WorkBuddy 专题报告前端逻辑
│   ├── workbuddy_report_template.html  # WorkBuddy 专题报告模板
│   ├── db.py                   # SQLite 数据库操作 (api_ledger.db)
│   ├── credit_db.py            # WorkBuddy 积分独立库 (workbuddy_credit.db)
│   └── importer.py             # 账单扫描/展开、列匹配、导入、归档
├── presets/                    # 平台导入预设 (每平台一个 .py 文件, 属于代码)
│   ├── deepseek.py
│   ├── paratera.py
│   ├── reverix.py
│   ├── siliconflow.py
│   ├── workbuddy.py
│   └── _template.py            # 预设模板
├── docs/                       # 使用与开发文档
├── tests/                      # pytest 测试套件
├── tools/                      # 开发辅助工具集
├── dev_notes/                  # 开发笔记 (本地维护, 不入库)
├── data/                       # 用户数据与产物 (运行时自动创建, 不入库)
│   ├── input/  archive/  raw/
│   ├── api_ledger.db
│   ├── workbuddy_credit.db   # WorkBuddy 积分独立库 (可选)
│   ├── report.html           # 通用账单报告
│   └── workbuddy_report.html # WorkBuddy 积分专题报告 (可选)
├── .cache/                     # 第三方下载缓存 (echarts.min.js, 不入库)
├── pixi.toml / pixi.lock       # Pixi 环境与任务清单 (依赖唯一来源)
└── pyproject.toml              # 项目元数据 + pytest 配置 (不打包发布)
```

## 依赖与环境

依赖与任务统一在 [pixi.toml](pixi.toml) 中声明（conda-forge）：`pandas` / `openpyxl`（账单读取）、`pytest`（测试）、`nodejs`（报告脚本校验，仅开发用）。

| 命令 | 作用 |
| :--- | :--- |
| `pixi run start` | 正常运行（导入新账单 + 替换重叠旧账单 + 生成报告） |
| `pixi run report` | 仅重建展示层（按现有数据库重新生成报告，不导入账单、不重建数据库） |
| `pixi run rebuild` | 原地全量重建数据库（预设规则变更后重算历史数据；成功文件原地保留，失败文件退回 `data/input/`） |
| `pixi run python -m pytest` | 跑测试套件 |
| `pixi run check-report` | 校验报告图表 JS（需先生成报告） |
| `pixi run check-workbuddy-report` | 校验 WorkBuddy 专题报告图表 JS（需先生成专题报告） |
