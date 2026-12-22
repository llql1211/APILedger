# 数据库结构

数据库文件：`data/api_ledger.db`（SQLite，运行时自动创建）；WorkBuddy 积分单独存放在 `data/workbuddy_credit.db`，两个库分开维护，`api_records` 不增加积分字段。

## 表：`api_records`（聚合表，每 key 一行）

| 列名 | 类型 | 说明 |
| :---: | :---: | ----- |
| `id` | INTEGER PK | 自增主键 |
| `date` | TEXT | 日期 (YYYY-MM-DD) |
| `platform` | TEXT | 平台名称 |
| `project` | TEXT | 项目名 |
| `model` | TEXT | 模型名称 |
| `type` | TEXT | 计费类型 (输入/输出/缓存输入/缓存写入/网页搜索/网页抓取/OCR识别/图片生成) |
| `tokens` | INTEGER | 用量 (token 行: Tokens 数量; call 行: 调用次数) |
| `cost` | REAL | 金额 |
| `unit` | TEXT | 计量单位 (`token` / `call`)，默认 `token` |
| `source_file` | TEXT | 来源文件 (多个以逗号分隔) |

唯一约束：`(date, platform, project, model, type)`。

## 表：`record_sources`（贡献明细表，每 key × source_file 一行）

记录每个账单文件对该 key 的贡献（tokens / cost / unit）。

- 聚合行 = 各贡献之和；单价不入库，由报告层按 `费用 / 用量` 实时折算
- 导入新账单时，同平台日期区段被完整覆盖的旧账单贡献被删除；仅部分重叠的旧账单逐 key 合并（新值不低于旧值时新贡献接管该 key，否则保留旧贡献）；互补文件（时间区段不重叠）自动累加
- 某 key 的贡献全部被删除时，对应聚合行一并删除（不留 `tokens=0` 空行）

## 索引

- `date`、`platform`、`project`、`model`、`type` — 加速筛选与聚合


## 积分独立库：`data/workbuddy_credit.db`

与 `api_ledger.db` 分开存储 WorkBuddy 积分，不参与 `api_records`（主库没有积分列、没有积分行）。首次导入 WorkBuddy 积分账单时自动建库建表；库缺失或为空时 WorkBuddy 专题报告仍可生成（图表为空态）。

### 表：`workbuddy_credits`（聚合表）

| 列名 | 类型 | 说明 |
| :---: | :---: | ----- |
| `id` | INTEGER PK | 自增主键 |
| `time` | TEXT | 小时起点 `YYYY-MM-DDTHH:00`（上游只给日期时为 `YYYY-MM-DD`），报告按日聚合 |
| `platform` | TEXT | 平台，默认 `Workbuddy` |
| `project` | TEXT | 项目，默认 `dsh` |
| `model` | TEXT | 展示名（`DeepSeek-V4.1-Flash-1214` / `HY-4-Flash` 等） |
| `credits` | REAL | 积分（各来源文件贡献之和；整行合计，不拆分 token 类型） |
| `source_file` | TEXT | 来源文件（多个以逗号分隔） |

唯一约束：`(time, platform, project, model)`。

### 表：`workbuddy_credit_sources`（贡献明细表）

记录每个账单文件对该 key 的贡献（`credits`），唯一约束 `(time, platform, project, model, source_file)`。

- 替换 / 合并语义与主库一致：同平台、文件名日期区段重叠的旧账单按整份替换或逐 key 合并，同一文件重导幂等
- `--rebuild` 同步清空 `api_ledger.db` 与 `workbuddy_credit.db` 并从 `data/archive/` 重导；重建失败文件退回逻辑不变
- 只有开启 `--workbuddy-report` 生成 WorkBuddy 专题报告时才读取该库；通用报告与默认关闭时都不读
