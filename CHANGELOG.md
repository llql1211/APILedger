<!--
维护规则：
- 本文件遵循 Keep a Changelog 1.1.0 与 Semantic Versioning 2.0.0。
- [未发布] 在最上面；已发布版本按新到旧排列，必须带日期（YYYY-MM-DD）。
- 只记录用户可见的改动，分组为 Added / Changed / Deprecated / Removed / Fixed / Security，只显示非空分组。
- 发布时：把 [未发布] 改为“[X.Y.Z] - 日期”，再在最上面新建空的 [未发布]，并补版本对比链接。
- 因严重 bug 撤下的版本标 [YANKED]，不要删掉条目。
- 版本号不带 v，git tag 带 v；compare 链接里的版本号与实际 tag 名逐字一致。
- fork 仓库（可选）：用 +fork.N 时，N 是构建元数据，不参与优先级比较；换上游基线时 N 重置为 1。
- fork 仓库（可选）：改动被上游收录后，原条目加删除线并注明收录版本、日期、PR 号；可加「上游收录情况」小节汇总。
-->

# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/lang/zh-CN/).

## [未发布]

## [0.2.1] - 2026-12-27

### Added
- Workbuddy 预设新增模型映射 `hy4.1-flash` → `Hy-4.1-Flash`，Paratera 预设新增 `Hy4.1-Flash` → `Hy-4.1-Flash`（官方单价：缓存输入 0.02 / 输入 0.5 / 输出 2 元/百万 tokens；费用仍以账单为准，不内置价表）
- Workbuddy 预设新增模型映射 `kimi-k3.2-flash` → `Kimi-K3.2-Flash`（主库与积分库同步生效）

### Changed
- Pixi 环境与任务配置并入 `pyproject.toml` 的 `[tool.pixi.*]`，移除 `pixi.toml`（`pixi run start` / `report` / `rebuild` 等命令不变）
- 精简 README 为面向使用者的快速开始与平台说明，并补充报告预览截图

### Fixed
- Paratera 账单只导入「结算状态」为「已结算」的行：此前仅跳过「结算中」，新出现的「未结算」行（费用为 0）会被计入用量并拉低均价；结算后由新账单重新导入

## [0.2.0] - 2026-12-22

### Added
- WorkBuddy 专题报告顶部筛选栏新增关键词搜索（匹配模型 / 项目），同时作用于图表、汇总卡片与明细表
- 两份报告页头新增「账单最后更新」：取当前有效来源账单文件的最新修改时间（归档 / 原始文件保留源文件 mtime），来源文件不可用时回退到数据库文件时间；仅重生成报告不会改变该值
- WorkBuddy 专题报告历史记录新增「汇率(1积分=¥)」列：按「模型×天」合并单元格（通常跨缓存输入 / 输入 / 输出 3 行），显示该模型该天的 `当日等价费用 ÷ 当日积分`；免费模型与数据异常显示 `—`
- 新增 WorkBuddy 积分独立库 `data/workbuddy_credit.db`：按 `(time, platform, project, model)` 存小时级积分（报告按日聚合），与主库同样的替换 / 合并与幂等语义；`--rebuild` 同步清空重建
- 新增 WorkBuddy 积分专题报告 `data/workbuddy_report.html`（由 `--workbuddy-report` 控制，默认关闭；`pixi run start` / `report` / `rebuild` 任务默认带上；旧参数 `--show-workbuddy-credits` 保留为兼容别名）：每日总用量（等价花费柱状 + Tokens 与积分曲线，日 / 周 / 月切换）、模型总 Token / 等价花费 / 积分、模型 Token / 费用 / 积分构成、各模型积分汇率变化趋势（tooltip 显示 4 位小数 ￥/积分与费用 / 积分）、每日模型用量变化趋势，以及按（日 × 模型 × 类型）的历史记录表格（含单价与积分单价）；有 Token 无积分按免费处理，有积分无 Token 标为数据异常；表格不写「合计」行，积分按等价金额比例分摊到各 Token 类型（保留 2 位小数，最大余数法补尾差）
- 新增报告公共前端脚本 `src/report_common.js` 与专题报告脚本 / 模板 `src/workbuddy_report.js` / `src/workbuddy_report_template.html`；`pixi run check-workbuddy-report` 提供专题报告数据口径校验
- 新增「各平台 Token / 费用对比」图：每平台两根横向条（Token / 费用），横轴为占总量百分比，按 Token 降序排列，位于「每日模型用量变化趋势」之前；Token 只统计 token 计量行，费用包含按次调用
- 新增 Workbuddy 平台预设：识别 2026-12-21 起的新导出格式（`时间` / `模型` / 四类 token / `积分消耗` / `等价账单`，可选四类单价列），按「等价账单」（优先单价列 `tokens × 单价 / 1e6`，无单价列时按 0.02 : 1 : 4 : 1 兜底并告警）把费用拆成缓存输入 / 输入 / 输出 / 缓存写入；时间截断为日期入主库；积分写入独立库 `data/workbuddy_credit.db`，不进 `api_records`；`deepseek-v4.1-flash` → `DeepSeek-V4.1-Flash-1214`，`hy4flash-free` / `hy4flash` / `hy4-flash-free` → `HY-4-Flash`，`glm-5.3-flash` → `GLM-5.3-Flash`；项目默认 `dsh`；支持识别 `workbuddy_bill_<月份>_<时间戳>.csv` 并按数据日期重命名；旧格式账单不再支持
- 新增 Reverix 平台预设：使用日志的 `输入 tokens` 按账单费用与单价拆分为缓存输入 / 输入 / 输出，`gpt-6.3-astra` 映射为 `GPT-6.3-Astra`，支持识别原始导出 `usage-logs.xlsx`
- 预设 `parse_row` 支持返回记录列表，一行账单可拆成多条标准记录（如 Reverix 的合并输入列按单价拆分类型）
- 命令行支持直接传入账单文件 / 目录路径（可多个），省略时仍扫描 `data/input/`
- 新增 `--delete-source`：指定路径的账单导入成功后删除原位置文件；默认保留
- 新增 `pixi run report`（`--report-only`）：仅根据现有数据库重新生成报告，不导入账单、不重建数据库
- 「模型均价变化趋势」图纵轴支持线性 / 对数刻度切换（默认线性）
- 支持在 `data/project_map.json` 中自定义项目映射（原始项目名 → 报告展示名），生成报告时合并展示，不改动数据库
- `data/project_map.json` 支持将原始项目映射为 `null` 以隐藏该项目（不显示、不计入汇总 / 图表 / 筛选 / WorkBuddy 积分记录，数据库原始数据保留）
- 新增入库示例模板 `data/project_map.example.json`，个人映射文件 `data/project_map.json` 不入库
- 新增「项目 Token / 费用排序」图，展示项目 Token 与费用两根横向条，按 Token 降序排列
- 新增「按次调用工具 费用 / 次数排序」图，展示各调用工具费用与次数两根横向条，按费用降序排列
- 新增「每日平台用量变化趋势」图，在「每日模型用量变化趋势」下方按平台展示每日 Token / 费用堆叠柱形趋势

### Changed
- 两份报告「历史记录」标题、条数、每页条数、表格说明与分页合并为一行并移入表格卡片；WorkBuddy 表格说明精简为积分分摊与数据异常口径，异常提示与汇率值改用正文文字色
- 精简两份报告模板的图表标题、说明和提示文案，保留必要口径信息
- WorkBuddy 专题报告历史记录默认改为按日期由早到晚排序，积分单价（积分/M）按量级自适应保留小数位（小于 10 保留 2 位，其余保留 1 位）
- 通用报告 `data/report.html` 不再包含任何积分数据 / 图表 / 文案，也不读取 `data/workbuddy_credit.db`；积分内容全部改由 WorkBuddy 专题报告展示
- Workbuddy 费用口径改为「等价账单」：不再使用 1 积分 = 0.03 元折算，不再内置 WorkBuddy 单价表或按积分反推费用
- 导入失败时不再提前归档文件：`pixi run start` 中 `data/input/` 内的文件留在原处，指定路径的原文件保持原位且不产生归档副本；`--rebuild` 中导入失败的归档文件退回 `data/input/` 待处理
- `pixi run rebuild` 改为原地全量重建：清空数据库后直接读取 `data/archive/` 重导，不再把归档文件搬回 `data/input/`、不再删除数据库文件（新增对应命令行参数 `--rebuild`）；完成后生成报告并自动打开浏览器；`data/archive/` 无账单时直接报错且不改动数据库
- 指定外部路径导入时，规范文件复制到 `data/archive/`、展开前的原始文件复制到 `data/raw/`，原文件保留；`data/input/` 中的文件仍按原逻辑移走
- 账单文件更新时，不再被引用的旧归档账单自动移入 `data/old/` 留档（同名旧文件已存在时追加序号），`data/archive/` 只保留当前有效账单
- DeepSeek `deepseek-flash` 自 2026-12-14 起映射为 `DeepSeek-V4.1-Flash-1214`，12-13 及以前仍为 `DeepSeek-V4.1-Flash-1017`
- 硅基流动 `deepseek-ai/DeepSeek-V4.1-Flash` 自 2026-12-18 起映射为 `DeepSeek-V4.1-Flash-1214`，12-17 及以前仍为 `DeepSeek-V4.1-Flash-1017`
- 模型展示名大小写统一：硅基流动 `Hy-MT-7B` → `HY-MT-7B`，Paratera `Hy-4-Flash` → `HY-4-Flash`
- 「模型 Token / 费用对比」与「模型 Token / 费用构成对比」图表高度随模型行数向下拉伸，并加大每行间距，默认高度作为最小高度

### Removed
- 使用趋势图移除费用均值线

### Fixed
- WorkBuddy 专题报告历史记录「汇率(1积分=¥)」表头改为居中对齐，与合并单元格内容一致
- 修复 Workbuddy 账单在只提供部分单价列（如上游只输出缓存输入 / 输入 / 输出单价、无缓存写入单价）时整体回退参考比例、导致明细表单价与账单实际单价不符的问题：现在只要求 token 大于 0 的类型具备单价，缺少所需单价或单价为空时才回退等价账单分摊
- 修复「每日模型用量变化趋势」只显示前 15 个模型的问题：现在展示当前筛选下的全部模型（「每日平台用量变化趋势」同样不再截断）
- 修复 Reverix 模型映射：新增 `deepseek-flash` → `DeepSeek-V4.1-Flash-1214` 映射及对应单价（0.02 / 1 / 4 元/百万 tokens）；项目仍取原始密钥名称，密钥的映射与隐藏由 `data/project_map.json` 负责
- 修复「模型 Token / 费用对比」与「模型 Token / 费用构成对比」并排时左侧图仅按自身模型数定高、内容挤在上半部分的问题：两张图现在取相同的类目行数定高，行距同步拉伸
- 修复自定义项目映射把多个原始项目归到同一展示名后，历史记录明细表仍保留多条同日期 / 平台 / 模型 / 类型的重复行、费用未合并完全的问题；现在映射后按报告 key 重新聚合 Tokens 与费用并合并来源文件，记录数同步按合并后的条数统计
- 修复「模型均价变化趋势」「每日模型用量 / 平台用量变化趋势」图底部斜体日期标签与平铺图例重叠的问题：按图例文字实际宽度估算换行数，并为日期标签预留足够高度
- 修复「每日模型用量变化趋势」图例悬停时其他模型柱条有时不灰显的问题，图例悬停联动现在始终生效
- 修复暗色主题下「模型均价变化趋势」切换对数刻度时网格线回退为浅色默认色、与线性刻度不一致的问题

## [0.1.1] - 2026-12-12

### Added
- 硅基流动预设改用 2026-12 起的新导出结构（`时间周期` / `模型名称` / `功能` / `原始用量` / `单价`），按功能后缀归类输入 / 输出 / 缓存输入；`tencent/Hunyuan-MT-7B` 映射为 `Hy-MT-7B`。旧版「计费项」单列结构不再支持
- 硅基流动生图计费项 `image-cnt` 按张计入「图片生成」（`unit=call`，单价元/张），复用按次调用通道；曲线 tooltip 的分类明细同时显示各类型次数与金额
- DeepSeek 账单支持新增的 OCR 识别按次计费项（`tools-ocr`，1.5 元 / 1000 次 = 0.0015 元/次）：复用 `unit=call` 机制导入为「OCR识别」，无需改数据库与报告代码
- 使用趋势图的按次调用曲线在 tooltip 中显示搜索 / 抓取 / OCR 的分类次数明细
- 硅基流动新版账单按 API Key 归属项目：取「API Key 描述」括号前的名称（如 `dsh(pk-w***epnwar)` → `dsh`），与 DeepSeek 预设的 `api_key_name` 口径一致
- 硅基流动模型映射新增 `deepseek-ai/DeepSeek-V4.1-Flash` → `DeepSeek-V4.1-Flash-1017`

### Changed
- 使用趋势图「搜索/抓取」曲线更名为「按次调用」，汇总全部按次计费项，新增品类不再增加曲线与坐标轴
- 「模型 Token / 费用构成对比」tooltip 不再展示调价过程（`¥2.00→¥5.00`），改为在缓存输入 / 输入 / 输出各行末尾显示该类型加权均价（两位小数），并移除底部整行均价
- Token 用量展示改为自适应单位（<1K 显示整数 / ≥1K 显示 1 位小数 K / ≥1M 显示 3 位小数 M），趋势与每日用量的纵轴刻度同步自适应
- 硅基流动金额口径改为「账单金额」+「代金券抵扣金额」：代金券抵扣的用量计入总价，折扣优惠金额不计入；修复代金券全额抵扣时账单金额为 0、用量被记为免费的问题
- 所有单价展示改为按「费用 / 用量」实时折算（元/百万 tokens），构成对比的单价与均价图不再吸附预设官方价；明细表新增「历史记录」标题
- 账单只有单价没有金额时，单价作为预设内部临时字段参与计算后即丢弃，不再入库
- README 精简为概览、快速开始与文档索引，详细规则拆分到 `docs/` 下分篇维护

### Removed
- 移除单价相关机制：数据库 `unit_price` 列、导入期单价推算与价格反推类型、各预设官方价表、展示层单价吸附 / 未吸附提示 /「只看未吸附」筛选
- 旧库仍可直接使用（残留列不再写入）；如需物理清理可执行 `pixi run rebuild`
- 明细表表头说明移除「单价 = 金额 / 用量实时折算（元/百万 tokens，按每天每种 token 聚合）」文案

### Fixed
- 单价展示精度自适应：默认保留 2 位小数并吸附折算产生的微小误差（`2.0001` → `¥2.00`），`0.115` 这类真实三位单价保留 3 位；明细表单价单元格使用同一套精度规则

## [0.1.0] - 2026-11-28

### Added
- 新增硅基流动（SiliconFlow）账单导入预设：从计费项解析模型与输入 / 输出 / 缓存输入类型，K tokens 用量换算为 tokens，单价换算为元/百万 tokens，金额取账单实付
- 免费文本模型的通用计费项 `free-text-model.online` 映射为 `Hy-MT-7B`，用量按天聚合
- Paratera 预设补充 `Hy4-Flash` → `Hy-4-Flash` 模型名映射与官方单价表
- 支持平台原始导出文件自动识别展开：硅基流动的紧凑时间戳文件名、Paratera 的中文导出名（内容可能为 xlsx）、DeepSeek 的 zip 包
- 命令行导入支持新账单替换同平台日期重叠的旧账单，部分重叠按 key 合并，提供 `--dry-run` 预检
- 网页搜索 / 网页抓取按次计费（`unit=call`）导入与报告展示
- 单文件自包含 HTML 报告：筛选、汇总卡片、使用趋势 / 模型对比 / 每日用量变化 / 均价趋势图表、明细表与明暗主题
- `pixi run check-report` 校验报告图表的数据口径

[未发布]: <https://github.com/llql1211/APILedger/compare/v0.2.1...HEAD>
[0.2.1]: <https://github.com/llql1211/APILedger/compare/v0.2.0...v0.2.1>
[0.2.0]: <https://github.com/llql1211/APILedger/compare/v0.1.1...v0.2.0>
[0.1.1]: <https://github.com/llql1211/APILedger/compare/v0.1.0...v0.1.1>
[0.1.0]: <https://github.com/llql1211/APILedger/releases/tag/v0.1.0>
