"""
APILedger - SQLite 数据库管理

提供: 建表、贡献明细 + 聚合写入、冲突检测、筛选查询、去重取值。

数据模型:
  api_records     聚合表, 每 key (date, platform, project, model, type) 一行,
                  tokens/cost 为各来源文件贡献之和
  record_sources  贡献明细表, 每 (key, source_file) 一行, 记录每个账单文件
                  对该 key 的贡献。同 key 跨文件时:
                    - 文件名时间区段不重叠 → 互补数据, 贡献累加
                    - 文件名时间区段重叠   → 重复数据, 默认流程为替换:
                        · 新账单区段完整覆盖旧账单 → 整份替换 (replace_import)
                        · 仅部分重叠 → 逐 key 合并, 新值更高才取代旧值
                          (merge_import, --replace-lower 强制以新值为准)
                      --legacy 下则视为冲突交用户裁决 (check_conflicts /
                      replace_keys_batch)

  计量单位: unit=token (默认, tokens 为 token 数)
            unit=call (按次计费, tokens 为次数;
                       如 DeepSeek 网页搜索/网页抓取/OCR识别)
"""

import os
import re
import sqlite3
from typing import Any, Dict, List, Optional, Tuple

from models import normalize_unit
from paths import DB_PATH

# ── 建表 SQL ─────────────────────────────────────

CREATE_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS api_records (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,

    date            TEXT NOT NULL,           -- 日期 (YYYY-MM-DD)
    platform        TEXT NOT NULL DEFAULT '',
    project         TEXT NOT NULL DEFAULT '',
    model           TEXT NOT NULL DEFAULT '',
    type            TEXT NOT NULL DEFAULT '',
    tokens          INTEGER NOT NULL DEFAULT 0,
    cost            REAL NOT NULL DEFAULT 0.0,
    unit            TEXT NOT NULL DEFAULT 'token',  -- token: 按 tokens 计量; call: 按次计量

    source_file     TEXT NOT NULL DEFAULT '',

    UNIQUE(date, platform, project, model, type)
)
"""

CREATE_INDEXES_SQL = [
    "CREATE INDEX IF NOT EXISTS idx_date ON api_records(date);",
    "CREATE INDEX IF NOT EXISTS idx_platform ON api_records(platform);",
    "CREATE INDEX IF NOT EXISTS idx_project ON api_records(project);",
    "CREATE INDEX IF NOT EXISTS idx_model ON api_records(model);",
    "CREATE INDEX IF NOT EXISTS idx_type ON api_records(type);",
]

# 贡献明细表: 每个账单文件对每个 key 的贡献
CREATE_SOURCES_SQL = """
CREATE TABLE IF NOT EXISTS record_sources (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    date        TEXT NOT NULL,
    platform    TEXT NOT NULL DEFAULT '',
    project     TEXT NOT NULL DEFAULT '',
    model       TEXT NOT NULL DEFAULT '',
    type        TEXT NOT NULL DEFAULT '',
    source_file TEXT NOT NULL DEFAULT '',
    tokens      INTEGER NOT NULL DEFAULT 0,
    cost        REAL NOT NULL DEFAULT 0.0,
    unit        TEXT NOT NULL DEFAULT 'token',

    UNIQUE(date, platform, project, model, type, source_file)
)
"""

UPSERT_SOURCE_SQL = """
INSERT INTO record_sources (date, platform, project, model, type, source_file,
                            tokens, cost, unit)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(date, platform, project, model, type, source_file)
DO UPDATE SET
    tokens      = excluded.tokens,
    cost        = excluded.cost,
    unit        = excluded.unit
"""

UPSERT_AGGREGATE_SQL = """
INSERT INTO api_records (date, platform, project, model, type,
                         tokens, cost, unit, source_file)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(date, platform, project, model, type)
DO UPDATE SET
    tokens      = excluded.tokens,
    cost        = excluded.cost,
    unit        = excluded.unit,
    source_file = excluded.source_file
"""

# 从文件名提取日期 (如 paratera_2026-08-01_2026-08-31.csv → 两个日期)
_DATE_IN_FILENAME_RE = re.compile(r"(\d{4}-\d{2}-\d{2})")


def parse_file_date_range(filename: str) -> Optional[Tuple[str, str]]:
    """
    从文件名解析时间区段 (起, 止)。
    无日期或仅一个日期时, 区段为 (d, d); 完全无日期返回 None。
    """
    dates = _DATE_IN_FILENAME_RE.findall(os.path.basename(filename))
    if not dates:
        return None
    return (min(dates), max(dates))


def ranges_overlap(
    a: Optional[Tuple[str, str]], b: Optional[Tuple[str, str]]
) -> bool:
    """
    判断两个文件名时间区段是否重叠。
    任一区段未知 (None) 时保守视为重叠 (走冲突流程, 交用户裁决)。
    """
    if a is None or b is None:
        return True
    return a[0] <= b[1] and b[0] <= a[1]


def range_covers(
    outer: Optional[Tuple[str, str]], inner: Optional[Tuple[str, str]]
) -> bool:
    """
    判断 outer 区段是否完整覆盖 inner 区段 (含端点)。
    任一方未知 (None) 时保守视为覆盖 (整份替换), 与 ranges_overlap 的保守方向一致。
    """
    if outer is None or inner is None:
        return True
    return outer[0] <= inner[0] and inner[1] <= outer[1]


def _normalize_str_list(values: Any) -> List[str]:
    """归一化为去空去重的字符串列表 (接受 str 或任意可迭代)"""
    if values is None:
        return []
    if isinstance(values, str):
        values = [values]
    return [v for v in dict.fromkeys(values) if v]


class Database:
    """SQLite 数据库管理器"""

    def __init__(self, db_path: str = DB_PATH):
        os.makedirs(os.path.dirname(db_path), exist_ok=True)
        self.db_path = db_path
        self.conn: Optional[sqlite3.Connection] = None

    def connect(self):
        """打开数据库连接并初始化表结构"""
        self.conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=DELETE;")
        self.conn.execute("PRAGMA foreign_keys=ON;")
        self._init_tables()

    def _init_tables(self):
        cur = self.conn.cursor()
        # 检测旧表结构 (旧版含 bill_start / bill_end, 新版用 date)
        old_cols = [
            r[1] for r in cur.execute("PRAGMA table_info(api_records)").fetchall()
        ] if self._table_exists("api_records") else []
        if old_cols and "date" not in old_cols:
            print("  [数据库] 检测到旧表结构, 重建为新 schema (date 字段)", flush=True)
            self._rebuild_table()

        cur.execute(CREATE_TABLE_SQL)
        for idx_sql in CREATE_INDEXES_SQL:
            cur.execute(idx_sql)
        cur.execute(CREATE_SOURCES_SQL)

        # 旧库迁移: 补 unit 列 (token / call 计量单位), 旧数据默认为 token
        self._ensure_column(cur, "api_records", "unit", "TEXT NOT NULL DEFAULT 'token'")
        self._ensure_column(cur, "record_sources", "unit", "TEXT NOT NULL DEFAULT 'token'")

        # 旧库迁移: api_records 已有数据但无贡献明细时, 整表回填
        # (每行视为其 source_file 的一次贡献, 数值不变)
        src_cnt = cur.execute("SELECT COUNT(*) FROM record_sources").fetchone()[0]
        rec_cnt = cur.execute("SELECT COUNT(*) FROM api_records").fetchone()[0]
        if rec_cnt > 0 and src_cnt == 0:
            print("  [数据库] 迁移: 按 api_records 回填来源明细 (record_sources)", flush=True)
            cur.execute(
                """INSERT INTO record_sources
                     (date, platform, project, model, type, source_file,
                      tokens, cost, unit)
                   SELECT date, platform, project, model, type, source_file,
                          tokens, cost, unit
                   FROM api_records"""
            )

        self.conn.commit()

    def _ensure_column(
        self, cur: sqlite3.Cursor, table: str, column: str, ddl: str
    ) -> None:
        """表已存在但缺少某列时补列 (SQLite 的 ADD COLUMN 不支持复杂默认值以外的东西,
        这里只用于新增带常量默认值的列)。"""
        cols = [r[1] for r in cur.execute(f"PRAGMA table_info({table})").fetchall()]
        if column not in cols:
            cur.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")

    def _table_exists(self, name: str) -> bool:
        cur = self.conn.cursor()
        cur.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,))
        return cur.fetchone() is not None

    def _rebuild_table(self):
        """旧表 (bill_start/bill_end) → 新表 (date) 结构重建。
        数据不迁移 (由重新导入恢复); 仅删除旧表, 避免残留旧 schema。"""
        cur = self.conn.cursor()
        cur.execute("DROP TABLE IF EXISTS api_records")
        self.conn.commit()

    def clear(self) -> None:
        """
        原地清空全部记录 (保留表结构与数据库文件), 供全量重建使用。
        贡献明细与聚合表在同一事务内清空; 重建过程中若中途失败,
        已清空的数据不会凭空恢复, 需重新导入归档账单。
        """
        with self.conn:
            self.conn.execute("DELETE FROM record_sources")
            self.conn.execute("DELETE FROM api_records")
            # 自增 id 也从 1 重新开始, 与删库重建的结果一致
            if self._table_exists("sqlite_sequence"):
                self.conn.execute(
                    "DELETE FROM sqlite_sequence WHERE name IN "
                    "('api_records', 'record_sources')"
                )

    def close(self):
        if self.conn:
            self.conn.close()
            self.conn = None

    # ═══════════════════════════════════════════════
    # 写入
    # ═══════════════════════════════════════════════

    def check_conflicts(
        self, records: List[Dict[str, Any]]
    ) -> Dict[str, Any]:
        """
        两阶段导入的检测阶段：
        逐行检查这批记录与数据库中已有数据的冲突情况。

        判定规则 (按 key = date/platform/project/model/type 查贡献明细):
          - key 不存在                          → new (新增)
          - 同文件已有贡献, 数值一致             → same (无变化)
          - 同文件已有贡献, 数值不一致           → conflict (同文件数据变动)
          - 其他文件的贡献, 文件名区段不重叠     → merge (互补数据, 累加)
          - 其他文件的贡献, 文件名区段重叠       → conflict (重复数据)

        返回:
        {
            "new":    List[Dict],   # 库中没有, 可直接插入
            "same":   List[Dict],   # 数值完全一致, 可跳过
            "merges": List[Dict],   # 互补数据, 贡献累加
            "conflicts": [          # 数值不一致, 需要用户确认
                {
                    "row":        Dict,  # 本次导入的行
                    "existing":   Dict,  # 数据库中已有的聚合行
                    "old_file":   str,   # 已有数据的来源文件
                    "new_file":   str,   # 本次导入的来源文件
                }
            ]
        }
        """
        if not records:
            return {"new": [], "same": [], "merges": [], "conflicts": []}

        cur = self.conn.cursor()
        new_rows: List[Dict[str, Any]] = []
        same_rows: List[Dict[str, Any]] = []
        merge_rows: List[Dict[str, Any]] = []
        conflicts: List[Dict[str, Any]] = []

        for row in records:
            key = _record_key(row)
            cur.execute(
                """SELECT source_file, tokens, cost FROM record_sources
                   WHERE date = ? AND platform = ? AND project = ?
                     AND model = ? AND type = ?""",
                key,
            )
            contributions = cur.fetchall()

            if not contributions:
                new_rows.append(row)
                continue

            tokens = int(row.get("tokens", 0) or 0)
            cost = float(row.get("cost", 0.0) or 0.0)
            src = row.get("source_file", "")

            # 同一文件再次导入: 比对该文件的贡献值
            mine = [c for c in contributions if c["source_file"] == src]
            if mine:
                if mine[0]["tokens"] == tokens and abs(mine[0]["cost"] - cost) < 1e-9:
                    same_rows.append(row)
                else:
                    conflicts.append(self._conflict_entry(cur, row, key))
                continue

            # 其他文件的贡献: 按文件名时间区段判断互补 / 重复
            new_range = parse_file_date_range(src)
            overlap = any(
                ranges_overlap(new_range, parse_file_date_range(c["source_file"]))
                for c in contributions
            )
            if overlap:
                conflicts.append(self._conflict_entry(cur, row, key))
            else:
                merge_rows.append(row)

        return {
            "new": new_rows,
            "same": same_rows,
            "merges": merge_rows,
            "conflicts": conflicts,
        }

    def _conflict_entry(
        self, cur: sqlite3.Cursor, row: Dict[str, Any], key: tuple
    ) -> Dict[str, Any]:
        """构造冲突条目, existing 取聚合行供 UI 展示"""
        cur.execute(
            """SELECT tokens, cost, unit, source_file
               FROM api_records
               WHERE date = ? AND platform = ? AND project = ?
                 AND model = ? AND type = ?""",
            key,
        )
        existing = cur.fetchone()
        old = dict(existing) if existing else {
            "tokens": 0, "cost": 0.0,
            "unit": "token", "source_file": "",
        }
        return {
            "row": row,
            "existing": old,
            "old_file": old.get("source_file", ""),
            "new_file": row.get("source_file", ""),
        }

    def upsert_batch(self, records: List[Dict[str, Any]]):
        """
        批量写入记录 (贡献累加)。

        每条记录作为其 source_file 对该 key 的一次贡献写入 record_sources,
        然后重算该 key 的聚合行 (tokens/cost = 各贡献之和)。
        同 key 跨文件多次导入自动累加; 同文件重复导入以最新值替换其贡献。

        records 中每项应包含:
          bill_start (日期), platform, project, model, type,
          tokens, cost, source_file
        可选 unit: "token" (默认) / "call" (按次计费)
        """
        if not records:
            return 0

        with self.conn:
            return self._upsert_batch_cur(self.conn.cursor(), records)

    def _upsert_batch_cur(
        self, cur: sqlite3.Cursor, records: List[Dict[str, Any]]
    ) -> int:
        """upsert_batch 的主体 (不提交事务, 供 replace_import 复用)"""
        for r in records:
            key = _record_key(r)
            cur.execute(UPSERT_SOURCE_SQL, key + (
                r.get("source_file", ""),
                int(r.get("tokens", 0) or 0),
                float(r.get("cost", 0.0) or 0.0),
                normalize_unit(r.get("unit")),
            ))
            self._refresh_aggregate(cur, key)

        return len(records)

    def replace_keys_batch(self, records: List[Dict[str, Any]]):
        """
        强制覆盖: 清空这些 key 的全部贡献明细, 以本次记录为准重建。
        用于用户确认覆盖的冲突行 (重复数据语义)。
        """
        if not records:
            return 0

        cur = self.conn.cursor()
        for r in records:
            key = _record_key(r)
            cur.execute(
                """DELETE FROM record_sources
                   WHERE date = ? AND platform = ? AND project = ?
                     AND model = ? AND type = ?""",
                key,
            )
            cur.execute(UPSERT_SOURCE_SQL, key + (
                r.get("source_file", ""),
                int(r.get("tokens", 0) or 0),
                float(r.get("cost", 0.0) or 0.0),
                normalize_unit(r.get("unit")),
            ))
            self._refresh_aggregate(cur, key)

        self.conn.commit()
        return len(records)

    # ═══════════════════════════════════════════════
    # 替换导入 (新账单替换重叠的旧账单)
    # ═══════════════════════════════════════════════

    def find_overlapping_source_files(
        self,
        platforms: Any,
        new_range: Optional[Tuple[str, str]],
    ) -> List[str]:
        """
        查出与本次新账单重叠的旧账单文件名 (用于替换前清理)。

        重叠判定同 check_conflicts: 按文件名时间区段, 区段未知时保守视为重叠。

        参数:
          platforms: 本次新账单涉及的平台 (str 或可迭代); 为空表示不限制平台
          new_range: 本次新账单文件名的日期区段 (见 parse_file_date_range)

        返回: 重叠的 source_file 列表 (去重, 按文件名排序)
        """
        plats = _normalize_str_list(platforms)
        sql = "SELECT DISTINCT source_file FROM record_sources WHERE source_file != ''"
        params: List[Any] = []
        if plats:
            sql += f" AND platform IN ({','.join('?' * len(plats))})"
            params.extend(plats)
        sql += " ORDER BY source_file"

        cur = self.conn.cursor()
        cur.execute(sql, params)
        return [
            r[0]
            for r in cur.fetchall()
            if ranges_overlap(new_range, parse_file_date_range(r[0]))
        ]

    def delete_sources(self, source_files: Any) -> int:
        """
        删除指定账单文件的全部贡献明细, 并重算受影响的聚合行。
        聚合行已无任何贡献时由 _refresh_aggregate 一并删除。

        返回删除的贡献明细行数。
        """
        files = _normalize_str_list(source_files)
        if not files:
            return 0

        with self.conn:
            return self._delete_sources_cur(self.conn.cursor(), files)

    def _delete_sources_cur(self, cur: sqlite3.Cursor, files: List[str]) -> int:
        """delete_sources 的主体 (不提交事务, 供 replace_import / merge_import 复用)"""
        if not files:
            return 0

        placeholders = ",".join("?" * len(files))
        cur.execute(
            f"""SELECT DISTINCT date, platform, project, model, type
                FROM record_sources WHERE source_file IN ({placeholders})""",
            files,
        )
        keys = [tuple(r) for r in cur.fetchall()]

        cur.execute(
            f"DELETE FROM record_sources WHERE source_file IN ({placeholders})",
            files,
        )
        deleted = cur.rowcount

        for key in keys:
            self._refresh_aggregate(cur, key)

        return deleted

    def replace_import(
        self, source_files: Any, records: List[Dict[str, Any]]
    ) -> Tuple[int, int]:
        """
        替换导入: 删除旧账单的贡献明细 + 写入新记录, 同一事务。

        单事务的意义: 删除与写入之间任一步失败 (异常 / 进程被杀前的事务未提交 /
        磁盘满) 都整体回滚, 不会留下"旧数据已删、新数据没写"的空洞。

        参数:
          source_files: 要整份替换掉的旧账单文件名 (可为空)
          records:      本次新账单解析出的记录

        返回 (deleted, written), 语义同 delete_sources / upsert_batch 的返回值。
        仅整份替换时是 merge_import 的简化调用 (部分重叠合并见 merge_import)。
        """
        res = self.merge_import(records, full_replace_files=source_files)
        return res["deleted"], res["written"]

    def merge_import(
        self,
        records: List[Dict[str, Any]],
        full_replace_files: Any = (),
        partial_merge_files: Any = (),
        prefer_new: bool = False,
    ) -> Dict[str, Any]:
        """
        替换 + 合并导入, 同一事务。

        旧账单按新账单的文件名区段分两类处理:
          full_replace_files  新账单区段完整覆盖旧账单 → 整份删除旧贡献, 新值一律生效
                              (重导出 / 向下修正都能生效, 语义同 replace_import)
          partial_merge_files 仅部分重叠 → 不整份删除, 逐 key 合并:
                                - 新旧都有: 新值 tokens/cost ≥ 旧值 → 新值胜;
                                  低于旧值 → 默认保留旧值 (视为部分导出), 计入 kept
                                - 旧有新无: 保留旧贡献 (文件区段外的那段数据不丢)
                                - 新有旧无: 新增
                              新值胜时删掉这几个旧账单对同 key 的贡献再写入新贡献,
                              避免同一份数据在聚合里被重复累加。

        参数:
          records:            本次新账单解析出的记录
          full_replace_files: 整份替换的旧账单文件名
          partial_merge_files: 逐 key 合并的旧账单文件名
          prefer_new:         部分重叠时也以新值为准 (--replace-lower, 用于明确的向下修正)

        返回:
        {
            "deleted": int,        # 删除的贡献明细行数 (整份替换 + 被新值取代的旧贡献)
            "written": int,        # 写入的记录数 (不含被保留旧值挡下的)
            "kept":    int,        # 保留旧值、忽略本次新值的记录数
            "kept_rows": [         # 保留旧值的明细, 供终端列出核对
                {"row", "old_file", "old_tokens", "old_cost"}, ...
            ],
        }
        """
        full = _normalize_str_list(full_replace_files)
        partial = _normalize_str_list(partial_merge_files)
        kept_rows: List[Dict[str, Any]] = []

        with self.conn:
            cur = self.conn.cursor()
            deleted = self._delete_sources_cur(cur, full)

            to_write: List[Dict[str, Any]] = []
            for r in records or []:
                key = _record_key(r)
                olds = self._sources_for_key(cur, key, partial)
                if olds and not prefer_new and _is_lower_value(r, olds):
                    best = max(
                        olds,
                        key=lambda c: (int(c["tokens"] or 0), float(c["cost"] or 0.0)),
                    )
                    kept_rows.append({
                        "row": r,
                        "old_file": best["source_file"],
                        "old_tokens": int(best["tokens"] or 0),
                        "old_cost": float(best["cost"] or 0.0),
                    })
                    continue
                # 新值胜: 这几个旧账单的同 key 贡献由新贡献取代 (否则会重复累加)
                deleted += self._delete_key_sources_cur(cur, key, partial)
                to_write.append(r)

            written = self._upsert_batch_cur(cur, to_write)

        return {
            "deleted": deleted,
            "written": written,
            "kept": len(kept_rows),
            "kept_rows": kept_rows,
        }

    def _sources_for_key(
        self, cur: sqlite3.Cursor, key: tuple, files: List[str]
    ) -> List[Dict[str, Any]]:
        """取这些账单文件对该 key 的贡献明细 (无文件时返回空)"""
        if not files:
            return []
        placeholders = ",".join("?" * len(files))
        cur.execute(
            f"""SELECT source_file, tokens, cost FROM record_sources
                WHERE date = ? AND platform = ? AND project = ?
                  AND model = ? AND type = ?
                  AND source_file IN ({placeholders})""",
            key + tuple(files),
        )
        return [dict(r) for r in cur.fetchall()]

    def _delete_key_sources_cur(
        self, cur: sqlite3.Cursor, key: tuple, files: List[str]
    ) -> int:
        """删除这些账单文件对某 key 的贡献明细, 返回删除行数 (聚合行由调用方重算)"""
        if not files:
            return 0
        placeholders = ",".join("?" * len(files))
        cur.execute(
            f"""DELETE FROM record_sources
                WHERE date = ? AND platform = ? AND project = ?
                  AND model = ? AND type = ?
                  AND source_file IN ({placeholders})""",
            key + tuple(files),
        )
        return cur.rowcount

    def _refresh_aggregate(self, cur: sqlite3.Cursor, key: tuple):
        """
        按贡献明细重算某 key 的聚合行。
        该 key 已无任何贡献明细时删除聚合行, 避免残留 tokens=0 的空行。
        """
        cur.execute(
            """SELECT COUNT(*), SUM(tokens), SUM(cost),
                      GROUP_CONCAT(DISTINCT source_file), MAX(unit)
               FROM record_sources
               WHERE date = ? AND platform = ? AND project = ?
                 AND model = ? AND type = ?""",
            key,
        )
        count, total_tokens, total_cost, files, unit = cur.fetchone()

        if not count:
            cur.execute(
                """DELETE FROM api_records
                   WHERE date = ? AND platform = ? AND project = ?
                     AND model = ? AND type = ?""",
                key,
            )
            return

        total_tokens = int(total_tokens or 0)
        total_cost = float(total_cost or 0.0)
        unit = normalize_unit(unit)

        cur.execute(UPSERT_AGGREGATE_SQL, key + (
            total_tokens, total_cost, unit, files or "",
        ))

    # ═══════════════════════════════════════════════
    # 查询
    # ═══════════════════════════════════════════════

    def query(
        self,
        bill_start: Optional[str] = None,
        bill_end: Optional[str] = None,
        platform: Optional[str] = None,
        project: Optional[str] = None,
        model: Optional[str] = None,
        type_: Optional[str] = None,
        keyword: Optional[str] = None,
        order_by: str = "date DESC",
        limit: Optional[int] = None,
        offset: Optional[int] = None,
    ) -> Tuple[List[Dict[str, Any]], int]:
        """
        筛选查询。

        返回 (records_list, total_count)。
        records_list 中每项为 dict。
        bill_start/bill_end 参数映射到 date 列 (日期范围筛选)。
        """
        conditions: List[str] = []
        params: List[Any] = []

        if bill_start:
            conditions.append("date >= ?")
            params.append(bill_start)
        if bill_end:
            conditions.append("date <= ?")
            params.append(bill_end)
        if platform:
            conditions.append("platform = ?")
            params.append(platform)
        if project:
            conditions.append("project = ?")
            params.append(project)
        if model:
            conditions.append("model = ?")
            params.append(model)
        if type_:
            conditions.append("type = ?")
            params.append(type_)
        if keyword:
            conditions.append("(model LIKE ? OR project LIKE ? OR platform LIKE ? OR type LIKE ?)")
            kw = f"%{keyword}%"
            params.extend([kw, kw, kw, kw])

        where_clause = ""
        if conditions:
            where_clause = "WHERE " + " AND ".join(conditions)

        # 总数
        cur = self.conn.cursor()
        cur.execute(f"SELECT COUNT(*) FROM api_records {where_clause}", params)
        total: int = cur.fetchone()[0]

        # 数据
        sql = f"SELECT * FROM api_records {where_clause} ORDER BY {order_by}"
        if limit is not None:
            sql += f" LIMIT {limit}"
            if offset is not None:
                sql += f" OFFSET {offset}"
        cur.execute(sql, params)
        rows = [dict(r) for r in cur.fetchall()]

        return rows, total

    def get_all(self, order_by: str = "date DESC") -> List[Dict[str, Any]]:
        """获取全部记录"""
        cur = self.conn.cursor()
        cur.execute(f"SELECT * FROM api_records ORDER BY {order_by}")
        return [dict(r) for r in cur.fetchall()]

    def list_source_files(self) -> List[str]:
        """列出当前仍被贡献明细引用的来源账单文件名 (去重排序)"""
        cur = self.conn.cursor()
        cur.execute(
            """SELECT DISTINCT source_file FROM record_sources
               WHERE source_file != '' ORDER BY source_file"""
        )
        return [r[0] for r in cur.fetchall()]

    # ═══════════════════════════════════════════════
    # 下拉选项 (去重)
    # ═══════════════════════════════════════════════

    def get_distinct(self, field: str) -> List[str]:
        """获取某字段的去重值 (用于下拉筛选)"""
        allowed = {"platform", "project", "model", "type"}
        if field not in allowed:
            return []
        cur = self.conn.cursor()
        cur.execute(f"SELECT DISTINCT {field} FROM api_records WHERE {field} != '' ORDER BY {field}")
        return [r[0] for r in cur.fetchall()]

    def get_date_range(self) -> Tuple[Optional[str], Optional[str]]:
        """获取记录中的最早和最晚日期"""
        cur = self.conn.cursor()
        cur.execute("SELECT MIN(date), MAX(date) FROM api_records")
        row = cur.fetchone()
        return (row[0], row[1]) if row else (None, None)

    # ═══════════════════════════════════════════════
    # 聚合统计 (用于图表)
    # ═══════════════════════════════════════════════

    def aggregate_by_date(
        self,
        value_field: str = "cost",
        group_by: str = "date",
        filters: Optional[Dict[str, Any]] = None,
    ) -> List[Dict[str, Any]]:
        """
        按时间聚合。value_field: cost / tokens
        group_by: date 或 strftime('%Y-%m', date)
        """
        conditions, params = self._build_filter_conditions(filters)
        where = "WHERE " + " AND ".join(conditions) if conditions else ""

        sql = f"""
            SELECT {group_by} AS period,
                   SUM({value_field}) AS total,
                   COUNT(*) AS record_count
            FROM api_records {where}
            GROUP BY period
            ORDER BY period ASC
        """
        cur = self.conn.cursor()
        cur.execute(sql, params)
        return [dict(r) for r in cur.fetchall()]

    def aggregate_by_field(
        self,
        value_field: str = "cost",
        group_field: str = "platform",
        filters: Optional[Dict[str, Any]] = None,
        top_n: int = 10,
    ) -> List[Dict[str, Any]]:
        """
        按某字段 (platform/project/model/type) 聚合。
        返回前 top_n 项 + 余项合计。
        """
        conditions, params = self._build_filter_conditions(filters)
        where = "WHERE " + " AND ".join(conditions) if conditions else ""

        sql = f"""
            SELECT {group_field} AS name,
                   SUM({value_field}) AS total,
                   COUNT(*) AS record_count
            FROM api_records {where}
            GROUP BY name
            ORDER BY total DESC
            LIMIT {top_n}
        """
        cur = self.conn.cursor()
        cur.execute(sql, params)
        return [dict(r) for r in cur.fetchall()]

    # ── 内部 ─────────────────────────────────────

    @staticmethod
    def _build_filter_conditions(filters: Optional[Dict[str, Any]] = None):
        conditions: List[str] = []
        params: List[Any] = []
        if filters:
            if filters.get("bill_start"):
                conditions.append("date >= ?")
                params.append(filters["bill_start"])
            if filters.get("bill_end"):
                conditions.append("date <= ?")
                params.append(filters["bill_end"])
            if filters.get("platform"):
                conditions.append("platform = ?")
                params.append(filters["platform"])
            if filters.get("project"):
                conditions.append("project = ?")
                params.append(filters["project"])
            if filters.get("model"):
                conditions.append("model = ?")
                params.append(filters["model"])
            if filters.get("type_"):
                conditions.append("type = ?")
                params.append(filters["type_"])
        return conditions, params


def _record_key(row: Dict[str, Any]) -> tuple:
    """从标准记录提取唯一键 (date, platform, project, model, type)"""
    return (
        str(row.get("bill_start", ""))[:10],
        row.get("platform", ""),
        row.get("project", ""),
        row.get("model", ""),
        row.get("type", ""),
    )


def _is_lower_value(
    row: Dict[str, Any], old_contributions: List[Dict[str, Any]]
) -> bool:
    """
    判断新记录的值是否低于旧贡献 (部分重叠合并时用于"保留旧值")。

    旧账单对该 key 的贡献可能不止一条, 取其中最大的一份作比较基准
    (多条旧贡献本身是重复数据, 不该累加后当基数)。
    tokens 或 cost 任一项低于旧值即视为"部分导出", 默认保留旧值;
    需要明确的向下修正时用 --replace-lower 强制以新值为准。
    """
    new_tokens = int(row.get("tokens", 0) or 0)
    new_cost = float(row.get("cost", 0.0) or 0.0)
    old_tokens = max(int(c["tokens"] or 0) for c in old_contributions)
    old_cost = max(float(c["cost"] or 0.0) for c in old_contributions)
    return new_tokens < old_tokens or new_cost < old_cost - 1e-9
