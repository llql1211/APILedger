# APILedger

API 账单数据管理与可视化工具（命令行导入 + 自包含 HTML 报告）。

## 使用说明

1. **放入账单**：将 API 平台的账单文件（`.csv` / `.xlsx`）放入 `data/input/`
2. **运行主程序**：`pixi run start`（等价于 `pixi run python src/main.py`）
   - 自动扫描并导入 `input/` 中的所有账单文件
   - **新账单替换旧账单**：同平台、文件名日期区段重叠的旧账单被本次新账单替换（重导出、补发、修正过的账单直接放进来即可，无需手工清理）；新账单只覆盖旧账单的一部分时按 key 逐条合并，旧账单里未被覆盖的那段数据保留
   - 同平台但日期区段不重叠的账单视为互补数据，正常累加
   - 导入完成自动生成 `data/report.html` 并用浏览器打开
3. **自动归档**：导入成功的文件自动移至 `data/archive/`
4. **随时查看报告**：双击 `data/report.html` 即可（单文件自包含，可复制分享，离线可用；导入新数据后重新运行主程序即会覆盖更新）

### 导入规则（替换模式）

以文件名中的日期区段（`平台_YYYY-MM-DD_YYYY-MM-DD.csv`）判断新旧账单是否重叠：

| 情况 | 行为 |
| :--- | :--- |
| 首次导入 | 直接写入 |
| 同平台、区段**完整覆盖**旧账单 | 旧账单整份替换：旧贡献全部删除，以新账单为准（消失的 key 一并删除，向下修正也生效） |
| 同平台、区段**仅部分重叠** | 逐 key 合并：旧账单区段之外的数据保留；新旧都有的 key 新值 ≥ 旧值才生效，新值更低视为部分导出、保留旧值并在终端列出（`--replace-lower` 可强制以新值为准） |
| 同平台、区段**不重叠** | 互补数据，贡献累加 |
| 其他平台、区段重叠 | 互不影响（按平台隔离） |
| 文件名无日期 | 保守处理：视为与该平台全部旧账单重叠（日志会列出整份替换清单） |

同一份账单连跑两次是幂等的（旧贡献先删后写，数值不变）。
替换与合并（删旧 + 写新）在**同一事务**内完成，写入失败会整体回滚，不会留下「旧数据已删、新数据没写」的空洞。
`--dry-run` 可先看一遍「将替换 / 合并哪些旧账单」而不落库。

### 重建数据库

`pixi run rebuild` — 全量重建数据库：

1. 将 `data/archive/` 中的账单文件移回 `data/input/`
2. 删除旧数据库 `data/api_ledger.db`
3. 重新运行主程序（导入 → 生成报告）

适用于预设规则变更（列映射 / 单价解析等）后，需要用新规则重算全部历史数据的情况。原 `rebuild_db.bat` 已由该任务替代。

### 校验报告图表（开发用）

`pixi run check-report` — 用 node 最小桩件跑一遍 `data/report.html` 内嵌的图表脚本，
校验数据口径 / tooltip 文案 / 空态：均价曲线的点是否落在当日原始单价范围内、
类型占比是否合计 100.00%、tooltip 是否出现 `undefined`、空态是否抛异常。
报告需先生成，检查失败退出码为 1。

只检查「数据对不对」，**不检查排版**（图例换行、标签遮挡、刻度美观只能在浏览器里看）。
详见 [tools/report_check/README.md](tools/report_check/README.md)。

### 命令行参数

| 参数 | 作用 |
| :--- | :--- |
| （无参数） | 导入全部文件；同平台日期重叠的旧账单被替换 / 部分重叠按 key 合并 |
| `--legacy` | 回退到旧的冲突裁决流程（逐条询问覆盖 / 跳过） |
| `--force` | 冲突全部覆盖，不询问（**仅 `--legacy` 下生效**） |
| `--yes` | 冲突全部跳过，不询问（**仅 `--legacy` 下生效**，适合脚本） |
| `--dry-run` | 仅检测，列出将被替换 / 合并的旧账单，不写入数据库也不归档文件 |
| `--replace-lower` | 部分重叠时也以新账单为准（用于明确的向下修正） |
| `--no-report` | 只导入，不生成报告 |
| `--no-open` | 生成报告但不弹出浏览器 |

### 冲突裁决（旧流程，`--legacy`）

判定规则（按 key = 日期/平台/项目/模型/类型）：

- 文件名时间区段**不重叠** → 互补数据，自动累加，无需确认
- 文件名时间区段**重叠**且数值不同 → 冲突，终端逐条展示「已有值 vs 本次值」，可选：
  - `y` 覆盖本条　`n` 跳过本条
  - `a` 覆盖本文件全部冲突　`s` 跳过本文件全部冲突
  - `q` 中止导入（本文件不写入不归档）

账单必须能匹配 `presets/` 下某个平台预设，否则导入会被拒绝并提示编写预设（参照 `presets/_template.py`）。

## HTML 报告功能

报告为**单文件自包含 HTML**：全部明细以 JSON 内嵌，echarts 内联（首次自动下载到本地），无需服务器、离线可用。

- **筛选栏**（日期范围 / 平台 / 项目 / 模型 / 类型 / 关键词）——筛选同时作用于汇总卡片、全部图表和明细表
- **汇总卡片**：总费用 / 总 Tokens / 记录数 / 模型数 / 平台数（随筛选联动）
- **图表**（全部由前端按当前筛选实时计算）：
  - 使用趋势折线图：费用 + Tokens 双轴，日 / 周 / 月粒度切换，含均值线
  - 模型 Token / 费用对比：每模型两根横向条（Token / 费用），横轴为占总量百分比，条右侧标注绝对值
  - 模型 Token / 费用构成对比：平台 × 模型 100% 堆叠条形图（缓存输入 / 输入 / 输出），右侧标注每 1M Tokens 均价；悬停显示各类型占比与单价，期间调价显示为 `¥2→¥5`
  - 模型均价变化趋势：每模型一条线，y 为当日每 1M Tokens 加权均价 `Σ单价×Tokens / ΣTokens`（保留 3 位小数），与「模型 Token / 费用构成对比」同口径；悬停显示当日该模型的类型 Token 占比；同模型跨平台时按平台拆线
- **明细表**：默认按 平台 → 项目 → 日期 排序，支持表头点击排序、翻页；列含 时间 / 平台 / 项目 / 模型 / 类型 / Tokens / 金额 / 单价 / 来源文件
- **浅色 / 暗色主题**：默认跟随系统（`prefers-color-scheme`），右上角按钮可手动切换并记住选择（`localStorage`）。图表文字画在 canvas 里，浏览器/扩展的强制暗色反色不到，所以报告自带暗色配色（CSS 变量 + 注册给 ECharts 的主题）

## 输入文件格式

### 平台导入预设

程序会优先匹配 `presets/` 下的**平台预设**。每个平台一个 `.py` 文件，定义该平台的相关规则：

- 列名映射（表头 → 标准字段）
- 默认值（如无 platform 列时自动填充）
- type 翻译（统一为：输入 / 输出 / 缓存输入）
- 模型名映射（平台原始名 → 统一名称）
- 可选 `parse_row` 函数（处理从单个单元格解析多字段、跳过特殊记录等复杂逻辑）

匹配规则：先按文件名关键词，再按表头关键词，命中即使用该预设。**匹配不到任何预设时拒绝导入**，提示参照 `presets/_template.py` 编写预设。

新增平台只需在 `presets/` 放一个 `.py` 文件，无需改代码。

### 标准字段

所有平台账单最终统一映射到以下标准字段（在预设的 `COLUMN_MAPPING` 中声明）：

| 标准字段 | 类型 | 说明 | 数据格式 / 可选范围 |
| :---: | :---: | :---: | ----- |
| `bill_start` | TEXT | 账单开始时间 | `yyyy-MM-dd` 或 `yyyy-MM-dd HH:mm:ss` |
| `bill_end` | TEXT | 账单截止时间 | 缺省时自动取 `bill_start` |
| `platform` | TEXT | 平台名称 | 任意文本，如 `DeepSeek`、`Paratera` |
| `project` | TEXT | 项目名 | 任意文本，如 `sakura`、`vscode` |
| `model` | TEXT | 模型名称 | 任意文本，如 `DeepSeek-V4-Flash`、`Kimi-K2.5` |
| `type` | TEXT | 计费类型 | 仅限：`输入`、`输出`、`缓存输入` |
| `tokens` | INTEGER | Tokens 数量 | 非负整数 |
| `cost` | REAL | 金额 | 非负浮点数，单位：元 |
| `unit_price` | REAL | 单价 | 非负浮点数，单位：元/百万tokens |

### 未匹配的列

未在 `COLUMN_MAPPING` 中映射的列会被忽略，不写入数据库。

### 时间粒度兼容

按小时计费的账单会自动截断为按日聚合（归入 `bill_start` 那天）；按日计费的账单只需提供日期列。

---

## 目录结构

```text
APILedger/
├── src/                        # 全部 Python 源码 (平铺, 无包层级)
│   ├── paths.py                # 路径解析: 项目根与 data/presets/.cache 各目录
│   ├── main.py                 # 程序入口 (导入替换 → 生成报告 → 弹出浏览器)
│   ├── models.py               # 标准字段定义
│   ├── presets.py              # 平台预设引擎 (加载/匹配/应用 presets/*.py)
│   ├── report.py               # HTML 报告生成器 (数据提取 + 模板渲染)
│   ├── report_template.html    # 报告 HTML 模板 (布局 / 样式 / 数据占位)
│   ├── report.js               # 报告前端逻辑 (主题/图表/筛选/表格, 注入模板)
│   ├── db.py                   # SQLite 数据库操作 (建表/UPSERT/替换删除/聚合查询)
│   └── importer.py             # XLSX / CSV 文件扫描、列匹配、导入 (替换/两阶段)、归档
├── presets/                    # 平台导入预设 (每平台一个 .py 文件, 属于代码)
│   ├── deepseek.py
│   ├── paratera.py
│   └── _template.py            # 预设模板 (新建平台时复制参考)
├── tests/                      # pytest 测试套件
│   └── fixtures/               # 测试用账单样本 (generate_test_data.py 生成)
├── tools/                      # 开发辅助工具集 (每工具一个目录 + README)
│   └── report_check/           # 报告图表 JS 校验 (pixi run check-report)
├── dev_notes/                  # 开发文档与踩坑笔记 (本地维护, 不入库)
├── data/                       # 用户数据与产物 (运行时自动创建, 不入库)
│   ├── input/                  # 待导入的 XLSX / CSV 文件存放处
│   ├── archive/                # 已导入文件的归档目录
│   ├── api_ledger.db           # SQLite 数据库文件
│   └── report.html             # 生成的报告 (单文件自包含)
├── .cache/                     # 运行时第三方下载缓存 (echarts.min.js, 不入库)
├── pyproject.toml              # 项目元数据 + pytest 配置 (不打包发布)
├── pixi.toml                   # Pixi 环境与任务清单 (依赖唯一来源)
└── pixi.lock                   # 环境锁文件
```

`data/`（含 `input/`、`archive/`、数据库、报告）与 `.cache/` 均为运行时自动创建，不纳入版本控制。

---

## 数据库结构

### 表: `api_records` (聚合表, 每 key 一行)

| 列名 | 类型 | 说明 |
| :---: | :---: | ----- |
| `id` | INTEGER PK | 自增主键 |
| `date` | TEXT | 日期 (YYYY-MM-DD) |
| `platform` | TEXT | 平台名称 |
| `project` | TEXT | 项目名 |
| `model` | TEXT | 模型名称 |
| `type` | TEXT | 计费类型 (输入/输出/缓存输入) |
| `tokens` | INTEGER | Tokens 数量 |
| `cost` | REAL | 金额 |
| `unit_price` | REAL | 单价 (元/百万tokens) |
| `source_file` | TEXT | 来源文件 (多个以逗号分隔) |

唯一约束：`(date, platform, project, model, type)`。

### 表: `record_sources` (贡献明细表, 每 key × source_file 一行)

记录每个账单文件对该 key 的贡献（tokens / cost / unit_price）。聚合行 = 各贡献之和。
导入新账单时，同平台日期区段被完整覆盖的旧账单贡献被删除；仅部分重叠的旧账单逐 key 合并
（新值不低于旧值时新贡献接管该 key，否则保留旧贡献）；互补文件（时间区段不重叠）自动累加。
某 key 的贡献全部被删除时，对应聚合行一并删除（不留 `tokens=0` 空行）。

### 索引

- `date`、`platform`、`project`、`model`、`type` — 加速筛选与聚合

---

## 依赖与环境

依赖与任务统一在 [pixi.toml](pixi.toml) 中声明（conda-forge），`pyproject.toml` 只放项目元数据与 pytest 配置，不重复声明依赖。

| 包 | 用途 |
| :---: | ----- |
| `pandas` | XLSX / CSV 文件读取 |
| `openpyxl` | XLSX 引擎 (pandas 依赖) |
| `pytest` | 测试 (`pixi run python -m pytest`) |
| `nodejs` | 报告图表 JS 校验 (`pixi run check-report`)，仅开发用 |

常用命令：

| 命令 | 作用 |
| :--- | :--- |
| `pixi run start` | 正常运行（导入新账单 + 替换重叠旧账单 + 生成报告） |
| `pixi run rebuild` | 全量重建数据库（预设规则变更后重算历史数据） |
| `pixi run python -m pytest` | 跑测试套件 |
| `pixi run check-report` | 校验报告图表 JS（需先生成报告） |
