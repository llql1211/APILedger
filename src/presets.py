"""
APILedger - 平台账单导入预设引擎

每个 API 平台在 presets/ 下有一个 .py 预设模块，定义该平台的
列名映射、默认值、type 翻译、模型映射、价格表，以及可选的行级解析逻辑。

本模块统一扫描、加载、匹配、应用这些预设，供 importer 调用。
新增平台只需在 presets/ 放一个 .py 文件，无需改代码。
"""

import datetime as dt
import importlib.util
import os
import re
from typing import Any, Dict, Iterable, List, Optional, Tuple

from paths import PRESETS_DIR


# ═══════════════════════════════════════════════════
# 模块加载
# ═══════════════════════════════════════════════════

def load_all_presets() -> List[Any]:
    """
    扫描 presets/ 目录，导入所有 .py 预设模块（__init__.py 除外）。
    返回模块对象列表，模块的全局变量即为预设配置。
    """
    if not os.path.isdir(PRESETS_DIR):
        return []

    modules = []
    for fname in sorted(os.listdir(PRESETS_DIR)):
        if not fname.endswith(".py") or fname.startswith("_") or fname.startswith("."):
            continue
        name = os.path.splitext(fname)[0]
        path = os.path.join(PRESETS_DIR, fname)
        try:
            mod = _import_module(path, name)
            # 基本校验：至少要有 MATCH_FILENAME 和 COLUMN_MAPPING
            if not hasattr(mod, "MATCH_FILENAME") or not hasattr(mod, "COLUMN_MAPPING"):
                print(f"  [预设] {fname} 缺少必要字段 (MATCH_FILENAME / COLUMN_MAPPING), 跳过", flush=True)
                continue
            modules.append(mod)
        except Exception as e:
            print(f"  [预设] 加载失败 {fname}: {e}", flush=True)

    return modules


def _import_module(path: str, name: str):
    """从文件路径导入 Python 模块"""
    spec = importlib.util.spec_from_file_location(f"apiledger_preset.{name}", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ═══════════════════════════════════════════════════
# 匹配
# ═══════════════════════════════════════════════════

def _norm(s: str) -> str:
    return s.lower().replace(" ", "")


def detect_preset(
    filename: str,
    headers: List[str],
    presets: Optional[List[Any]] = None,
) -> Optional[Any]:
    """
    自动匹配预设模块。

    规则:
      1. 文件名包含 MATCH_FILENAME 中任一关键词 → 候选
      2. 如定义了 MATCH_HEADERS，必须全部出现在表头中
      3. 多个候选时取 MATCH_HEADERS 命中数最多的
    """
    if presets is None:
        presets = load_all_presets()
    if not presets:
        return None

    name_norm = _norm(filename)
    header_norm = [_norm(h) for h in headers]

    best = None
    best_hits = -1

    for mod in presets:
        # 1. 文件名关键词 (任一命中)
        fw = getattr(mod, "MATCH_FILENAME", [])
        if fw and not any(_norm(kw) in name_norm for kw in fw):
            continue

        # 2. 表头关键词 (有定义时全部命中)
        hw = getattr(mod, "MATCH_HEADERS", [])
        if hw:
            hits = sum(
                1 for kw in hw
                if any(_norm(kw) == h or _norm(kw) in h for h in header_norm)
            )
            if hits != len(hw):
                continue
        else:
            hits = 0

        if hits > best_hits:
            best = mod
            best_hits = hits

    return best


# ═══════════════════════════════════════════════════
# 列名映射
# ═══════════════════════════════════════════════════

def apply_column_mapping(
    column_mapping: Dict[str, List[str]],
    headers: List[str],
) -> Dict[str, str]:
    """
    用平台的 COLUMN_MAPPING 匹配表头，返回 {标准字段: 原始列名}。
    关键词按长度降序匹配，每字段只匹配一列，每列只使用一次。
    """
    flat: List[tuple[str, str]] = []
    for field, keywords in column_mapping.items():
        for kw in keywords:
            flat.append((kw, field))
    flat.sort(key=lambda x: len(x[0]), reverse=True)

    matched: Dict[str, str] = {}
    used_headers: set = set()
    used_fields: set = set()

    for kw, field in flat:
        if field in used_fields:
            continue
        kw_norm = _norm(kw)
        for header in headers:
            if header in used_headers:
                continue
            if kw_norm in _norm(header):
                matched[field] = header
                used_headers.add(header)
                used_fields.add(field)
                break

    return matched


# ═══════════════════════════════════════════════════
# 表达式计算 (COMPUTED)
# ═══════════════════════════════════════════════════

_SAFE_RE = re.compile(r"^[a-z_0-9+\-*/().\s]+$", re.IGNORECASE)


def compute_field(expr: str, row: Dict[str, Any]) -> Optional[float]:
    """计算表达式，如 'unit_price * tokens'。失败返回 None。"""
    if not expr or not _SAFE_RE.match(expr):
        return None
    try:
        ns: Dict[str, Any] = {}
        for field in set(re.findall(r"[a-z_][a-z_0-9]*", expr, re.IGNORECASE)):
            val = row.get(field, 0)
            try:
                ns[field] = float(val)
            except (ValueError, TypeError):
                ns[field] = 0.0
        result = eval(expr, {"__builtins__": {}}, ns)  # noqa: S307
        if isinstance(result, (int, float)):
            return round(float(result), 6)
    except Exception:
        return None
    return None


def apply_computed_fields(computed: Dict[str, str], row: Dict[str, Any]):
    """按声明顺序执行 COMPUTED 表达式并写回 row（后计算的可引用先计算的结果）。"""
    for field, expr in computed.items():
        val = compute_field(expr, row)
        if val is not None:
            row[field] = val


# ═══════════════════════════════════════════════════
# 价格匹配（依据 PRICING 和账单日期识别 type）
# ═══════════════════════════════════════════════════

def get_price_for_date(pricing_cfg: dict, model: str, bill_date: str) -> dict | None:
    """
    获取某模型在某日期的价格配置。
    pricing_cfg 是 preset.PRICING，结构:
      { "模型名": { "input_hit": 0.5, "input_miss": 2.0,
                    "output": 8.0,
                    "history": [{ "until": "2025-02-01", ... }] } }
    """
    cfg = pricing_cfg.get(model)
    if not cfg:
        return None

    # 检查历史价格（按 until 日期降序，取第一个匹配的）
    history = cfg.get("history", [])
    if history and bill_date:
        for h in sorted(history, key=lambda x: x.get("until", ""), reverse=True):
            if bill_date <= h["until"]:
                return h  # 返回匹配的历史价格

    return cfg  # 返回当前价格


def match_type_by_price(
    pricing_cfg: dict, entry: Dict[str, Any]
) -> Optional[str]:
    """
    用计算出的 unit_price 匹配预设价格表，返回类型标签。
    已精确区分的 type 不再修改。
    """
    typ = entry.get("type", "")
    if typ in ("输入", "输出", "缓存输入"):
        return None  # 已精确区分

    up = entry.get("unit_price", 0.0)
    if up <= 0:
        return None

    model = entry.get("model", "")
    bill_date = entry.get("bill_start", "")
    if not model:
        return None

    price_cfg = get_price_for_date(pricing_cfg, model, bill_date)
    if not price_cfg:
        return None

    best_label = None
    best_diff = float("inf")

    for key, label in [
        ("input_hit", "输入(缓存命中)"),
        ("input_miss", "输入(缓存未命中)"),
        ("output", "输出"),
    ]:
        price = price_cfg.get(key)
        if price is not None:
            diff = abs(up - price)
            if diff < best_diff:
                best_diff = diff
                best_label = label

    return best_label


# ═══════════════════════════════════════════════════
# 预设模块 → 完整解析
# ═══════════════════════════════════════════════════

def get_preset_name(mod: Any) -> str:
    """获取预设名称（优先用模块的 PRESET_NAME，否则用文件名）"""
    if hasattr(mod, "PRESET_NAME"):
        return mod.PRESET_NAME
    return os.path.splitext(os.path.basename(mod.__file__))[0]


def get_pricing_dict(mod: Any) -> dict:
    """获取预设的价格表"""
    return getattr(mod, "PRICING", {}).copy()


def get_model_map(mod: Any) -> Dict[str, str]:
    """获取预设的模型名映射"""
    return getattr(mod, "MODEL_MAP", {}).copy()


# ═══════════════════════════════════════════════════
# 原始账单展开 / 重命名 (prepare_input 钩子辅助)
# ═══════════════════════════════════════════════════

# 文件名中的日期只用带分隔符的写法, 避免把订单号等长数字误认成日期
_FILENAME_DATE_RE = re.compile(r"(\d{4})-(\d{2})-(\d{2})")
# 账单日期值: 兼容 yyyymmdd 与 ISO 日期/日期时间
_COMPACT_DATE_RE = re.compile(r"^(\d{4})(\d{2})(\d{2})$")
_ISO_DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})")


def _valid_date(year: str, month: str, day: str) -> Optional[str]:
    """校验并格式化为 yyyy-mm-dd; 非法日期返回 None。"""
    try:
        return dt.date(int(year), int(month), int(day)).isoformat()
    except ValueError:
        return None


def parse_filename_dates(filename: str) -> Optional[Tuple[str, str]]:
    """
    从文件名解析日期区段 (起, 止), 只认 yyyy-mm-dd。
    文件名没有日期时返回 None; 只有一个日期时区段为 (d, d)。
    """
    found = _FILENAME_DATE_RE.findall(os.path.basename(filename))
    dates = [d for d in (_valid_date(*parts) for parts in found) if d]
    if not dates:
        return None
    return min(dates), max(dates)


def normalize_bill_date(value: Any) -> Optional[str]:
    """
    把账单里的日期值归一化为 yyyy-mm-dd。
    兼容 yyyymmdd (20260621)、ISO 日期 (2026-06-21) 与日期时间
    (2026-06-22T00:00:00+08:00 / 2026-06-22 00:00:00); 无法识别返回 None。
    """
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    m = _COMPACT_DATE_RE.match(text)
    if m:
        return _valid_date(m.group(1), m.group(2), m.group(3))
    m = _ISO_DATE_RE.match(text)
    if m:
        return _valid_date(m.group(1), m.group(2), m.group(3))
    return None


def bill_date_bounds(
    rows: List[Dict[str, Any]], columns: Iterable[str]
) -> Tuple[Optional[str], Optional[str]]:
    """
    取账单数据的 (最早, 最晚) 计费日。
    columns 为候选日期列 (按顺序取第一个能解析的列); 没有可解析日期时返回 (None, None)。
    """
    dates: List[str] = []
    for row in rows:
        for col in columns:
            date = normalize_bill_date(row.get(col))
            if date:
                dates.append(date)
                break
    if not dates:
        return None, None
    return min(dates), max(dates)


def _next_day(date: str) -> str:
    return (dt.date.fromisoformat(date) + dt.timedelta(days=1)).isoformat()


def resolve_bill_period(
    source_name: str, bill_dates: Tuple[Optional[str], Optional[str]]
) -> Optional[Tuple[str, str]]:
    """
    决定归档文件名的日期区段 (起, 止)。

    规则:
      - 起始日优先取原始文件名区间的起点 (导出周期起点), 没有文件名日期时取最早计费日
      - 截止日优先取原始文件名区间的终点; 若终点恰好比最晚计费日晚一天
        (平台把"今天"也算进导出区间, 但当天还没有账单), 则回退到最晚计费日
      - 文件名完全没有日期时, 用数据的 (最早, 最晚) 计费日

    这样 2026-11-01~2026-11-07 的导出 (数据到 11-06) 命名为 ..._11-01_11-06,
    而整月导出 (数据到 10-28) 仍保留 ..._10-01_10-31。
    """
    source = parse_filename_dates(source_name)
    data_min, data_max = bill_dates

    start = source[0] if source else data_min
    if source:
        end = source[1]
        if data_max and end and _next_day(data_max) == end:
            end = data_max
    else:
        end = data_max

    if not start:
        start = data_min
    if not end:
        end = start
    if not start:
        return None
    return start, end


def build_canonical_filename(
    prefix: str,
    source_name: str,
    bill_dates: Tuple[Optional[str], Optional[str]],
) -> Optional[str]:
    """
    生成归档用的规范文件名: <prefix>_<起>_<止>.csv。
    无法确定日期时返回 None (调用方应放弃重命名)。
    """
    period = resolve_bill_period(source_name, bill_dates)
    if not period:
        return None
    return f"{prefix.lower()}_{period[0]}_{period[1]}.csv"
