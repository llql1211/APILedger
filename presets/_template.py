"""【预设模板】复制本文件并改名后填充，例如 deepseek.py / openai.py。

文件名（去 .py）即预设名，程序按文件名匹配账单。文件名含下划线 _ 开头的文件会被忽略，所以模板本身不会生效。

每个预设是一个 Python 文件，程序自动加载 presets/ 目录下所有 .py 文件。
新增平台只需复制本模板、改名、填写下面对应的字段即可。
"""

import re  # 若用到 parse_row 里的正则解析才需要


# ═══════════════════════════════════════════════════
# 1. 匹配规则 (必填)
# ═══════════════════════════════════════════════════

# 文件名关键词：账单文件名包含其中任一关键词，即进入候选。
# 建议用平台英文名，避免误匹配。
MATCH_FILENAME = ["yourplatform"]

# 表头关键词：账单表头必须包含其中全部关键词，预设才真正命中。
# 强烈建议填 2 个以上账单特有的列名，防止误认。
# 不填则只按文件名匹配（容易误匹配，不推荐）。
MATCH_HEADERS = ["你的平台列名1", "你的平台列名2"]


# ═══════════════════════════════════════════════════
# 2. 列名映射 (必填)
# ═══════════════════════════════════════════════════

# 标准字段 → 本平台账单中对应列的【关键词列表】。
# 匹配方式：对表头做子串匹配（不区分大小写、忽略空格），
# 每个标准字段只匹配一列，每列只被使用一次；关键词越长越优先。
COLUMN_MAPPING = {
    "bill_start":   ["账单开始时间", "start_time", "utc_date"],  # 日期 (按天聚合, 自动截断到 YYYY-MM-DD)
    "platform":     ["平台"],                                     # 平台名（若无此列，用 DEFAULTS 填）
    "project":      ["项目", "资源名称", "api_key_name"],        # 项目名
    "model":        ["模型", "model"],                            # 模型名
    "type":         ["类型", "type"],                             # 计费类型
    "tokens":       ["tokens", "token", "amount"],               # tokens 数量
    "cost":         ["金额", "费用", "cost"],                     # 金额
    "unit_price":   ["单价", "unit_price"],                       # 单价（可选，见下方说明）
}


# ═══════════════════════════════════════════════════
# 3. 固定值填充 (可选)
# ═══════════════════════════════════════════════════

# 账单中没有对应列、但每行都是固定值的字段。
# 常见场景：账单里没有"平台"列，但整份账单都是同一家平台的。
DEFAULTS = {
    "platform": "你的平台名",
}


# ═══════════════════════════════════════════════════
# 4. 类型翻译 (可选)
# ═══════════════════════════════════════════════════

# 把本平台账单里的原始 type 值翻译成标准中文。
# 标准中文目前约定为：输入 / 输出 / 缓存输入
# 若账单 type 已是标准中文，可留空 dict。
TYPE_MAP = {
    "input":        "输入",  # 示例：英文原值 → 标准中文
    "output":       "输出",
    "cached_input": "缓存输入",
}

# 需要整体跳过的 type 原始值 (如免费/无意义的计费类型)。
# 命中这些 type 的记录整行不导入。留空集则不跳过任何 type。
SKIP_TYPES = set()


# ═══════════════════════════════════════════════════
# 5. 计算字段 (可选)
# ═══════════════════════════════════════════════════

# 需要由其他字段推算出来的字段。值为表达式，按声明顺序执行，
# 后计算的可以引用先计算的结果。只支持 + - * / ( ) 和字段名。
# 注意：unit_price 统一按【元/百万tokens】存储；cost 按【元】存储。
# 若账单的单价单位不同，需要在这里换算。
# 按次计费的行（unit="call"）不走 COMPUTED，需在 parse_row 里自行算好 cost 与
# unit_price（元/次），否则会被按 tokens 错误换算。
COMPUTED = {
    # 例：账单只有每 token 单价，没有金额 → 计算金额
    # "cost":       "unit_price * tokens",
    # 例：单价是每 token 元，需换算成每百万 token 元
    # "unit_price": "unit_price * 1000000",
}


# ═══════════════════════════════════════════════════
# 6. 模型名映射 (可选)
# ═══════════════════════════════════════════════════

# 本平台账单中的原始模型名 → 统一名称。
# 用于跨平台统一（如 deepseek-chat 和 DeepSeek-V3 是同一模型）。
# 不填或没有对应项时，模型名保持原样。
MODEL_MAP = {
    # "platform-model-name": "统一模型名",
}


# ═══════════════════════════════════════════════════
# 7. 行级自定义解析 (可选)
# ═══════════════════════════════════════════════════

# 若以上声明式配置不够用（如 type 和 tokens 藏在同一个单元格里），
# 可定义 parse_row 函数做任意处理：
#
#   参数:
#     raw_row     CSV 原始行 {原始列名: 值}
#     mapped_row  已经按 COLUMN_MAPPING 提取并填好 DEFAULTS 的字段 dict
#   返回:
#     修改后的 mapped_row（继续处理）或 None（跳过这一行，不导入）
#
# 它会在 DEFAULTS 之后、TYPE_MAP / COMPUTED / MODEL_MAP 之前执行。
#
# def parse_row(raw_row: dict, mapped_row: dict) -> dict | None:
#     # 示例：从 "配置描述" 列解析出 type 和 tokens（形如 "输入:52,110tokens"）
#     m = re.match(r"^(\S+)\s*:\s*([\d,]+)\s*tokens?\s*$", str(raw_row.get("配置描述", "")))
#     if not m:
#         return None  # 无法解析，跳过该行
#     type_raw = m.group(1)
#     if type_raw in SKIP_TYPES:   # 命中 SKIP_TYPES 的 type 整行跳过
#         return None
#     mapped_row["type"] = TYPE_MAP.get(type_raw, type_raw)
#     mapped_row["tokens"] = int(m.group(2).replace(",", ""))
#     return mapped_row
#
# 按次计费（如网页搜索/抓取）示例：amount 是次数、price 是元/次
#     mapped_row["type"] = "网页搜索"
#     mapped_row["unit"] = "call"           # 标记按次计量
#     mapped_row["tokens"] = int(raw_row["amount"])
#     mapped_row["cost"] = float(raw_row["price"]) * mapped_row["tokens"]
#     mapped_row["unit_price"] = float(raw_row["price"])  # 元/次
#     return mapped_row


# ═══════════════════════════════════════════════════
# 8. 价格表 (可选)
# ═══════════════════════════════════════════════════

# 若账单没有明确区分 type（只有金额和 tokens），可用价格表反推 type。
# 当且仅当账单的 type 列缺失/不明确时才需要。
# 结构：{ 模型名: { "input_hit": 元/百万tokens, "input_miss": 元/百万tokens, "output": 元/百万tokens } }
# 可选 "history" 支持历史价格：{ "until": "2025-02-01", "input_hit": .., ... } 按日期匹配。
# 注意：Paratera / DeepSeek 的账单 type 已明确，不需要此项。
#
# PRICING = {
#     "Model-Name": {
#         "input_hit":  0.5,
#         "input_miss": 2.0,
#         "output":     8.0,
#     },
# }


# ═══════════════════════════════════════════════════
# 9. 原始账单展开 / 重命名 (可选)
# ═══════════════════════════════════════════════════

# 平台后台下载的文件不是规范名 (例如 zip 压缩包、含中文的导出名) 时,
# 可定义 prepare_input(ctx) 在读取前展开、选出正确的 CSV 并重命名。
# 返回规范化后的文件路径; 返回 None 表示不处理该文件 (继续尝试其他预设)。
#
# ctx 提供:
#   ctx.filename / ctx.path      原始文件名 / 路径
#   ctx.read_table()             按魔数读取本地 csv/xlsx → list[dict]
#   ctx.zip_entries()            zip 内条目名列表
#   ctx.read_zip_table(entry)    读取 zip 内 CSV 条目 → list[dict]
#   ctx.read_zip_bytes(entry)    读取 zip 内条目原始字节
#   ctx.prepare_file(src, name)  复制本地文件为 input/<name>, 返回新路径
#   ctx.prepare_bytes(data, name) 写入 input/<name>, 返回新路径
#
# 引擎 helpers:
#   from presets import bill_date_bounds, build_canonical_filename
#   bill_date_bounds(rows, ["日期列"]) → (最早, 最晚) 计费日
#   build_canonical_filename("前缀", ctx.filename, 日期范围) → "前缀_起_止.csv"
#
# 示例 (zip 内有两个 CSV, 取含 price/amount 的用量明细):
# from presets import bill_date_bounds, build_canonical_filename
#
# def prepare_input(ctx):
#     if not ctx.filename.lower().endswith(".zip"):
#         return None
#     entries = [e for e in ctx.zip_entries() if e.lower().endswith(".csv")]
#     for entry in entries:
#         rows = ctx.read_zip_table(entry)
#         if rows and {"price", "amount"} <= {str(k).lower() for k in rows[0]}:
#             name = build_canonical_filename(
#                 "yourplatform", ctx.filename,
#                 bill_date_bounds(rows, ["日期列"]),
#             )
#             return ctx.prepare_bytes(ctx.read_zip_bytes(entry), name)
#     return None
