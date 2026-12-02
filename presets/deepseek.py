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
    (如 tool-fetch / tool-search / tools-ocr; 旧账单前缀可能是 server-tool-)
  - 按次计费行: type=function_call, price 是每次请求单价, amount 是调用次数
    (并非 tokens), 按次计费导入 (unit=call), 类型显示为 网页搜索 / 网页抓取 / OCR识别
    (官方价: 搜索/抓取 5 元 / 1000 次 = 0.005 元/次, OCR 1.5 元 / 1000 次 = 0.0015 元/次;
     统一以账单 price 为准, 新增按次计费项只需在 TOOL_TYPE_KEYWORDS 加关键词)
  - price 是每 token 单价 (如 0.00000002)，非金额
  - amount 是 token 数 (工具调用行是调用次数)
  - type 是英文 (input_cache_hit_tokens 等)，需翻译
  - 无 cost 列，需计算: cost = price * amount
  - 无 platform 列，默认填 DeepSeek
  - 滚动别名 deepseek-flash 不同时段指向不同快照, 按账单日期映射 (见 MODEL_MAP_BY_DATE)
"""

import os
import re

from presets import bill_date_bounds, build_canonical_filename

# 文件名关键词
MATCH_FILENAME = ["deepseek"]

# 平台后台下载的原始文件是 zip; 内含 cost-*.csv 与 amount-*.csv 两个文件,
# 只有 amount-*.csv 含 price/amount 用量明细 (cost-*.csv 只有汇总金额)。
ZIP_SUFFIX = ".zip"
AMOUNT_ENTRY_KEYWORD = "amount"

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

# type 翻译: token 计费项 → 标准中文
# (网页搜索/抓取由 parse_row 按工具名直接写入类型, 不走这张表)
TYPE_MAP = {
    "input_cache_hit_tokens":  "缓存输入",
    "input_cache_miss_tokens": "输入",
    "output_tokens":           "输出",
}

# 跳过的非 token 计费行 (不导入, 见 parse_row):
#   request_count  调用量, 无单价
# function_call (网页搜索/抓取/OCR) 不再跳过: 按次计费导入, 类型见 TOOL_TYPE_KEYWORDS
SKIP_TYPES = {"request_count"}

# 按次计费行 (type=function_call) 的计费项名关键词 → 标准类型。
# 官方账单 name 形如 tool-search / tool-fetch / tools-ocr (旧版可能带 server- 前缀),
# 按关键词归并; 未识别的调用行仍跳过 (amount 可能是次数, 但口径未知)。
# 新增按次计费项只需在这里加一行, 无需改引擎 / 数据库 / 报告代码。
TOOL_TYPE_KEYWORDS = (
    ("search", "网页搜索"),
    ("fetch", "网页抓取"),
    ("ocr", "OCR识别"),
)
FUNCTION_CALL = "function_call"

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
    "DeepSeek-V4.1-Flash-1017": {
        "history": [
            {"until": "2099-12-31", "input_hit": 0.04, "input_miss": 2.00, "output": 8.00},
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


def _normalize_bill_date(mapped_row: dict) -> None:
    """账单日期统一成 ISO 日期 (yyyy-mm-dd): 新版取日期部分, 旧版 yyyymmdd 补横杠。"""
    d = str(mapped_row.get("bill_start", "")).strip()
    m = DATE_COMPACT_RE.match(d)
    if m:
        mapped_row["bill_start"] = f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
        return
    m = DATE_ISO_RE.match(d)
    if m:
        mapped_row["bill_start"] = m.group(1)


def _tool_type(raw_row: dict, mapped_row: dict) -> str | None:
    """识别按次计费行 (搜索/抓取/OCR): 按 name (新版) 或 type 的关键词判定。"""
    hint = (
        str(raw_row.get("name", "")) + " " + str(mapped_row.get("type", ""))
    ).lower()
    for keyword, label in TOOL_TYPE_KEYWORDS:
        if keyword in hint:
            return label
    return None


def _parse_tool_row(raw_row: dict, mapped_row: dict) -> dict | None:
    """
    按次计费的工具调用行 (网页搜索 / 网页抓取 / OCR识别):
      - amount 是调用次数, price 是每次单价 → cost = price * amount
      - unit=call, unit_price 保持元/次 (不换算成 1M tokens)
      - 模型名取账单 name (如 server-tool-search), 便于在明细里定位来源
    未识别的工具调用返回 None (跳过)。
    """
    label = _tool_type(raw_row, mapped_row)
    if not label:
        return None
    price = float(mapped_row.get("unit_price", 0.0) or 0.0)
    count = int(mapped_row.get("tokens", 0) or 0)

    mapped_row["type"] = label
    mapped_row["unit"] = "call"
    mapped_row["model"] = str(raw_row.get("name", "") or label).strip()
    mapped_row["tokens"] = count
    mapped_row["cost"] = price * count
    mapped_row["unit_price"] = price
    _normalize_bill_date(mapped_row)
    return mapped_row


def parse_row(raw_row: dict, mapped_row: dict) -> dict | None:
    """
    1. 跳过非 token 计费行 (SKIP_TYPES): request_count
    2. 搜索/抓取/OCR (function_call) 按次计费导入 (unit=call)
    3. 账单日期统一成 ISO 日期 (yyyy-mm-dd):
       新版 start_time_iso 取日期部分 (2026-06-22T00:00:00+08:00 → 2026-06-22)
       旧版 utc_date 由 yyyymmdd 拆分 (20260621 → 2026-06-21)
    4. 滚动别名按日期映射 (deepseek-flash → V4-Flash / V4.1-Flash / V4.1-Flash-1017)

    raw_row:     CSV 原始行 {原始列名: 值}
    mapped_row:  COLUMN_MAPPING 已提取的字段
    返回合并后的 row, 或 None 跳过该行。
    """
    # 按次计费项 (搜索/抓取/OCR): amount 是调用次数, 按次计费 (unit=call)
    raw_type = str(mapped_row.get("type", ""))
    if raw_type == FUNCTION_CALL or raw_type in ("web_search", "web_fetch"):
        return _parse_tool_row(raw_row, mapped_row)

    # 跳过非 token 计费记录 (调用量, amount 不是 tokens)
    if mapped_row.get("type") in SKIP_TYPES:
        return None

    # 日期格式转换
    _normalize_bill_date(mapped_row)

    # 滚动别名按日期映射 (需先归一化日期)
    mapped_row["model"] = _model_for_date(
        mapped_row.get("model", ""), mapped_row.get("bill_start", "")
    )
    return mapped_row


def _norm(text: str) -> str:
    return str(text).lower().replace(" ", "")


def _headers_match(headers) -> bool:
    """表头是否含 DeepSeek 账单的稳定列 (user_id / price / amount)。"""
    normalized = [_norm(h) for h in headers]
    return all(
        any(_norm(keyword) in header for header in normalized)
        for keyword in MATCH_HEADERS
    )


def _pick_amount_entry(ctx, entries: list[str]):
    """
    从 zip 中选出用量明细 CSV。

    优先文件名含 amount 的条目; 再用表头 (user_id / price / amount) 校验,
    避免平台改命名后选到 cost-*.csv (只有汇总金额, 没有 tokens 明细)。
    """
    preferred = [e for e in entries if AMOUNT_ENTRY_KEYWORD in os.path.basename(e).lower()]
    ordered = preferred + [e for e in entries if e not in preferred]
    for entry in ordered:
        try:
            rows = ctx.read_zip_table(entry)
        except Exception:
            continue
        if rows and _headers_match(rows[0].keys()):
            return entry, rows
    return None, None


def prepare_input(ctx) -> str | None:
    """
    展开平台下载的 ZIP 账单。

    zip 内同时有 cost-*.csv 与 amount-*.csv, 取 amount-*.csv (含 price/amount
    用量明细), 重命名为 deepseek_<起>_<止>.csv 再走正常导入流程。
    未命中 (不是 zip / 没有可用 CSV) 返回 None。
    """
    if not ctx.filename.lower().endswith(ZIP_SUFFIX):
        return None

    entries = [e for e in ctx.zip_entries() if e.lower().endswith(".csv")]
    if not entries:
        return None
    entry, rows = _pick_amount_entry(ctx, entries)
    if not entry:
        return None

    source_name = f"{ctx.filename} {os.path.basename(entry)}"
    filename = build_canonical_filename(
        "deepseek",
        source_name,
        bill_date_bounds(rows, ["start_time_iso", "utc_date"]),
    )
    if not filename:
        return None
    return ctx.prepare_bytes(ctx.read_zip_bytes(entry), filename)
