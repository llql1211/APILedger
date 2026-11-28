"""硅基流动 (SiliconFlow) 账单导入预设。

真实账单列 (费用账单明细导出):
    计费周期, 费用流水ID, 费用发生时间, 计费项, 计费项原始用量,
    资源包抵扣用量, 资源包抵扣后余量, 用量单位, 计费项单价,
    计费金额, 折扣优惠金额, 代金券抵扣金额, 账单金额

关键点:
  - 计费项把模型与类型合并在一个单元格, 形如
        free-text-model.online.input-tokens
        deepseek-ai/DeepSeek-V4-Flash.output-tokens
    按最后一个 "." 拆成 模型名 + 计费类型 (见 BILLING_ITEM_RE / _classify_kind)
  - 注意: 免费模型统一记在 "free-text-model.online" 这个计费项下, 账单不含实际
    模型 ID; 本预设按 MODEL_MAP 把它映射成账户实际使用的模型展示名。
  - 用量单位是 "K tokens" (千 tokens), 计费项原始用量 0.146 → 146 tokens
  - 计费项单价单位随用量单位走, "K tokens" 时是 元/K tokens,
    需换算成标准字段的 元/百万tokens (×1000)
  - 金额取 "账单金额" (扣除折扣/代金券后的实付), 资源包抵扣的行金额为 0 但用量仍导入
  - 无 platform / project 列, 平台默认填 SiliconFlow, 项目留空
  - 平台原始导出文件名形如
        bills_<id>_bet_<id>_20261101000000_20261130235959.csv
    文件名里的 yyyymmddHHMMSS 时间戳只取日期部分 (20261101 → 2026-11-01),
    prepare_input 据此生成规范名 siliconflow_<起>_<止>.csv
"""

import os
import re

from presets import bill_date_bounds, normalize_bill_date

# 文件名关键词 (规范化后的文件名以 siliconflow 开头)
MATCH_FILENAME = ["siliconflow"]

# 表头关键词: 取硅基流动账单特有的稳定列, 防止误认其他平台
MATCH_HEADERS = ["计费项", "计费项原始用量", "账单金额"]

# 标准字段 → 原始列。用量/单价/类型/模型都在 parse_row 里从计费项解析, 这里只映射可直接取用的列。
COLUMN_MAPPING = {
    "bill_start": ["费用发生时间"],
    "cost":       ["账单金额"],
}

# 固定值填充 (账单无 platform 列)
DEFAULTS = {"platform": "SiliconFlow"}

# 类型翻译在 parse_row 内按计费项后缀关键词完成, 这里留空以兼容预设契约
TYPE_MAP = {}
SKIP_TYPES = set()

# 用量/单价换算在 parse_row 里按 "用量单位" 列完成, 不走 COMPUTED
COMPUTED = {}

# 计费项里的 "free-text-model.online" 是硅基流动所有免费文本模型共用的计费标识,
# 账单本身不携带实际模型 ID (如 tencent/Hunyuan-MT-7B)。本账户该计费项全部来自
# Hunyuan-MT-7B, 故映射成统一展示名。若以后混用其他免费模型, 此单一映射不再准确,
# 需要按调用日志另行拆分 (见文件顶部说明)。
MODEL_MAP = {
    "free-text-model.online": "Hy-MT-7B",
}

# 不提供官方价格表: 本平台价格随模型/分时活动变化, 且免费模型单价为 0,
# 避免用猜测的价格表污染 type 反推。type 已由计费项直接给出。
PRICING = {}

# ── 解析用常量 ──────────────────────────────────────
ITEM_COLUMN = "计费项"
USAGE_COLUMN = "计费项原始用量"
PRICE_COLUMN = "计费项单价"
UNIT_COLUMN = "用量单位"
BILL_START_COLUMN = "费用发生时间"

# 计费项: <模型标识>.<计费类型>, 模型标识本身可含 "." 和 "/" (贪婪取到最后一个点)
BILLING_ITEM_RE = re.compile(r"^(?P<model>.+)\.(?P<kind>[a-z0-9_+-]*tokens)$", re.IGNORECASE)

# 用量单位 → 1 单位等于多少 token。默认按 K tokens (硅基流动明细的标准单位) 处理。
UNIT_SCALE = {
    "token":       1,
    "tokens":      1,
    "k token":     1_000,
    "k tokens":    1_000,
    "千tokens":     1_000,
    "m token":     1_000_000,
    "m tokens":    1_000_000,
    "百万tokens":   1_000_000,
}
DEFAULT_SCALE = 1_000

# 文件名里的 yyyymmddHHMMSS 时间戳 (前后不接数字, 避免误切流水号)
FILENAME_TIMESTAMP_RE = re.compile(r"(?<!\d)(\d{14})(?!\d)")


def _to_float(value) -> float:
    """把账单数值字符串转 float, 兼容千分位逗号和空值。"""
    try:
        return float(str(value).strip().replace(",", ""))
    except (ValueError, TypeError):
        return 0.0


def _usage_scale(value) -> int:
    """按 "用量单位" 列返回单位对应的 token 倍数。"""
    unit = re.sub(r"\s+", " ", str(value or "").strip().lower())
    return UNIT_SCALE.get(unit, DEFAULT_SCALE)


def _classify_kind(kind: str):
    """计费项后缀 → 标准 type。无法识别的 token 计费项跳过, 不猜测口径。"""
    k = kind.lower()
    if "cache" in k:
        # 缓存命中/缓存输入 → 缓存输入; 缓存输出按输出计
        return "输出" if "output" in k else "缓存输入"
    if "reasoning" in k or "think" in k:
        # 思维链按输出 token 计费
        return "输出"
    if "input" in k:
        return "输入"
    if "output" in k:
        return "输出"
    return None


def parse_row(raw_row: dict, mapped_row: dict) -> dict | None:
    """
    从计费项解析模型与类型, 从用量/单价列换算 tokens 与 unit_price。

    raw_row:     CSV 原始行 {原始列名: 值}
    mapped_row:  COLUMN_MAPPING 已提取的字段 (bill_start / cost)
    返回合并后的 row, 或 None 跳过该行 (非 token 计费项)。
    """
    item = str(raw_row.get(ITEM_COLUMN, "") or "").strip()
    m = BILLING_ITEM_RE.match(item)
    if not m:
        return None

    typ = _classify_kind(m.group("kind"))
    if not typ:
        return None

    scale = _usage_scale(raw_row.get(UNIT_COLUMN))
    usage = _to_float(raw_row.get(USAGE_COLUMN))
    price = _to_float(raw_row.get(PRICE_COLUMN))

    mapped_row["model"] = m.group("model").strip()
    mapped_row["type"] = typ
    mapped_row["tokens"] = int(round(usage * scale))
    # 账单单价是 元/单位用量, 标准字段统一存 元/百万tokens
    mapped_row["unit_price"] = round(price * (1_000_000 / scale), 6)

    # 账单时间形如 2026-11-27 23:08:00 (分钟级), 这里就归一化到日期 yyyy-mm-dd。
    # 同一天不同时刻的行在 importer 里按 (日期, 平台, 项目, 模型, 类型) 合并,
    # 最终统计口径是每天用量, 不保留小时/分钟粒度。
    date = normalize_bill_date(mapped_row.get("bill_start"))
    if date:
        mapped_row["bill_start"] = date
    return mapped_row


def _filename_dates(filename: str):
    """
    从文件名的 yyyymmddHHMMSS 时间戳取 (起, 止) 两个日期 (yyyy-mm-dd)。

    只取日期部分, 时分秒丢弃; 文件名没有时间戳时返回 (None, None)。
    """
    dates = []
    for stamp in FILENAME_TIMESTAMP_RE.findall(filename):
        date = normalize_bill_date(stamp[:8])  # yyyymmdd → yyyy-mm-dd, 非法日期返回 None
        if date:
            dates.append(date)
    dates.sort()
    if not dates:
        return None, None
    return dates[0], dates[-1]


def _headers_match(headers) -> bool:
    """表头是否含硅基流动账单的稳定列。"""
    return all(
        any(keyword in header for header in headers)
        for keyword in MATCH_HEADERS
    )


def prepare_input(ctx) -> str | None:
    """
    识别平台原始导出文件并重命名为 siliconflow_<起>_<止>.csv。

    命中条件: csv/xlsx 且表头含硅基流动特征列。规范名的日期区段直接取
    文件名里两个 yyyymmddHHMMSS 时间戳的日期部分, 不参考数据里的计费日;
    文件名没带时间戳时 (平台改导出名) 才退回按数据的最早/最晚计费日。
    未命中返回 None。
    """
    if ctx.filename.lower().startswith("siliconflow"):
        return None  # 已是规范名, 不再处理
    if not ctx.filename.lower().endswith((".csv", ".xlsx")):
        return None

    rows = ctx.read_table()
    if not rows:
        return None
    if not _headers_match(list(rows[0].keys())):
        return None

    start, end = _filename_dates(ctx.filename)
    if not start:
        # 文件名无日期 (如 export.csv): 退回用账单数据的计费日区段
        start, end = bill_date_bounds(rows, [BILL_START_COLUMN])
    if not start:
        return None
    filename = f"siliconflow_{start}_{end or start}.csv"
    return ctx.prepare_file(ctx.path, filename)
