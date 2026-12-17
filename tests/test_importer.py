"""src/importer.py - 文件读取、解析、聚合、导入 (替换 / 两阶段)、归档"""

import csv
import io
import os
import zipfile

import pytest

from conftest import PARATERA_HEADERS, make_paratera_row, write_xlsx
from importer import (
    NoPresetError,
    _is_xlsx_file,
    _merge_by_key,
    _post_process,
    archive_file,
    collect_input_files,
    commit_import,
    normalize_input_file,
    normalize_input_files,
    parse_records_from_file,
    process_single_file,
    process_single_file_replace,
    read_csv,
    read_xlsx,
    scan_input_files,
)


# ── 文件读取 ──────────────────────────────────────────

class TestFileReading:
    def test_is_xlsx_magic(self, tmp_path):
        p = str(tmp_path / "renamed.csv")
        write_xlsx(p, [{"a": 1}])  # xlsx 内容, .csv 后缀
        assert _is_xlsx_file(p) is True
        plain = tmp_path / "plain.csv"
        plain.write_text("a,b\n1,2\n", encoding="utf-8")
        assert _is_xlsx_file(str(plain)) is False

    def test_read_csv_utf8(self, tmp_path):
        p = tmp_path / "t.csv"
        p.write_text("模型,金额\nGLM-5,1.5\n", encoding="utf-8")
        rows = read_csv(str(p))
        assert rows == [{"模型": "GLM-5", "金额": "1.5"}]

    def test_read_csv_gbk_fallback(self, tmp_path):
        p = tmp_path / "t.csv"
        p.write_text("模型,金额\nGLM-5,1.5\n", encoding="gbk")
        rows = read_csv(str(p))
        assert rows[0]["模型"] == "GLM-5"

    def test_read_xlsx(self, tmp_path):
        p = str(tmp_path / "t.xlsx")
        write_xlsx(p, [{"模型": "GLM-5", "金额": "1.5"}])
        rows = read_xlsx(p)
        assert rows[0]["模型"] == "GLM-5"

    def test_scan_input_files_sorted(self, import_env):
        input_dir, _ = import_env
        for name in ["b.csv", "a.csv", "c.txt", "d.zip", "~$lock.xlsx"]:
            open(os.path.join(input_dir, name), "w").close()
        files = scan_input_files()
        names = [os.path.basename(f) for f in files]
        assert "c.txt" not in names and "~$lock.xlsx" not in names
        assert set(names) == {"a.csv", "b.csv", "d.zip"}


class TestCollectInputFiles:
    def test_default_scans_input_dir(self, import_env):
        input_dir, _ = import_env
        for name in ("a.csv", "b.zip"):
            open(os.path.join(input_dir, name), "w").close()
        names = [os.path.basename(f) for f in collect_input_files()]
        assert set(names) == {"a.csv", "b.zip"}

    def test_explicit_file_and_directory(self, tmp_path):
        folder = tmp_path / "downloads"
        folder.mkdir()
        a = folder / "a.csv"
        a.write_text("x\n", encoding="utf-8")
        b = folder / "b.xlsx"
        b.write_bytes(b"PK\x03\x04")
        skip = folder / "note.txt"
        skip.write_text("x", encoding="utf-8")

        files = collect_input_files([str(a), str(folder), str(a)])
        assert {os.path.basename(f) for f in files} == {"a.csv", "b.xlsx"}
        assert len(files) == 2

    def test_missing_path_raises(self, tmp_path):
        with pytest.raises(FileNotFoundError, match="路径不存在"):
            collect_input_files([str(tmp_path / "nope.csv")])

    def test_unsupported_file_raises(self, tmp_path):
        p = tmp_path / "note.txt"
        p.write_text("x", encoding="utf-8")
        with pytest.raises(ValueError, match="不支持的文件类型"):
            collect_input_files([str(p)])

    def test_duplicate_paths_kept_once(self, tmp_path):
        p = tmp_path / "a.csv"
        p.write_text("x\n", encoding="utf-8")
        assert len(collect_input_files([str(p), str(p)])) == 1


class TestArchiveKeepSource:
    def test_external_file_keep_source_copies(self, import_env, tmp_path):
        _, archive_dir = import_env
        src = tmp_path / "external.csv"
        src.write_text("x\n", encoding="utf-8")

        name = archive_file(str(src), keep_source=True)
        assert name == "external.csv"
        assert src.exists()
        assert os.path.exists(os.path.join(archive_dir, name))

    def test_input_file_is_always_moved(self, import_env):
        input_dir, archive_dir = import_env
        src = os.path.join(input_dir, "a.csv")
        with open(src, "w", encoding="utf-8") as f:
            f.write("x\n")

        archive_file(src, keep_source=True)
        assert not os.path.exists(src)
        assert os.path.exists(os.path.join(archive_dir, "a.csv"))

    def test_same_name_archive_moves_previous_to_old(
        self, import_env, old_dir
    ):
        input_dir, archive_dir = import_env
        src = os.path.join(input_dir, "a.csv")
        for content in ("v1\n", "v2\n"):
            with open(src, "w", encoding="utf-8") as f:
                f.write(content)
            archive_file(src)

        with open(os.path.join(archive_dir, "a.csv"), encoding="utf-8") as f:
            assert f.read() == "v2\n"
        with open(os.path.join(old_dir, "a.csv"), encoding="utf-8") as f:
            assert f.read() == "v1\n"


# ── 解析 ──────────────────────────────────────────────

class TestParseRecords:
    def test_deepseek_fixture(self, deepseek_csv):
        records = parse_records_from_file(deepseek_csv)
        # 7 行数据, 2 行 request_count 被跳过
        assert len(records) == 5
        r = records[0]
        assert r["platform"] == "DeepSeek"
        assert r["model"] == "DeepSeek-V3"       # MODEL_MAP 归一化
        assert r["type"] == "缓存输入"
        assert r["bill_start"] == "2024-06-01"
        assert r["cost"] == pytest.approx(10.0)  # 0.002 * 5000
        assert "_price" not in r                  # 中间字段不落库

    def test_deepseek_search_fetch_ocr_imported_as_call(self, tmp_path):
        """搜索/抓取/OCR: amount 是次数, price 是元/次, 导入为 unit=call"""
        headers = ["user_id", "start_time_iso", "end_time_iso", "model", "name",
                   "api_key_name", "api_key", "type", "price", "amount"]
        row_tpl = {
            "user_id": "u1", "start_time_iso": "2026-11-02T00:00:00+08:00",
            "end_time_iso": "2026-11-03T00:00:00+08:00", "api_key_name": "dsh",
            "api_key": "sk-test", "price": "0.005",
        }
        lines = [",".join(headers)]
        for name, typ, amount, price in [
            ("server-tool-search", "function_call", "2", "0.005"),
            ("server-tool-fetch", "function_call", "3", "0.005"),
            ("tools-ocr", "function_call", "7", "0.0015"),
            ("tools-ocr", "request_count", "7", ""),
            ("DeepSeek-V4-Flash", "input_cache_hit_tokens", "1000", "0.00002"),
            ("DeepSeek-V4-Flash", "request_count", "5", "0.00002"),
        ]:
            row = {**row_tpl, "name": name, "type": typ,
                   "model": "" if typ.startswith("function_call") else name,
                   "amount": amount, "price": price}
            lines.append(",".join(row[h] for h in headers))
        p = tmp_path / "deepseek_2026-11-01_2026-11-02.csv"
        p.write_text("\n".join(lines) + "\n", encoding="utf-8")

        records = parse_records_from_file(str(p))
        assert len(records) == 4  # 两条 request_count 跳过
        calls = {r["type"]: r for r in records if r["unit"] == "call"}
        assert set(calls) == {"网页搜索", "网页抓取", "OCR识别"}
        assert calls["网页搜索"]["tokens"] == 2
        assert calls["网页搜索"]["cost"] == pytest.approx(0.01)
        assert calls["OCR识别"]["tokens"] == 7
        assert calls["OCR识别"]["cost"] == pytest.approx(0.0105)
        token_row = next(r for r in records if r["unit"] == "token")
        assert token_row["type"] == "缓存输入"
        assert token_row["cost"] == pytest.approx(0.02)  # 0.00002 * 1000

    def test_paratera_synthetic(self, paratera_xlsx_factory):
        path = paratera_xlsx_factory(
            "paratera_2026-08-01_2026-08-31.csv",
            [
                make_paratera_row(desc="文本输入:1,000tokens", cost=0.03),
                make_paratera_row(desc="文本输出:2,000tokens", cost=0.06),
                make_paratera_row(desc="缓存存储:99tokens", cost=0.0),
            ],
        )
        records = parse_records_from_file(path)
        assert len(records) == 2  # 缓存存储被跳过
        assert {r["type"] for r in records} == {"输入", "输出"}
        assert all(r["platform"] == "Paratera" for r in records)
        assert all(r["bill_start"] == "2026-08-01" for r in records)

    def test_paratera_new_spec_header(self, tmp_path):
        """2026-10 起明细列改名 "规格", 仍能按同一预设解析"""
        headers = ["规格" if h == "配置描述" else h for h in PARATERA_HEADERS]
        row = make_paratera_row(desc="文本输入:1,000tokens", cost=0.03, desc_col="规格")
        path = str(tmp_path / "paratera_2026-10-01_2026-10-31.csv")
        write_xlsx(path, [row], headers)

        records = parse_records_from_file(path)
        assert len(records) == 1
        assert records[0]["type"] == "输入"
        assert records[0]["tokens"] == 1000

    def test_unknown_preset_rejected(self, tmp_path):
        p = tmp_path / "unknown_platform.csv"
        p.write_text("foo,bar\n1,2\n", encoding="utf-8")
        with pytest.raises(NoPresetError):
            parse_records_from_file(str(p))

    def test_empty_file_returns_empty(self, tmp_path):
        p = tmp_path / "paratera_empty.csv"
        p.write_text("模型,配置描述,费用(元)\n", encoding="utf-8")
        assert parse_records_from_file(str(p)) == []


class TestMergeByKey:
    def test_in_file_merge_sums(self):
        records = [
            {"bill_start": "2026-08-01", "platform": "P", "project": "p",
             "model": "m", "type": "输入", "tokens": 100, "cost": 1.0,
             "source_file": "a.csv"},
            {"bill_start": "2026-08-01", "platform": "P", "project": "p",
             "model": "m", "type": "输入", "tokens": 50, "cost": 0.5,
             "source_file": "a.csv"},
            {"bill_start": "2026-08-02", "platform": "P", "project": "p",
             "model": "m", "type": "输入", "tokens": 10, "cost": 0.1,
             "source_file": "a.csv"},
        ]
        merged = _merge_by_key(records)
        assert len(merged) == 2
        first = merged[0]
        assert first["tokens"] == 150 and first["cost"] == pytest.approx(1.5)

    def test_order_preserved(self):
        def rec(date):
            return {"bill_start": date, "platform": "P", "project": "p",
                    "model": "m", "type": "输入", "tokens": 1, "cost": 1.0,
                    "source_file": "a.csv"}
        merged = _merge_by_key([rec("2026-08-03"), rec("2026-08-01")])
        assert [m["bill_start"] for m in merged] == ["2026-08-03", "2026-08-01"]


class TestPostProcess:
    def test_transient_price_removed(self):
        """内部算金额用的 _price 在后处理中清除, 不落库"""
        records = [{"tokens": 100, "cost": 2.0, "_price": 0.02, "type": "输入"}]
        _post_process(records)
        assert "_price" not in records[0]
        assert records[0]["cost"] == pytest.approx(2.0)

    def test_empty_records_filtered(self):
        records = [
            {"tokens": 0, "cost": 0.0, "type": ""},
            {"tokens": 5, "cost": 0.0, "type": ""},
        ]
        _post_process(records)
        assert len(records) == 1  # 空 (无 tokens 且无费用) 被丢弃

    def test_negative_cost_kept(self):
        """负费用 (退款) 不被过滤"""
        records = [{"tokens": 0, "cost": -1.0, "type": ""}]
        _post_process(records)
        assert len(records) == 1


# ── 替换导入 (端到端) ─────────────────────────────────

class TestReplaceImport:
    def test_first_import(self, db, import_env, paratera_xlsx_factory):
        p = paratera_xlsx_factory(
            "paratera_2026-08-01_2026-08-31.csv",
            [make_paratera_row(model="GLM-5", desc="输入:1,000tokens", cost=0.5)],
        )
        res = process_single_file_replace(db, p)
        assert res["platforms"] == ["Paratera"]
        assert res["date_range"] == ("2026-08-01", "2026-08-31")
        assert res["replaced"] == [] and res["deleted"] == 0
        assert res["written"] == 1
        assert not os.path.exists(p)  # 已归档

        rows, _ = db.query()
        assert rows[0]["tokens"] == 1000

    def test_partial_overlap_keeps_earlier_days(self, db, import_env, paratera_xlsx_factory, capsys):
        """仅部分重叠: 旧账单区段截止日之前的数据保留, 同 key 新值更高才生效"""
        old = paratera_xlsx_factory(
            "paratera_2026-10-01_2026-10-31.csv",
            [
                make_paratera_row(model="GLM-5", desc="输入:1,000tokens",
                                  bill_start="2026-10-01 00:00:00", cost=0.5),
                make_paratera_row(model="GLM-5", desc="输入:2,000tokens",
                                  bill_start="2026-10-31 00:00:00", cost=1.0),
            ],
        )
        process_single_file_replace(db, old)

        new = paratera_xlsx_factory(
            "paratera_2026-10-15_2026-10-31.csv",
            [make_paratera_row(model="GLM-5", desc="输入:9,999tokens",
                               bill_start="2026-10-31 00:00:00", cost=9.9)],
        )
        res = process_single_file_replace(db, new)
        out = capsys.readouterr().out
        assert "部分重叠旧账单 1 个 (逐 key 合并): paratera_2026-10-01_2026-10-31.csv" in out
        assert res["replaced"] == []
        assert res["merged"] == ["paratera_2026-10-01_2026-10-31.csv"]
        assert res["deleted"] == 1 and res["written"] == 1 and res["kept"] == 0

        rows, total = db.query()
        assert total == 2
        by_date = {r["date"]: r for r in rows}
        assert by_date["2026-10-01"]["tokens"] == 1000          # 区段外的旧数据不丢
        assert by_date["2026-10-31"]["tokens"] == 9999          # 新值更高 → 生效
        assert by_date["2026-10-31"]["source_file"] == "paratera_2026-10-15_2026-10-31.csv"

    def test_partial_lower_value_kept_and_reported(self, db, import_env,
                                                   paratera_xlsx_factory, capsys):
        """部分重叠且新值更低 → 保留旧值, 终端列出被忽略的行"""
        old = paratera_xlsx_factory(
            "paratera_2026-10-01_2026-10-31.csv",
            [make_paratera_row(model="GLM-5", desc="输入:2,000tokens",
                               bill_start="2026-10-20 00:00:00", cost=1.0)],
        )
        process_single_file_replace(db, old)

        new = paratera_xlsx_factory(
            "paratera_2026-10-15_2026-10-31.csv",
            [make_paratera_row(model="GLM-5", desc="输入:800tokens",
                               bill_start="2026-10-20 00:00:00", cost=0.4)],
        )
        res = process_single_file_replace(db, new)
        out = capsys.readouterr().out
        assert res["kept"] == 1 and res["written"] == 0
        assert "[保留旧值] 1 条" in out
        assert "旧 2,000 tokens/¥1.0000" in out and "新 800 tokens/¥0.4000" in out
        assert "paratera_2026-10-01_2026-10-31.csv" in out

        rows, _ = db.query()
        assert rows[0]["tokens"] == 2000
        assert rows[0]["source_file"] == "paratera_2026-10-01_2026-10-31.csv"
        assert not os.path.exists(new)                 # 忽略部分仍归档, 不留待重跑

    def test_replace_lower_overrides_kept_value(self, db, import_env,
                                                paratera_xlsx_factory):
        """--replace-lower: 部分重叠时也以新值为准 (明确的向下修正)"""
        old = paratera_xlsx_factory(
            "paratera_2026-10-01_2026-10-31.csv",
            [make_paratera_row(model="GLM-5", desc="输入:2,000tokens",
                               bill_start="2026-10-20 00:00:00", cost=1.0)],
        )
        process_single_file_replace(db, old)

        new = paratera_xlsx_factory(
            "paratera_2026-10-15_2026-10-31.csv",
            [make_paratera_row(model="GLM-5", desc="输入:800tokens",
                               bill_start="2026-10-20 00:00:00", cost=0.4)],
        )
        res = process_single_file_replace(db, new, replace_lower=True)
        assert res["kept"] == 0 and res["written"] == 1

        rows, _ = db.query()
        assert rows[0]["tokens"] == 800
        assert rows[0]["source_file"] == "paratera_2026-10-15_2026-10-31.csv"

    def test_full_cover_replaces_whole_file(self, db, import_env,
                                            paratera_xlsx_factory, capsys):
        """新账单区段完整覆盖旧账单 → 整份替换: 消失的 key 被删, 向下修正也生效"""
        old = paratera_xlsx_factory(
            "paratera_2026-10-01_2026-10-31.csv",
            [
                make_paratera_row(model="GLM-5", desc="输入:1,000tokens", cost=0.5),
                make_paratera_row(model="Kimi-K2.5", desc="输入:500tokens", cost=0.25),
            ],
        )
        process_single_file_replace(db, old)

        new = paratera_xlsx_factory(
            "paratera_2026-10-01_2026-10-31.csv",
            [make_paratera_row(model="GLM-5", desc="输入:400tokens", cost=0.2)],
        )
        res = process_single_file_replace(db, new)
        out = capsys.readouterr().out
        assert "整份替换旧账单 1 个: paratera_2026-10-01_2026-10-31.csv" in out
        assert res["replaced"] == ["paratera_2026-10-01_2026-10-31.csv"]
        assert res["merged"] == [] and res["kept"] == 0

        rows, total = db.query()
        assert total == 1                              # Kimi 行随旧账单消失
        assert rows[0]["model"] == "GLM-5"
        assert rows[0]["tokens"] == 400                # 向下修正生效

    def test_partial_merge_idempotent(self, db, import_env, paratera_xlsx_factory):
        """部分合并后同一文件连跑两次 → 幂等"""
        old = paratera_xlsx_factory(
            "paratera_2026-10-01_2026-10-31.csv",
            [
                make_paratera_row(model="GLM-5", desc="输入:1,000tokens",
                                  bill_start="2026-10-01 00:00:00", cost=0.5),
                make_paratera_row(model="GLM-5", desc="输入:2,000tokens",
                                  bill_start="2026-10-31 00:00:00", cost=1.0),
            ],
        )
        process_single_file_replace(db, old)

        rows = [make_paratera_row(model="GLM-5", desc="输入:9,999tokens",
                                  bill_start="2026-10-31 00:00:00", cost=9.9)]
        first_path = paratera_xlsx_factory("paratera_2026-10-15_2026-10-31.csv", rows)
        process_single_file_replace(db, first_path)
        first = {(r["date"], r["model"]): (r["tokens"], round(r["cost"], 6))
                 for r in db.query()[0]}

        second_path = paratera_xlsx_factory("paratera_2026-10-15_2026-10-31.csv", rows)
        process_single_file_replace(db, second_path)
        second = {(r["date"], r["model"]): (r["tokens"], round(r["cost"], 6))
                  for r in db.query()[0]}

        assert first == second
        assert first[("2026-10-01", "GLM-5")][0] == 1000
        assert first[("2026-10-31", "GLM-5")][0] == 9999

    def test_disjoint_file_accumulates(self, db, import_env, paratera_xlsx_factory, capsys):
        """区段不重叠 → 不替换, 数据累加"""
        aug = paratera_xlsx_factory(
            "paratera_2026-08-01_2026-08-31.csv",
            [make_paratera_row(model="GLM-5", desc="输入:1,000tokens",
                               bill_start="2026-08-31 10:00:00", cost=0.5)],
        )
        process_single_file_replace(db, aug)

        sep = paratera_xlsx_factory(
            "paratera_2026-09-01_2026-09-30.csv",
            [make_paratera_row(model="GLM-5", desc="输入:2,000tokens",
                               bill_start="2026-08-31 20:00:00", cost=1.0)],
        )
        res = process_single_file_replace(db, sep)
        out = capsys.readouterr().out
        assert "未发现重叠账单, 数据累加" in out
        assert res["replaced"] == [] and res["deleted"] == 0

        rows, _ = db.query()
        assert rows[0]["tokens"] == 3000           # 两天同 key 累加
        assert rows[0]["cost"] == pytest.approx(1.5)

    def test_other_platform_untouched(self, db, import_env, paratera_xlsx_factory):
        """同日期区段的其他平台账单不受影响"""
        import shutil

        from conftest import FIXTURE_DIR
        input_dir, _ = import_env
        ds = os.path.join(input_dir, "deepseek_2026-06-01_2026-07-01.csv")
        shutil.copy(os.path.join(FIXTURE_DIR, "test_deepseek.csv"), ds)
        process_single_file_replace(db, ds)

        n_before = db.query()[1]
        assert n_before > 0

        # paratera 账单日期区段与 deepseek 重叠, 但不该动 deepseek 的数据
        p = paratera_xlsx_factory(
            "paratera_2026-06-01_2026-07-01.csv",
            [make_paratera_row(desc="输入:1,000tokens", cost=0.5)],
        )
        res = process_single_file_replace(db, p)
        assert res["replaced"] == []
        assert db.query()[1] == n_before + 1

    def test_rerun_same_file_idempotent(self, db, import_env, paratera_xlsx_factory):
        """同一账单连跑两次 → 幂等, 数值不变"""
        rows = [make_paratera_row(model="GLM-5", desc="输入:1,000tokens", cost=0.5)]

        p = paratera_xlsx_factory("paratera_2026-08-01_2026-08-31.csv", rows)
        process_single_file_replace(db, p)
        first = db.query()[0]

        p2 = paratera_xlsx_factory("paratera_2026-08-01_2026-08-31.csv", rows)
        res = process_single_file_replace(db, p2)
        assert res["replaced"] == ["paratera_2026-08-01_2026-08-31.csv"]

        second = db.query()[0]
        assert db.query()[1] == 1
        assert second[0]["tokens"] == first[0]["tokens"]
        assert second[0]["cost"] == pytest.approx(first[0]["cost"])
        assert second[0]["source_file"] == "paratera_2026-08-01_2026-08-31.csv"

    def test_dry_run_touches_nothing(self, db, import_env, paratera_xlsx_factory, capsys):
        old = paratera_xlsx_factory(
            "paratera_2026-08-01_2026-08-31.csv",
            [make_paratera_row(model="GLM-5", desc="输入:1,000tokens", cost=0.5)],
        )
        process_single_file_replace(db, old)

        new = paratera_xlsx_factory(
            "paratera_2026-08-15_2026-08-31.csv",
            [make_paratera_row(model="GLM-5", desc="输入:9,999tokens", cost=9.9)],
        )
        res = process_single_file_replace(db, new, dry_run=True)
        out = capsys.readouterr().out
        assert "dry-run" in out
        assert "部分重叠旧账单 1 个" in out
        assert res["replaced"] == []
        assert res["merged"] == ["paratera_2026-08-01_2026-08-31.csv"]
        assert res["deleted"] == 0 and res["written"] == 0 and res["kept"] == 0
        assert db.query()[0][0]["tokens"] == 1000   # 未写入
        assert os.path.exists(new)                  # 未归档

    def test_full_cover_moves_old_archive_to_old(
        self, db, import_env, old_dir, paratera_xlsx_factory
    ):
        """新账单完整替换旧账单后, 旧归档文件自动移入 data/old/"""
        input_dir, archive_dir = import_env
        old_name = "paratera_2026-12-01_2026-12-15.csv"
        old = paratera_xlsx_factory(
            old_name,
            [make_paratera_row(model="GLM-5", desc="输入:1,000tokens", cost=0.5)],
        )
        process_single_file_replace(db, old)
        assert os.path.exists(os.path.join(archive_dir, old_name))

        new_name = "paratera_2026-12-01_2026-12-16.csv"
        new = paratera_xlsx_factory(
            new_name,
            [make_paratera_row(model="GLM-5", desc="输入:2,000tokens", cost=1.0)],
        )
        res = process_single_file_replace(db, new)
        assert res["replaced"] == [old_name]
        assert not os.path.exists(os.path.join(archive_dir, old_name))
        assert os.path.exists(os.path.join(old_dir, old_name))
        assert os.path.exists(os.path.join(archive_dir, new_name))

    def test_same_name_reimport_moves_previous_archive_to_old(
        self, db, import_env, old_dir, paratera_xlsx_factory
    ):
        """同日期区段账单更新: 旧归档内容移入 old/, 新内容进入 archive/"""
        _, archive_dir = import_env
        name = "paratera_2026-12-01_2026-12-15.csv"
        for tokens in (1000, 2000):
            p = paratera_xlsx_factory(
                name,
                [make_paratera_row(model="GLM-5", desc=f"输入:{tokens}tokens", cost=0.5)],
            )
            process_single_file_replace(db, p)

        archived = parse_records_from_file(os.path.join(archive_dir, name))
        retired = parse_records_from_file(os.path.join(old_dir, name))
        assert archived[0]["tokens"] == 2000
        assert retired[0]["tokens"] == 1000

    def test_old_dir_name_collision_appends_sequence(
        self, db, import_env, old_dir, paratera_xlsx_factory
    ):
        """old/ 中同名旧文件已存在时追加序号, 不覆盖更早版本"""
        _, archive_dir = import_env
        name = "paratera_2026-12-01_2026-12-15.csv"
        for tokens in (1000, 2000, 3000):
            p = paratera_xlsx_factory(
                name,
                [make_paratera_row(model="GLM-5", desc=f"输入:{tokens}tokens", cost=0.5)],
            )
            process_single_file_replace(db, p)

        stem, ext = os.path.splitext(name)
        tokens_by_path = {
            os.path.join(archive_dir, name): 3000,
            os.path.join(old_dir, name): 1000,
            os.path.join(old_dir, f"{stem}.1{ext}"): 2000,
        }
        for path, expected in tokens_by_path.items():
            records = parse_records_from_file(path)
            assert records[0]["tokens"] == expected

    def test_partial_merge_keeps_old_archive(
        self, db, import_env, old_dir, paratera_xlsx_factory
    ):
        """部分重叠后旧账单仍承载区段外数据时, 旧归档保留在 archive/"""
        _, archive_dir = import_env
        old_name = "paratera_2026-10-01_2026-10-31.csv"
        old = paratera_xlsx_factory(
            old_name,
            [
                make_paratera_row(model="GLM-5", desc="输入:1,000tokens",
                                  bill_start="2026-10-01 00:00:00", cost=0.5),
                make_paratera_row(model="GLM-5", desc="输入:2,000tokens",
                                  bill_start="2026-10-31 00:00:00", cost=1.0),
            ],
        )
        process_single_file_replace(db, old)

        new = paratera_xlsx_factory(
            "paratera_2026-10-15_2026-10-31.csv",
            [make_paratera_row(model="GLM-5", desc="输入:9,999tokens",
                               bill_start="2026-10-31 00:00:00", cost=9.9)],
        )
        res = process_single_file_replace(db, new)
        assert res["merged"] == [old_name]
        assert os.path.exists(os.path.join(archive_dir, old_name))
        assert not os.path.exists(os.path.join(old_dir, old_name))

    def test_unknown_preset_rejected(self, db, import_env, tmp_path):
        p = str(tmp_path / "unknown_bill_2026-08-01_2026-08-31.csv")
        with open(p, "w", encoding="utf-8") as f:
            f.write("foo,bar\n1,2\n")
        with pytest.raises(NoPresetError):
            process_single_file_replace(db, p)

    def test_empty_file_archived(self, db, import_env):
        input_dir, archive_dir = import_env
        p = os.path.join(input_dir, "paratera_empty_2026-08-01.csv")
        with open(p, "w", encoding="utf-8") as f:
            f.write("模型,配置描述,费用(元)\n")
        res = process_single_file_replace(db, p)
        assert res["records"] == 0 and res["written"] == 0
        assert not os.path.exists(p)
        assert os.path.exists(os.path.join(archive_dir, "paratera_empty_2026-08-01.csv"))


# ── 两阶段导入 (端到端, --legacy) ──────────────────────

class TestTwoPhaseImport:
    def test_new_then_idempotent(self, db, import_env, tmp_path):
        import shutil

        # deepseek_csv fixture 每次生成副本, 这里手动放两次 (首次导入会归档移走)
        from conftest import FIXTURE_DIR
        src = os.path.join(FIXTURE_DIR, "test_deepseek.csv")
        target = str(tmp_path / "deepseek_2026-06-01_2026-07-01.csv")
        shutil.copy(src, target)

        res = process_single_file(db, target)
        assert res["new_count"] == 5 and not res["conflicts"]
        written = commit_import(db, target, res)
        assert written == 5

        # 重新导入同一文件 → 全部"无变化"
        shutil.copy(src, target)
        res2 = process_single_file(db, target)
        assert res2["same_count"] == 5 and not res2["conflicts"]

    def test_complementary_boundary_merge(self, db, import_env, paratera_xlsx_factory):
        """月账单边界日的互补切片自动合并 (真实场景: 9月文件带 8/31 尾时)"""
        sep = paratera_xlsx_factory(
            "paratera_2026-09-01_2026-09-01.csv",
            [
                # 9 月文件带上了 8 月最后小时的账单
                make_paratera_row(model="GLM-5", desc="输入:2,000tokens",
                                  bill_start="2026-08-31 23:00:00", cost=1.0),
                make_paratera_row(model="GLM-5", desc="输入:3,000tokens",
                                  bill_start="2026-09-01 00:00:00", cost=1.5),
            ],
        )
        res_sep = process_single_file(db, sep)
        assert res_sep["new_count"] == 2
        commit_import(db, sep, res_sep)

        # 8 月文件也含 8/31 的数据 → 与 9 月文件的切片互补, 自动合并
        aug = paratera_xlsx_factory(
            "paratera_2026-08-01_2026-08-31.csv",
            [make_paratera_row(model="GLM-5", desc="输入:5,000tokens",
                               bill_start="2026-08-31 10:00:00", cost=2.5)],
        )
        res_aug = process_single_file(db, aug)
        assert res_aug["merge_count"] == 1  # 区段不重叠 → 互补合并
        assert res_aug["new_count"] == 0 and not res_aug["conflicts"]
        commit_import(db, aug, res_aug)

        rows, _ = db.query(bill_start="2026-08-31", bill_end="2026-08-31")
        assert len(rows) == 1
        assert rows[0]["tokens"] == 7000  # 2,000 + 5,000
        assert rows[0]["cost"] == pytest.approx(3.5)
        assert "2026-09-01_2026-09-01" in rows[0]["source_file"]
        assert "2026-08-01_2026-08-31" in rows[0]["source_file"]

    def test_overlapping_file_conflicts(self, db, import_env, paratera_xlsx_factory):
        """区段重叠的重复文件 → 冲突, 默认跳过, force 覆盖"""
        rows = [make_paratera_row(model="GLM-5", desc="输入:1,000tokens", cost=0.5)]
        full = paratera_xlsx_factory("paratera_2026-08-01_2026-08-31.csv", rows)
        res = process_single_file(db, full)
        commit_import(db, full, res)

        # 同区段重叠、不同数值的重复导出
        dup_rows = [make_paratera_row(model="GLM-5", desc="输入:9,999tokens", cost=9.9)]
        dup = paratera_xlsx_factory("paratera_2026-08-15_2026-08-31.csv", dup_rows)
        res_dup = process_single_file(db, dup)
        assert len(res_dup["conflicts"]) == 1
        assert res_dup["merge_count"] == 0

        # 默认跳过: 数据库保持原值, 文件仍归档
        written = commit_import(db, dup, res_dup, force_overwrite_conflicts=False)
        got, _ = db.query()
        assert got[0]["tokens"] == 1000
        assert written == 0

        # force 覆盖: 重建该 key 的贡献, 以新文件数值为准
        full = paratera_xlsx_factory(  # 原文件已归档, 重建后再导入
            "paratera_2026-08-01_2026-08-31.csv", rows,
        )
        res2 = process_single_file(db, full)
        assert res2["same_count"] == 1  # 数值未变, 无变化
        commit_import(db, full, res2, force_overwrite_conflicts=True)

        # 换成 dup 的数值再 force → 覆盖生效
        dup = paratera_xlsx_factory(
            "paratera_2026-08-15_2026-08-31.csv", dup_rows,
        )
        res_dup2 = process_single_file(db, dup)
        commit_import(db, dup, res_dup2, force_overwrite_conflicts=True)
        got, _ = db.query()
        assert got[0]["tokens"] == 9999
        assert got[0]["source_file"] == "paratera_2026-08-15_2026-08-31.csv"

    def test_empty_file_archived(self, db, import_env):
        input_dir, archive_dir = import_env
        p = os.path.join(input_dir, "paratera_empty.csv")
        with open(p, "w", encoding="utf-8") as f:
            f.write("模型,配置描述,费用(元)\n")
        res = process_single_file(db, p)
        assert res["new_count"] == 0
        assert not os.path.exists(p)                       # 已归档
        assert os.path.exists(os.path.join(archive_dir, "paratera_empty.csv"))


# ── 原始账单展开 / 重命名 ─────────────────────────────

DEEPSEEK_AMOUNT_HEADERS = [
    "user_id", "start_time_iso", "end_time_iso", "model", "name",
    "api_key_name", "api_key", "type", "price", "amount",
]
DEEPSEEK_COST_HEADERS = [
    "user_id", "start_time_iso", "end_time_iso", "model", "name",
    "wallet_type", "cost", "currency",
]


def _csv_bytes(headers, rows):
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=headers)
    writer.writeheader()
    writer.writerows(rows)
    return buf.getvalue().encode("utf-8")


def _deepseek_amount_csv():
    rows = [
        {"user_id": "u", "start_time_iso": "2026-11-02T00:00:00+08:00",
         "end_time_iso": "2026-11-03T00:00:00+08:00", "model": "deepseek-flash",
         "name": "deepseek-flash", "api_key_name": "dsh", "api_key": "sk-x",
         "type": "input_cache_miss_tokens", "price": "0.000001", "amount": "1000"},
        {"user_id": "u", "start_time_iso": "2026-11-02T00:00:00+08:00",
         "end_time_iso": "2026-11-03T00:00:00+08:00", "model": "deepseek-flash",
         "name": "deepseek-flash", "api_key_name": "dsh", "api_key": "sk-x",
         "type": "request_count", "price": "", "amount": "2"},
        {"user_id": "u", "start_time_iso": "2026-11-06T00:00:00+08:00",
         "end_time_iso": "2026-11-07T00:00:00+08:00", "model": "deepseek-flash",
         "name": "deepseek-flash", "api_key_name": "dsh", "api_key": "sk-x",
         "type": "output_tokens", "price": "0.000004", "amount": "100"},
    ]
    return _csv_bytes(DEEPSEEK_AMOUNT_HEADERS, rows)


def _deepseek_cost_csv():
    rows = [
        {"user_id": "u", "start_time_iso": "2026-11-02T00:00:00+08:00",
         "end_time_iso": "2026-11-03T00:00:00+08:00", "model": "deepseek-flash",
         "name": "deepseek-flash", "wallet_type": "Paid",
         "cost": "0.1", "currency": "CNY"},
    ]
    return _csv_bytes(DEEPSEEK_COST_HEADERS, rows)


def _write_deepseek_zip(path):
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("cost-2026-11-01_2026-11-07.csv", _deepseek_cost_csv())
        zf.writestr("amount-2026-11-01_2026-11-07.csv", _deepseek_amount_csv())
    return path


class TestRawInputPreparation:
    def test_paratera_raw_export_renamed_and_imported(
        self, db, import_env, raw_dir, paratera_xlsx_factory
    ):
        input_dir, archive_dir = import_env
        raw_name = "明细账单_2026-11-01_2026-11-07_1794021714455_按扣费周期.csv"
        raw = paratera_xlsx_factory(raw_name, [
            make_paratera_row(desc="输入:1,000tokens",
                              bill_start="2026-11-01 14:00:00", cost=0.5),
            make_paratera_row(desc="输出:2,000tokens",
                              bill_start="2026-11-06 23:00:00", cost=0.8),
        ])

        res = process_single_file_replace(db, raw)
        canonical = "paratera_2026-11-01_2026-11-06.csv"
        assert res["filename"] == canonical
        assert res["date_range"] == ("2026-11-01", "2026-11-06")
        assert res["records"] == 2
        assert os.path.exists(os.path.join(archive_dir, canonical))
        assert not os.path.exists(raw)
        assert os.path.exists(os.path.join(raw_dir, raw_name))
        assert not os.listdir(input_dir)

        got, _ = db.query()
        assert len(got) == 2
        assert {r["source_file"] for r in got} == {canonical}

    def test_deepseek_zip_picks_amount_csv_and_imports(
        self, db, import_env, raw_dir, tmp_path
    ):
        input_dir, archive_dir = import_env
        raw_name = "usage_data_2026-11-01_2026-11-07.zip"
        raw = _write_deepseek_zip(str(tmp_path / raw_name))

        res = process_single_file_replace(db, raw)
        canonical = "deepseek_2026-11-01_2026-11-06.csv"
        assert res["filename"] == canonical
        assert res["date_range"] == ("2026-11-01", "2026-11-06")
        assert res["records"] == 2           # request_count 行被跳过
        assert os.path.exists(os.path.join(archive_dir, canonical))
        assert not os.path.exists(raw)
        assert os.path.exists(os.path.join(raw_dir, raw_name))
        assert not os.listdir(input_dir)

        archived = os.path.join(archive_dir, canonical)
        assert list(read_csv(archived)[0].keys()) == DEEPSEEK_AMOUNT_HEADERS

        got, _ = db.query()
        assert {r["type"] for r in got} == {"输入", "输出"}
        assert sum(r["tokens"] for r in got) == 1100

    def test_normalize_input_file_canonical_name_is_noop(self, import_env):
        input_dir, _ = import_env
        p = os.path.join(input_dir, "paratera_2026-11-01_2026-11-06.csv")
        with open(p, "w", encoding="utf-8") as f:
            f.write("资源名称,费用(元)\n")
        assert normalize_input_file(p) is None
        assert os.path.exists(p)

    def test_normalize_dry_run_keeps_raw_file(
        self, import_env, raw_dir, paratera_xlsx_factory
    ):
        input_dir, _ = import_env
        raw_name = "明细账单_2026-11-01_2026-11-07_1_按扣费周期.csv"
        raw = paratera_xlsx_factory(
            os.path.join(input_dir, raw_name),
            [make_paratera_row(bill_start="2026-11-06 23:00:00")],
        )
        files = normalize_input_files(archive_raw=False)
        assert [os.path.basename(f) for f in files] == [
            "paratera_2026-11-01_2026-11-06.csv"
        ]
        assert os.path.exists(raw)                 # dry-run 不移动原始文件
        assert os.listdir(raw_dir) == []
        assert os.path.exists(os.path.join(
            input_dir, "paratera_2026-11-01_2026-11-06.csv"
        ))

    def test_normalize_input_files_dedupes_same_canonical(
        self, import_env, paratera_xlsx_factory
    ):
        input_dir, _ = import_env
        rows = [make_paratera_row(bill_start="2026-11-06 23:00:00")]
        for suffix in ("1", "2"):
            paratera_xlsx_factory(
                os.path.join(
                    input_dir,
                    f"明细账单_2026-11-01_2026-11-07_{suffix}_按扣费周期.csv",
                ),
                rows,
            )
        files = normalize_input_files()
        assert [os.path.basename(f) for f in files] == [
            "paratera_2026-11-01_2026-11-06.csv"
        ]
