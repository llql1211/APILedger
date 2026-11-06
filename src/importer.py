"""
APILedger - XLSX / CSV 文件扫描、读取、列匹配、两阶段导入、归档
"""

import os
import shutil
from typing import Any, Dict, List, Optional

import pandas as pd

from models import STANDARD_FIELDS, UNIT_CALL, normalize_unit
from db import (
    Database,
    parse_file_date_range,
    range_covers,
)
from paths import INPUT_DIR, ARCHIVE_DIR
from presets import (
    load_all_presets,
    detect_preset,
    apply_column_mapping,
    apply_computed_fields,
    get_preset_name,
    get_pricing_dict,
    get_model_map,
)


SUPPORTED_EXTENSIONS = (".xlsx", ".csv")


class NoPresetError(Exception):
    """
    没有匹配到任何平台预设时抛出。
    提示用户参照 presets/_template.py 为当前账单格式编写预设。
    """


def scan_input_files() -> List[str]:
    """扫描 input/ 目录, 返回所有 .xlsx / .csv 文件路径 (按修改时间排序)"""
    if not os.path.isdir(INPUT_DIR):
        return []

    files = []
    for f in os.listdir(INPUT_DIR):
        lower = f.lower()
        if lower.endswith(SUPPORTED_EXTENSIONS) and not f.startswith("~$"):
            full = os.path.join(INPUT_DIR, f)
            if os.path.isfile(full):
                files.append(full)

    files.sort(key=lambda p: os.path.getmtime(p))
    return files


def read_xlsx(filepath: str) -> List[Dict[str, Any]]:
    """用 pandas 读取 xlsx, 返回 list of dict"""
    df = pd.read_excel(filepath, dtype=str)
    df = df.fillna("")
    df.columns = [str(c).strip() for c in df.columns]
    return df.to_dict(orient="records")


def read_csv(filepath: str) -> List[Dict[str, Any]]:
    """用 pandas 读取 csv, 自动探测编码 (utf-8 → gbk 兜底), 返回 list of dict"""
    for enc in ["utf-8", "utf-8-sig", "gbk", "gb18030", "latin-1"]:
        try:
            df = pd.read_csv(filepath, dtype=str, encoding=enc)
            df = df.fillna("")
            df.columns = [str(c).strip() for c in df.columns]
            return df.to_dict(orient="records")
        except (UnicodeDecodeError, UnicodeError):
            continue
    # 最后兜底
    df = pd.read_csv(filepath, dtype=str, encoding="utf-8", errors="replace")
    df = df.fillna("")
    df.columns = [str(c).strip() for c in df.columns]
    return df.to_dict(orient="records")


XLSX_MAGIC = b"PK\x03\x04"


def _is_xlsx_file(filepath: str) -> bool:
    """
    通过魔数判断文件是否为 xlsx 格式。
    避免用户将 .xlsx 重命名为 .csv 后 CSV 解析器卡死。
    """
    try:
        with open(filepath, "rb") as f:
            return f.read(4) == XLSX_MAGIC
    except OSError:
        return False


def parse_records_from_file(filepath: str) -> List[Dict[str, Any]]:
    """
    读取 xlsx / csv 并解析为标准记录。
    不涉及数据库写入, 纯解析。

    匹配流程:
      尝试平台预设 (presets/*.py)，匹配则按预设解析。
      未匹配到任何预设时抛出 NoPresetError（严格模式，拒绝导入）。
    """
    filename = os.path.basename(filepath)
    if filepath.lower().endswith(".csv") and not _is_xlsx_file(filepath):
        records = read_csv(filepath)
    else:
        records = read_xlsx(filepath)

    if not records:
        return []

    headers = list(records[0].keys())

    # ── 预设匹配 ──
    presets = load_all_presets()
    preset = detect_preset(filename, headers, presets)

    if preset is None:
        raise NoPresetError(
            f"\n  [拒绝] {filename}: 没有匹配到任何平台预设。\n"
            f"     表头: {headers}\n"
            f"     请参照 presets/_template.py 为当前账单格式编写预设，"
            f"放入 presets/ 目录后重新导入。"
        )

    preset_name = get_preset_name(preset)
    col_map = apply_column_mapping(preset.COLUMN_MAPPING, headers)

    # 终端提示: 显示列名匹配情况
    print(f"\n  [读取] {filename}", flush=True)
    print(f"     预设: {preset_name}", flush=True)
    print(f"     原始表头: {headers}", flush=True)
    print(f"     字段映射: {col_map}", flush=True)
    ignored_cols = [h for h in headers if h not in col_map.values()]
    if ignored_cols:
        print(f"     忽略列: {ignored_cols}", flush=True)
    print(f"     数据行数: {len(records)}", flush=True)

    parsed: List[Dict[str, Any]] = []
    for row in records:
        entry: Dict[str, Any] = {}

        # 1. 列名映射提取字段
        for field in STANDARD_FIELDS:
            original_col = col_map.get(field)
            if original_col:
                val = row.get(original_col, "")
                if field == "unit_price":
                    try:
                        val = float(str(val).replace(",", ""))
                    except (ValueError, TypeError):
                        val = 0.0
                elif field == "tokens":
                    try:
                        val = int(float(str(val).replace(",", "")))
                    except (ValueError, TypeError):
                        val = 0
                elif field == "cost":
                    try:
                        val = float(str(val).replace(",", ""))
                    except (ValueError, TypeError):
                        val = 0.0
            else:
                val = ""
                if field == "tokens":
                    val = 0
                elif field == "cost":
                    val = 0.0
                elif field == "unit_price":
                    val = 0.0

            entry[field] = val

        # 2. 预设行级处理
        row_result = _apply_preset_row(preset, row, entry)
        if row_result is None:
            continue  # 预设跳过此行
        entry = row_result

        # 时间粒度统一为日期 (YYYY-MM-DD): 截断小时部分
        # 按天聚合, 跨天记录归入 bill_start 那天
        if entry.get("bill_start"):
            entry["bill_start"] = str(entry["bill_start"])[:10]

        entry["source_file"] = filename
        parsed.append(entry)

    # ── 后处理: unit_price 计算、过滤、价格匹配 ──
    pricing = get_pricing_dict(preset)
    _post_process(parsed, pricing)

    # ── 文件内聚合: 同 key (date, platform, project, model, type) 求和 ──
    before = len(parsed)
    parsed = _merge_by_key(parsed)
    merged = before - len(parsed)
    if merged:
        print(f"     合并: {merged} 条同 key 记录", flush=True)

    # 终端提示: 显示处理完成
    models_set = set(r["model"] for r in parsed if r["model"] and r.get("unit") != UNIT_CALL)
    types_set = set(r["type"] for r in parsed if r["type"])
    platforms_set = set(r["platform"] for r in parsed if r["platform"])
    total_tokens = sum(r["tokens"] for r in parsed if r.get("unit") != UNIT_CALL)
    total_calls = sum(r["tokens"] for r in parsed if r.get("unit") == UNIT_CALL)
    total_cost = sum(r["cost"] for r in parsed)
    print(f"     完成: {len(parsed)} 条 -> 平台 {len(platforms_set)} 个, 模型 {len(models_set)} 个, 类型 {len(types_set)} 个", flush=True)
    if total_calls:
        print(f"     tokens: {total_tokens:,}, 网页工具调用: {total_calls:,} 次, 金额: {total_cost:.2f}", flush=True)
    else:
        print(f"     tokens: {total_tokens:,}, 金额: {total_cost:.2f}", flush=True)

    return parsed


def _merge_by_key(records: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    按 (date, platform, project, model, type) 聚合求和。
    用于合并同一账单文件内同 key 的多条记录 (如平台调价对冲、同天多时段)。

    返回合并后的列表，顺序保持首次出现的顺序。
    """
    merged: Dict[tuple, Dict[str, Any]] = {}
    order: List[tuple] = []

    for r in records:
        key = (
            str(r.get("bill_start", ""))[:10],
            r.get("platform", ""),
            r.get("project", ""),
            r.get("model", ""),
            r.get("type", ""),
        )
        if key in merged:
            merged[key]["tokens"] += int(r.get("tokens", 0) or 0)
            merged[key]["cost"] += float(r.get("cost", 0.0) or 0.0)
            # unit_price 取新值; source_file 合并去重
            src = merged[key].get("source_file", "")
            if r.get("source_file") and r["source_file"] not in src:
                merged[key]["source_file"] = (src + "," + r["source_file"]).strip(",")
        else:
            merged[key] = dict(r)
            order.append(key)

    return [merged[k] for k in order]


def _apply_preset_row(preset: Any, raw_row: Dict[str, Any], entry: Dict[str, Any]):
    """
    预设行级处理 (按顺序):
    1. DEFAULTS 固定值填充
    2. parse_row() 自定义解析 (如定义, 返回 None 则跳过此行)
    3. TYPE_MAP 类型翻译
    4. COMPUTED 计算字段
    5. MODEL_MAP 模型名归一化
    """
    # 1. 固定值填充
    for field, value in getattr(preset, "DEFAULTS", {}).items():
        if entry.get(field, "") in ("", None):
            entry[field] = value

    # 2. 自定义行解析 (可在此跳过调用量等特殊记录)
    parse_row = getattr(preset, "parse_row", None)
    if callable(parse_row):
        result = parse_row(raw_row, entry)
        if result is None:
            return None  # 跳过此行
        entry = result

    # 计量单位: 预设可在 parse_row 中标记 call (按次), 其余一律按 token。
    # 按次计费行的 cost/unit_price 由 parse_row 自行算好, 不走下面的 COMPUTED
    # (COMPUTED 的换算基于 tokens, 对按次计费不适用)。
    entry["unit"] = normalize_unit(entry.get("unit"))

    # 3. 类型翻译
    typ = entry.get("type", "")
    tl = getattr(preset, "TYPE_MAP", {}).get(typ)
    if tl:
        entry["type"] = tl

    # 4. 计算字段 (仅 token 计量)
    if entry["unit"] != UNIT_CALL:
        apply_computed_fields(getattr(preset, "COMPUTED", {}), entry)

    # 5. 模型名归一化
    raw_model = entry.get("model", "")
    if raw_model:
        model_map = get_model_map(preset)
        entry["model"] = model_map.get(raw_model, raw_model)

    return entry


def _post_process(records: List[Dict[str, Any]], pricing: dict):
    """
    解析后的后处理:
    1. 计算 unit_price (若为 0 则按 cost/tokens 推算)
    2. 过滤空记录 (无 tokens 且无费用)
    3. 根据 unit_price 匹配价格表 → 设置 type (可选, 预设定义了 PRICING 时才生效)

    注意: 负费用 (退款/对冲) 记录会被保留, 不计入过滤。
    """
    # ── 第一遍: 计算 unit_price ──
    for entry in records:
        # 按次计费行的单价是元/次, 已由预设算好; 不能按 tokens 再乘 1e6
        if entry.get("unit") == UNIT_CALL:
            continue
        if entry.get("unit_price", 0.0) == 0.0:
            tokens = entry.get("tokens", 0)
            cost = entry.get("cost", 0.0)
            if tokens > 0 and cost > 0:
                entry["unit_price"] = round(cost * 1_000_000 / tokens, 4)

    # ── 过滤: 仅丢弃 无 tokens 且无费用 的空记录 ──
    before = len(records)
    records[:] = [
        r for r in records
        if int(r.get("tokens", 0) or 0) != 0 or abs(float(r.get("cost", 0.0) or 0.0)) > 1e-9
    ]
    filtered = before - len(records)
    if filtered:
        print(f"     过滤: {filtered} 条（无 tokens 且无费用）", flush=True)

    # ── 第二遍: 根据 unit_price 匹配类型 ──
    _apply_price_hint(records, pricing)


def _apply_price_hint(records: List[Dict[str, Any]], pricing: dict):
    """
    根据预设价格表 (PRICING), 用 unit_price 匹配并设置 type。

    仅当预设定义了 PRICING 且有 type 未明确的记录时生效。
    pricing 结构: { model: {"input_hit":.., "input_miss":.., "output":..,
                            "history": [{"until": "日期", ...}]} }
    会依据 bill_start 匹配对应时间段的历史价格。
    """
    if not pricing:
        return

    for entry in records:
        # 按次计费行没有 1M tokens 单价, 不参与价格表反推
        if entry.get("unit") == UNIT_CALL:
            continue
        typ = entry.get("type", "")
        # 已精确区分的不再修改
        if typ in ("输入", "输出", "缓存输入"):
            continue

        up = entry.get("unit_price", 0.0)
        if up <= 0:
            continue

        platform = entry.get("platform", "")
        model = entry.get("model", "")
        if not model:
            continue

        # 尝试预设格式 (model 顶层) 或旧格式 (platform → model)
        price_cfg = pricing.get(model)
        if not price_cfg:
            price_cfg = pricing.get(platform, {}).get(model, {})
        if not price_cfg:
            continue

        # 预设格式支持 history 时间段匹配: 自日期早向日期晚,
        # 取 until ≥ 账单日期中最小的 (即账单真正落在的时段)
        if isinstance(price_cfg, dict) and "history" in price_cfg:
            bill_date = entry.get("bill_start", "")
            history = price_cfg.get("history", [])
            for h in sorted(history, key=lambda x: str(x.get("until", ""))):
                if bill_date and bill_date <= str(h.get("until", "")):
                    price_cfg = h
                    break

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

        if best_label:
            entry["type"] = best_label


def archive_file(filepath: str) -> str:
    """
    将文件移至 archive/ 目录。
    保持原文件名不变，若目标已存在则覆盖。
    返回归档后的文件名。
    """
    os.makedirs(ARCHIVE_DIR, exist_ok=True)
    dest_name = os.path.basename(filepath)
    dest = os.path.join(ARCHIVE_DIR, dest_name)
    shutil.move(filepath, dest)
    return dest_name


def _split_overlaps(
    new_range: Optional[tuple], old_files: List[str]
) -> tuple:
    """
    按"新账单区段是否完整覆盖旧账单区段"把重叠旧账单分成两组:
      full    整份替换 (重导出 / 向下修正都生效)
      partial 仅部分重叠, 逐 key 合并 (区段外的新数据补进来, 已有的按值高低取舍)

    区段未知 (文件名无日期) 时 range_covers 保守返回 True → 走整份替换,
    与查找重叠时的保守判断一致。
    """
    full: List[str] = []
    partial: List[str] = []
    for name in old_files:
        if range_covers(new_range, parse_file_date_range(name)):
            full.append(name)
        else:
            partial.append(name)
    return full, partial


def _print_kept(kept_rows: List[Dict[str, Any]]) -> None:
    """列出"新值更低、保留旧值"的行, 便于核对部分导出 (--replace-lower 可强制覆盖)"""
    if not kept_rows:
        return
    print(f"     [保留旧值] {len(kept_rows)} 条同 key 新值更低, 已忽略新值"
          f" (视为部分导出; 需要向下修正请加 --replace-lower):", flush=True)
    for k in kept_rows:
        r = k["row"]
        print(f"       {str(r.get('bill_start', ''))[:10]} | {r.get('platform', '')} | "
              f"{r.get('project', '')} | {r.get('model', '')} | {r.get('type', '')}: "
              f"旧 {k['old_tokens']:,} tokens/¥{k['old_cost']:.4f} > "
              f"新 {int(r.get('tokens', 0) or 0):,} tokens/¥{float(r.get('cost', 0.0) or 0.0):.4f}"
              f" (旧账单 {k['old_file']})", flush=True)


def process_single_file_replace(
    db: Database, filepath: str, dry_run: bool = False, replace_lower: bool = False
) -> Dict[str, Any]:
    """
    单文件导入 (替换模式): 新账单替换同平台、日期范围重叠的旧账单。

    流程:
      解析文件 → 取平台集合 + 文件名日期区段 → 查同平台下日期范围重叠的旧账单
      → 按区段覆盖关系分成"整份替换"与"部分重叠逐 key 合并"两组并打印清单
      → 非 dry_run 时在同一事务内删旧贡献 + 写新记录 (db.merge_import), 最后归档

    完整覆盖的旧账单被整份替换; 仅部分重叠的旧账单按 key 合并:
    新值 ≥ 旧值才生效, 更低则保留旧值并打印清单 (replace_lower=True 时强制以新值为准)。
    互补数据 (同平台但文件名日期区段不重叠) 不受影响, 保持累加。
    同一文件重复导入时, 其结果幂等。

    返回:
    {
        "filename":   str,
        "platforms":  List[str],
        "date_range": (起, 止) | None,
        "replaced":   List[str],   # 被整份替换的旧账单文件名
        "merged":     List[str],   # 仅部分重叠、逐 key 合并的旧账单文件名
        "records":    int,         # 本次解析出的记录数
        "deleted":    int,         # 删除的贡献明细行数
        "written":    int,         # 写入的记录数
        "kept":       int,         # 保留旧值、忽略新值的记录数
    }
    """
    filename = os.path.basename(filepath)
    records = parse_records_from_file(filepath)

    if not records:
        if not dry_run:
            archive_file(filepath)
        return {
            "filename": filename, "platforms": [], "date_range": None,
            "replaced": [], "merged": [], "records": 0, "deleted": 0,
            "written": 0, "kept": 0,
        }

    platforms = sorted({r.get("platform", "") for r in records if r.get("platform")})
    new_range = parse_file_date_range(filename)

    overlapped = db.find_overlapping_source_files(platforms, new_range)
    replaced, merged = _split_overlaps(new_range, overlapped)

    rng = f"{new_range[0]} ~ {new_range[1]}" if new_range else "未知 (文件名无日期)"
    print(f"     范围: 平台 {', '.join(platforms) or '(未指定)'} | 日期 {rng}", flush=True)
    if replaced:
        print(f"     整份替换旧账单 {len(replaced)} 个: {', '.join(replaced)}", flush=True)
    if merged:
        how = "以新值为准 (--replace-lower)" if replace_lower else "逐 key 合并"
        print(f"     部分重叠旧账单 {len(merged)} 个 ({how}): {', '.join(merged)}", flush=True)
    if not overlapped:
        print("     未发现重叠账单, 数据累加", flush=True)

    if dry_run:
        print("     (dry-run 模式, 跳过替换/写入/归档)", flush=True)
        return {
            "filename": filename, "platforms": platforms, "date_range": new_range,
            "replaced": replaced, "merged": merged, "records": len(records),
            "deleted": 0, "written": 0, "kept": 0,
        }

    result = db.merge_import(
        records,
        full_replace_files=replaced,
        partial_merge_files=merged,
        prefer_new=replace_lower,
    )
    _print_kept(result["kept_rows"])
    archive_file(filepath)

    return {
        "filename": filename, "platforms": platforms, "date_range": new_range,
        "replaced": replaced, "merged": merged, "records": len(records),
        "deleted": result["deleted"], "written": result["written"],
        "kept": result["kept"],
    }


def process_single_file(
    db: Database, filepath: str
) -> Dict[str, Any]:
    """
    单文件两阶段导入:

    第一阶段 (检测):
      解析文件 → check_conflicts → 分出 new / same / merges / conflicts
      (merges 为文件名时间区段不重叠的互补数据, 自动累加, 无需确认)

    第二阶段 (执行):
      由调用方决定如何处理 conflicts, 然后调用 commit_import() 写入。

    返回:
    {
        "filename": str,
        "new_count": int,
        "merge_count": int,
        "same_count": int,
        "conflicts": List[conflict],
    }
    """
    filename = os.path.basename(filepath)

    # 空文件直接归档
    records = parse_records_from_file(filepath)
    if not records:
        archive_file(filepath)
        return {
            "filename": filename,
            "new_count": 0, "merge_count": 0, "same_count": 0,
            "conflicts": [],
        }

    # 检测冲突 / 互补合并
    result = db.check_conflicts(records)
    conflicts: List = result.get("conflicts", [])

    # 给每条冲突行附上文件名信息供 UI 展示
    for c in conflicts:
        c["filename"] = filename

    return {
        "filename": filename,
        "new_count": len(result["new"]),
        "merge_count": len(result.get("merges", [])),
        "same_count": len(result["same"]),
        "conflicts": conflicts,
        "_new_records": result["new"],
        "_merge_records": result.get("merges", []),
        "_same_records": result["same"],
    }


def commit_import(
    db: Database,
    filepath: str,
    file_result: Dict[str, Any],
    force_overwrite_conflicts: bool = False,
    overwrite_rows: Optional[List[Dict[str, Any]]] = None,
) -> int:
    """
    第二阶段执行：确认导入。
    写入 new + merges (互补数据累加); 若 force_overwrite_conflicts 则
    将冲突行强制覆盖 (清空该 key 已有贡献, 以本次为准)。
    overwrite_rows 指定逐条裁决时要覆盖的冲突行 (优先于 force_overwrite_conflicts)。
    最后归档文件。

    返回实际写入行数。
    """
    to_write: List[Dict[str, Any]] = list(file_result.get("_new_records", []))
    to_write += file_result.get("_merge_records", [])

    written = 0
    if to_write:
        written = db.upsert_batch(to_write)

    if overwrite_rows is not None:
        if overwrite_rows:
            written += db.replace_keys_batch(overwrite_rows)
    elif force_overwrite_conflicts:
        conflict_rows = [c["row"] for c in file_result.get("conflicts", [])]
        if conflict_rows:
            written += db.replace_keys_batch(conflict_rows)

    # 归档
    archive_file(filepath)
    return written
