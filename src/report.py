"""
APILedger - HTML 报告生成器

从数据库提取数据，生成自包含的 HTML 报告文件：
  - 通用账单报告 report.html: 全部平台按 RMB 结算口径 (WorkBuddy 用等价账单),
    不读取、不展示积分;
  - WorkBuddy 专题报告 workbuddy_report.html: 仅 WorkBuddy 的 Token / 等价花费 /
    积分分析, 在开启 --workbuddy-report 时与通用报告一起生成。
每份报告都包含汇总卡片、ECharts 交互图表与可筛选 / 排序 / 翻页的明细表,
全部聚合在前端按当前筛选实时重算。

每份报告各生成一个 .html 文件，用浏览器打开，无需服务器。
数据以 JSON 内嵌在页面中，所有聚合计算在前端完成。
模板 (report_template.html) 只放 HTML/CSS 与数据占位, 前端逻辑在 report.js,
生成时注入 __REPORT_JS__ 占位符, 产物仍是单文件。
"""

import json
import os
import urllib.request
from datetime import datetime
from typing import Any, Dict, List, Optional

from db import Database
from credit_db import CreditDatabase
from models import UNIT_CALL, normalize_unit
from paths import (
    ARCHIVE_DIR, CACHE_DIR, COMMON_REPORT_JS_PATH, CREDIT_DB_PATH, DATA_DIR,
    ECHARTS_PATH, PROJECT_MAP_PATH, RAW_DIR, REPORT_JS_PATH, TEMPLATE_PATH,
    WORKBUDDY_REPORT_JS_PATH, WORKBUDDY_TEMPLATE_PATH,
)

# 报告属于用户数据, 与 input/archive/数据库同放 data/, 固定文件名, 重新生成即覆盖
REPORT_FILENAME = "report.html"
WORKBUDDY_REPORT_FILENAME = "workbuddy_report.html"
WORKBUDDY_PLATFORM = "Workbuddy"

ECHARTS_CDN = "https://cdn.jsdelivr.net/npm/echarts@5/dist/echarts.min.js"

# 主题色
CHART_COLORS = [
    "#1f538d", "#2fa572", "#e8a838", "#c0392b",
    "#8e44ad", "#16a085", "#2980b9", "#d35400",
    "#27ae60", "#f39c12", "#7f8c8d", "#2c3e50",
]

# 暗色主题的系列配色: 与浅色同色序 (同一模型两种主题下颜色含义一致), 整体提亮以适配深底
CHART_COLORS_DARK = [
    "#5b9bd5", "#3fbf8a", "#f0b445", "#e5736a",
    "#b07fd8", "#2ec4a6", "#4aa8e0", "#e88a4a",
    "#4dd18a", "#f5c542", "#9aa5b1", "#a8b8cc",
]

# 主题配色单一来源: 模板的 CSS 变量与注入页面的图表 PALETTE 都从 THEMES 生成,
# 避免 report_template.html / report.js 里各写一份同色值、改一处忘另一处。
# CSS 变量名 = token 名 (不含 -- 前缀); 其余 token 供图表配色与 ECharts 主题派生使用。
CSS_VAR_TOKENS = [
    "primary", "accent", "secondary", "bg", "card", "field", "border",
    "text", "muted", "empty", "thead", "hover", "row-hover",
    "btn2-bg", "btn2-text", "warn",
]

THEMES = {
    "light": {
        "primary": "#1f538d", "accent": "#1f538d", "secondary": "#2fa572",
        "bg": "#f4f6f9", "card": "#ffffff", "field": "#ffffff",
        "border": "#e3e6ea", "text": "#1a1a1a", "muted": "#6b7280",
        "empty": "#9ca3af", "thead": "#f9fafb", "hover": "#eef1f4",
        "row-hover": "#f8fafc", "btn2-bg": "#e5e7eb", "btn2-text": "#374151",
        "series": CHART_COLORS,
        "call": "#8e44ad",
        "bucket-cache": "#16a085",
        "warn": "#e8a838",
        "tip-muted": "#d1d5db",
        "label": "inherit",     # 浅色图内数值标注沿用 ECharts 默认色
    },
    "dark": {
        "primary": "#2f6ca8", "accent": "#7fb3e0", "secondary": "#3fbf8a",
        "bg": "#12151b", "card": "#1b1f27", "field": "#232a34",
        "border": "#2c3340", "text": "#e5e7eb", "muted": "#9ca3af",
        "empty": "#7d8794", "thead": "#22262f", "hover": "#2b323d",
        "row-hover": "#212630", "btn2-bg": "#2c3340", "btn2-text": "#d1d5db",
        "series": CHART_COLORS_DARK,
        "call": "#b07fd8",
        "bucket-cache": "#2ec4a6",
        "warn": "#f0b445",
        "tip-muted": "#9ca3af",
        "label": "#e5e7eb",     # 暗色图内数值标注显式用浅色
        "tooltip-bg": "rgba(24,28,34,0.95)",
    },
}


def _css_vars(theme: Dict[str, Any]) -> str:
    """由主题 token 生成一组 CSS 自定义属性声明 (写入模板占位符)"""
    return " ".join(f"--{k}: {theme[k]};" for k in CSS_VAR_TOKENS)


def _chart_palette(theme: Dict[str, Any]) -> Dict[str, Any]:
    """由主题 token 生成前端图表用的 PALETTE 条目 (与 CSS 变量同源)"""
    palette: Dict[str, Any] = {
        "canvas": theme["card"],
        "series": theme["series"],
        "cost": theme["accent"],
        "tokens": theme["secondary"],
        "call": theme["call"],
        "bucket": {
            "缓存输入": theme["bucket-cache"],
            "输入": theme["accent"],
            "输出": theme["warn"],
        },
        "warn": theme["warn"],
        "note": theme["muted"],
        "tipMuted": theme["tip-muted"],
        "label": theme["label"],
        # 供 ECharts 主题派生: 轴线/刻度取 border, 轴文字/网格线取 muted, 图例与 tooltip 文字取 text
        "border": theme["border"],
        "muted": theme["muted"],
        "text": theme["text"],
    }
    if "tooltip-bg" in theme:
        palette["tooltipBg"] = theme["tooltip-bg"]
    return palette


def _chart_palettes() -> Dict[str, Dict[str, Any]]:
    """浅色/暗色两套图表配色 (注入模板的 const PALETTE)"""
    return {name: _chart_palette(theme) for name, theme in THEMES.items()}


# ═══════════════════════════════════════════════════
# 自定义项目映射 (data/project_map.json)
# ═══════════════════════════════════════════════════

def _load_project_map(path: str = "") -> Dict[str, Optional[str]]:
    """
    读取用户自定义项目映射: 原始项目名 -> 报告展示名, 或 None (隐藏该项目)。

    文件不存在返回空映射; 文件格式错误或含非法条目时打印提示并忽略,
    不影响报告生成。映射只作用于报告展示层, 不修改数据库中的原始项目名。
    值写 JSON null 表示隐藏该原始项目的全部记录 (不显示、不计入汇总)。
    """
    path = path or PROJECT_MAP_PATH
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except Exception as e:
        print(f"  [报告] 项目映射读取失败, 已忽略: {e}", flush=True)
        return {}
    if not isinstance(raw, dict):
        print("  [报告] 项目映射格式应为 JSON 对象 {原始项目: 展示项目}, 已忽略", flush=True)
        return {}

    mapping: Dict[str, Optional[str]] = {}
    for key, value in raw.items():
        # 以下划线开头的键视为注释/示例 (JSON 不支持注释), 不参与映射
        if isinstance(key, str) and key.strip().startswith("_"):
            continue
        if isinstance(key, str) and key.strip():
            if value is None:
                mapping[key.strip()] = None       # null = 隐藏该原始项目
            elif isinstance(value, str) and value.strip():
                mapping[key.strip()] = value.strip()
            else:
                print(f"  [报告] 忽略无效项目映射项: {key!r} -> {value!r}", flush=True)
        else:
            print(f"  [报告] 忽略无效项目映射项: {key!r} -> {value!r}", flush=True)
    return mapping


# ═══════════════════════════════════════════════════
# 数据提取
# ═══════════════════════════════════════════════════

def _merge_source_files(*values: str) -> str:
    """把多行的来源文件列合并成去重、保序的逗号列表"""
    names = []
    for value in values:
        for name in str(value or "").split(","):
            name = name.strip()
            if name and name not in names:
                names.append(name)
    return ",".join(names)


def _merge_report_records(records: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    合并映射后 key 相同的报告记录 (tokens / 费用累加, 来源文件去重合并)。

    项目映射可能把多个原始项目归到同一个展示名, 映射后这些行在报告里
    属于同一条明细, 必须重新聚合, 否则历史记录明细表和记录数会出现重复行。
    """
    merged: Dict[tuple, Dict[str, Any]] = {}
    for record in records:
        key = (
            record["bill_start"], record["platform"], record["project"],
            record["model"], record["type"], record["unit"],
        )
        existing = merged.get(key)
        if existing is None:
            merged[key] = dict(record)
            continue
        existing["tokens"] += record["tokens"]
        existing["cost"] += record["cost"]
        existing["source_file"] = _merge_source_files(
            existing["source_file"], record["source_file"]
        )
    return list(merged.values())


def _load_workbuddy_credits(
    credit_db: Optional[CreditDatabase],
    project_map: Optional[Dict[str, Optional[str]]] = None,
) -> Dict[str, Any]:
    """
    读取 WorkBuddy 独立积分库 (仅供 WorkBuddy 专题报告), 输出 DATA.workbuddyCredits:
      { enabled: bool, records: [{date, platform, project, model, credits, source_file}] }

    积分库缺失/为空时 records 为空列表, 报告仍可生成。
    日期按需聚合到日 (小时级 time 截断到 YYYY-MM-DD, 同日同模型合并)。
    只保留 WorkBuddy 平台的积分行; 通用报告不调用本函数, 不读取积分库。
    """
    opened_here = False
    if credit_db is None:
        path = CREDIT_DB_PATH
        if not os.path.isfile(path):
            return {"enabled": True, "records": []}
        credit_db = CreditDatabase(path)
        credit_db.connect()
        opened_here = True
    if project_map is None:
        project_map = _load_project_map()
    try:
        rows = credit_db.get_all()
    finally:
        if opened_here:
            credit_db.close()

    merged: Dict[tuple, Dict[str, Any]] = {}
    for r in rows:
        if r.get("platform", "") != WORKBUDDY_PLATFORM:
            continue
        date = str(r.get("time", ""))[:10]
        if not date:
            continue
        raw_project = r.get("project", "")
        project = project_map.get(raw_project, raw_project)
        if project is None:
            continue  # 项目被 null 隐藏: 积分记录也不进入报告
        key = (date, r.get("platform", ""), project, r.get("model", ""))
        existing = merged.get(key)
        if existing is None:
            merged[key] = {
                "date": date,
                "platform": r.get("platform", ""),
                "project": project,
                "model": r.get("model", ""),
                "credits": float(r.get("credits", 0.0) or 0.0),
                "source_file": r.get("source_file", ""),
            }
        else:
            existing["credits"] += float(r.get("credits", 0.0) or 0.0)
            existing["source_file"] = _merge_source_files(
                existing["source_file"], r.get("source_file", "")
            )
    records = sorted(
        merged.values(),
        key=lambda x: (x["date"], x["platform"], x["project"], x["model"]),
    )
    return {"enabled": True, "records": records}


def _collect_mapped_records(
    db: Database, project_map: Dict[str, Optional[str]]
) -> tuple:
    """从主库取全量明细, 应用项目映射并重新聚合。

    返回 (records, mapped_count, hidden_count); 映射后同 key 的明细合并为一条。
    """
    records = db.get_all(order_by="date DESC")
    raw_records = []
    mapped_count = 0
    hidden_count = 0
    for r in records:
        raw_project = r.get("project", "")
        project = project_map.get(raw_project, raw_project)
        if project is None:
            hidden_count += 1
            continue
        if project != raw_project:
            mapped_count += 1
        raw_records.append({
            "bill_start": r.get("date", "") or r.get("bill_start", ""),
            "platform": r.get("platform", ""),
            "project": project,
            "model": r.get("model", ""),
            "type": r.get("type", ""),
            "tokens": int(r.get("tokens", 0) or 0),
            "cost": float(r.get("cost", 0.0) or 0.0),
            "unit": normalize_unit(r.get("unit")),
            "source_file": r.get("source_file", ""),
        })
    # 映射后重新聚合: 多个原始项目映射到同一展示名时, 同 key 行合并为一条
    return _merge_report_records(raw_records), mapped_count, hidden_count


def _print_project_mapping(
    project_map: Dict[str, Optional[str]], mapped_count: int, hidden_count: int
) -> None:
    if not project_map:
        return
    message = (
        f"  [报告] 已应用项目映射: {len(project_map)} 条规则, "
        f"影响 {mapped_count} 条记录"
    )
    if hidden_count:
        message += f", 隐藏 {hidden_count} 条记录"
    print(message, flush=True)


def _build_report_data(db: Database) -> Dict[str, Any]:
    """
    通用报告数据: 全平台明细 + 汇总; 不读取、不注入积分库。

    只输出全量明细 records + 一个全库兜底 summary;
    所有维度聚合 (趋势 / 平台 / 模型 / 类型) 由前端按筛选结果实时计算。
    单价不入库, 由前端按 金额/用量 实时折算。
    """
    project_map = _load_project_map()
    raw_records, mapped_count, hidden_count = _collect_mapped_records(db, project_map)

    summary = {
        "record_count": len(raw_records),
        # 总 Tokens 只统计 token 计量行; 按次计费行存的是次数, 不混入
        "total_tokens": sum(
            int(r.get("tokens", 0) or 0)
            for r in raw_records if normalize_unit(r.get("unit")) != UNIT_CALL
        ),
        "total_cost": round(sum(float(r.get("cost", 0.0) or 0.0) for r in raw_records), 2),
        "model_count": len(set(
            r.get("model", "") for r in raw_records
            if r.get("model") and normalize_unit(r.get("unit")) != UNIT_CALL
        )),
        "platform_count": len(set(r.get("platform", "") for r in raw_records if r.get("platform"))),
    }
    dates = [str(r.get("bill_start", ""))[:10] for r in raw_records]
    if dates:
        summary["date_min"] = min(dates)
        summary["date_max"] = max(dates)
    else:
        summary["date_min"] = summary["date_max"] = ""

    _print_project_mapping(project_map, mapped_count, hidden_count)

    return {"summary": summary, "records": raw_records}


def _build_workbuddy_report_data(
    db: Database,
    credit_db: Optional[CreditDatabase] = None,
) -> Dict[str, Any]:
    """
    WorkBuddy 专题报告数据: 仅 WorkBuddy 的 token 明细 + 按日聚合的积分记录。

    项目映射与通用报告一致 (隐藏项目同时从明细和积分中排除)。
    积分不与 token 明细混存在 records 中 (积分是独立库)。
    """
    project_map = _load_project_map()
    raw_records, _, _ = _collect_mapped_records(db, project_map)
    wb_records = [
        r for r in raw_records
        if r.get("platform") == WORKBUDDY_PLATFORM
        and normalize_unit(r.get("unit")) != UNIT_CALL
    ]
    return {
        "records": wb_records,
        "workbuddyCredits": _load_workbuddy_credits(credit_db, project_map),
    }


# ═══════════════════════════════════════════════════
# ECharts 引入 (内联优先, CDN 兜底)
# ═══════════════════════════════════════════════════

def _echarts_script_tag() -> str:
    """
    返回 echarts 的 <script> 标签。

    策略: 本地已有 echarts.min.js → 内容内联进 HTML (真正单文件自包含);
          否则尝试下载到本地一次; 下载失败 → 改用 CDN 引用。
    """
    if os.path.exists(ECHARTS_PATH):
        with open(ECHARTS_PATH, "r", encoding="utf-8", errors="replace") as f:
            return "<script>\n" + f.read() + "\n</script>"

    # 尝试下载到本地
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        print("  [报告] 下载 echarts.min.js (首次使用)...", flush=True)
        urllib.request.urlretrieve(ECHARTS_CDN, ECHARTS_PATH)
        with open(ECHARTS_PATH, "r", encoding="utf-8", errors="replace") as f:
            return "<script>\n" + f.read() + "\n</script>"
    except Exception as e:
        print(f"  [报告] 下载 echarts 失败, 改用 CDN: {e}", flush=True)
        return f'<script src="{ECHARTS_CDN}"></script>'


# ═══════════════════════════════════════════════════
# 报告生成
# ═══════════════════════════════════════════════════

def _read_text(path: str) -> str:
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


def _latest_source_mtime(source_files: List[str]) -> Optional[float]:
    """当前仍被引用的来源账单文件的最新 mtime。

    归档 / 原始文件用 shutil.copy2 或 move 保存, 保留源文件修改时间;
    找不到文件时返回 None。
    """
    latest = None
    for name in source_files or []:
        base = os.path.basename(str(name or ""))
        if not base:
            continue
        for directory in (ARCHIVE_DIR, RAW_DIR):
            path = os.path.join(directory, base)
            if not os.path.isfile(path):
                continue
            try:
                mtime = os.path.getmtime(path)
            except OSError:
                break
            if latest is None or mtime > latest:
                latest = mtime
            break
    return latest


def _infer_bill_last_updated(
    source_files: List[str],
    fallback_paths: Optional[List[str]] = None,
) -> str:
    """推断「账单最后更新」时间: 有效来源文件最新 mtime, 回退到数据库文件 mtime。

    不记录报告生成时间, 因此 --report-only 不会改变展示值; 无可用时间返回空串。
    """
    latest = _latest_source_mtime(source_files)
    if latest is None:
        for path in fallback_paths or []:
            if not path or not os.path.isfile(path):
                continue
            try:
                mtime = os.path.getmtime(path)
            except OSError:
                continue
            if latest is None or mtime > latest:
                latest = mtime
    if latest is None:
        return ""
    try:
        return datetime.fromtimestamp(latest).astimezone().strftime("%Y-%m-%d %H:%M")
    except (OSError, OverflowError, ValueError):
        return ""


def _render_report_html(
    template_path: str,
    page_js_path: str,
    data: Dict[str, Any],
    bill_last_updated: str = "",
) -> str:
    """把数据 / 公共 JS / 页面 JS / 主题配色注入模板, 生成单文件自包含 HTML。"""
    echarts_tag = _echarts_script_tag()
    html = _read_text(template_path)
    # 先注入外置 JS, 再替换其余占位符 (JS 内不再有占位符, 顺序仅防误替换)
    html = html.replace("__REPORT_COMMON_JS__", _read_text(COMMON_REPORT_JS_PATH))
    html = html.replace("__REPORT_JS__", _read_text(page_js_path))
    html = html.replace("__DATA_JSON__", json.dumps(data, ensure_ascii=False))
    html = html.replace("__CHART_COLORS__", json.dumps(CHART_COLORS, ensure_ascii=False))
    html = html.replace("__CHART_COLORS_DARK__", json.dumps(CHART_COLORS_DARK, ensure_ascii=False))
    html = html.replace("__THEME_CSS_LIGHT__", _css_vars(THEMES["light"]))
    html = html.replace("__THEME_CSS_DARK__", _css_vars(THEMES["dark"]))
    html = html.replace("__PALETTE__", json.dumps(_chart_palettes(), ensure_ascii=False))
    html = html.replace("__ECHARTS_TAG__", echarts_tag)
    html = html.replace("__BILL_LAST_UPDATED__", bill_last_updated or "—")
    return html


def build_html(db: Database) -> str:
    """生成通用账单报告 HTML (全平台 RMB 口径, 不读取积分库, 不含积分内容)"""
    last_updated = _infer_bill_last_updated(
        db.list_source_files(), [db.db_path]
    )
    return _render_report_html(
        TEMPLATE_PATH, REPORT_JS_PATH, _build_report_data(db), last_updated
    )


def build_workbuddy_html(
    db: Database,
    credit_db: Optional[CreditDatabase] = None,
) -> str:
    """生成 WorkBuddy 专题报告 HTML"""
    source_files = db.list_source_files()
    fallback_paths = [db.db_path]
    if credit_db is not None:
        source_files += credit_db.list_source_files()
        fallback_paths.append(credit_db.db_path)
    last_updated = _infer_bill_last_updated(source_files, fallback_paths)
    return _render_report_html(
        WORKBUDDY_TEMPLATE_PATH, WORKBUDDY_REPORT_JS_PATH,
        _build_workbuddy_report_data(db, credit_db=credit_db),
        last_updated,
    )


def export_report(
    db: Database,
    output_path: str = "",
) -> str:
    """
    生成通用账单报告文件并写入磁盘, 返回文件绝对路径。
    默认写到 data/report.html (固定文件名, 重新生成即覆盖)。
    """
    os.makedirs(DATA_DIR, exist_ok=True)
    path = output_path or os.path.join(DATA_DIR, REPORT_FILENAME)
    with open(path, "w", encoding="utf-8") as f:
        f.write(build_html(db))
    return os.path.abspath(path)


def export_workbuddy_report(
    db: Database,
    output_path: str = "",
    credit_db: Optional[CreditDatabase] = None,
) -> str:
    """
    生成 WorkBuddy 专题报告文件并写入磁盘, 返回文件绝对路径。
    默认写到 data/workbuddy_report.html (固定文件名, 重新生成即覆盖)。
    仅在开启 WorkBuddy 专题报告时调用; 通用报告不会读取积分库。
    """
    os.makedirs(DATA_DIR, exist_ok=True)
    path = output_path or os.path.join(DATA_DIR, WORKBUDDY_REPORT_FILENAME)
    with open(path, "w", encoding="utf-8") as f:
        f.write(build_workbuddy_html(db, credit_db=credit_db))
    return os.path.abspath(path)
