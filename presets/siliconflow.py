"""硅基流动 (SiliconFlow) 账单导入预设（2026-12 起的新导出结构）。

导出列:
    时间周期, API Key, API Key 描述, 模型名称, 功能, 原始用量,
    资源包抵扣用量, 用量单位, 单价, 折扣优惠金额, 代金券抵扣金额, 账单金额

关键点:
  - 模型与计费类型分列给出: 模型名称 (如 tencent/Hunyuan-MT-7B) 与
    功能 (如 input-tokens / output-tokens), 按功能后缀归类到 输入 / 输出 / 缓存输入。
  - 用量单位是 "K tokens" (千 tokens): 原始用量 0.146 → 146 tokens;
    单价仅用于金额为 0 时的兜底计算, 不再入库。
  - 金额取「账单金额」+「代金券抵扣金额」(即用量总价, 折扣优惠不计入);
     没有代金券时实付即总价; 资源包抵扣的行金额为 0 但用量仍导入。
  - 生图功能项 (image-cnt / 图片) 是按张计费的模型调用: 按 unit=call 导入,
    类型记为 图片生成, tokens 列存张数 (不套 K tokens 倍数), 单价为 元/张;
    仍统一走「按次计费」通道, 不新增曲线或坐标轴。
  - 本预设只处理新版导出结构; 旧版「计费项」单列结构不再支持。
  - 无 platform 列, 平台默认填 SiliconFlow。
  - 项目取「API Key 描述」括号前的名称 (如 dsh(pk-w***epnwar) → dsh), 与 DeepSeek 预设用 api_key_name 做项目的口径一致。
  - 滚动别名 deepseek-ai/DeepSeek-V4.1-Flash 不同时段指向不同快照,
    按账单日期映射 (见 MODEL_MAP_BY_DATE)。
  - 平台原始导出文件名形如
        bills_<id>_bet_<id>_20261101000000_20261130235959.csv
    文件名里的 yyyymmddHHMMSS 时间戳只取日期部分 (20261101 → 2026-11-01),
    prepare_input 据此生成规范名 siliconflow_<起>_<止>.csv。
"""

import re

from presets import bill_date_bounds, normalize_bill_date

# 文件名关键词 (规范化后的文件名以 siliconflow 开头)
MATCH_FILENAME = ["siliconflow"]

# 表头关键词: 新版导出特有的列, 防止误认其他平台
MATCH_HEADERS = ["模型名称", "功能", "账单金额"]

# 标准字段 → 原始列。用量/单价/类型/模型都在 parse_row 里解析, 这里只映射可直接取用的列。
COLUMN_MAPPING = {
    "bill_start": ["时间周期"],
    "project":    ["API Key 描述"],
    "cost":       ["账单金额"],
}

# 固定值填充 (账单无 platform 列)
DEFAULTS = {"platform": "SiliconFlow"}

# 类型翻译在 parse_row 内按功能后缀关键词完成, 这里留空以兼容预设契约
TYPE_MAP = {}
SKIP_TYPES = set()

# 用量/单价换算在 parse_row 里按 "用量单位" 列完成, 不走 COMPUTED
COMPUTED = {}

# 新版账单直接给出实际模型名, 这里只做展示名归一, 与既有报表里的模型名保持一致。
# 滚动别名 (不同时段指向不同快照) 见 MODEL_MAP_BY_DATE。
MODEL_MAP = {
    "Kwai-Kolors/Kolors": "Kolors",
    "PaddlePaddle/PaddleOCR-VL-1.5": "PaddleOCR-VL-1.5",
    "tencent/Hunyuan-MT-7B": "HY-MT-7B",
}

# 滚动别名的按日期映射: 同一个 model 名在不同时段指向不同快照。
# 硅基流动侧 deepseek-ai/DeepSeek-V4.1-Flash 的切换时间:
#   2026-12-17 及以前 → V4.1-Flash-1017
#   2026-12-18 起 → V4.1-Flash-1214
# history 的 until 含当日。
MODEL_MAP_BY_DATE = {
    "deepseek-ai/DeepSeek-V4.1-Flash": [
        {"until": "2026-12-17", "name": "DeepSeek-V4.1-Flash-1017"},
        {"until": "2099-12-31", "name": "DeepSeek-V4.1-Flash-1214"},
    ],
}

# ── 解析用常量 ──────────────────────────────────────
# 生图是按张计费的模型调用, 归入按次计费通道 (unit=call), 与搜索/抓取/OCR 同类
CALL_TYPE = "图片生成"

MODEL_COLUMN = "模型名称"
FUNCTION_COLUMN = "功能"
USAGE_COLUMN = "原始用量"
PRICE_COLUMN = "单价"
VOUCHER_COLUMN = "代金券抵扣金额"
UNIT_COLUMN = "用量单位"
BILL_START_COLUMN = "时间周期"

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

# 「API Key 描述」形如 dsh(pk-w***epnwar): 取括号前的名称作为项目 (兼容中英文括号)
PROJECT_NAME_SPLIT_RE = re.compile(r"[（(]")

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


def _project_name(value) -> str:
    """从「API Key 描述」取括号前的 key 名称; 无括号时原样返回。"""
    name = str(value or "").strip()
    return PROJECT_NAME_SPLIT_RE.split(name, maxsplit=1)[0].strip()


def _model_for_date(model: str, bill_date: str) -> str:
    """按账单日期解析滚动别名 (MODEL_MAP_BY_DATE), 无规则或无日期时原样返回。"""
    rules = MODEL_MAP_BY_DATE.get(model)
    if not rules or not bill_date:
        return model
    for rule in rules:
        if bill_date <= rule["until"]:
            return rule["name"]
    return model


def _classify_kind(kind: str):
    """功能后缀 → 标准 type。生图走按次通道, 其余非 token 功能项跳过。"""
    k = kind.lower()
    if "image" in k or "picture" in k:
        return CALL_TYPE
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
    从 模型名称 + 功能 解析模型与类型, 按计量方式分两路:
      - token 行: 原始用量 × 单位倍数 → tokens, 单价换算成 元/百万tokens
      - 生图行:   原始用量就是张数 → tokens=张数, unit=call, 单价为 元/张
    两路金额都取「账单金额」+「代金券抵扣金额」(不含折扣优惠); 生图行金额为 0 但单价非 0 时按 单价×张数 兜底。
    项目取「API Key 描述」列 (COLUMN_MAPPING 提取) 括号前的名称 (如 dsh)。

    raw_row:     CSV 原始行 {原始列名: 值}
    mapped_row:  COLUMN_MAPPING 已提取的字段 (bill_start / project / cost)
    返回合并后的 row, 或 None 跳过该行 (无法识别的功能项)。
    """
    model = str(raw_row.get(MODEL_COLUMN) or "").strip()
    kind = str(raw_row.get(FUNCTION_COLUMN) or "").strip()
    if not model or not kind:
        return None

    typ = _classify_kind(kind)
    if not typ:
        return None

    mapped_row["model"] = model
    mapped_row["project"] = _project_name(mapped_row.get("project"))
    mapped_row["type"] = typ
    usage = _to_float(raw_row.get(USAGE_COLUMN))
    price = _to_float(raw_row.get(PRICE_COLUMN))
    # 「账单金额」只是实付部分, 代金券抵扣的用量也是真实消耗, 需加回才得到用量总价。
    # 「折扣优惠金额」不计入: 没有代金券时实付即总价。
    cost = _to_float(mapped_row.get("cost")) + _to_float(raw_row.get(VOUCHER_COLUMN))
    mapped_row["cost"] = cost

    if typ == CALL_TYPE:
        # 生图: 按张计费的模型调用, 与搜索/抓取/OCR 同走 unit=call 通道。
        # 张数不套 K tokens 倍数; 金额为 0 时按 单价 × 张数 兜底。
        count = int(round(usage))
        if cost <= 0 and price > 0:
            cost = round(price * count, 6)
        mapped_row["unit"] = "call"
        mapped_row["tokens"] = count
        mapped_row["cost"] = cost
    else:
        scale = _usage_scale(raw_row.get(UNIT_COLUMN))
        mapped_row["tokens"] = int(round(usage * scale))

    # 账单时间形如 2026-12-02 00:00:00 (日粒度), 归一化到 yyyy-mm-dd。
    # 同一天不同时刻的行在 importer 里按 (日期, 平台, 项目, 模型, 类型) 合并,
    # 最终统计口径是每天用量, 不保留小时/分钟粒度。
    date = normalize_bill_date(mapped_row.get("bill_start"))
    if date:
        mapped_row["bill_start"] = date

    # 滚动别名按账单日期映射 (需先归一化日期)。
    mapped_row["model"] = _model_for_date(
        mapped_row.get("model", ""), mapped_row.get("bill_start", "")
    )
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
    """表头是否含新版导出账单的稳定列。"""
    return all(
        any(keyword in header for header in headers)
        for keyword in MATCH_HEADERS
    )


def prepare_input(ctx) -> str | None:
    """
    识别平台原始导出文件并重命名为 siliconflow_<起>_<止>.csv。

    命中条件: csv/xlsx 且表头含新版特征列。规范名的日期区段直接取文件名里
    两个 yyyymmddHHMMSS 时间戳的日期部分, 不参考数据里的计费日; 文件名没带
    时间戳时 (平台改导出名) 才退回按数据的最早/最晚计费日。未命中返回 None。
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
