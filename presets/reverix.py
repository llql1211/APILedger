"""Reverix 账单导入预设。

使用日志导出列:
    时间（北京时间） / Time (UTC+8), 状态 / Status, 模型 / Model,
    密钥名称 / Key name, 请求编号 / Request ID, 输入 tokens, 输出 tokens,
    消费 CNY, 消费 USD, 成功次数 / Success, 失败次数 / Errors

关键点:
  - 账单只有合计的「输入 tokens」列, 其中同时包含「缓存输入」与「输入」;
    没有单独的缓存列。已知整行费用和三种单价, 按费用倒推缓存 token 数,
    再把一行拆成 缓存输入 / 输入 / 输出 三条标准记录。
  - 单价 (元/百万 tokens):
      gpt-6.3-astra: 缓存输入 0.105, 输入 2.1, 输出 10.5
      deepseek-flash: 缓存输入 0.02, 输入 1, 输出 4
    展示名映射: gpt-6.3-astra → GPT-6.3-Astra,
    deepseek-flash → DeepSeek-V4.1-Flash-1214。
  - 未配置单价的模型无法拆分输入, 直接跳过 (不猜测换算口径)。
  - 金额以账单「消费 CNY」为准; 各类型金额按单价权重分配,
    合计与账单消费一致。
  - 平台默认 Reverix; 只计入密钥名称为「某人的dsh」的记录并映射为项目 dsh,
    其他密钥 (如「ji」) 跳过; 状态为错误 / Error 的行跳过。
  - 原始导出文件名形如 usage-logs.xlsx, prepare_input 按表头识别后
    重命名为 reverix_<起>_<止>.csv。
"""

from presets import bill_date_bounds, build_canonical_filename, normalize_bill_date

# 文件名关键词 (规范化后的文件名以 reverix 开头)
MATCH_FILENAME = ["reverix"]

# 表头关键词: 使用日志导出特有的列, 防止误认其他平台
MATCH_HEADERS = ["输入 tokens", "输出 tokens", "消费 CNY"]

# 标准字段 → 原始列。输入/输出 tokens 与类型在 parse_row 里拆分, 不直接映射。
COLUMN_MAPPING = {
    "bill_start": ["时间（北京时间）", "Time (UTC+8)"],
    "project":    ["密钥名称 / Key name", "密钥名称"],
    "model":      ["模型 / Model", "模型"],
    "cost":       ["消费 CNY"],
}

# 固定值填充 (账单无 platform 列)
DEFAULTS = {"platform": "Reverix"}

# 类型在 parse_row 内直接写成标准中文, 这里留空以兼容预设契约
TYPE_MAP = {}
SKIP_TYPES = set()
COMPUTED = {}

# 模型名映射: 平台原始名 → 统一展示名
MODEL_MAP = {
    "gpt-6.3-astra": "GPT-6.3-Astra",
    "deepseek-flash": "DeepSeek-V4.1-Flash-1214",
}

# 只导入指定密钥 (原始项目名) 的记录, 并映射为报告项目名; 其他项目跳过
PROJECT_MAP = {
    "某人的dsh": "dsh",
}

# 标准计费类型
CACHE_INPUT = "缓存输入"
INPUT = "输入"
OUTPUT = "输出"
TYPE_ORDER = (CACHE_INPUT, INPUT, OUTPUT)

# 模型单价 (元/百万 tokens)
MODEL_PRICES = {
    "gpt-6.3-astra": {
        CACHE_INPUT: 0.105,
        INPUT: 2.1,
        OUTPUT: 10.5,
    },
    "deepseek-flash": {
        CACHE_INPUT: 0.02,
        INPUT: 1.0,
        OUTPUT: 4.0,
    },
}

# 解析用原始列名
TIME_COLUMN = "时间（北京时间） / Time (UTC+8)"
STATUS_COLUMN = "状态 / Status"
INPUT_TOKENS_COLUMN = "输入 tokens"
OUTPUT_TOKENS_COLUMN = "输出 tokens"
COST_COLUMN = "消费 CNY"

_ERROR_KEYWORDS = ("错误", "失败", "error", "fail")
_UNIT = 1_000_000


def _to_float(value) -> float:
    """把账单数值字符串转 float, 兼容千分位逗号和空值。"""
    try:
        return float(str(value).strip().replace(",", ""))
    except (ValueError, TypeError):
        return 0.0


def _to_int(value) -> int:
    """把 token 数转非负整数。"""
    return max(0, int(round(_to_float(value))))


def _is_error(status) -> bool:
    """状态为错误 / Error 的行不导入。"""
    text = str(status or "").strip().lower()
    return any(keyword in text for keyword in _ERROR_KEYWORDS)


def _split_types(prices: dict, input_tokens: int, output_tokens: int, cost: float):
    """
    把合计输入 tokens 拆成缓存输入 / 输入, 并与输出一起分配费用。

    已知费用 cost = (cache*缓存价 + (input-cache)*输入价 + output*输出价) / 1M,
    可反解 cache 数; 再按各类型单价权重把账单费用分配到三类, 保证合计等于 cost。
    若费用低于全缓存价或高于全输入价 (如平台折扣 / 异常数据), token 数夹到
    [0, input_tokens], 费用按权重同比缩放, 不丢弃账单金额。
    """
    cache_price = prices[CACHE_INPUT]
    input_price = prices[INPUT]
    output_price = prices[OUTPUT]

    # 反解缓存输入 token 数 (单位: tokens)
    cache_raw = (
        input_tokens * input_price
        + output_tokens * output_price
        - cost * _UNIT
    ) / (input_price - cache_price)
    cache_tokens = int(round(min(max(cache_raw, 0.0), float(input_tokens))))
    uncached_input_tokens = input_tokens - cache_tokens

    tokens = {
        CACHE_INPUT: cache_tokens,
        INPUT: uncached_input_tokens,
        OUTPUT: output_tokens,
    }
    # 名义费用, 单位与 cost*1e6 一致 (百万分之一元)
    nominal = {typ: tokens[typ] * prices[typ] for typ in TYPE_ORDER}
    total_nominal = sum(nominal.values())
    if total_nominal > 0:
        scale = cost * _UNIT / total_nominal
        costs = {typ: nominal[typ] * scale / _UNIT for typ in TYPE_ORDER}
    else:
        costs = {typ: 0.0 for typ in TYPE_ORDER}

    return [
        (typ, tokens[typ], costs[typ])
        for typ in TYPE_ORDER
        if tokens[typ] > 0
    ]


def parse_row(raw_row: dict, mapped_row: dict):
    """
    把一条原始请求记录拆成标准记录列表 (最多 3 条):
      缓存输入 / 输入 / 输出, 其中输入列 = 缓存输入 + 输入。

    raw_row:     CSV 原始行 {原始列名: 值}
    mapped_row:  COLUMN_MAPPING 已提取的字段 (bill_start / project / model / cost)
    返回记录列表; 跳过该行时返回 None。
    """
    if _is_error(raw_row.get(STATUS_COLUMN)):
        return None

    raw_project = str(mapped_row.get("project", "")).strip()
    project = PROJECT_MAP.get(raw_project)
    if project is None:
        return None  # 只计入指定密钥 (某人的dsh → dsh), 其他项目 (如 ji) 跳过

    model = str(mapped_row.get("model") or "").strip()
    prices = MODEL_PRICES.get(model)
    if not prices:
        return None  # 未配置单价的模型无法拆分输入, 跳过

    input_tokens = _to_int(raw_row.get(INPUT_TOKENS_COLUMN))
    output_tokens = _to_int(raw_row.get(OUTPUT_TOKENS_COLUMN))
    if input_tokens <= 0 and output_tokens <= 0:
        return None

    cost = _to_float(mapped_row.get("cost", raw_row.get(COST_COLUMN)))
    mapped_row["cost"] = cost
    mapped_row["model"] = model
    mapped_row["project"] = project

    date = normalize_bill_date(mapped_row.get("bill_start"))
    if date:
        mapped_row["bill_start"] = date

    parts = _split_types(prices, input_tokens, output_tokens, cost)
    if not parts:
        return None

    records = []
    for typ, tokens, part_cost in parts:
        row = dict(mapped_row)
        row["type"] = typ
        row["tokens"] = tokens
        row["cost"] = part_cost
        records.append(row)
    return records


def _headers_match(headers) -> bool:
    """表头是否含 Reverix 使用日志导出的稳定列。"""
    normalized = [str(h).lower().replace(" ", "") for h in headers]
    return all(
        any(keyword.lower().replace(" ", "") in header for header in normalized)
        for keyword in MATCH_HEADERS
    )


def prepare_input(ctx):
    """
    识别平台原始导出文件并重命名为 reverix_<起>_<止>.csv。

    原始文件名通常是 usage-logs.xlsx (无日期), 命中表头后按数据里的
    最早 / 最晚计费日生成规范名。已是规范名或表头不符时返回 None。
    """
    if ctx.filename.lower().startswith("reverix"):
        return None  # 已是规范名, 不再处理
    if not ctx.filename.lower().endswith((".csv", ".xlsx")):
        return None

    rows = ctx.read_table()
    if not rows:
        return None
    if not _headers_match(list(rows[0].keys())):
        return None

    start, end = bill_date_bounds(rows, [TIME_COLUMN])
    filename = build_canonical_filename("reverix", ctx.filename, (start, end))
    if not filename:
        return None
    return ctx.prepare_file(ctx.path, filename)
