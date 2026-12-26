"""Paratera 账单导入预设。

真实账单列: 资源名称, 资源ID, 计费方式, 资源类型, 模型, 规格, 站点,
交易类型, 交易时间, 账单开始时间, 账单结束时间, 服务费(元), 费用(元), 结算状态

关键点:
  - type 和 tokens 合并在同一单元格, 需单格解析, 兼容两种格式:
      旧版 (2026-07 及以前): "输入:52,110tokens" / "输出:..." / "缓存输入:..."
      新版 (2026-08 起):    "文本输入:61,444tokens" / "文本输出:..." / "缓存输入:..."
  - 该列 2026-10 起由 "配置描述" 更名为 "规格", 两版表头都要兼容 (见 DESC_COLUMNS)
  - 只导入 "结算状态" 为 "已结算" 的行; "未结算" / "结算中" 金额为 0,
    提前导入会把 token 计入用量、拉低均价, 等平台结算后由新账单重新导入
  - 无 platform 列, 默认填 Paratera
  - 金额在 "费用(元)" 列
"""

import re

from presets import bill_date_bounds, build_canonical_filename

# 文件名关键词
MATCH_FILENAME = ["paratera"]

# 平台后台导出的原始文件名关键词 (中文导出名, 不含 "paratera")
# 命中后由 prepare_input 展开并重命名为 paratera_<起>_<止>.csv
RAW_FILENAME_KEYWORDS = ("明细账单", "按扣费周期")

# 表头关键词: 只取新旧账单都有的稳定列。
# 2026-10 起明细列由 "配置描述" 改名为 "规格", 不能写进这里, 否则旧账单匹配不上预设。
MATCH_HEADERS = ["资源名称", "费用(元)"]

# 列名 → 标准字段关键词映射
COLUMN_MAPPING = {
    "bill_start": ["账单开始时间"],
    "project":    ["资源名称"],
    "model":      ["模型"],
    "cost":       ["费用(元)"],
}

# 固定值填充
DEFAULTS = {"platform": "Paratera"}

# type 翻译: 配置描述中的原始值 → 标准中文 (标准 type 仅三种: 输入/输出/缓存输入)
# 2026-08 账单改版, token 类型细分, 按单价归并到等价的标准类型:
#   文本输入/图片输入 ¥3 = 输入, 文本输出/图片输出/缓存输出 ¥9 = 输出
# 视频输入/输出按 "个" 计费且免费 (¥0), DESC_RE 不匹配 tokens 单位, parse_row 自然跳过
# 缓存存储 (免费, cost=0) 在 parse_row 中跳过, 不导入
TYPE_MAP = {
    "输入":     "输入",
    "输出":     "输出",
    "文本输入": "输入",
    "文本输出": "输出",
    "图片输入": "输入",
    "图片输出": "输出",
    "缓存输出": "输出",
    "缓存输入": "缓存输入",
}

# 需要跳过的 type 原始值
SKIP_TYPES = {"缓存存储"}

# 只有该状态的行才计入统计; 账单没有 "结算状态" 列时按已结算处理
SETTLED_STATUS = "已结算"

# 模型名映射
MODEL_MAP = {
    "DeepSeek-V4-Flash": "DeepSeek-V4-Flash",
    "DeepSeek-V4-Pro":   "DeepSeek-V4-Pro",
    "DeepSeek-V4.1-Flash": "DeepSeek-V4.1-Flash",
    "DeepSeek-V4.1-Flash-1017": "DeepSeek-V4.1-Flash-1017",
    "GLM-5":             "GLM-5",
    "Hy4-Flash":         "HY-4-Flash",
    "Hy4.1-Flash":       "Hy-4.1-Flash",
    "Kimi-K2.5":         "Kimi-K2.5",
    "Qwen3.5-122B-A10B": "Qwen3.5-122B-A10B",
    "Qwen3.5-35B-A3B":   "Qwen3.5-35B-A3B",
    "Qwen3.6-Plus":      "Qwen3.6-Plus",
}

# type/tokens 明细列: 2026-10 起 "配置描述" 更名为 "规格", 按顺序取第一个非空单元格
DESC_COLUMNS = ("规格", "配置描述")

# 解析明细列: "输入:52,110tokens" → ("输入", 52110)
DESC_RE = re.compile(r'^(\S+)\s*:\s*([\d,]+)\s*tokens?\s*$')


def _get_desc(raw_row: dict) -> str:
    """取明细单元格文本, 兼容 "规格" / "配置描述" 两种表头。"""
    for col in DESC_COLUMNS:
        val = raw_row.get(col)
        if val is not None and str(val).strip():
            return str(val).strip()
    return ""


def parse_row(raw_row: dict, mapped_row: dict) -> dict | None:
    """
    从明细列 ("规格" 或旧表头 "配置描述") 解析 type 和 tokens。

    raw_row:     CSV 原始行 {原始列名: 值}
    mapped_row:  COLUMN_MAPPING 已提取的字段
    返回合并后的 row。明细列解析失败则返回 None 跳过该行。
    """
    # 跳过未结算账单: "未结算" / "结算中" 金额为 0, 提前导入会虚增用量并拉低均价;
    # 待平台结算后, 新账单里的同批行会以 "已结算" 状态重新导入
    status = raw_row.get("结算状态")
    if status is not None and str(status).strip() != SETTLED_STATUS:
        return None

    desc = _get_desc(raw_row)
    m = DESC_RE.match(desc)
    if not m:
        return None

    type_raw = m.group(1)
    # 跳过免费类型 (如缓存存储)
    if type_raw in SKIP_TYPES:
        return None

    mapped_row["type"] = TYPE_MAP.get(type_raw, type_raw)
    mapped_row["tokens"] = int(m.group(2).replace(",", ""))
    return mapped_row


def prepare_input(ctx) -> str | None:
    """
    展开平台后台导出的原始明细账单。

    原始文件名形如
        明细账单_2026-11-01_2026-11-07_1794021714455_按扣费周期.csv
    实际内容可能是 xlsx (后缀被平台写成 .csv), 读取由 ctx.read_table 按魔数兼容。
    命中后重命名为 paratera_<起>_<止>.csv 再走正常导入流程; 未命中返回 None。
    """
    # 已经是规范名的账单不再处理, 避免重复展开
    if ctx.filename.lower().startswith("paratera"):
        return None
    # 其他命名的 csv/xlsx 也允许按表头识别 (平台改导出名时仍可用)
    is_table = ctx.filename.lower().endswith((".csv", ".xlsx"))
    has_keyword = any(keyword in ctx.filename for keyword in RAW_FILENAME_KEYWORDS)
    if not (is_table or has_keyword):
        return None

    rows = ctx.read_table()
    if not rows:
        return None
    headers = list(rows[0].keys())
    if not all(any(keyword in header for header in headers)
               for keyword in MATCH_HEADERS):
        return None  # 文件名像导出账单, 但表头不是 Paratera, 交给其他预设

    filename = build_canonical_filename(
        "paratera", ctx.filename, bill_date_bounds(rows, ["账单开始时间"])
    )
    if not filename:
        return None
    return ctx.prepare_file(ctx.path, filename)
