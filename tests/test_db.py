"""src/db.py - 数据库: 贡献明细、冲突检测、聚合、查询"""

import sqlite3

import pytest

from db import (
    Database, _is_lower_value, _record_key, parse_file_date_range, range_covers,
    ranges_overlap,
)


def make_row(date="2026-08-01", platform="Paratera", project="vscode",
             model="GLM-5", type_="输入", tokens=1000, cost=0.01,
             source_file="a.csv", unit_price=0.0, unit="token"):
    return {
        "bill_start": date, "platform": platform, "project": project,
        "model": model, "type": type_, "tokens": tokens, "cost": cost,
        "source_file": source_file, "unit_price": unit_price, "unit": unit,
    }


# ── 文件名时间区段 ────────────────────────────────────

class TestFileDateRange:
    @pytest.mark.parametrize("filename,expected", [
        ("paratera_2026-08-01_2026-08-31.csv", ("2026-08-01", "2026-08-31")),
        ("deepseek_2026-06-01_2026-07-01.csv", ("2026-06-01", "2026-07-01")),
        ("bill_2026-08-15.xlsx", ("2026-08-15", "2026-08-15")),   # 单日期
        ("test_basic_chinese.xlsx", None),                          # 无日期
        ("20260801.csv", None),                                     # 非 ISO 格式
    ])
    def test_parse(self, filename, expected):
        assert parse_file_date_range(filename) == expected

    @pytest.mark.parametrize("a,b,expected", [
        (("2026-08-01", "2026-08-31"), ("2026-09-01", "2026-09-01"), False),  # 相邻不重叠
        (("2026-08-01", "2026-08-31"), ("2026-08-15", "2026-08-31"), True),   # 部分重叠
        (("2026-08-01", "2026-08-31"), ("2026-08-01", "2026-08-31"), True),   # 完全重叠
        (("2026-08-01", "2026-08-31"), ("2026-07-01", "2026-08-02"), True),   # 包含
        (None, ("2026-08-01", "2026-08-31"), True),                            # 未知保守重叠
        (("2026-08-01", "2026-08-31"), None, True),
    ])
    def test_overlap(self, a, b, expected):
        assert ranges_overlap(a, b) == expected

    @pytest.mark.parametrize("outer,inner,expected", [
        (("2026-08-01", "2026-08-31"), ("2026-08-01", "2026-08-31"), True),   # 完全相同
        (("2026-08-01", "2026-08-31"), ("2026-08-15", "2026-08-31"), True),   # 覆盖后半段
        (("2026-08-01", "2026-08-31"), ("2026-08-01", "2026-08-20"), True),   # 覆盖前半段
        (("2026-08-01", "2026-08-31"), ("2026-08-01", "2026-09-05"), False),  # 超出尾部
        (("2026-08-15", "2026-08-31"), ("2026-08-01", "2026-08-31"), False),  # 缺头部
        (("2026-09-01", "2026-09-30"), ("2026-08-01", "2026-08-31"), False),  # 完全不重叠
        (None, ("2026-08-01", "2026-08-31"), True),                            # 未知保守覆盖
        (("2026-08-01", "2026-08-31"), None, True),
    ])
    def test_covers(self, outer, inner, expected):
        assert range_covers(outer, inner) == expected


def test_record_key():
    row = make_row(date="2026-08-01 12:00:00")
    assert _record_key(row) == ("2026-08-01", "Paratera", "vscode", "GLM-5", "输入")


# ── 建表与迁移 ────────────────────────────────────────

class TestInitAndMigration:
    def test_fresh_db_empty(self, db):
        assert db.conn.execute("SELECT COUNT(*) FROM api_records").fetchone()[0] == 0
        assert db.conn.execute("SELECT COUNT(*) FROM record_sources").fetchone()[0] == 0

    def test_legacy_backfill(self, tmp_path):
        """旧库只有 api_records 时, 重新连接应回填 record_sources"""
        path = str(tmp_path / "legacy.db")
        db = Database(path)
        db.connect()
        # 模拟旧库数据 (绕过贡献写入, 直接插聚合表)
        db.conn.execute(
            "INSERT INTO api_records (date, platform, project, model, type,"
            " tokens, cost, unit_price, source_file)"
            " VALUES ('2026-08-01','Paratera','vscode','GLM-5','输入',100,1.0,10.0,'old.csv')"
        )
        db.conn.commit()
        db.close()

        # 重新连接 → 自动迁移
        db2 = Database(path)
        db2.connect()
        n_src = db2.conn.execute("SELECT COUNT(*) FROM record_sources").fetchone()[0]
        assert n_src == 1
        row = db2.conn.execute(
            "SELECT tokens, cost, source_file FROM record_sources"
        ).fetchone()
        assert tuple(row) == (100, 1.0, "old.csv")
        db2.close()

    def test_backfill_not_repeated(self, tmp_path):
        """已有贡献明细时, 重复连接不重复回填"""
        path = str(tmp_path / "legacy.db")
        db = Database(path)
        db.connect()
        db.conn.execute(
            "INSERT INTO api_records (date, platform, project, model, type,"
            " tokens, cost, unit_price, source_file)"
            " VALUES ('2026-08-01','P','p','m','输入',100,1.0,10.0,'old.csv')"
        )
        db.conn.commit()
        db.close()
        db2 = Database(path)
        db2.connect()  # 第一次回填
        db2.close()
        db3 = Database(path)
        db3.connect()  # 不应再回填
        n = db3.conn.execute("SELECT COUNT(*) FROM record_sources").fetchone()[0]
        assert n == 1
        db3.close()

    def test_old_schema_without_unit_migrated(self, tmp_path):
        """旧库无 unit 列: 连接时自动补列, 历史数据默认按 token 计量"""
        path = str(tmp_path / "oldschema.db")
        conn = sqlite3.connect(path)
        conn.execute(
            """CREATE TABLE api_records (
                 id INTEGER PRIMARY KEY AUTOINCREMENT,
                 date TEXT NOT NULL, platform TEXT NOT NULL DEFAULT '',
                 project TEXT NOT NULL DEFAULT '', model TEXT NOT NULL DEFAULT '',
                 type TEXT NOT NULL DEFAULT '', tokens INTEGER NOT NULL DEFAULT 0,
                 cost REAL NOT NULL DEFAULT 0.0, unit_price REAL NOT NULL DEFAULT 0.0,
                 source_file TEXT NOT NULL DEFAULT '',
                 UNIQUE(date, platform, project, model, type))"""
        )
        conn.execute(
            """CREATE TABLE record_sources (
                 id INTEGER PRIMARY KEY AUTOINCREMENT,
                 date TEXT NOT NULL, platform TEXT NOT NULL DEFAULT '',
                 project TEXT NOT NULL DEFAULT '', model TEXT NOT NULL DEFAULT '',
                 type TEXT NOT NULL DEFAULT '', source_file TEXT NOT NULL DEFAULT '',
                 tokens INTEGER NOT NULL DEFAULT 0, cost REAL NOT NULL DEFAULT 0.0,
                 unit_price REAL NOT NULL DEFAULT 0.0,
                 UNIQUE(date, platform, project, model, type, source_file))"""
        )
        conn.execute(
            "INSERT INTO api_records (date, platform, project, model, type,"
            " tokens, cost, unit_price, source_file)"
            " VALUES ('2026-08-01','P','p','m','输入',100,1.0,10000.0,'old.csv')"
        )
        conn.commit()
        conn.close()

        db = Database(path)
        db.connect()
        cols = [r[1] for r in db.conn.execute("PRAGMA table_info(api_records)").fetchall()]
        assert "unit" in cols
        row = db.conn.execute(
            "SELECT unit, tokens FROM api_records WHERE model='m'"
        ).fetchone()
        assert tuple(row) == ("token", 100)
        src = db.conn.execute(
            "SELECT unit FROM record_sources WHERE model='m'"
        ).fetchone()
        assert src[0] == "token"
        db.close()


# ── 写入: 贡献累加与聚合 ──────────────────────────────

class TestUpsertBatch:
    def test_new_key_creates_aggregate(self, db):
        n = db.upsert_batch([make_row(tokens=100, cost=1.0)])
        assert n == 1
        rows, total = db.query()
        assert total == 1
        assert rows[0]["tokens"] == 100 and rows[0]["cost"] == pytest.approx(1.0)
        # 单价按总量重算: 1.0 / 100 * 1e6 = 10000
        assert rows[0]["unit_price"] == pytest.approx(10000.0)

    def test_complementary_files_accumulate(self, db):
        """同 key 两个不重叠文件的贡献 → 聚合行累加"""
        db.upsert_batch([make_row(tokens=100, cost=1.0, source_file="a_2026-08-01_2026-08-10.csv")])
        db.upsert_batch([make_row(tokens=50, cost=0.5, source_file="b_2026-08-11_2026-08-20.csv")])

        rows, _ = db.query()
        assert len(rows) == 1
        assert rows[0]["tokens"] == 150
        assert rows[0]["cost"] == pytest.approx(1.5)
        assert set(rows[0]["source_file"].split(",")) == {
            "a_2026-08-01_2026-08-10.csv", "b_2026-08-11_2026-08-20.csv",
        }
        n_src = db.conn.execute("SELECT COUNT(*) FROM record_sources").fetchone()[0]
        assert n_src == 2

    def test_same_file_reread_replaces_contribution(self, db):
        """同文件重复导入: 替换该文件的贡献, 不重复累加"""
        db.upsert_batch([make_row(tokens=100, cost=1.0, source_file="a.csv")])
        db.upsert_batch([make_row(tokens=120, cost=1.2, source_file="a.csv")])

        rows, _ = db.query()
        assert rows[0]["tokens"] == 120
        assert rows[0]["cost"] == pytest.approx(1.2)
        n_src = db.conn.execute("SELECT COUNT(*) FROM record_sources").fetchone()[0]
        assert n_src == 1

    def test_zero_tokens_keeps_unit_price(self, db):
        """无 tokens (纯费用) 记录: 单价沿用贡献值, 不做除法"""
        db.upsert_batch([make_row(tokens=0, cost=5.0, unit_price=3.3)])
        rows, _ = db.query()
        assert rows[0]["unit_price"] == pytest.approx(3.3)

    def test_call_unit_aggregates_per_call_price(self, db):
        """按次计费: tokens 列累计次数, 单价 = 总费用 / 总次数 (元/次)"""
        db.upsert_batch([make_row(
            model="server-tool-search", type_="网页搜索", tokens=2, cost=0.01,
            unit_price=0.005, unit="call", source_file="a_2026-11-01_2026-11-02.csv",
        )])
        db.upsert_batch([make_row(
            model="server-tool-search", type_="网页搜索", tokens=3, cost=0.015,
            unit_price=0.005, unit="call", source_file="b_2026-11-03_2026-11-04.csv",
        )])
        rows, _ = db.query()
        assert len(rows) == 1
        assert rows[0]["unit"] == "call"
        assert rows[0]["tokens"] == 5
        assert rows[0]["cost"] == pytest.approx(0.025)
        assert rows[0]["unit_price"] == pytest.approx(0.005)


class TestReplaceKeysBatch:
    def test_replace_clears_other_contributions(self, db):
        """强制覆盖: 该 key 的全部贡献被替换为本次记录"""
        db.upsert_batch([
            make_row(tokens=100, cost=1.0, source_file="a.csv"),
            make_row(tokens=50, cost=0.5, source_file="b.csv"),
        ])
        n = db.replace_keys_batch([make_row(tokens=999, cost=9.9, source_file="c.csv")])
        assert n == 1

        rows, _ = db.query()
        assert rows[0]["tokens"] == 999
        assert rows[0]["source_file"] == "c.csv"
        n_src = db.conn.execute("SELECT COUNT(*) FROM record_sources").fetchone()[0]
        assert n_src == 1


# ── 冲突检测 ──────────────────────────────────────────

class TestCheckConflicts:
    def test_empty(self, db):
        assert db.check_conflicts([]) == {"new": [], "same": [], "merges": [], "conflicts": []}

    def test_new(self, db):
        res = db.check_conflicts([make_row()])
        assert len(res["new"]) == 1
        assert not res["same"] and not res["merges"] and not res["conflicts"]

    def test_same_file_same_values(self, db):
        db.upsert_batch([make_row(tokens=100, cost=1.0, source_file="a.csv")])
        res = db.check_conflicts([make_row(tokens=100, cost=1.0, source_file="a.csv")])
        assert len(res["same"]) == 1

    def test_same_file_changed_values(self, db):
        """同文件再导入但数值变了 → 冲突 (需用户裁决)"""
        db.upsert_batch([make_row(tokens=100, cost=1.0, source_file="a.csv")])
        res = db.check_conflicts([make_row(tokens=200, cost=2.0, source_file="a.csv")])
        assert len(res["conflicts"]) == 1
        c = res["conflicts"][0]
        assert c["row"]["tokens"] == 200
        assert c["existing"]["tokens"] == 100
        assert c["old_file"] == "a.csv" and c["new_file"] == "a.csv"

    def test_disjoint_file_merges(self, db):
        """其他文件且文件名区段不重叠 → 互补合并"""
        db.upsert_batch([make_row(source_file="a_2026-08-01_2026-08-10.csv")])
        res = db.check_conflicts([make_row(source_file="b_2026-08-11_2026-08-20.csv")])
        assert len(res["merges"]) == 1

    def test_overlapping_file_conflicts(self, db):
        """其他文件且文件名区段重叠 → 冲突"""
        db.upsert_batch([make_row(source_file="a_2026-08-01_2026-08-31.csv")])
        res = db.check_conflicts([make_row(source_file="b_2026-08-15_2026-08-31.csv")])
        assert len(res["conflicts"]) == 1

    def test_unknown_filename_conflicts(self, db):
        """文件名无日期 → 保守判冲突"""
        db.upsert_batch([make_row(source_file="a.csv")])
        res = db.check_conflicts([make_row(source_file="b.csv")])
        assert len(res["conflicts"]) == 1

    def test_conflict_existing_is_aggregate(self, db):
        """冲突条目的 existing 应为聚合行数值 (两个文件之和)"""
        db.upsert_batch([
            make_row(tokens=100, cost=1.0, source_file="a_2026-08-01_2026-08-10.csv"),
            make_row(tokens=50, cost=0.5, source_file="b_2026-08-11_2026-08-20.csv"),
        ])
        res = db.check_conflicts([make_row(tokens=999, cost=9.9, source_file="c_2026-08-01_2026-08-31.csv")])
        assert len(res["conflicts"]) == 1
        assert res["conflicts"][0]["existing"]["tokens"] == 150

    def test_different_keys_independent(self, db):
        """不同 key 互不影响"""
        db.upsert_batch([make_row(model="GLM-5", source_file="a.csv")])
        res = db.check_conflicts([make_row(model="DeepSeek-V4-Pro", source_file="b.csv")])
        assert len(res["new"]) == 1


# ── 替换导入: 查重叠旧账单 + 删除 ─────────────────────

class TestFindOverlappingSourceFiles:
    def test_no_sources(self, db):
        assert db.find_overlapping_source_files("Paratera", ("2026-08-01", "2026-08-31")) == []

    def test_overlapping_found(self, db):
        db.upsert_batch([make_row(source_file="paratera_2026-08-01_2026-08-31.csv")])
        assert db.find_overlapping_source_files(
            "Paratera", ("2026-08-15", "2026-08-31")
        ) == ["paratera_2026-08-01_2026-08-31.csv"]

    def test_disjoint_not_found(self, db):
        db.upsert_batch([make_row(source_file="paratera_2026-07-01_2026-07-31.csv")])
        assert db.find_overlapping_source_files(
            "Paratera", ("2026-08-01", "2026-08-31")
        ) == []

    def test_other_platform_not_found(self, db):
        """同日期区段但不同平台 → 不替换"""
        db.upsert_batch([make_row(platform="DeepSeek",
                                  source_file="deepseek_2026-08-01_2026-08-31.csv")])
        assert db.find_overlapping_source_files(
            "Paratera", ("2026-08-01", "2026-08-31")
        ) == []

    def test_platform_iterable_scopes_to_all_given(self, db):
        db.upsert_batch([
            make_row(platform="Paratera", source_file="paratera_2026-08-01_2026-08-31.csv"),
            make_row(platform="DeepSeek", source_file="deepseek_2026-08-01_2026-08-31.csv"),
            make_row(platform="GLM", source_file="glm_2026-08-01_2026-08-31.csv"),
        ])
        assert db.find_overlapping_source_files(
            ["Paratera", "DeepSeek"], ("2026-08-01", "2026-08-31")
        ) == ["deepseek_2026-08-01_2026-08-31.csv", "paratera_2026-08-01_2026-08-31.csv"]

    def test_unknown_new_range_replaces_all(self, db):
        """新文件名无日期 → 保守视为重叠, 同平台旧账单全部返回"""
        db.upsert_batch([
            make_row(source_file="paratera_2026-07-01_2026-07-31.csv"),
            make_row(source_file="paratera_2026-08-01_2026-08-31.csv"),
        ])
        assert len(db.find_overlapping_source_files("Paratera", None)) == 2

    def test_unknown_old_range_replaces(self, db):
        """旧文件名无日期 → 保守视为重叠"""
        db.upsert_batch([make_row(source_file="legacy_bill.csv")])
        assert db.find_overlapping_source_files(
            "Paratera", ("2026-08-01", "2026-08-31")
        ) == ["legacy_bill.csv"]

    def test_empty_platform_means_unscoped(self, db):
        db.upsert_batch([make_row(source_file="paratera_2026-08-01_2026-08-31.csv")])
        assert db.find_overlapping_source_files(
            [], ("2026-08-01", "2026-08-31")
        ) == ["paratera_2026-08-01_2026-08-31.csv"]

    def test_empty_name_ignored(self, db):
        db.upsert_batch([make_row(source_file="")])
        assert db.find_overlapping_source_files("Paratera", None) == []


class TestReplaceImport:
    """替换导入: 删旧贡献 + 写新记录, 同一事务"""

    def test_returns_deleted_and_written(self, db):
        db.upsert_batch([
            make_row(source_file="old_2026-08-01_2026-08-31.csv"),
            make_row(model="GLM-5-Pro", source_file="old_2026-08-01_2026-08-31.csv"),
        ])
        deleted, written = db.replace_import(
            ["old_2026-08-01_2026-08-31.csv"],
            [make_row(tokens=9999, cost=9.9, source_file="new_2026-08-01_2026-08-31.csv")],
        )
        assert (deleted, written) == (2, 1)

        rows, total = db.query()
        assert total == 1                      # 旧账单两个 key 都被替换, 只留新 key
        assert rows[0]["tokens"] == 9999
        assert rows[0]["source_file"] == "new_2026-08-01_2026-08-31.csv"

    def test_other_files_untouched(self, db):
        """只替换指定旧账单, 互补文件的贡献照常累加"""
        db.upsert_batch([
            make_row(tokens=100, cost=1.0, source_file="a_2026-08-01_2026-08-10.csv"),
            make_row(tokens=50, cost=0.5, source_file="b_2026-08-11_2026-08-20.csv"),
        ])
        db.replace_import(
            ["a_2026-08-01_2026-08-10.csv"],
            [make_row(tokens=70, cost=0.7, source_file="c_2026-08-01_2026-08-31.csv")],
        )
        rows, _ = db.query()
        assert rows[0]["tokens"] == 120
        assert set(rows[0]["source_file"].split(",")) == {
            "b_2026-08-11_2026-08-20.csv", "c_2026-08-01_2026-08-31.csv",
        }

    def test_write_failure_rolls_back_delete(self, db):
        """故障注入: 删掉旧贡献后写入抛异常 → 旧聚合行与贡献明细完整保留"""
        old_file = "old_2026-08-01_2026-08-31.csv"
        db.upsert_batch([
            make_row(tokens=100, cost=1.0, source_file=old_file),
            make_row(model="GLM-5-Pro", tokens=200, cost=2.0, source_file=old_file),
        ])
        before_rows, before_total = db.query()
        before_src = db.conn.execute(
            "SELECT date, model, source_file, tokens, cost FROM record_sources ORDER BY model"
        ).fetchall()

        good = make_row(tokens=9999, cost=9.9, source_file="new_2026-08-01_2026-08-31.csv")
        bad = make_row(tokens="不是数字", cost=9.9, source_file="new_2026-08-01_2026-08-31.csv")

        with pytest.raises(ValueError):
            db.replace_import([old_file], [good, bad])

        after_rows, after_total = db.query()
        assert after_total == before_total == 2
        assert after_rows == before_rows           # 聚合行原样, 无 tokens=0 空行
        after_src = db.conn.execute(
            "SELECT date, model, source_file, tokens, cost FROM record_sources ORDER BY model"
        ).fetchall()
        assert after_src == before_src             # 旧贡献没有被删掉
        assert all(r["source_file"] == old_file for r in after_src)

    def test_failed_import_keeps_db_usable(self, db):
        """回滚后连接仍可用, 后续正常导入不受影响"""
        db.upsert_batch([make_row(tokens=100, cost=1.0, source_file="a.csv")])
        with pytest.raises(ValueError):
            db.replace_import(["a.csv"], [make_row(tokens="x", cost=1.0, source_file="b.csv")])

        n = db.upsert_batch([make_row(tokens=5, cost=0.5, source_file="c.csv")])
        assert n == 1
        assert db.query()[1] == 1

    def test_empty_inputs_are_noop(self, db):
        db.upsert_batch([make_row(source_file="a.csv")])
        assert db.replace_import([], []) == (0, 0)
        assert db.replace_import(None, [make_row(source_file="b.csv")])[1] == 1
        assert db.query()[1] == 1


class TestMergeImport:
    """重叠账单逐 key 合并: 完整覆盖整份替换, 部分重叠按值高低取舍"""

    OLD = "paratera_2026-10-01_2026-10-31.csv"
    NEW = "paratera_2026-10-15_2026-10-31.csv"

    def _seed(self, db):
        db.upsert_batch([
            make_row(date="2026-10-01", tokens=1000, cost=1.0, source_file=self.OLD),
            make_row(date="2026-10-20", tokens=2000, cost=2.0, source_file=self.OLD),
        ])

    def _by_date(self, db):
        return {r["date"]: r for r in db.query()[0]}

    def test_partial_keeps_keys_outside_new_range(self, db):
        """部分重叠: 新账单区段之外的旧数据不丢"""
        self._seed(db)
        res = db.merge_import(
            [make_row(date="2026-10-20", tokens=2000, cost=2.0, source_file=self.NEW)],
            partial_merge_files=[self.OLD],
        )
        rows = self._by_date(db)
        assert rows["2026-10-01"]["tokens"] == 1000              # 10-01 不在新区段内 → 保留
        assert rows["2026-10-01"]["source_file"] == self.OLD
        assert rows["2026-10-20"]["tokens"] == 2000              # 同值 → 新账单接管
        assert rows["2026-10-20"]["source_file"] == self.NEW
        assert res == {"deleted": 1, "written": 1, "kept": 0, "kept_rows": []}

    def test_partial_new_value_wins_when_higher(self, db):
        self._seed(db)
        res = db.merge_import(
            [make_row(date="2026-10-20", tokens=3000, cost=3.0, source_file=self.NEW)],
            partial_merge_files=[self.OLD],
        )
        rows = self._by_date(db)
        assert rows["2026-10-20"]["tokens"] == 3000              # 不累加成 5000
        assert res["deleted"] == 1 and res["written"] == 1 and res["kept"] == 0

    def test_partial_lower_value_kept_by_default(self, db):
        """部分重叠且新值更低 → 视为部分导出, 保留旧值并报告 kept"""
        self._seed(db)
        new_row = make_row(date="2026-10-20", tokens=800, cost=0.8, source_file=self.NEW)
        res = db.merge_import([new_row], partial_merge_files=[self.OLD])

        rows = self._by_date(db)
        assert rows["2026-10-20"]["tokens"] == 2000              # 旧值保留
        assert rows["2026-10-20"]["cost"] == pytest.approx(2.0)
        assert rows["2026-10-20"]["source_file"] == self.OLD
        assert res["kept"] == 1 and res["written"] == 0 and res["deleted"] == 0
        kept = res["kept_rows"][0]
        assert kept["row"] is new_row
        assert kept["old_file"] == self.OLD
        assert (kept["old_tokens"], kept["old_cost"]) == (2000, pytest.approx(2.0))

    def test_partial_lower_value_forced_by_prefer_new(self, db):
        """--replace-lower: 部分重叠也以新值为准 (明确的向下修正)"""
        self._seed(db)
        res = db.merge_import(
            [make_row(date="2026-10-20", tokens=800, cost=0.8, source_file=self.NEW)],
            partial_merge_files=[self.OLD],
            prefer_new=True,
        )
        rows = self._by_date(db)
        assert rows["2026-10-20"]["tokens"] == 800
        assert rows["2026-10-20"]["source_file"] == self.NEW
        assert res["kept"] == 0 and res["written"] == 1

    def test_full_cover_deletes_disappeared_keys(self, db):
        """完整覆盖: 重导出中消失的 key 被删除, 即使新值更低也以新值为准"""
        db.upsert_batch([
            make_row(date="2026-10-01", model="GLM-5", tokens=1000, cost=1.0,
                     source_file=self.OLD),
            make_row(date="2026-10-01", model="Kimi-K2.5", tokens=500, cost=0.5,
                     source_file=self.OLD),
        ])
        res = db.merge_import(
            [make_row(date="2026-10-01", model="GLM-5", tokens=700, cost=0.7,
                      source_file="paratera_2026-10-01_2026-10-31_reexport.csv")],
            full_replace_files=[self.OLD],
        )
        rows, total = db.query()
        assert total == 1                                        # Kimi 行随旧账单删除
        assert rows[0]["model"] == "GLM-5"
        assert rows[0]["tokens"] == 700                          # 完整覆盖下向下修正生效
        assert res == {"deleted": 2, "written": 1, "kept": 0, "kept_rows": []}

    def test_partial_replaces_duplicate_old_contributions(self, db):
        """多个旧账单都有同 key 的重复贡献时, 新贡献一并取代, 不只删第一个"""
        db.upsert_batch([
            make_row(date="2026-10-20", tokens=2000, cost=2.0, source_file=self.OLD),
            make_row(date="2026-10-20", tokens=2000, cost=2.0,
                     source_file="paratera_2026-10-10_2026-10-31.csv"),
        ])
        res = db.merge_import(
            [make_row(date="2026-10-20", tokens=2500, cost=2.5, source_file=self.NEW)],
            partial_merge_files=[self.OLD, "paratera_2026-10-10_2026-10-31.csv"],
        )
        rows = self._by_date(db)
        assert rows["2026-10-20"]["tokens"] == 2500
        assert res["deleted"] == 2

    def test_complementary_files_untouched(self, db):
        """区段不重叠的互补贡献不参与合并, 照常累加"""
        db.upsert_batch([
            make_row(date="2026-09-15", tokens=100, cost=0.1,
                     source_file="paratera_2026-09-01_2026-09-30.csv"),
        ])
        db.merge_import(
            [make_row(date="2026-10-20", tokens=200, cost=0.2, source_file=self.NEW)],
            partial_merge_files=[self.OLD],
        )
        rows = self._by_date(db)
        assert rows["2026-09-15"]["tokens"] == 100
        assert rows["2026-10-20"]["tokens"] == 200

    def test_empty_inputs_noop(self, db):
        self._seed(db)
        res = db.merge_import([])
        assert res == {"deleted": 0, "written": 0, "kept": 0, "kept_rows": []}
        assert db.query()[1] == 2


class TestIsLowerValue:
    @pytest.mark.parametrize("new,old,expected", [
        ((1000, 1.0), (1000, 1.0), False),      # 一致 → 不算更低
        ((1200, 1.2), (1000, 1.0), False),      # 更高
        ((900, 1.2), (1000, 1.0), True),        # tokens 更低
        ((1000, 0.9), (1000, 1.0), True),       # 金额更低 (向下修正)
        ((0, 0.0), (10, 0.1), True),
    ])
    def test_compare(self, new, old, expected):
        row = make_row(tokens=new[0], cost=new[1])
        olds = [{"source_file": "a.csv", "tokens": old[0], "cost": old[1]}]
        assert _is_lower_value(row, olds) is expected

    def test_uses_largest_old_contribution(self):
        """多条旧贡献 (重复数据) 取最大的一份作基准, 不累加"""
        row = make_row(tokens=1500, cost=1.5)
        olds = [
            {"source_file": "a.csv", "tokens": 1000, "cost": 1.0},
            {"source_file": "b.csv", "tokens": 2000, "cost": 2.0},
        ]
        assert _is_lower_value(row, olds) is True


class TestDeleteSources:
    def test_delete_removes_rows_and_aggregate(self, db):
        """唯一来源被删除 → 聚合行一并删除 (不留 tokens=0 空行)"""
        db.upsert_batch([make_row(source_file="a_2026-08-01_2026-08-31.csv")])
        assert db.delete_sources(["a_2026-08-01_2026-08-31.csv"]) == 1

        _, total = db.query()
        assert total == 0
        assert db.conn.execute("SELECT COUNT(*) FROM record_sources").fetchone()[0] == 0

    def test_delete_one_of_two_contributions(self, db):
        """互补数据: 删除一个来源后聚合行按剩余贡献重算"""
        db.upsert_batch([
            make_row(tokens=100, cost=1.0, source_file="a_2026-08-01_2026-08-10.csv"),
            make_row(tokens=50, cost=0.5, source_file="b_2026-08-11_2026-08-20.csv"),
        ])
        db.delete_sources(["a_2026-08-01_2026-08-10.csv"])

        rows, total = db.query()
        assert total == 1
        assert rows[0]["tokens"] == 50
        assert rows[0]["cost"] == pytest.approx(0.5)
        assert rows[0]["source_file"] == "b_2026-08-11_2026-08-20.csv"

    def test_multi_key_and_multi_file(self, db):
        db.upsert_batch([
            make_row(source_file="a.csv"),
            make_row(model="GLM-5-Pro", source_file="a.csv"),
            make_row(model="Kimi-K2.5", source_file="b.csv"),
        ])
        assert db.delete_sources(["a.csv", "b.csv"]) == 3
        assert db.query()[1] == 0

    def test_empty_input_noop(self, db):
        db.upsert_batch([make_row(source_file="a.csv")])
        assert db.delete_sources([]) == 0
        assert db.delete_sources(None) == 0
        assert db.query()[1] == 1

    def test_unknown_file_noop(self, db):
        db.upsert_batch([make_row(source_file="a.csv")])
        assert db.delete_sources(["nope.csv"]) == 0
        assert db.query()[1] == 1


# ── 查询与聚合 ────────────────────────────────────────

class TestQuery:
    @pytest.fixture(autouse=True)
    def _seed(self, db):
        db.upsert_batch([
            make_row(date="2026-08-01", platform="Paratera", project="vscode",
                     model="GLM-5", type_="输入", tokens=100, cost=1.0),
            make_row(date="2026-08-02", platform="Paratera", project="vscode",
                     model="GLM-5", type_="输出", tokens=200, cost=2.0),
            make_row(date="2026-08-03", platform="DeepSeek", project="prod",
                     model="DeepSeek-V3", type_="输入", tokens=300, cost=3.0),
        ])

    def test_get_all(self, db):
        rows, total = db.query()
        assert total == 3 and len(rows) == 3

    def test_filter_date_range(self, db):
        rows, total = db.query(bill_start="2026-08-02", bill_end="2026-08-03")
        assert total == 2 and {r["date"] for r in rows} == {"2026-08-02", "2026-08-03"}

    def test_filter_field(self, db):
        rows, total = db.query(platform="DeepSeek")
        assert total == 1 and rows[0]["model"] == "DeepSeek-V3"

    def test_filter_multiple(self, db):
        rows, total = db.query(platform="Paratera", type_="输出")
        assert total == 1 and rows[0]["date"] == "2026-08-02"

    def test_keyword(self, db):
        rows, total = db.query(keyword="V3")
        assert total == 1 and rows[0]["model"] == "DeepSeek-V3"

    def test_pagination_and_order(self, db):
        rows, total = db.query(order_by="date ASC", limit=2, offset=1)
        assert total == 3 and len(rows) == 2
        assert rows[0]["date"] == "2026-08-02"


class TestAggregates:
    @pytest.fixture(autouse=True)
    def _seed(self, db):
        db.upsert_batch([
            make_row(date="2026-08-01", platform="A", tokens=100, cost=1.0),
            make_row(date="2026-08-01", platform="B", tokens=200, cost=2.0),
            make_row(date="2026-09-01", platform="A", tokens=400, cost=4.0),
        ])

    def test_aggregate_by_date(self, db):
        rows = db.aggregate_by_date(value_field="cost")
        by_period = {r["period"]: r["total"] for r in rows}
        assert by_period["2026-08-01"] == pytest.approx(3.0)
        assert by_period["2026-09-01"] == pytest.approx(4.0)

    def test_aggregate_by_month(self, db):
        rows = db.aggregate_by_date(value_field="tokens",
                                    group_by="strftime('%Y-%m', date)")
        by_period = {r["period"]: r["total"] for r in rows}
        assert by_period["2026-08"] == 300
        assert by_period["2026-09"] == 400

    def test_aggregate_by_field(self, db):
        rows = db.aggregate_by_field(value_field="cost", group_field="platform")
        assert rows[0]["name"] == "A" and rows[0]["total"] == pytest.approx(5.0)

    def test_aggregate_with_filters(self, db):
        rows = db.aggregate_by_date(value_field="cost",
                                    filters={"platform": "B"})
        assert len(rows) == 1 and rows[0]["total"] == pytest.approx(2.0)

    def test_get_distinct(self, db):
        assert db.get_distinct("platform") == ["A", "B"]
        assert db.get_distinct("date") == []  # 不在允许列表

    def test_get_date_range(self, db):
        assert db.get_date_range() == ("2026-08-01", "2026-09-01")
