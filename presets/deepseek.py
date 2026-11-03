"""DeepSeek 官方账单导入预设。

新版账单列 (2026-09 起):
    user_id, start_time_iso, end_time_iso, model, name, api_key_name,
    api_key, type, price, amount
旧版账单列 (2026-08 及以前):
    user_id, utc_date, model, api_key_name, api_key, type, price, amount

关键点:
  - 账单日期: 新版取 start_time_iso 的日期部分 (ISO 8601, 带 +08:00)，
    按账单所在时区的自然日聚合; 旧版 utc_date 是 yyyymmdd (如 20260621)，需转 ISO
  - name 是新版的计费项名: token 行与 model 同值, 工具调用行是工具名
    (如 server-tool-search), 当前只用于跳过非 token 行
  - price 是每 token 单价 (如 0.00000002)，非金额
  - amount 是 token 数 (工具调用行是调用次数)
  - type 是英文 (input_cache_hit_tokens 等)，需翻译
  - 无 cost 列，需计算: cost = price * amount
  - 无 platform 列，默认填 DeepSeek
  - 滚动别名 deepseek-flash 不同时段指向不同快照, 按账单日期映射 (见 MODEL_MAP_BY_DATE)
"""

import re

# 文件名关键词
MATCH_FILENAME = ["deepseek"]

# 表头关键词: 取新旧账单都有的稳定列, 避免改版后匹配不上
# (旧版 utc_date / 新版 start_time_iso 都不写进这里)
MATCH_HEADERS = ["user_id", "price", "amount"]

# 列名 → 标准字段关键词映射
COLUMN_MAPPING = {
    # 新版 start_time_iso 优先 (关键词更长), 旧版 utc_date 兜底
    "bill_start": ["start_time_iso", "utc_date"],
    "model":      ["model"],
    "project":    ["api_key_name"],
    "type":       ["type"],
    "tokens":     ["amount"],
    "unit_price": ["price"],
}

# 固定值填充
DEFAULTS = {"platform": "DeepSeek"}

# type 翻译: 原始值 → 标准中文
# 标准 type 仅三种: 输入 / 输出 / 缓存输入
TYPE_MAP = {
    "input_cache_hit_tokens":  "缓存输入",
    "input_cache_miss_tokens": "输入",
    "output_tokens":           "输出",
}

# 跳过的非 token 计费行 (不导入, 见 parse_row):
#   request_count  调用量, 无单价
#   function_call  工具调用 (search/fetch 等), amount 是调用次数不是 tokens
# 以后要统计工具调用费用, 需在数据模型里加"次数/按次单价"维度再放开这里
SKIP_TYPES = {"request_count", "function_call"}

# 计算字段 (按声明顺序执行)
COMPUTED = {
    # price 是每 token 单价，先算总金额
    "cost": "unit_price * tokens",
    # 再把 unit_price 换算成 元/百万tokens
    "unit_price": "unit_price * 1000000",
}

# 模型名映射: 平台原始名 → 统一名称 (不随日期变化的别名)
MODEL_MAP = {
    "deepseek-chat":     "DeepSeek-V3",
    "deepseek-reasoner": "DeepSeek-R1",
    "deepseek-v4-flash": "DeepSeek-V4-Flash",
    "deepseek-v4-pro":   "DeepSeek-V4-Pro",
}

# 滚动别名的按日期映射: 同一个 model 名在不同时段指向不同快照。
# deepseek-flash 是官方不带宽度的别名, 与 Paratera 的带版本名对齐:
#   2026-09-11 及以前 → V4-Flash (V4.1-Flash 于 2026-09-12 上线)
#   2026-09-12 ~ 2026-10-16 → V4.1-Flash
#   2026-10-17 起 → V4.1-Flash-1017
# history 的 until 含当日, 与 PRICING 的时段语义一致。
MODEL_MAP_BY_DATE = {
    "deepseek-flash": [
        {"until": "2026-09-11", "name": "DeepSeek-V4-Flash"},
        {"until": "2026-10-16", "name": "DeepSeek-V4.1-Flash"},
        {"until": "2099-12-31", "name": "DeepSeek-V4.1-Flash-1017"},
    ],
}

# 官方单价表 (元/百万tokens), 可选。供报告展示层"单价吸附":
# 账单按请求取整导致计算单价微偏 (如 2.01), 与该账单日期生效的官方价
# 相对误差 ≤2% 时, 报告按官方价显示。同一模型不同时段价格不同, 用 history
# 表达 (until 为该时段截止日, 含当日)。各模型价格不同, 逐模型填写。
#
# PRICING = {
#     "DeepSeek-V3": {"input_hit": 0.5, "input_miss": 2.0, "output": 8.0},
#     "DeepSeek-R1": {
#         "history": [
#             {"until": "2026-08-31", "input_hit": 0.5, "input_miss": 2.0, "output": 8.0},
#             {"until": "2099-12-31", "input_hit": 0.8, "input_miss": 3.0, "output": 10.0},
#         ],
#     },
# }

PRICING = {
    "DeepSeek-V4-Flash": {
        "history": [
            {"until": "2026-06-30", "input_hit": 0.02, "input_miss": 1.00, "output": 2.00},
            {"until": "2099-12-31", "input_hit": 0.02, "input_miss": 1.00, "output": 2.00},
        ],
    },
}


# 账单日期格式:
#   新版 start_time_iso: ISO 8601 带时区 (2026-06-22T00:00:00+08:00) → 取日期部分
#   旧版 utc_date: yyyymmdd (20260621) → 拆分补横杠
# 只取日期、不做时区换算: 账单时间戳按自身时区 (+08:00) 的日期归日。
DATE_COMPACT_RE = re.compile(r'^(\d{4})(\d{2})(\d{2})$')
DATE_ISO_RE = re.compile(r'^(\d{4}-\d{2}-\d{2})')


def _model_for_date(model: str, bill_date: str) -> str:
    """按账单日期解析滚动别名 (MODEL_MAP_BY_DATE), 无规则或无日期时原样返回。"""
    rules = MODEL_MAP_BY_DATE.get(model)
    if not rules or not bill_date:
        return model
    for rule in rules:
        if bill_date <= rule["until"]:
            return rule["name"]
    return model


def parse_row(raw_row: dict, mapped_row: dict) -> dict | None:
    """
    1. 跳过非 token 计费行 (SKIP_TYPES): request_count / function_call
    2. 账单日期统一成 ISO 日期 (yyyy-mm-dd):
       新版 start_time_iso 取日期部分 (2026-06-22T00:00:00+08:00 → 2026-06-22)
       旧版 utc_date 由 yyyymmdd 拆分 (20260621 → 2026-06-21)
    3. 滚动别名按日期映射 (deepseek-flash → V4-Flash / V4.1-Flash / V4.1-Flash-1017)

    raw_row:     CSV 原始行 {原始列名: 值}
    mapped_row:  COLUMN_MAPPING 已提取的字段
    返回合并后的 row, 或 None 跳过该行。
    """
    # 跳过非 token 计费记录 (调用量 / 工具调用, amount 不是 tokens)
    if mapped_row.get("type") in SKIP_TYPES:
        return None

    # 日期格式转换
    d = str(mapped_row.get("bill_start", "")).strip()
    m = DATE_COMPACT_RE.match(d)
    if m:
        mapped_row["bill_start"] = f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    else:
        m = DATE_ISO_RE.match(d)
        if m:
            mapped_row["bill_start"] = m.group(1)

    # 滚动别名按日期映射 (需先归一化日期)
    mapped_row["model"] = _model_for_date(
        mapped_row.get("model", ""), mapped_row.get("bill_start", "")
    )
    return mapped_row
