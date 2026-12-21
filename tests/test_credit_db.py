"""src/credit_db.py + importer 积分写入 - WorkBuddy 积分独立库"""

import os

import pandas as pd
import pytest

from credit_db import CreditDatabase
from db import Database
from importer import process_single_file_replace


WB_HEADERS = [
    "时间", "模型", "缓存输入", "输入", "输出", "缓存写入token数", "积分消耗", "等价账单",
    "缓存输入单价", "输入单价", "输出单价", "缓存写入单价",
]


def wb_row(time="2026-12-20T10:00", model="deepseek-v4.1-flash",
           cache_input="1000", inp="500", out="100", cache_write="0",
           credits="10", equiv="0.001", p_cache="0.2", p_in="2", p_out="8", p_cw="2"):
    return {
        "时间": time, "模型": model,
        "缓存输入": cache_input,
        "输入": inp,
        "输出": out, "缓存写入token数": cache_write,
        "积分消耗": credits, "等价账单": equiv,
        "缓存输入单价": p_cache, "输入单价": p_in,
        "输出单价": p_out, "缓存写入单价": p_cw,
    }


def write_csv(tmp_path, name, rows):
    path = tmp_path / name
    pd.DataFrame(rows, columns=WB_HEADERS).to_csv(path, index=False, encoding="utf-8-sig")
    return str(path)


@pytest.fixture
def dbs(tmp_path):
    db = Database(str(tmp_path / "ledger.db"))
    db.connect()
    cdb = CreditDatabase(str(tmp_path / "credit.db"))
    cdb.connect()
    yield db, cdb
    cdb.close()
    db.close()


class TestCreditDatabase:
    def test_create_and_write(self, dbs):
        db, cdb = dbs
        res = cdb.merge_import([
            {"time": "2026-12-20T10:00", "platform": "Workbuddy", "project": "dsh",
             "model": "HY-4-Flash", "credits": 3.5, "source_file": "workbuddy_a.csv"},
            {"time": "2026-12-20T11:00", "platform": "Workbuddy", "project": "dsh",
             "model": "HY-4-Flash", "credits": 4.5, "source_file": "workbuddy_a.csv"},
        ])
        assert res["written"] == 2
        rows = cdb.get_all()
        assert len(rows) == 2
        assert sum(r["credits"] for r in rows) == pytest.approx(8.0)
        assert cdb.list_source_files() == ["workbuddy_a.csv"]

    def test_same_file_reimport_idempotent(self, dbs):
        db, cdb = dbs
        rec = [{"time": "2026-12-20T10:00", "platform": "Workbuddy", "project": "dsh",
                "model": "HY-4-Flash", "credits": 3.5, "source_file": "workbuddy_a.csv"}]
        cdb.merge_import(rec)
        cdb.merge_import(rec, full_replace_files=["workbuddy_a.csv"])
        rows = cdb.get_all()
        assert len(rows) == 1 and rows[0]["credits"] == pytest.approx(3.5)

    def test_overlap_full_replace_drops_old_credits(self, dbs):
        db, cdb = dbs
        old = [{"time": "2026-12-20T10:00", "platform": "Workbuddy", "project": "dsh",
                "model": "HY-4-Flash", "credits": 3.5, "source_file": "workbuddy_2026-12-20_2026-12-20.csv"},
               {"time": "2026-12-20T11:00", "platform": "Workbuddy", "project": "dsh",
                "model": "HY-4-Flash", "credits": 4.5, "source_file": "workbuddy_2026-12-20_2026-12-20.csv"}]
        new = [{"time": "2026-12-20T10:00", "platform": "Workbuddy", "project": "dsh",
                "model": "HY-4-Flash", "credits": 1.0, "source_file": "workbuddy_2026-12-19_2026-12-20.csv"}]
        cdb.merge_import(old)
        cdb.merge_import(new, full_replace_files=["workbuddy_2026-12-20_2026-12-20.csv"])
        rows = cdb.get_all()
        assert len(rows) == 1
        assert rows[0]["credits"] == pytest.approx(1.0)
        assert rows[0]["source_file"] == "workbuddy_2026-12-19_2026-12-20.csv"

    def test_partial_merge_keeps_lower(self, dbs):
        db, cdb = dbs
        cdb.merge_import([{"time": "2026-12-20T10:00", "platform": "Workbuddy",
                           "project": "dsh", "model": "HY-4-Flash", "credits": 5.0,
                           "source_file": "workbuddy_2026-12-01_2026-12-20.csv"}])
        res = cdb.merge_import(
            [{"time": "2026-12-20T10:00", "platform": "Workbuddy", "project": "dsh",
              "model": "HY-4-Flash", "credits": 2.0,
              "source_file": "workbuddy_2026-12-10_2026-12-20.csv"}],
            partial_merge_files=["workbuddy_2026-12-01_2026-12-20.csv"],
        )
        assert res["kept"] == 1
        assert cdb.get_all()[0]["credits"] == pytest.approx(5.0)

    def test_clear(self, dbs):
        db, cdb = dbs
        cdb.merge_import([{"time": "2026-12-20T10:00", "platform": "Workbuddy",
                           "project": "dsh", "model": "HY-4-Flash", "credits": 5.0,
                           "source_file": "a.csv"}])
        cdb.clear()
        assert cdb.get_all() == []


class TestImportWritesBoth:
    def test_import_writes_credits_and_tokens(self, dbs, tmp_path, import_env):
        db, cdb = dbs
        p = write_csv(tmp_path, "workbuddy_2026-12-20_2026-12-20.csv", [
            wb_row(time="2026-12-20T10:00", credits="10"),
            wb_row(time="2026-12-20T11:00", credits="5"),
        ])
        res = process_single_file_replace(db, p, credit_db=cdb)
        assert res["credits"] == 2
        credits = cdb.get_all()
        assert sum(c["credits"] for c in credits) == pytest.approx(15.0)
        assert {c["time"] for c in credits} == {"2026-12-20T10:00", "2026-12-20T11:00"}
        rows = db.get_all()
        assert rows
        assert all(r["platform"] == "Workbuddy" for r in rows)
        assert all("credit" not in k for r in rows for k in r)

    def test_reimport_idempotent(self, dbs, tmp_path, import_env):
        db, cdb = dbs
        p = write_csv(tmp_path, "workbuddy_2026-12-20_2026-12-20.csv", [
            wb_row(credits="10"),
        ])
        process_single_file_replace(db, p, credit_db=cdb)
        p2 = write_csv(tmp_path, "workbuddy_2026-12-20_2026-12-20.csv", [
            wb_row(credits="10"),
        ])
        process_single_file_replace(db, p2, credit_db=cdb)
        assert sum(c["credits"] for c in cdb.get_all()) == pytest.approx(10.0)

    def test_web_only_row_credit_written(self, dbs, tmp_path, import_env):
        db, cdb = dbs
        p = write_csv(tmp_path, "workbuddy_2026-12-20_2026-12-20.csv", [
            wb_row(time="2026-12-20T12:00", model="hy4flash-ranked",
                   cache_input="0", inp="0", out="0", credits="2.5", equiv="0"),
        ])
        res = process_single_file_replace(db, p, credit_db=cdb)
        assert res["records"] == 0
        assert res["credits"] == 1
        credits = cdb.get_all()
        assert credits[0]["model"] == "hy4flash-ranked"
        assert credits[0]["credits"] == pytest.approx(2.5)
        assert db.get_all() == []
