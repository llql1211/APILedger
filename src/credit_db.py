"""
APILedger - WorkBuddy 积分独立库 (data/workbuddy_credit.db)

与 api_ledger.db 分开存储: api_records 不加积分字段、不产生积分行。
积分只用于 WorkBuddy 专题报告 (￥/积分、积分单价、每日/模型积分用量等), 费用仍来自等价账单 (api_records)。

数据模型:
  workbuddy_credits      聚合表, 每 key (time, platform, project, model) 一行,
                         credits 为各来源文件贡献之和。
                         time 为小时起点 YYYY-MM-DDTHH:00 (或按输入粒度 YYYY-MM-DD,
                         若上游只给日粒度); 报告按日聚合。
  workbuddy_credit_sources  贡献明细表, 每 (key, source_file) 一行,
                         替换 / 合并语义与主库一致 (按文件名日期区段判断重叠)。
"""

import os
import sqlite3
from typing import Any, Dict, List, Optional, Tuple

from db import _normalize_str_list, parse_file_date_range, ranges_overlap
from paths import CREDIT_DB_PATH

CREATE_CREDITS_SQL = """
CREATE TABLE IF NOT EXISTS workbuddy_credits (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    time        TEXT NOT NULL,               -- 小时起点 YYYY-MM-DDTHH:00 (或日期, 按输入粒度)
    platform    TEXT NOT NULL DEFAULT 'Workbuddy',
    project     TEXT NOT NULL DEFAULT 'dsh',
    model       TEXT NOT NULL DEFAULT '',
    credits     REAL NOT NULL DEFAULT 0.0,
    source_file TEXT NOT NULL DEFAULT '',
    UNIQUE(time, platform, project, model)
)
"""

CREATE_CREDIT_INDEXES_SQL = [
    "CREATE INDEX IF NOT EXISTS idx_wb_time ON workbuddy_credits(time);",
    "CREATE INDEX IF NOT EXISTS idx_wb_model ON workbuddy_credits(model);",
]

CREATE_CREDIT_SOURCES_SQL = """
CREATE TABLE IF NOT EXISTS workbuddy_credit_sources (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    time        TEXT NOT NULL,
    platform    TEXT NOT NULL DEFAULT 'Workbuddy',
    project     TEXT NOT NULL DEFAULT 'dsh',
    model       TEXT NOT NULL DEFAULT '',
    source_file TEXT NOT NULL DEFAULT '',
    credits     REAL NOT NULL DEFAULT 0.0,
    UNIQUE(time, platform, project, model, source_file)
)
"""


def _credit_key(row: Dict[str, Any]) -> tuple:
    """(time, platform, project, model) 唯一键。"""
    return (
        str(row.get("time", "")),
        row.get("platform", ""),
        row.get("project", ""),
        row.get("model", ""),
    )


class CreditDatabase:
    """WorkBuddy 积分独立库 (结构镜像 db.Database 的贡献明细 + 聚合表模式)"""

    def __init__(self, db_path: str = CREDIT_DB_PATH):
        os.makedirs(os.path.dirname(db_path), exist_ok=True)
        self.db_path = db_path
        self.conn: Optional[sqlite3.Connection] = None

    def connect(self):
        self.conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=DELETE;")
        cur = self.conn.cursor()
        cur.execute(CREATE_CREDITS_SQL)
        for idx in CREATE_CREDIT_INDEXES_SQL:
            cur.execute(idx)
        cur.execute(CREATE_CREDIT_SOURCES_SQL)
        self.conn.commit()

    def close(self):
        if self.conn:
            self.conn.close()
            self.conn = None

    def clear(self) -> None:
        """原地清空 (保留表结构), 供 --rebuild 使用。"""
        with self.conn:
            self.conn.execute("DELETE FROM workbuddy_credit_sources")
            self.conn.execute("DELETE FROM workbuddy_credits")
            cur = self.conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='sqlite_sequence'"
            )
            if cur.fetchone():
                self.conn.execute(
                    "DELETE FROM sqlite_sequence WHERE name IN "
                    "('workbuddy_credits', 'workbuddy_credit_sources')"
                )

    # ═══════════════════════════════════════════════
    # 写入
    # ═══════════════════════════════════════════════

    def merge_import(
        self,
        records: List[Dict[str, Any]],
        full_replace_files: Any = (),
        partial_merge_files: Any = (),
        prefer_new: bool = False,
    ) -> Dict[str, Any]:
        """
        替换 + 合并导入, 同一事务。

        records: 积分记录 {time, platform, project, model, credits, source_file}
        full_replace_files / partial_merge_files: 同主库语义, 按文件名日期区段判定。
        """
        full = _normalize_str_list(full_replace_files)
        partial = _normalize_str_list(partial_merge_files)
        kept_rows: List[Dict[str, Any]] = []

        with self.conn:
            cur = self.conn.cursor()
            deleted = 0
            if full:
                ph = ",".join("?" * len(full))
                cur.execute(
                    f"SELECT DISTINCT time, platform, project, model "
                    f"FROM workbuddy_credit_sources WHERE source_file IN ({ph})",
                    full,
                )
                keys = [tuple(r) for r in cur.fetchall()]
                cur.execute(
                    f"DELETE FROM workbuddy_credit_sources WHERE source_file IN ({ph})",
                    full,
                )
                deleted += cur.rowcount
                for key in keys:
                    self._refresh_aggregate(cur, key)

            to_write: List[Dict[str, Any]] = []
            for r in records or []:
                key = _credit_key(r)
                olds = self._sources_for_key(cur, key, partial)
                if olds and not prefer_new and _is_lower_credit(r, olds):
                    best = max(olds, key=lambda c: float(c["credits"] or 0.0))
                    kept_rows.append({"row": r, "old_file": best["source_file"],
                                      "old_credits": float(best["credits"] or 0.0)})
                    continue
                deleted += self._delete_key_sources_cur(cur, key, partial)
                to_write.append(r)

            for r in to_write:
                key = _credit_key(r)
                cur.execute(
                    """INSERT INTO workbuddy_credit_sources
                         (time, platform, project, model, source_file, credits)
                       VALUES (?, ?, ?, ?, ?, ?)
                       ON CONFLICT(time, platform, project, model, source_file)
                       DO UPDATE SET credits = excluded.credits""",
                    key + (r.get("source_file", ""), float(r.get("credits", 0.0) or 0.0)),
                )
                self._refresh_aggregate(cur, key)

        return {"deleted": deleted, "written": len(to_write),
                "kept": len(kept_rows), "kept_rows": kept_rows}

    def _sources_for_key(self, cur, key: tuple, files: List[str]):
        if not files:
            return []
        ph = ",".join("?" * len(files))
        cur.execute(
            f"""SELECT source_file, credits FROM workbuddy_credit_sources
                WHERE time = ? AND platform = ? AND project = ? AND model = ?
                  AND source_file IN ({ph})""",
            key + tuple(files),
        )
        return [dict(r) for r in cur.fetchall()]

    def _delete_key_sources_cur(self, cur, key: tuple, files: List[str]) -> int:
        if not files:
            return 0
        ph = ",".join("?" * len(files))
        cur.execute(
            f"""DELETE FROM workbuddy_credit_sources
                WHERE time = ? AND platform = ? AND project = ? AND model = ?
                  AND source_file IN ({ph})""",
            key + tuple(files),
        )
        return cur.rowcount

    def _refresh_aggregate(self, cur, key: tuple):
        cur.execute(
            """SELECT COUNT(*), SUM(credits), GROUP_CONCAT(DISTINCT source_file)
               FROM workbuddy_credit_sources
               WHERE time = ? AND platform = ? AND project = ? AND model = ?""",
            key,
        )
        count, total, files = cur.fetchone()
        if not count:
            cur.execute(
                """DELETE FROM workbuddy_credits
                   WHERE time = ? AND platform = ? AND project = ? AND model = ?""",
                key,
            )
            return
        cur.execute(
            """INSERT INTO workbuddy_credits
                 (time, platform, project, model, credits, source_file)
               VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT(time, platform, project, model)
               DO UPDATE SET credits = excluded.credits, source_file = excluded.source_file""",
            key + (float(total or 0.0), files or ""),
        )

    # ═══════════════════════════════════════════════
    # 查询
    # ═══════════════════════════════════════════════

    def find_overlapping_source_files(
        self,
        platforms: Any,
        new_range: Optional[Tuple[str, str]],
    ) -> List[str]:
        plats = _normalize_str_list(platforms)
        sql = "SELECT DISTINCT source_file FROM workbuddy_credit_sources WHERE source_file != ''"
        params: List[Any] = []
        if plats:
            sql += f" AND platform IN ({','.join('?' * len(plats))})"
            params.extend(plats)
        sql += " ORDER BY source_file"
        cur = self.conn.cursor()
        cur.execute(sql, params)
        return [
            r[0] for r in cur.fetchall()
            if ranges_overlap(new_range, parse_file_date_range(r[0]))
        ]

    def list_source_files(self) -> List[str]:
        cur = self.conn.cursor()
        cur.execute(
            "SELECT DISTINCT source_file FROM workbuddy_credit_sources "
            "WHERE source_file != '' ORDER BY source_file"
        )
        return [r[0] for r in cur.fetchall()]

    def get_all(self) -> List[Dict[str, Any]]:
        cur = self.conn.cursor()
        cur.execute("SELECT time, platform, project, model, credits, source_file "
                    "FROM workbuddy_credits ORDER BY time, platform, project, model")
        return [dict(r) for r in cur.fetchall()]


def open_existing_credit_db(db_path: str = CREDIT_DB_PATH) -> Optional[CreditDatabase]:
    """
    只读打开已存在的积分库 (供 --report-only / 报告生成使用)。
    文件不存在返回 None (报告按「无积分数据」展示, 不创建空库)。
    """
    if not os.path.isfile(db_path):
        return None
    cdb = CreditDatabase(db_path)
    cdb.connect()
    return cdb


def _is_lower_credit(row: Dict[str, Any], olds: List[Dict[str, Any]]) -> bool:
    new = float(row.get("credits", 0.0) or 0.0)
    old = max(float(c["credits"] or 0.0) for c in olds)
    return new < old - 1e-9
