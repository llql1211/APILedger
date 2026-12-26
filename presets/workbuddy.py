"""Workbuddy 积分账单导入预设 (2026-12-21 起的新格式)。

导出列 (由 WorkbuddyExport 输出):
    时间, 模型, 缓存输入, 输入, 输出, 积分消耗, 等价账单
    (+ 可选各类型单价列: 缓存输入单价 / 输入单价 / 输出单价 / 缓存写入单价, 元/百万 tokens;
     只需覆盖账单中实际出现且 token > 0 的类型, 缺失类型的单价列不影响其他类型;
     兼容旧长列名 缓存输入token数 / 输入token数（不包括缓存输入） / 输出token数)

关键点:
  - 时间列为小时起点 YYYY-MM-DDTHH:00 (或日期); 主库 api_records 按日聚合
    (importer 截断到 YYYY-MM-DD, 小时价格已在上游算成等价账单);
    积分库保留原始时间粒度 (小时或日), 报告按日聚合。
  - 一行是 (时间, 模型) 的合计, 「等价账单」是该小时各类 token 按单价之和
    (峰谷与单价表统一由 WorkbuddyExport 负责, APILedger 不内置价格表,
    不用积分反推费用, 不再使用 1 积分 = 0.03 元)。
    费用拆分到各 token 类型:
      1. 有单价列: cost = tokens × 单价 / 1e6;
      2. 无单价列: 按参考比例 0.02 : 1 : 4 : 1 分摊等价账单 (仅兜底, 打印告警);
      合计校验: Σ类型 cost 与「等价账单」相差 ≥ 0.01 时告警。
  - 「积分消耗」不进入 api_records (APILedger 主库不加积分字段), 由 importer 交给
    独立积分库 data/workbuddy_credit.db (见 credit_db.py)。token 全 0 的网页独有行
    不产生 token 记录, 但积分照常写入积分库。
  - 模型名映射 (兼容映射, 上游已输出展示名):
      deepseek-v4.1-flash → DeepSeek-V4.1-Flash-1214
      hy4flash-free / hy4flash / hy4-flash-free → HY-4-Flash
      hy4.1-flash → Hy-4.1-Flash
      glm-5.3-flash → GLM-5.3-Flash
      kimi-k3.2-flash → Kimi-K3.2-Flash
  - 无 platform 列, 平台默认填 Workbuddy; 账单无项目列, 项目默认填 dsh。
  - 旧格式 (日期 / 模型名称 / 积分 表头) 不再支持, 需用新链路重新生成账单并重建。
  - 原始导出文件 workbuddy_bill_2026-12_20261220_223149.csv 按数据里的最早 / 最晚
    日期重命名为 workbuddy_<起>_<止>.csv。
"""

import re

from presets import bill_date_bounds, build_canonical_filename, normalize_bill_date

# 文件名关键词 (规范名为 workbuddy_<起>_<止>.csv)
MATCH_FILENAME = ["workbuddy"]

# 表头关键词: 新格式 Workbuddy 导出的 token 分列 + 积分消耗 + 四类单价列。
# (旧格式只有「积分」没有「积分消耗」/ 单价列, 不会再被识别)
MATCH_HEADERS = [
    "缓存输入", "输入", "输出", "积分消耗", "等价账单",
]

# 标准字段 → 原始列; token 列与积分/单价在 parse_row 中读取
COLUMN_MAPPING = {
    "bill_start": ["时间"],
    "model":      ["模型"],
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
    "hy4flash-free": "HY-4-Flash",
    "hy4flash": "HY-4-Flash",
    "hy4-flash-free": "HY-4-Flash",
    "hy4.1-flash": "Hy-4.1-Flash",
    "glm-5.3-flash": "GLM-5.3-Flash",
    "kimi-k3.2-flash": "Kimi-K3.2-Flash",
}

# 无单价列时的兜底参考比例 (缓存输入 : 输入 : 输出 : 缓存写入), 不是实际单价。
# 峰谷 / 定价统一由 WorkbuddyExport 负责, 兜底仅在账单缺单价列时使用并打印告警。
REFERENCE_PRICE_RATIOS = {
    "缓存输入": 0.02,
    "输入": 1.0,
    "输出": 4.0,
    "缓存写入": 1.0,
}

# 合计校验容差 (元): Σ(tokens×单价) 与「等价账单」相差达到该值即告警
EQUIV_TOLERANCE = 0.01

# 解析用原始列名
DATE_COLUMN = "时间"
CACHE_INPUT_COLUMNS = ("缓存输入", "缓存输入token数")
INPUT_COLUMNS = ("输入", "输入token数（不包括缓存输入）", "输入token数(不包括缓存输入)", "输入token数")
OUTPUT_COLUMNS = ("输出", "输出token数")
CACHE_WRITE_COLUMN = "缓存写入token数"
CREDITS_COLUMN = "积分消耗"
EQUIV_COLUMN = "等价账单"

# 单价列 (元/百万 tokens); 表头含「单价」且含对应类型关键词即命中。
# 类型按关键词从长到短匹配, 避免「缓存输入单价」被「输入单价」误配。
PRICE_COLUMN_KEYWORDS = {
    "缓存写入": "缓存写入",
    "缓存输入": "缓存输入",
    "输入": "输入",
    "输出": "输出",
}

# 标准类型 → 对应 token 列 (按输出顺序; 缓存写入在报告中归入缓存输入桶)
TOKEN_COLUMNS = (
    ("缓存输入", CACHE_INPUT_COLUMNS),
    ("输入", INPUT_COLUMNS),
    ("输出", OUTPUT_COLUMNS),
    ("缓存写入", (CACHE_WRITE_COLUMN,)),
)

# 规范名形如 workbuddy_2026-12-20_2026-12-20.csv; 原始导出名
# workbuddy_bill_2026-12_... 虽然也以 workbuddy 开头, 但不能据此跳过重命名。
CANONICAL_FILENAME_RE = re.compile(
    r"^workbuddy_\d{4}-\d{2}-\d{2}_\d{4}-\d{2}-\d{2}\.(?:csv|xlsx)$",
    re.IGNORECASE,
)

# 时间列归一化: 允许 YYYY-MM-DD / YYYY-MM-DDTHH:MM / YYYY-MM-DD HH:MM
_TIME_HOUR_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})[T ](\d{2}):(\d{2})")

# 本次解析的告警 (按 类型 + 日期 + 模型 去重; 避免逐小时刷屏)
_warned_keys: set = set()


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


def normalize_credit_time(value) -> str:
    """
    把时间列归一化: 小时级 YYYY-MM-DDTHH:00, 日级 YYYY-MM-DD; 非法返回 ""。
    """
    date = normalize_bill_date(value)
    if not date:
        return ""
    m = _TIME_HOUR_RE.match(str(value).strip())
    if m:
        return f"{m.group(1)}T{m.group(2)}:00"
    return date


def _find_price_columns(headers) -> dict:
    """从表头中找各类型的单价列 (长关键词优先, 避免「缓存输入单价」被「输入单价」抢走)。"""
    found = {}
    used = set()
    for typ in ("缓存写入", "缓存输入", "输入", "输出"):
        keyword = PRICE_COLUMN_KEYWORDS[typ]
        for header in headers:
            if header in used:
                continue
            h = str(header)
            if "单价" in h and keyword in h:
                found[typ] = header
                used.add(header)
                break
    return found


def _optional_price(value):
    """读取单价单元格: 空值 / 非数字返回 None, 合法的 0 仍返回 0.0。"""
    text = str(value).strip().replace(",", "") if value is not None else ""
    if not text:
        return None
    try:
        return float(text)
    except (ValueError, TypeError):
        return None


def _unit_prices(raw_row: dict, needed_types=None):
    """
    读取上游输出的各类型单价列 (元/百万 tokens)。

    needed_types 缺省为全部标准类型; 传入时只要求这些类型有单价
    (账单中不存在的类型 / token 为 0 的类型不需要单价列)。
    任一需要的类型缺少单价列或单元格为空时返回 None (走等价账单按参考比例兜底)。
    """
    headers = list(raw_row.keys())
    found = _find_price_columns(headers)
    types = PRICE_COLUMN_KEYWORDS.keys() if needed_types is None else needed_types
    prices = {}
    for typ in types:
        header = found.get(typ)
        if header is None:
            return None
        value = _optional_price(raw_row.get(header))
        if value is None:
            return None
        prices[typ] = value
    return prices


def parse_row(raw_row: dict, mapped_row: dict) -> list:
    """
    把一行 (时间, 模型) 的合计拆成 缓存输入 / 输入 / 输出 / 缓存写入 多条 token 记录。

    费用只来自「等价账单」列 (APILedger 不内置 WorkBuddy 单价表, 不用积分反推费用,
    不再使用 1 积分 = 0.03 元; 峰谷与单价由 WorkbuddyExport 负责):
      1. 账单带各类型单价列时: cost = tokens × 单价 / 1e6;
         若 Σcost 与「等价账单」相差 ≥ 0.01, 打印告警 (以单价列为准)。
      2. 没有单价列时: 按参考比例 0.02 : 1 : 4 : 1 算出参考费用, 再整体缩放到
         「等价账单」 (仅兜底, 打印告警)。
    「积分消耗」不变成 api_records 行 (由 importer 写入 workbuddy_credit.db)。
    token 全 0 的网页独有行返回 None (不产生 token 记录, 积分由 importer 另行写入)。

    raw_row:    CSV 原始行 {原始列名: 值}
    mapped_row: COLUMN_MAPPING 已提取的字段 (bill_start / model)
    返回记录列表; 合计行或无法识别日期的行返回 None。
    """
    date = normalize_bill_date(mapped_row.get("bill_start"))
    if not date:
        return None  # 合计（调用 N 次）等非明细行

    model = str(mapped_row.get("model") or "").strip()
    if not model:
        return None

    token_counts = []
    for typ, columns in TOKEN_COLUMNS:
        tokens = _to_int(_get_value(raw_row, columns))
        if tokens > 0:
            token_counts.append((typ, tokens))
    if not token_counts:
        return None

    equiv_fee = _to_float(_get_value(raw_row, (EQUIV_COLUMN,)))
    prices = _unit_prices(raw_row, [typ for typ, _ in token_counts])
    if prices is not None:
        costs = {typ: tokens * prices[typ] / 1e6 for typ, tokens in token_counts}
        total = sum(costs.values())
        if abs(total - equiv_fee) >= EQUIV_TOLERANCE:
            key = ("equiv", date, model)
            if key not in _warned_keys:
                _warned_keys.add(key)
                print(
                    f"     [警告] Workbuddy {date} {model}: Σ(tokens×单价) = {total:.4f} "
                    f"与等价账单 {equiv_fee:.4f} 相差 ≥ {EQUIV_TOLERANCE}",
                    flush=True,
                )
    else:
        key = ("fallback", date, model)
        if key not in _warned_keys:
            _warned_keys.add(key)
            print(
                f"     [警告] Workbuddy {date} {model}: 缺少单价列, 按参考比例 "
                f"0.02:1:4:1 分摊等价账单 (峰谷时可能失真)",
                flush=True,
            )
        reference_total = sum(
            tokens * REFERENCE_PRICE_RATIOS[typ] for typ, tokens in token_counts
        )
        scale = equiv_fee / reference_total if reference_total > 0 else 0.0
        costs = {
            typ: tokens * REFERENCE_PRICE_RATIOS[typ] * scale
            for typ, tokens in token_counts
        }

    mapped_row["bill_start"] = date
    mapped_row["model"] = model

    records = []
    for typ, tokens in token_counts:
        row = dict(mapped_row)
        row["type"] = typ
        row["tokens"] = tokens
        row["cost"] = costs[typ]
        records.append(row)
    return records


def _headers_match(headers) -> bool:
    """表头是否含新格式 Workbuddy 账单的稳定列。"""
    normalized = [str(h).lower().replace(" ", "") for h in headers]
    return all(
        any(keyword.lower().replace(" ", "") in header for header in normalized)
        for keyword in MATCH_HEADERS
    )


def prepare_input(ctx):
    """
    识别 Workbuddy 原始导出文件并重命名为 workbuddy_<起>_<止>.csv。

    原始文件名形如 workbuddy_bill_2026-12_20261220_223149.csv, 没有
    yyyy-mm-dd 区段; 命中表头后按账单数据里的最早 / 最晚日期生成规范名。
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


# ═══════════════════════════════════════════════════
# 积分行 (供 importer 写入 workbuddy_credit.db)
# ═══════════════════════════════════════════════════

def detect_credit_column(headers):
    """在新格式表头中找「积分消耗」列名 (支持全/半角括号等变体); 没有返回 None。"""
    for header in headers:
        if CREDITS_COLUMN in str(header).replace(" ", ""):
            return header
    return None


def build_credit_record(raw_row: dict, mapped_row: dict):
    """
    从一行账单构造积分记录 {time, platform, project, model, credits, source_file}。

    time 保留小时粒度 (YYYY-MM-DDTHH:00; 若时间列只有日期则为 YYYY-MM-DD);
    token 全 0 的网页独有行也返回积分记录 (只要积分非零)。
    合计行 / 无法识别日期 / 空模型 / 非零积分缺失时返回 None。
    """
    time = normalize_credit_time(mapped_row.get("bill_start"))
    if not time:
        return None
    model_raw = str(mapped_row.get("model") or "").strip()
    if not model_raw:
        return None
    credits = _to_float(_get_value(raw_row, (CREDITS_COLUMN,)))
    if abs(credits) < 1e-12:
        return None
    return {
        "time": time,
        "platform": mapped_row.get("platform", ""),
        "project": mapped_row.get("project", ""),
        "model": MODEL_MAP.get(model_raw, model_raw),
        "credits": credits,
        "source_file": mapped_row.get("source_file", ""),
    }
