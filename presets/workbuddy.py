"""Workbuddy 积分账单导入预设。

导出列:
    日期, 模型名称, 缓存输入token数, 输入token数（不包括缓存输入）,
    输出token数, 调用次数, 缓存写入token数, 积分, 总token数

关键点:
  - 原始导出文件形如 workbuddy_bill_2026-12_20261220_223149.csv:
    文件名里的 2026-12 是月份、20261220_223149 是导出时间, 都不含完整
    yyyy-mm-dd 日期区段; prepare_input 按表头识别后, 用账单数据里的
    最早 / 最晚计费日重命名为 workbuddy_<起>_<止>.csv。
  - 账单按天 + 模型汇总, 每行有四个 token 列:
      缓存输入token数 / 输入token数（不包括缓存输入）/ 输出token数 / 缓存写入token数
    另有一行 "合计（调用 N 次）" 汇总行, 日期解析失败, 在 parse_row 中跳过。
  - 积分是整行合计的积分, 不含分项单价; 目前按 1 积分 = 0.03 元折算整行费用。
    各类型 token 先按参考单价比例 0.02 : 1 : 4 (缓存输入 : 输入 : 输出) 算出
    参考费用, 再整体缩放到整行费用, 使各类型单价保持 0.02 : 1 : 4 的比例,
    拆分后的费用合计仍等于整行费用。缓存写入账单未给出参考价, 暂按输入价计。
  - 调用次数只是调用量, 不是计费类型, 不单独导入。
  - 无 platform 列, 平台默认填 Workbuddy; 账单无项目列, 项目默认填 dsh。
  - 模型名 deepseek-v4.1-flash 映射为既有的展示名 DeepSeek-V4.1-Flash-1214。
"""

import re

from presets import bill_date_bounds, build_canonical_filename, normalize_bill_date

# 文件名关键词 (规范名为 workbuddy_<起>_<止>.csv)
MATCH_FILENAME = ["workbuddy"]

# 表头关键词: Workbuddy 导出的 token 分列 + 积分列, 防止误认其他平台
MATCH_HEADERS = ["缓存输入token数", "输入token数", "输出token数", "积分"]

# 标准字段 → 原始列; token 列在 parse_row 中按类型拆成多条记录
COLUMN_MAPPING = {
    "bill_start": ["日期"],
    "model":      ["模型名称"],
    "_price":     ["积分"],  # 整行积分, 仅供内部换算费用, 不落库
}

# 固定值填充 (账单无 platform / project 列)
DEFAULTS = {"platform": "Workbuddy", "project": "dsh"}

# 类型在 parse_row 中直接写成标准中文, 这里留空以兼容预设契约
TYPE_MAP = {}
SKIP_TYPES = set()
COMPUTED = {}

# 模型名映射: 平台原始名 → 统一展示名
MODEL_MAP = {
    "deepseek-v4.1-flash": "DeepSeek-V4.1-Flash-1214",
}

# 积分 → 人民币换算比例
CREDITS_TO_CNY = 0.03

# 各类型 token 的参考单价比例 (缓存输入 : 输入 : 输出 = 0.02 : 1 : 4)。
# 仅用于按比例分摊整行积分费用, 不是实际单价; 缓存写入暂按输入价计。
REFERENCE_PRICE_RATIOS = {
    "缓存输入": 0.02,
    "输入": 1.0,
    "输出": 4.0,
    "缓存写入": 1.0,
}

# 解析用原始列名
DATE_COLUMN = "日期"
CACHE_INPUT_COLUMN = "缓存输入token数"
INPUT_COLUMNS = ("输入token数（不包括缓存输入）", "输入token数(不包括缓存输入)")
OUTPUT_COLUMN = "输出token数"
CACHE_WRITE_COLUMN = "缓存写入token数"

# 标准类型 → 对应 token 列 (按输出顺序; 缓存写入在报告中归入缓存输入桶)
TOKEN_COLUMNS = (
    ("缓存输入", (CACHE_INPUT_COLUMN,)),
    ("输入", INPUT_COLUMNS),
    ("输出", (OUTPUT_COLUMN,)),
    ("缓存写入", (CACHE_WRITE_COLUMN,)),
)

# 规范名形如 workbuddy_2026-12-20_2026-12-20.csv; 原始导出名
# workbuddy_bill_2026-12_... 虽然也以 workbuddy 开头, 但不能据此跳过重命名。
CANONICAL_FILENAME_RE = re.compile(
    r"^workbuddy_\d{4}-\d{2}-\d{2}_\d{4}-\d{2}-\d{2}\.(?:csv|xlsx)$",
    re.IGNORECASE,
)


def _to_float(value) -> float:
    """把账单数值字符串转 float, 兼容千分位逗号和空值。"""
    try:
        return float(str(value).strip().replace(",", ""))
    except (ValueError, TypeError):
        return 0.0


def _to_int(value) -> int:
    """把 token 数转非负整数。"""
    return max(0, int(round(_to_float(value))))


def _get_value(raw_row: dict, columns):
    """按候选列名取第一个存在的单元格值 (兼容全角 / 半角括号表头)。"""
    for column in columns:
        if column in raw_row:
            return raw_row.get(column)
    return 0


def parse_row(raw_row: dict, mapped_row: dict):
    """
    跳过合计行, 把一行拆成 缓存输入 / 输入 / 输出 / 缓存写入 多条记录。

    整行费用 = 积分 × CREDITS_TO_CNY。各类型先按 token 数 × REFERENCE_PRICE_RATIOS
    算参考费用, 再整体缩放到整行费用: 各类型单价保持 0.02 : 1 : 4 的比例,
    拆分后费用合计等于整行费用; token 为 0 的类型不产生记录。

    raw_row:     CSV 原始行 {原始列名: 值}
    mapped_row:  COLUMN_MAPPING 已提取的字段 (bill_start / model / _price)
    返回记录列表; 合计行或无法识别日期的行返回 None。
    """
    date = normalize_bill_date(mapped_row.get("bill_start"))
    if not date:
        return None  # 合计（调用 N 次）等非明细行

    model = str(mapped_row.get("model") or "").strip()
    if not model:
        return None

    token_counts = []
    reference_total = 0.0
    for typ, columns in TOKEN_COLUMNS:
        tokens = _to_int(_get_value(raw_row, columns))
        if tokens <= 0:
            continue
        reference = tokens * REFERENCE_PRICE_RATIOS[typ]
        token_counts.append((typ, tokens, reference))
        reference_total += reference
    total_tokens = sum(tokens for _, tokens, _ in token_counts)
    if total_tokens <= 0:
        return None

    total_cost = _to_float(mapped_row.get("_price")) * CREDITS_TO_CNY
    scale = total_cost / reference_total if reference_total > 0 else 0.0
    mapped_row["bill_start"] = date
    mapped_row["model"] = model

    records = []
    for typ, tokens, reference in token_counts:
        row = dict(mapped_row)
        row["type"] = typ
        row["tokens"] = tokens
        row["cost"] = reference * scale
        records.append(row)
    return records


def _headers_match(headers) -> bool:
    """表头是否含 Workbuddy 导出账单的稳定列。"""
    normalized = [
        str(h).lower().replace(" ", "")
        for h in headers
    ]
    return all(
        any(keyword.lower().replace(" ", "") in header for header in normalized)
        for keyword in MATCH_HEADERS
    )


def prepare_input(ctx):
    """
    识别 Workbuddy 原始导出文件并重命名为 workbuddy_<起>_<止>.csv。

    原始文件名形如 workbuddy_bill_2026-12_20261220_223149.csv, 没有
    yyyy-mm-dd 区段; 命中表头后按账单数据里的最早 / 最晚计费日生成规范名。
    已是规范名或表头不符时返回 None。
    """
    if CANONICAL_FILENAME_RE.match(ctx.filename):
        return None  # 已是规范名, 不再处理
    if not ctx.filename.lower().endswith((".csv", ".xlsx")):
        return None

    rows = ctx.read_table()
    if not rows:
        return None
    if not _headers_match(list(rows[0].keys())):
        return None

    start, end = bill_date_bounds(rows, [DATE_COLUMN])
    filename = build_canonical_filename("workbuddy", ctx.filename, (start, end))
    if not filename:
        return None
    return ctx.prepare_file(ctx.path, filename)
