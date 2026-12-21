"""
APILedger - XLSX / CSV / ZIP 文件扫描、原始账单展开、列匹配、两阶段导入、归档
"""

import io
import os
import shutil
import zipfile
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import pandas as pd

from models import STANDARD_FIELDS, UNIT_CALL, normalize_unit
from db import (
    Database,
    parse_file_date_range,
    range_covers,
)
from paths import INPUT_DIR, ARCHIVE_DIR, OLD_DIR, RAW_DIR
from presets import (
    load_all_presets,
    detect_preset,
    apply_column_mapping,
    apply_computed_fields,
    get_preset_name,
    get_model_map,
)
from credit_db import CreditDatabase


SUPPORTED_EXTENSIONS = (".xlsx", ".csv", ".zip")

# 仅供预设内部计算金额的中间字段, 不进 STANDARD_FIELDS / 不落库。
# 典型用途: DeepSeek 账单只有每 token 单价, 需先据此算出 cost。
TRANSIENT_FIELDS = ["_price"]

CSV_ENCODINGS = ("utf-8", "utf-8-sig", "gbk", "gb18030", "latin-1")


class NoPresetError(Exception):
    """
    没有匹配到任何平台预设时抛出。
    提示用户参照 presets/_template.py 为当前账单格式编写预设。
    """


class InputPrepError(Exception):
    """预设的 prepare_input 钩子展开原始账单失败时抛出。"""


def _scan_dir(directory: str) -> List[str]:
    """扫描单个目录 (不递归) 下的账单文件, 按修改时间排序。"""
    if not os.path.isdir(directory):
        return []

    files = []
    for f in os.listdir(directory):
        lower = f.lower()
        if lower.endswith(SUPPORTED_EXTENSIONS) and not f.startswith("~$"):
            full = os.path.join(directory, f)
            if os.path.isfile(full):
                files.append(full)

    files.sort(key=os.path.getmtime)
    return files


def scan_input_files() -> List[str]:
    """扫描 input/ 目录, 返回所有 .xlsx / .csv / .zip 文件路径 (按修改时间排序)"""
    return _scan_dir(INPUT_DIR)


def scan_archive_files() -> List[str]:
    """扫描 archive/ 目录, 返回所有 .xlsx / .csv / .zip 文件路径 (按修改时间排序)"""
    return _scan_dir(ARCHIVE_DIR)


def is_in_input_dir(path: str) -> bool:
    """判断路径是否位于 input/ 内 (input/ 是暂存区, 导入后文件会被移走)。"""
    base = os.path.normcase(os.path.abspath(INPUT_DIR))
    target = os.path.normcase(os.path.abspath(path))
    return target == base or target.startswith(base + os.sep)


def collect_input_files(paths: Optional[List[str]] = None) -> List[str]:
    """
    把命令行给出的路径 (文件或目录, 可多个) 展开为待处理文件列表。

    paths 为空时扫描 data/input/。目录只扫描一层, 跳过 Excel 临时文件;
    显式指定的文件必须存在且后缀受支持。结果按修改时间排序并去重,
    与扫描 input/ 时的语义一致。

    路径不存在或不支持时抛出 FileNotFoundError / ValueError, 由调用方转成
    友好的命令行错误。
    """
    if not paths:
        return scan_input_files()

    files: List[str] = []
    for raw in paths:
        path = os.path.abspath(os.path.expanduser(str(raw)))
        if os.path.isdir(path):
            files.extend(_scan_dir(path))
        elif os.path.isfile(path):
            name = os.path.basename(path)
            if name.startswith("~$") or not name.lower().endswith(SUPPORTED_EXTENSIONS):
                raise ValueError(
                    f"不支持的文件类型: {path} (仅支持 .xlsx / .csv / .zip)"
                )
            files.append(path)
        else:
            raise FileNotFoundError(f"路径不存在: {path}")

    unique: List[str] = []
    seen: set = set()
    for path in files:
        key = os.path.normcase(os.path.abspath(path))
        if key not in seen:
            seen.add(key)
            unique.append(path)
    unique.sort(key=os.path.getmtime)
    return unique


def read_xlsx(filepath: str) -> List[Dict[str, Any]]:
    """用 pandas 读取 xlsx, 返回 list of dict"""
    df = pd.read_excel(filepath, dtype=str)
    df = df.fillna("")
    df.columns = [str(c).strip() for c in df.columns]
    return df.to_dict(orient="records")


def _records_from_csv_bytes(data: bytes) -> List[Dict[str, Any]]:
    """把 CSV 字节按常见编码依次尝试解码, 返回 list of dict。"""
    for enc in CSV_ENCODINGS:
        try:
            df = pd.read_csv(io.BytesIO(data), dtype=str, encoding=enc)
        except (UnicodeDecodeError, UnicodeError):
            continue
        df = df.fillna("")
        df.columns = [str(c).strip() for c in df.columns]
        return df.to_dict(orient="records")
    # 最后兜底
    df = pd.read_csv(io.BytesIO(data), dtype=str, encoding="utf-8", errors="replace")
    df = df.fillna("")
    df.columns = [str(c).strip() for c in df.columns]
    return df.to_dict(orient="records")


def read_csv(filepath: str) -> List[Dict[str, Any]]:
    """用 pandas 读取 csv, 自动探测编码 (utf-8 → gbk 兜底), 返回 list of dict"""
    with open(filepath, "rb") as f:
        return _records_from_csv_bytes(f.read())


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


def read_table(filepath: str) -> List[Dict[str, Any]]:
    """按后缀/魔数读取 xlsx 或 csv, 返回 list of dict。"""
    if filepath.lower().endswith(".csv") and not _is_xlsx_file(filepath):
        return read_csv(filepath)
    return read_xlsx(filepath)


# ═══════════════════════════════════════════════════
# 原始账单展开 / 重命名 (预设 prepare_input 钩子)
# ═══════════════════════════════════════════════════

class InputPrepContext:
    """
    prepare_input(ctx) 钩子的上下文, 由 importer 在读取前构造。

    预设用它识别原始下载文件 (zip / 平台自定义命名)、选择正确的 CSV、
    读取少量数据判断日期区段, 并把内容写成规范文件名放入 input/。
    """

    def __init__(self, filepath: str):
        self.path = filepath
        self.filename = os.path.basename(filepath)

    # ── 读取 ──
    def read_table(self, path: Optional[str] = None) -> List[Dict[str, Any]]:
        """读取本地 xlsx / csv 为 list of dict。"""
        return read_table(path or self.path)

    def zip_entries(self, path: Optional[str] = None) -> List[str]:
        """列出 zip 内所有条目名。"""
        with zipfile.ZipFile(path or self.path) as zf:
            return zf.namelist()

    def read_zip_bytes(self, entry: str, path: Optional[str] = None) -> bytes:
        """读取 zip 内单个条目的原始字节。"""
        with zipfile.ZipFile(path or self.path) as zf:
            return zf.read(entry)

    def read_zip_table(
        self, entry: str, path: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """把 zip 内的 CSV 条目读成 list of dict。"""
        return _records_from_csv_bytes(self.read_zip_bytes(entry, path))

    # ── 写出规范化账单 ──
    def prepare_bytes(self, data: bytes, filename: str) -> str:
        """把内容写入 input/<filename> (原子替换), 返回规范化后的文件路径。"""
        os.makedirs(INPUT_DIR, exist_ok=True)
        dest = os.path.join(INPUT_DIR, filename)
        tmp = dest + ".tmp"
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, dest)
        return dest

    def prepare_file(self, src_path: str, filename: str) -> str:
        """把本地文件复制为 input/<filename>, 返回规范化后的文件路径。"""
        with open(src_path, "rb") as f:
            return self.prepare_bytes(f.read(), filename)


def normalize_input_file(
    filepath: str,
    archive_raw: bool = True,
    presets: Optional[List[Any]] = None,
    keep_source: bool = False,
) -> Optional[str]:
    """
    在读取前让预设展开原始账单 (zip / 平台导出命名), 并重命名为规范文件名。

    返回规范化后的文件路径; 没有预设声明 prepare_input 或未命中时返回 None
    (调用方按普通 csv/xlsx 处理)。原始文件默认移至 data/raw/ 留档,
    archive_raw=False (dry-run) 时保留在原处。

    keep_source=True (命令行指定 input/ 之外的路径) 时改为复制到 raw/,
    原位置文件保留, 由调用方在导入成功后决定是否删除。
    """
    filename = os.path.basename(filepath)
    preset_list = presets if presets is not None else load_all_presets()
    for mod in preset_list:
        hook = getattr(mod, "prepare_input", None)
        if not callable(hook):
            continue
        try:
            prepared = hook(InputPrepContext(filepath))
        except Exception as e:
            raise InputPrepError(
                f"预设 {get_preset_name(mod)} 展开 {filename} 失败: {e}"
            ) from e
        if not prepared:
            continue

        prepared = os.path.abspath(str(prepared))
        if os.path.abspath(filepath) == prepared:
            return prepared
        if archive_raw:
            _archive_raw_file(filepath, keep_source=keep_source)
        print(f"  [重命名] {filename} -> {os.path.basename(prepared)}", flush=True)
        return prepared
    return None


@dataclass
class PreparedInput:
    """一个待导入文件: path 为规范文件名, sources 为展开它的所有原始路径。"""

    path: str
    sources: List[str] = field(default_factory=list)


def prepare_input_files(
    files: List[str], archive_raw: bool = True, keep_source: bool = False
) -> List[PreparedInput]:
    """
    展开并规范化给定的原始账单, 返回待导入文件列表。

    两个原始文件展开成同一规范文件名时只导入一次 (内容以最后处理的为准),
    它们的来源路径都记在 sources 中, 供 --delete-source 清理。
    """
    os.makedirs(INPUT_DIR, exist_ok=True)
    preset_list = load_all_presets()
    prepared_list: List[PreparedInput] = []
    index: Dict[str, PreparedInput] = {}

    for path in files:
        try:
            prepared = normalize_input_file(
                path,
                archive_raw=archive_raw,
                presets=preset_list,
                keep_source=keep_source,
            )
        except InputPrepError as e:
            print(f"  [错误] {e}", flush=True)
            prepared = None

        target = prepared or path
        key = os.path.normcase(os.path.abspath(target))
        if key in index:
            if path not in index[key].sources:
                index[key].sources.append(path)
            continue

        item = PreparedInput(path=target, sources=[path])
        index[key] = item
        prepared_list.append(item)
    return prepared_list


def normalize_input_files(
    archive_raw: bool = True, files: Optional[List[str]] = None
) -> List[str]:
    """
    展开所有可识别的原始账单并返回待导入文件列表。

    files 省略时扫描 input/; 两个原始文件展开成同一规范文件名时只导入一次。
    保留旧接口, 需要来源信息 (--delete-source) 时用 prepare_input_files。
    """
    if files is None:
        files = scan_input_files()
    return [item.path for item in prepare_input_files(files, archive_raw=archive_raw)]


def _archive_raw_file(filepath: str, keep_source: bool = False) -> None:
    """
    把展开前的原始下载文件留档到 data/raw/ (同名覆盖)。

    keep_source=False 时移走原文件; keep_source=True 且文件在 input/ 之外时
    复制一份、原文件保留。input/ 内的文件始终移走 (input/ 是暂存区)。
    """
    os.makedirs(RAW_DIR, exist_ok=True)
    dest = os.path.join(RAW_DIR, os.path.basename(filepath))
    if os.path.exists(dest):
        os.remove(dest)
    if keep_source and not is_in_input_dir(filepath):
        shutil.copy2(filepath, dest)
    else:
        shutil.move(filepath, dest)


def discard_source_files(sources: List[str]) -> None:
    """
    导入成功后删除原位置的来源文件 (--delete-source)。

    input/ 内的文件已由归档移走, 跳过; 删除失败只提示, 不影响导入结果。
    """
    for path in sources:
        if is_in_input_dir(path):
            continue
        try:
            os.remove(path)
        except FileNotFoundError:
            continue
        except OSError as e:
            print(f"  [警告] 无法删除原文件 {path}: {e}", flush=True)
            continue
        print(f"  [删除原文件] {path}", flush=True)


def archive_raw_sources(item: PreparedInput, keep_source: bool = False) -> None:
    """
    导入成功后归档被 prepare_input 展开的原始下载文件。

    仅处理被展开的文件 (规范路径与来源路径不同): 原始文件在 input/ 内时移走,
    在外部时按 keep_source 决定复制或移动; 未展开的普通账单不复制到 raw/。
    """
    prepared_abs = os.path.abspath(item.path)
    for source in item.sources:
        if os.path.abspath(source) == prepared_abs:
            continue
        if os.path.isfile(source):
            _archive_raw_file(source, keep_source=keep_source)


def discard_prepared_input(item: PreparedInput) -> None:
    """
    导入失败时删除 prepare_input 生成的暂存规范文件, 原始来源文件保持原位不动。
    """
    prepared_abs = os.path.abspath(item.path)
    if prepared_abs in {os.path.abspath(source) for source in item.sources}:
        return
    if not is_in_input_dir(prepared_abs) or not os.path.isfile(prepared_abs):
        return
    try:
        os.remove(prepared_abs)
    except OSError:
        return
    print(
        f"  [清理] {os.path.basename(prepared_abs)} (导入失败, 保留原始文件)",
        flush=True,
    )


def move_failed_archive_to_input(filepath: str) -> Optional[str]:
    """
    重建时导入失败的归档文件退回 input/ 待修复 / 重新导入。

    同名文件已存在时追加序号, 不覆盖 input/ 中已有文件。
    返回退回后的路径; 源文件不存在或不在 archive/ 中时返回 None。
    """
    src = os.path.abspath(filepath)
    archive_abs = os.path.abspath(ARCHIVE_DIR)
    try:
        in_archive = os.path.commonpath([src, archive_abs]) == archive_abs
    except ValueError:
        in_archive = False
    if not in_archive or not os.path.isfile(src):
        return None

    os.makedirs(INPUT_DIR, exist_ok=True)
    base = os.path.basename(src)
    dest = os.path.join(INPUT_DIR, base)
    if os.path.exists(dest):
        stem, ext = os.path.splitext(base)
        seq = 1
        while True:
            candidate = os.path.join(INPUT_DIR, f"{stem}.{seq}{ext}")
            if not os.path.exists(candidate):
                dest = candidate
                break
            seq += 1
    shutil.move(src, dest)
    print(
        f"  [退回待导入] {base} -> input/{os.path.basename(dest)}",
        flush=True,
    )
    return dest


def parse_records_from_file(filepath: str) -> List[Dict[str, Any]]:
    """
    读取 xlsx / csv 并解析为标准记录 (token / 按次调用)。
    不涉及数据库写入, 纯解析; 积分记录不进 api_records, 见 parse_credit_records_from_file。

    zip 必须先由预设 prepare_input 展开; 未展开的压缩包直接拒绝。
    匹配流程:
      尝试平台预设 (presets/*.py)，匹配则按预设解析。
      未匹配到任何预设时抛出 NoPresetError（严格模式，拒绝导入）。
    """
    filename = os.path.basename(filepath)
    if filename.lower().endswith(".zip"):
        raise NoPresetError(
            f"\n  [拒绝] {filename}: 压缩包没有被任何预设展开。\n"
            f"     请在 presets/ 对应平台预设中实现 prepare_input(ctx)，"
            f"选择压缩包内的账单 CSV 并重命名。"
        )
    records = read_table(filepath)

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

    parsed = _parse_token_records(filename, records, preset, col_map)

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
        print(f"     tokens: {total_tokens:,}, 按次调用: {total_calls:,} 次, 金额: {total_cost:.2f}", flush=True)
    else:
        print(f"     tokens: {total_tokens:,}, 金额: {total_cost:.2f}", flush=True)

    return parsed


def _parse_token_records(filename: str, records: List[Dict[str, Any]], preset: Any,
                         col_map: Dict[str, str]) -> List[Dict[str, Any]]:
    """按预设把原始行解析为 token / 按次调用标准记录 (含 parse_row 拆行)。"""
    parsed: List[Dict[str, Any]] = []
    for row in records:
        entry: Dict[str, Any] = {}

        # 1. 列名映射提取字段 (含仅供内部算金额用的 _price)
        for field in STANDARD_FIELDS + TRANSIENT_FIELDS:
            original_col = col_map.get(field)
            if original_col:
                val = row.get(original_col, "")
                if field in ("cost", "_price"):
                    try:
                        val = float(str(val).replace(",", ""))
                    except (ValueError, TypeError):
                        val = 0.0
                elif field == "tokens":
                    try:
                        val = int(float(str(val).replace(",", "")))
                    except (ValueError, TypeError):
                        val = 0
            else:
                val = ""
                if field == "tokens":
                    val = 0
                elif field in ("cost", "_price"):
                    val = 0.0

            entry[field] = val

        # 2. 预设行级处理 (parse_row 可跳过、返回一条或返回多条记录)
        for row_result in _apply_preset_row(preset, row, entry):
            # 时间粒度统一为日期 (YYYY-MM-DD): 截断小时部分
            # 按天聚合, 跨天记录归入 bill_start 那天
            if row_result.get("bill_start"):
                row_result["bill_start"] = str(row_result["bill_start"])[:10]

            row_result["source_file"] = filename
            parsed.append(row_result)

    _post_process(parsed)
    return parsed


def parse_credit_records_from_file(filepath: str) -> List[Dict[str, Any]]:
    """
    解析账单中的积分行 (仅预设提供 build_credit_record 钩子的平台, 如 Workbuddy)。
    不读 / 不写 api_records; 返回 [{time, platform, project, model, credits, source_file}]。
    积分按小时 / 日粒度保留在 time 中, 同一文件内同 key 合并求和。
    """
    filename = os.path.basename(filepath)
    if filename.lower().endswith(".zip"):
        return []
    records = read_table(filepath)
    if not records:
        return []
    headers = list(records[0].keys())
    preset = detect_preset(filename, headers)
    if preset is None:
        return []
    build_credit = getattr(preset, "build_credit_record", None)
    if not callable(build_credit):
        return []
    col_map = apply_column_mapping(preset.COLUMN_MAPPING, headers)
    defaults = getattr(preset, "DEFAULTS", {})
    merged: Dict[tuple, Dict[str, Any]] = {}
    order: List[tuple] = []
    for row in records:
        entry: Dict[str, Any] = {
            field: (row.get(col_map[field], "") if col_map.get(field) else "")
            for field in STANDARD_FIELDS
        }
        for field, value in defaults.items():
            if entry.get(field, "") in ("", None):
                entry[field] = value
        entry["source_file"] = filename
        credit = build_credit(row, entry)
        if not credit:
            continue
        if abs(float(credit.get("credits", 0.0) or 0.0)) < 1e-12:
            continue
        key = (credit["time"], credit["platform"], credit["project"], credit["model"])
        if key in merged:
            merged[key]["credits"] += float(credit["credits"])
        else:
            merged[key] = credit
            order.append(key)
    credits = [merged[k] for k in order]
    if credits:
        print(
            f"     积分: {len(credits)} 条, 合计 {sum(c['credits'] for c in credits):.2f}"
            f" (写入独立积分库, 不进 api_records)",
            flush=True,
        )
    return credits


def parse_file_with_credits(filepath: str):
    """返回 (token 记录, 积分记录); 积分解析在无积分预设时为空列表。"""
    records = parse_records_from_file(filepath)
    credits = parse_credit_records_from_file(filepath)
    return records, credits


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
            # source_file 合并去重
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
    2. parse_row() 自定义解析 (如定义, 返回 None 跳过, 返回 dict 得到一条记录,
       返回 dict 列表则可把一行拆成多条记录)
    3. TYPE_MAP 类型翻译
    4. COMPUTED 计算字段
    5. MODEL_MAP 模型名归一化

    返回处理后的记录列表 (过滤/跳过时为空列表)。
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
            return []  # 跳过此行
        items = result if isinstance(result, list) else [result]
    else:
        items = [entry]

    processed = []
    for item in items:
        if not isinstance(item, dict):
            continue

        # 一行拆多条时, 新构造的条目可能没带上固定值, 这里补齐
        for field, value in getattr(preset, "DEFAULTS", {}).items():
            if item.get(field, "") in ("", None):
                item[field] = value

        # 计量单位: 预设可在 parse_row 中标记 call (按次), 其余一律按 token。
        # 按次计费行的 cost 由 parse_row 自行算好, 不走下面的 COMPUTED
        # (COMPUTED 的换算基于 tokens, 对按次计费不适用)。
        item["unit"] = normalize_unit(item.get("unit"))

        # 3. 类型翻译
        typ = item.get("type", "")
        tl = getattr(preset, "TYPE_MAP", {}).get(typ)
        if tl:
            item["type"] = tl

        # 4. 计算字段 (仅 token 计量)
        if item["unit"] != UNIT_CALL:
            apply_computed_fields(getattr(preset, "COMPUTED", {}), item)

        # 5. 模型名归一化
        raw_model = item.get("model", "")
        if raw_model:
            model_map = get_model_map(preset)
            item["model"] = model_map.get(raw_model, raw_model)

        processed.append(item)

    return processed


def _post_process(records: List[Dict[str, Any]]):
    """
    解析后的后处理:
    1. 清除仅供预设内部算金额用的中间字段 (如 _price)
    2. 过滤空记录 (无 tokens 且无费用)

    注意: 负费用 (退款/对冲) 记录会被保留, 不计入过滤。
    """
    for entry in records:
        for field in TRANSIENT_FIELDS:
            entry.pop(field, None)

    # 过滤: 仅丢弃 无 tokens 且无费用 的空记录
    before = len(records)
    records[:] = [
        r for r in records
        if int(r.get("tokens", 0) or 0) != 0 or abs(float(r.get("cost", 0.0) or 0.0)) > 1e-9
    ]
    filtered = before - len(records)
    if filtered:
        print(f"     过滤: {filtered} 条（无 tokens 且无费用）", flush=True)


def retire_archive_file(filename: str) -> Optional[str]:
    """
    把 archive/ 下不再被引用的旧账单移到 old/ 留档。

    目标同名旧文件已存在时追加序号 (name.1.ext, name.2.ext ...),
    避免覆盖更早的历史版本。返回移出后的路径; archive/ 中没有该文件时返回 None。
    """
    src = os.path.join(ARCHIVE_DIR, os.path.basename(filename))
    if not os.path.isfile(src):
        return None
    os.makedirs(OLD_DIR, exist_ok=True)
    base = os.path.basename(src)
    dest = os.path.join(OLD_DIR, base)
    if os.path.exists(dest):
        stem, ext = os.path.splitext(base)
        seq = 1
        while True:
            candidate = os.path.join(OLD_DIR, f"{stem}.{seq}{ext}")
            if not os.path.exists(candidate):
                dest = candidate
                break
            seq += 1
    shutil.move(src, dest)
    print(f"  [移出旧账单] {base} -> {os.path.basename(dest)}", flush=True)
    return dest


def archive_file(filepath: str, keep_source: bool = False) -> str:
    """
    将文件归档到 archive/ 目录。
    保持原文件名不变；若 archive/ 中已有同名文件，先把旧文件移入 old/ 留档。

    keep_source=False 时移走文件; keep_source=True 且文件在 input/ 之外时
    复制一份、原文件保留 (命令行指定路径的默认行为)。
    返回归档后的文件名。
    """
    os.makedirs(ARCHIVE_DIR, exist_ok=True)
    dest_name = os.path.basename(filepath)
    dest = os.path.join(ARCHIVE_DIR, dest_name)
    if os.path.abspath(filepath) != os.path.abspath(dest) and os.path.exists(dest):
        retire_archive_file(dest_name)
    if keep_source and not is_in_input_dir(filepath):
        shutil.copy2(filepath, dest)
    else:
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
    db: Database,
    filepath: str,
    dry_run: bool = False,
    replace_lower: bool = False,
    keep_source: bool = False,
    manage_files: bool = True,
    credit_db: Optional[CreditDatabase] = None,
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

    keep_source=True 时归档用复制, 原位置文件保留 (命令行传入外部路径时使用,
    删除由调用方在成功后决定)。

    manage_files=False 用于原地重建: 只读文件、写数据库, 不展开重命名、不归档、
    不把不再引用的旧归档移入 old/ (数据库清空重导时, 磁盘上的归档保持原样)。

    credit_db: 可选积分库 (Workbuddy 等带积分列的账单)。传入时把解析出的积分记录
    按同一替换 / 合并规则写入独立积分库 (与主库两本书各自提交, 语义与主库一致);
    主库仍只写 token + 等价费用, 不含积分字段。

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
        "credits":    int,         # 写入积分库的积分行数
    }
    """
    # 原始账单 (zip / 平台导出命名) 先展开并重命名, 再按规范文件名导入
    if manage_files:
        filepath = normalize_input_file(
            filepath, archive_raw=not dry_run, keep_source=keep_source
        ) or filepath
    filename = os.path.basename(filepath)
    records, credit_records = parse_file_with_credits(filepath)

    if not records and not credit_records:
        if not dry_run and manage_files:
            archive_file(filepath, keep_source=keep_source)
        return {
            "filename": filename, "platforms": [], "date_range": None,
            "replaced": [], "merged": [], "records": 0, "deleted": 0,
            "written": 0, "kept": 0, "credits": 0,
        }

    platforms = sorted({
        p for p in (r.get("platform", "") for r in records + credit_records) if p
    })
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
            "deleted": 0, "written": 0, "kept": 0, "credits": len(credit_records),
        }

    result = db.merge_import(
        records,
        full_replace_files=replaced,
        partial_merge_files=merged,
        prefer_new=replace_lower,
    )
    # 积分记录写独立积分库: 同一份账单的重叠判定与主库一致 (同一 new_range)
    credits_written = 0
    if credit_db is not None and credit_records:
        credit_overlapped = credit_db.find_overlapping_source_files(platforms, new_range)
        credit_replaced, credit_merged = _split_overlaps(new_range, credit_overlapped)
        credit_result = credit_db.merge_import(
            credit_records,
            full_replace_files=credit_replaced,
            partial_merge_files=credit_merged,
            prefer_new=replace_lower,
        )
        credits_written = credit_result["written"]
    # 不再被任何贡献明细引用的旧账单 (整份替换, 或部分合并后旧贡献已全部让位)
    # 从 archive/ 移入 old/ 留档; 仍承载数据的旧账单继续留在 archive/
    if manage_files:
        active_sources = set(db.list_source_files())
        if credit_db is not None:
            active_sources |= set(credit_db.list_source_files())
        for old_name in dict.fromkeys(replaced + merged):
            if old_name not in active_sources:
                retire_archive_file(old_name)
    _print_kept(result["kept_rows"])
    if manage_files:
        archive_file(filepath, keep_source=keep_source)

    return {
        "filename": filename, "platforms": platforms, "date_range": new_range,
        "replaced": replaced, "merged": merged, "records": len(records),
        "deleted": result["deleted"], "written": result["written"],
        "kept": result["kept"], "credits": credits_written,
    }


def process_single_file(
    db: Database, filepath: str, keep_source: bool = False,
    credit_db: Optional[CreditDatabase] = None,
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
    filepath = normalize_input_file(
        filepath, archive_raw=False, keep_source=keep_source
    ) or filepath
    filename = os.path.basename(filepath)

    # 空文件直接归档
    records, credit_records = parse_file_with_credits(filepath)
    if not records and not credit_records:
        archive_file(filepath, keep_source=keep_source)
        return {
            "filename": filename,
            "new_count": 0, "merge_count": 0, "same_count": 0,
            "conflicts": [], "_credit_records": [],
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
        "_credit_records": credit_records,
    }


def commit_import(
    db: Database,
    filepath: str,
    file_result: Dict[str, Any],
    force_overwrite_conflicts: bool = False,
    overwrite_rows: Optional[List[Dict[str, Any]]] = None,
    keep_source: bool = False,
    credit_db: Optional[CreditDatabase] = None,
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

    # 积分记录写独立积分库 (旧 --legacy 流程: 同文件重导覆盖, 覆盖范围整份替换)
    credit_records = file_result.get("_credit_records") or []
    if credit_db is not None and credit_records:
        platforms = sorted({
            r.get("platform", "") for r in credit_records if r.get("platform")
        })
        new_range = parse_file_date_range(os.path.basename(filepath))
        overlapped = credit_db.find_overlapping_source_files(platforms, new_range)
        replaced, merged = _split_overlaps(new_range, overlapped)
        credit_db.merge_import(
            credit_records, full_replace_files=replaced,
            partial_merge_files=merged, prefer_new=True,
        )

    # 归档
    archive_file(filepath, keep_source=keep_source)
    return written
