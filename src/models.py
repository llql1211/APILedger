"""
APILedger - 数据模型

标准字段列表定义。
列名映射已迁移到平台预设 (presets/*.py)，不再在这里维护全局关键词表。
"""

# ── 计量单位 ──────────────────────────────────────
# tokens: 按 token 计量 (unit_price = 元/百万tokens)
# call:   按次计量 (unit_price = 元/次, tokens 列存调用次数; 如 DeepSeek 网页搜索/抓取)
UNIT_TOKEN = "token"
UNIT_CALL = "call"


def normalize_unit(value) -> str:
    """把任意输入归一化为 UNIT_TOKEN / UNIT_CALL, 未知值按 token 处理。"""
    return UNIT_CALL if str(value or "").strip().lower() == UNIT_CALL else UNIT_TOKEN


# ── 标准字段列表 ──────────────────────────────────
STANDARD_FIELDS = [
    "bill_start",
    "platform",
    "project",
    "model",
    "type",
    "tokens",
    "cost",
    "unit_price",
    "unit",
]
