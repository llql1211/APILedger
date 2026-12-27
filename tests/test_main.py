"""main.py - 命令行导入 + 报告生成 (数据库与目录已隔离)"""

import builtins
import os

import pytest

from conftest import make_paratera_row
import report as report
from db import Database


@pytest.fixture
def main_env(tmp_path, import_env, monkeypatch, paratera_xlsx_factory):
    """将 main 的 Database、报告输出目录都指向临时环境"""
    import main
    from credit_db import CreditDatabase

    db_path = tmp_path / "main.db"
    monkeypatch.setattr(main, "Database", lambda: Database(str(db_path)))
    credit_path = tmp_path / "credit.db"
    monkeypatch.setattr(
        main, "CreditDatabase", lambda: CreditDatabase(str(credit_path))
    )
    out_dir = tmp_path / "data"
    monkeypatch.setattr(report, "DATA_DIR", str(out_dir))
    monkeypatch.setattr(report, "CREDIT_DB_PATH", str(credit_path))
    return import_env, paratera_xlsx_factory, out_dir


def run_main(monkeypatch, *args, inputs=None):
    import sys

    import main

    if inputs is not None:
        it = iter(inputs)
        monkeypatch.setattr(builtins, "input", lambda *a: next(it))
    opened = []
    monkeypatch.setattr(main, "open_in_browser", lambda path: opened.append(path))
    monkeypatch.setattr(sys, "argv", ["main.py", *args])
    main.main()
    return opened


class TestMainImport:
    def test_import_and_summary(self, main_env, capsys, monkeypatch):
        (input_dir, _), factory, _ = main_env
        factory(os.path.join(input_dir, "paratera_2026-08-01_2026-08-31.csv"),
                [make_paratera_row(desc="输入:1,000tokens", cost=0.5)])

        run_main(monkeypatch, "--no-open")
        out = capsys.readouterr().out
        assert "发现 1 个待导入文件" in out
        assert "已写入" in out and "导入完成" in out
        assert "报告已生成" in out

        # 第二次运行: 重新放置同一文件 (首次运行已归档) → 幂等, 数值不变
        factory(os.path.join(input_dir, "paratera_2026-08-01_2026-08-31.csv"),
                [make_paratera_row(desc="输入:1,000tokens", cost=0.5)])
        run_main(monkeypatch, "--no-open")
        out = capsys.readouterr().out
        assert "替换旧账单 1 个" in out

    def test_empty_input_dir(self, main_env, capsys, monkeypatch):
        run_main(monkeypatch, "--no-open")
        assert "没有待导入文件" in capsys.readouterr().out

    def test_dry_run_does_not_archive(self, main_env, capsys, monkeypatch):
        (input_dir, archive_dir), factory, _ = main_env
        path = factory(os.path.join(input_dir, "paratera_2026-08-01_2026-08-31.csv"),
                       [make_paratera_row()])
        run_main(monkeypatch, "--dry-run")
        out = capsys.readouterr().out
        assert "dry-run" in out
        assert os.path.exists(path)  # 未归档
        assert "报告已生成" not in out  # dry-run 不生成报告

    def test_report_written_and_opened(self, main_env, capsys, monkeypatch):
        (input_dir, _), factory, out_dir = main_env
        factory(os.path.join(input_dir, "paratera_2026-08-01_2026-08-31.csv"),
                [make_paratera_row()])
        opened = run_main(monkeypatch)
        assert os.path.exists(os.path.join(str(out_dir), "report.html"))
        assert len(opened) == 1 and opened[0].endswith("report.html")

    def test_raw_export_imported_under_canonical_name(
        self, main_env, capsys, monkeypatch
    ):
        import importer

        (input_dir, archive_dir), factory, _ = main_env
        raw_name = "明细账单_2026-11-01_2026-11-07_1794021714455_按扣费周期.csv"
        raw = factory(
            os.path.join(input_dir, raw_name),
            [
                make_paratera_row(desc="输入:1,000tokens",
                                  bill_start="2026-11-01 14:00:00"),
                make_paratera_row(desc="输出:2,000tokens",
                                  bill_start="2026-11-06 23:00:00"),
            ],
        )
        run_main(monkeypatch, "--no-open")
        out = capsys.readouterr().out
        canonical = "paratera_2026-11-01_2026-11-06.csv"
        assert f"重命名] {raw_name} -> {canonical}" in out
        assert os.path.exists(os.path.join(archive_dir, canonical))
        assert not os.path.exists(raw)
        assert os.path.exists(os.path.join(importer.RAW_DIR, raw_name))

    def test_no_open_flag(self, main_env, capsys, monkeypatch):
        (input_dir, _), factory, _ = main_env
        factory(os.path.join(input_dir, "paratera_2026-08-01_2026-08-31.csv"),
                [make_paratera_row()])
        opened = run_main(monkeypatch, "--no-open")
        assert opened == []
        assert "报告已生成" in capsys.readouterr().out

    def test_no_report_flag(self, main_env, capsys, monkeypatch):
        (input_dir, _), factory, out_dir = main_env
        factory(os.path.join(input_dir, "paratera_2026-08-01_2026-08-31.csv"),
                [make_paratera_row()])
        run_main(monkeypatch, "--no-open", "--no-report")
        assert not os.path.exists(os.path.join(str(out_dir), "report.html"))


class TestReportOnly:
    def test_report_only_skips_import(self, main_env, capsys, monkeypatch):
        (input_dir, archive_dir), factory, out_dir = main_env
        import main

        db = main.Database()
        db.connect()
        db.upsert_batch([{
            "bill_start": "2026-08-01", "platform": "Paratera", "project": "vscode",
            "model": "GLM-5", "type": "输入", "tokens": 1000,
            "cost": 0.5, "source_file": "seed.csv",
        }])
        db.close()

        # input/ 里放一个新账单: --report-only 不应该导入/归档它
        path = factory(
            os.path.join(input_dir, "paratera_2026-08-01_2026-09-01.csv"),
            [make_paratera_row()],
        )
        opened = run_main(monkeypatch, "--no-open", "--report-only")
        out = capsys.readouterr().out
        assert os.path.exists(path)
        assert not os.path.exists(os.path.join(archive_dir, os.path.basename(path)))
        assert "发现" not in out
        assert "报告已生成" in out
        assert opened == []
        html = open(os.path.join(str(out_dir), "report.html"), encoding="utf-8").read()
        assert "GLM-5" in html
        assert "Paratera" in html


class TestWorkbuddyCreditsSwitch:
    def _write_wb(self, tmp_path, name, rows):
        import pandas as pd
        path = tmp_path / name
        headers = [
            "时间", "模型", "缓存输入", "输入", "输出", "缓存写入token数", "积分消耗", "等价账单",
        ]
        pd.DataFrame(rows, columns=headers).to_csv(
            path, index=False, encoding="utf-8-sig"
        )
        return str(path)

    def _report_data(self, out_dir, filename="report.html"):
        import json
        html = open(os.path.join(str(out_dir), filename), encoding="utf-8").read()
        marker = "const DATA = "
        start = html.index(marker) + len(marker)
        end = html.index(";\n  const CHART_COLORS")
        return json.loads(html[start:end])

    def test_default_off_generates_only_general_report(self, main_env, tmp_path, monkeypatch):
        (input_dir, _), factory, out_dir = main_env
        wb = self._write_wb(tmp_path, "workbuddy_2026-12-20_2026-12-20.csv", [{
            "时间": "2026-12-20T10:00", "模型": "hy4flash",
            "缓存输入": "1000", "输入": "0",
            "输出": "0", "缓存写入token数": "0",
            "积分消耗": "2.5", "等价账单": "0.01",
        }])
        os.replace(wb, os.path.join(input_dir, os.path.basename(wb)))
        run_main(monkeypatch, "--no-open")
        data = self._report_data(out_dir)
        assert "workbuddyCredits" not in data
        assert all("credits" not in r for r in data["records"])
        main_html = open(os.path.join(str(out_dir), "report.html"), encoding="utf-8").read()
        assert "积分" not in main_html
        assert not os.path.exists(os.path.join(str(out_dir), "workbuddy_report.html"))

    def test_flag_on_generates_workbuddy_report(self, main_env, tmp_path, monkeypatch):
        (input_dir, _), factory, out_dir = main_env
        wb = self._write_wb(tmp_path, "workbuddy_2026-12-20_2026-12-20.csv", [{
            "时间": "2026-12-20T10:00", "模型": "hy4flash",
            "缓存输入": "1000", "输入": "0",
            "输出": "0", "缓存写入token数": "0",
            "积分消耗": "2.5", "等价账单": "0.01",
        }])
        os.replace(wb, os.path.join(input_dir, os.path.basename(wb)))
        opened = run_main(monkeypatch, "--workbuddy-report")
        assert [os.path.basename(p) for p in opened] == ["report.html", "workbuddy_report.html"]
        main_html = open(os.path.join(str(out_dir), "report.html"), encoding="utf-8").read()
        assert "积分" not in main_html
        data = self._report_data(out_dir, "workbuddy_report.html")
        wc = data["workbuddyCredits"]
        assert wc["enabled"] is True
        assert len(wc["records"]) == 1
        assert wc["records"][0]["date"] == "2026-12-20"
        assert wc["records"][0]["model"] == "HY-4-Flash"
        assert wc["records"][0]["credits"] == pytest.approx(2.5)
        # 专题报告的 records 仍只有 WorkBuddy token 行, 不含积分字段
        assert all("credits" not in r for r in data["records"])
        assert all(r["platform"] == "Workbuddy" for r in data["records"])

    def test_legacy_flag_alias_still_generates_workbuddy_report(
        self, main_env, tmp_path, monkeypatch
    ):
        (input_dir, _), factory, out_dir = main_env
        wb = self._write_wb(tmp_path, "workbuddy_2026-12-20_2026-12-20.csv", [{
            "时间": "2026-12-20T10:00", "模型": "hy4flash",
            "缓存输入": "1000", "输入": "0", "输出": "0",
            "缓存写入token数": "0", "积分消耗": "2.5", "等价账单": "0.01",
        }])
        os.replace(wb, os.path.join(input_dir, os.path.basename(wb)))
        run_main(monkeypatch, "--no-open", "--show-workbuddy-credits")
        assert os.path.exists(os.path.join(str(out_dir), "workbuddy_report.html"))

    def test_flag_off_keeps_stale_workbuddy_report_with_hint(
        self, main_env, capsys, monkeypatch
    ):
        (input_dir, _), factory, out_dir = main_env
        os.makedirs(str(out_dir), exist_ok=True)
        stale = os.path.join(str(out_dir), "workbuddy_report.html")
        with open(stale, "w", encoding="utf-8") as f:
            f.write("old")
        run_main(monkeypatch, "--no-open")
        out = capsys.readouterr().out
        assert os.path.exists(stale)
        assert "可能已过期" in out

    def test_pixi_tasks_enable_credits_by_default(self):
        import main
        root = os.path.dirname(os.path.dirname(os.path.abspath(main.__file__)))
        text = open(os.path.join(root, "pyproject.toml"), encoding="utf-8").read()
        section = text.split("[tool.pixi.tasks]", 1)[1].split("\n[", 1)[0]
        for task in ("start", "report", "rebuild"):
            line = next(l for l in section.splitlines() if l.startswith(task + " ="))
            assert "--workbuddy-report" in line


class TestRebuild:
    """--rebuild: 原地读 archive/ 重导, 成功文件原地保留, 失败文件退回 input/"""

    def test_rebuild_in_place_reads_archive(self, main_env, capsys, monkeypatch):
        import main

        (input_dir, archive_dir), factory, out_dir = main_env
        factory(os.path.join(input_dir, "paratera_2026-08-01_2026-08-31.csv"),
                [make_paratera_row(desc="输入:1,000tokens", cost=0.5)])
        run_main(monkeypatch, "--no-open")
        capsys.readouterr()

        archive_files = {
            name: (os.path.getmtime(os.path.join(archive_dir, name)),
                   open(os.path.join(archive_dir, name), "rb").read())
            for name in os.listdir(archive_dir)
        }
        # 数据库里塞一条脏数据, 重建后被归档账单重算覆盖
        db = main.Database()
        db.connect()
        db.upsert_batch([{
            "bill_start": "2026-08-01", "platform": "Paratera", "project": "vscode",
            "model": "DeepSeek-V4-Flash", "type": "输入", "tokens": 1,
            "cost": 0.01, "source_file": "stale.csv",
        }])
        db.close()

        opened = run_main(monkeypatch, "--rebuild")
        out = capsys.readouterr().out
        assert "[重建] 清空数据库" in out
        assert "报告已生成" in out
        assert len(opened) == 1 and opened[0].endswith("report.html")  # 自动打开报告
        # archive/ 原地保留: 文件内容与修改时间不变
        assert set(os.listdir(archive_dir)) == set(archive_files)
        for name, (mtime, content) in archive_files.items():
            path = os.path.join(archive_dir, name)
            assert os.path.getmtime(path) == mtime
            assert open(path, "rb").read() == content
        assert os.listdir(input_dir) == []  # 文件没有被搬回 input/

        db = main.Database()
        db.connect()
        rows = db.get_all()
        db.close()
        assert len(rows) == 1
        assert rows[0]["tokens"] == 1000
        assert rows[0]["cost"] == pytest.approx(0.5)
        assert "stale.csv" not in {r["source_file"] for r in rows}

    def test_rebuild_ignores_input_dir(self, main_env, capsys, monkeypatch):
        (input_dir, archive_dir), factory, _ = main_env
        factory(os.path.join(input_dir, "paratera_2026-08-01_2026-08-31.csv"),
                [make_paratera_row(desc="输入:1,000tokens", cost=0.5)])
        run_main(monkeypatch, "--no-open")
        capsys.readouterr()

        # 新的待导入文件放在 input/: 重建只读 archive/, 不动 input/
        pending = factory(
            os.path.join(input_dir, "paratera_2026-10-01_2026-10-31.csv"),
            [make_paratera_row(desc="输入:9,999tokens", cost=9.9)],
        )
        run_main(monkeypatch, "--rebuild")
        out = capsys.readouterr().out
        assert "[重建]" in out
        assert os.path.exists(pending)
        assert not os.path.exists(
            os.path.join(archive_dir, "paratera_2026-10-01_2026-10-31.csv"))

    def test_rebuild_empty_archive_aborts_without_clearing(
        self, main_env, capsys, monkeypatch
    ):
        import main

        db = main.Database()
        db.connect()
        db.upsert_batch([{
            "bill_start": "2026-08-01", "platform": "Paratera", "project": "vscode",
            "model": "DeepSeek-V4-Flash", "type": "输入", "tokens": 1000,
            "cost": 0.5, "source_file": "seed.csv",
        }])
        db.close()

        with pytest.raises(SystemExit) as exc:
            run_main(monkeypatch, "--rebuild", "--no-open")
        assert exc.value.code == 2
        assert "data/archive/ 中没有可导入的账单文件" in capsys.readouterr().err

        db = main.Database()
        db.connect()
        assert len(db.get_all()) == 1  # 数据库未被清空
        db.close()

    def test_rebuild_rejects_conflicting_options(self, main_env, capsys, monkeypatch):
        for args in (
            ("--rebuild", "--report-only"),
            ("--rebuild", "--dry-run"),
            ("--rebuild", "--legacy"),
            ("--rebuild", "--force"),
            ("--rebuild", "--yes"),
            ("--rebuild", "--delete-source"),
            ("--rebuild", "some.csv"),
        ):
            with pytest.raises(SystemExit) as exc:
                run_main(monkeypatch, *args)
            assert exc.value.code == 2
            capsys.readouterr()

    def test_rebuild_no_report(self, main_env, capsys, monkeypatch):
        (input_dir, archive_dir), factory, out_dir = main_env
        factory(os.path.join(input_dir, "paratera_2026-08-01_2026-08-31.csv"),
                [make_paratera_row()])
        run_main(monkeypatch, "--no-open")
        capsys.readouterr()
        report_path = os.path.join(str(out_dir), "report.html")
        if os.path.exists(report_path):
            os.remove(report_path)

        run_main(monkeypatch, "--rebuild", "--no-report")
        out = capsys.readouterr().out
        assert "[重建]" in out
        assert "报告已生成" not in out
        assert not os.path.exists(report_path)

    def test_rebuild_failed_file_returns_to_input(
        self, main_env, capsys, monkeypatch
    ):
        """归档账单导入失败时退回 input/, 已成功的归档文件继续原地保留"""
        (input_dir, archive_dir), factory, _ = main_env
        good = factory(
            os.path.join(archive_dir, "paratera_2026-08-01_2026-08-31.csv"),
            [make_paratera_row(desc="输入:1,000tokens", cost=0.5)],
        )
        bad = os.path.join(archive_dir, "unknown_2026-08-01_2026-08-31.csv")
        with open(bad, "w", encoding="utf-8") as f:
            f.write("foo,bar\n1,2\n")

        run_main(monkeypatch, "--rebuild", "--no-open")
        out = capsys.readouterr().out
        assert "[跳过] unknown_2026-08-01_2026-08-31.csv" in out
        assert "退回待导入" in out
        assert os.path.exists(good)
        assert not os.path.exists(bad)
        assert os.path.exists(
            os.path.join(input_dir, "unknown_2026-08-01_2026-08-31.csv")
        )

        import main
        db = main.Database()
        db.connect()
        rows = db.get_all()
        db.close()
        assert len(rows) == 1
        assert rows[0]["platform"] == "Paratera"


class TestExternalPath:
    """命令行指定 input/ 之外的路径: 默认复制归档保留原文件, --delete-source 删除"""

    def test_external_file_kept(self, main_env, capsys, monkeypatch, tmp_path):
        (_, archive_dir), factory, _ = main_env
        src = str(tmp_path / "downloads" / "paratera_2026-08-01_2026-08-31.csv")
        os.makedirs(os.path.dirname(src))
        factory(src, [make_paratera_row(desc="输入:1,000tokens", cost=0.5)])

        run_main(monkeypatch, "--no-open", src)
        out = capsys.readouterr().out
        assert "发现 1 个待导入文件" in out
        assert "导入完成" in out
        assert os.path.exists(src)  # 默认保留原位置文件
        assert os.path.exists(os.path.join(archive_dir, os.path.basename(src)))

    def test_external_file_delete_source(self, main_env, capsys, monkeypatch, tmp_path):
        (_, archive_dir), factory, _ = main_env
        src = str(tmp_path / "downloads" / "paratera_2026-08-01_2026-08-31.csv")
        os.makedirs(os.path.dirname(src))
        factory(src, [make_paratera_row(desc="输入:1,000tokens", cost=0.5)])

        run_main(monkeypatch, "--no-open", "--delete-source", src)
        out = capsys.readouterr().out
        assert "[删除原文件]" in out
        assert not os.path.exists(src)
        assert os.path.exists(os.path.join(archive_dir, os.path.basename(src)))

    def test_external_raw_file_kept_and_archived_both(
        self, main_env, capsys, monkeypatch, tmp_path
    ):
        """原始导出名需要重命名: raw/ 留原始文件, archive/ 留规范文件, 原位置保留"""
        import importer

        (_, archive_dir), factory, _ = main_env
        raw_name = "明细账单_2026-11-01_2026-11-07_1794021714455_按扣费周期.csv"
        src = str(tmp_path / "downloads" / raw_name)
        os.makedirs(os.path.dirname(src))
        factory(src, [make_paratera_row(bill_start="2026-11-06 23:00:00")])

        run_main(monkeypatch, "--no-open", src)
        canonical = "paratera_2026-11-01_2026-11-06.csv"
        assert os.path.exists(src)
        assert os.path.exists(os.path.join(importer.RAW_DIR, raw_name))
        assert os.path.exists(os.path.join(archive_dir, canonical))

    def test_external_raw_file_delete_source(
        self, main_env, capsys, monkeypatch, tmp_path
    ):
        import importer

        (_, archive_dir), factory, _ = main_env
        raw_name = "明细账单_2026-11-01_2026-11-07_1794021714455_按扣费周期.csv"
        src = str(tmp_path / "downloads" / raw_name)
        os.makedirs(os.path.dirname(src))
        factory(src, [make_paratera_row(bill_start="2026-11-06 23:00:00")])

        run_main(monkeypatch, "--no-open", "--delete-source", src)
        canonical = "paratera_2026-11-01_2026-11-06.csv"
        assert not os.path.exists(src)
        assert os.path.exists(os.path.join(importer.RAW_DIR, raw_name))
        assert os.path.exists(os.path.join(archive_dir, canonical))

    def test_external_failed_file_stays_and_no_archive_copy(
        self, main_env, capsys, monkeypatch, tmp_path
    ):
        """指定路径导入失败: 原文件留在原处, 不生成 archive/raw 副本与暂存文件"""
        import importer

        (input_dir, archive_dir), factory, _ = main_env
        raw_name = "明细账单_2026-11-01_2026-11-07_1794021714455_按扣费周期.csv"
        src = str(tmp_path / "downloads" / raw_name)
        os.makedirs(os.path.dirname(src))
        factory(src, [make_paratera_row(bill_start="2026-11-06 23:00:00")])

        def fail(filepath):
            raise importer.NoPresetError("模拟解析失败")

        monkeypatch.setattr(importer, "parse_records_from_file", fail)
        run_main(monkeypatch, "--no-open", src)
        out = capsys.readouterr().out
        assert "无匹配预设" in out
        assert "清理" in out
        assert os.path.exists(src)
        assert os.listdir(input_dir) == []
        assert os.listdir(archive_dir) == []
        assert os.listdir(importer.RAW_DIR) == []

    def test_input_failed_file_stays_in_input(
        self, main_env, capsys, monkeypatch
    ):
        """pixi run start: 原始导出准备后解析失败, 原始文件仍留在 input/"""
        import importer

        (input_dir, archive_dir), factory, _ = main_env
        raw_name = "明细账单_2026-11-01_2026-11-07_1794021714455_按扣费周期.csv"
        raw = factory(
            os.path.join(input_dir, raw_name),
            [make_paratera_row(bill_start="2026-11-06 23:00:00")],
        )

        def fail(filepath):
            raise importer.NoPresetError("模拟解析失败")

        monkeypatch.setattr(importer, "parse_records_from_file", fail)
        run_main(monkeypatch, "--no-open")
        out = capsys.readouterr().out
        assert "无匹配预设" in out
        assert "清理" in out
        assert os.path.exists(raw)
        assert os.listdir(input_dir) == [raw_name]
        assert os.listdir(archive_dir) == []
        assert os.listdir(importer.RAW_DIR) == []

    def test_external_directory_scanned(self, main_env, capsys, monkeypatch, tmp_path):
        (_, archive_dir), factory, _ = main_env
        folder = tmp_path / "downloads"
        folder.mkdir()
        for start, end in (("2026-08-01", "2026-08-31"), ("2026-09-01", "2026-09-30")):
            factory(str(folder / f"paratera_{start}_{end}.csv"), [make_paratera_row()])

        run_main(monkeypatch, "--no-open", str(folder))
        out = capsys.readouterr().out
        assert "发现 2 个待导入文件" in out
        assert len(os.listdir(archive_dir)) == 2
        assert len(os.listdir(folder)) == 2  # 默认保留原文件

    def test_dry_run_keeps_external_source(self, main_env, capsys, monkeypatch, tmp_path):
        (_, archive_dir), factory, _ = main_env
        src = str(tmp_path / "downloads" / "paratera_2026-08-01_2026-08-31.csv")
        os.makedirs(os.path.dirname(src))
        factory(src, [make_paratera_row()])

        run_main(monkeypatch, "--dry-run", "--delete-source", src)
        assert os.path.exists(src)
        assert os.listdir(archive_dir) == []

    def test_missing_path_errors(self, main_env, capsys, monkeypatch, tmp_path):
        missing = str(tmp_path / "nope.csv")
        with pytest.raises(SystemExit) as exc:
            run_main(monkeypatch, missing)
        assert exc.value.code == 2
        assert "路径不存在" in capsys.readouterr().err


class TestReplaceImportFlow:
    """默认流程: 新账单替换同平台日期重叠的旧账单"""

    def test_summary_and_replacement(self, main_env, capsys, monkeypatch):
        (input_dir, _), factory, _ = main_env
        factory(os.path.join(input_dir, "paratera_2026-08-01_2026-08-31.csv"),
                [make_paratera_row(desc="输入:1,000tokens", cost=0.5)])
        run_main(monkeypatch, "--no-open")
        out = capsys.readouterr().out
        assert "未发现重叠账单, 数据累加" in out
        assert "导入完成: 处理 1 个文件 | 写入 1 条" in out

        # 区段仅部分重叠的新账单 → 逐 key 合并 (10-15 之前的旧数据保留)
        factory(os.path.join(input_dir, "paratera_2026-08-15_2026-08-31.csv"),
                [make_paratera_row(desc="输入:9,999tokens", cost=9.9)])
        run_main(monkeypatch, "--no-open")
        out = capsys.readouterr().out
        assert "部分重叠旧账单 1 个 (逐 key 合并): paratera_2026-08-01_2026-08-31.csv" in out
        assert "合并部分重叠旧账单 1 个" in out.split("=" * 20)[-1]  # 汇总

    def test_partial_lower_kept_reported(self, main_env, capsys, monkeypatch):
        """部分重叠且新值更低 → 保留旧值, 终端与汇总都列出条数"""
        (input_dir, _), factory, _ = main_env
        factory(os.path.join(input_dir, "paratera_2026-10-01_2026-10-31.csv"),
                [make_paratera_row(desc="输入:2,000tokens",
                                   bill_start="2026-10-20 00:00:00", cost=1.0)])
        run_main(monkeypatch, "--no-open")
        capsys.readouterr()

        factory(os.path.join(input_dir, "paratera_2026-10-15_2026-10-31.csv"),
                [make_paratera_row(desc="输入:800tokens",
                                   bill_start="2026-10-20 00:00:00", cost=0.4)])
        run_main(monkeypatch, "--no-open")
        out = capsys.readouterr().out
        assert "[保留旧值] 1 条" in out
        assert "写入 0 条" in out.split("=" * 20)[-1]
        assert "保留旧值 1 条" in out.split("=" * 20)[-1]

    def test_replace_lower_flag(self, main_env, capsys, monkeypatch):
        """--replace-lower: 部分重叠也以新值为准"""
        (input_dir, _), factory, out_dir = main_env
        factory(os.path.join(input_dir, "paratera_2026-10-01_2026-10-31.csv"),
                [make_paratera_row(desc="输入:2,000tokens",
                                   bill_start="2026-10-20 00:00:00", cost=1.0)])
        run_main(monkeypatch, "--no-open")
        capsys.readouterr()

        factory(os.path.join(input_dir, "paratera_2026-10-15_2026-10-31.csv"),
                [make_paratera_row(desc="输入:800tokens",
                                   bill_start="2026-10-20 00:00:00", cost=0.4)])
        run_main(monkeypatch, "--no-open", "--replace-lower")
        out = capsys.readouterr().out
        assert "以新值为准 (--replace-lower)" in out
        assert "保留旧值" not in out.split("=" * 20)[-1]
        with open(os.path.join(str(out_dir), "report.html"), encoding="utf-8") as f:
            assert '"tokens": 800' in f.read()

    def test_replace_lower_ignored_with_legacy(self, main_env, capsys, monkeypatch):
        (input_dir, _), factory, _ = main_env
        factory(os.path.join(input_dir, "paratera_2026-08-01_2026-08-31.csv"),
                [make_paratera_row()])
        run_main(monkeypatch, "--no-open", "--legacy", "--replace-lower")
        assert "--replace-lower 仅在默认替换流程生效" in capsys.readouterr().out

    def test_force_yes_ignored_without_legacy(self, main_env, capsys, monkeypatch):
        (input_dir, _), factory, _ = main_env
        factory(os.path.join(input_dir, "paratera_2026-08-01_2026-08-31.csv"),
                [make_paratera_row()])
        run_main(monkeypatch, "--no-open", "--force")
        out = capsys.readouterr().out
        assert "--force / --yes 仅在 --legacy 下生效" in out
        assert "导入完成" in out  # 仍按替换流程导入

    def test_legacy_flow_still_available(self, main_env, capsys, monkeypatch):
        """--legacy: 回退到旧的冲突裁决流程 (无变化 / 冲突提示)"""
        (input_dir, _), factory, _ = main_env
        factory(os.path.join(input_dir, "paratera_2026-08-01_2026-08-31.csv"),
                [make_paratera_row(desc="输入:1,000tokens", cost=0.5)])
        run_main(monkeypatch, "--no-open", "--legacy")
        assert "新增 1 条" in capsys.readouterr().out

        factory(os.path.join(input_dir, "paratera_2026-08-01_2026-08-31.csv"),
                [make_paratera_row(desc="输入:1,000tokens", cost=0.5)])
        run_main(monkeypatch, "--no-open", "--legacy")
        assert "无变化 1 条" in capsys.readouterr().out


class TestConflictResolution:
    """旧流程 (--legacy) 冲突裁决: --force / --yes / 交互逐条 (y/n/a/s/q)"""

    def _seed_conflict(self, main_env, monkeypatch):
        """导入一份, 再放置区段重叠但数值不同的文件, 返回 (input_dir, factory)"""
        (input_dir, _), factory, _ = main_env
        factory(os.path.join(input_dir, "paratera_2026-08-01_2026-08-31.csv"),
                [make_paratera_row(desc="输入:1,000tokens", cost=0.5)])
        run_main(monkeypatch, "--no-open", "--legacy")

        factory(os.path.join(input_dir, "paratera_2026-08-15_2026-08-31.csv"),
                [make_paratera_row(desc="输入:9,999tokens", cost=9.9)])
        return input_dir, factory

    def test_force_overwrites(self, main_env, capsys, monkeypatch):
        self._seed_conflict(main_env, monkeypatch)
        run_main(monkeypatch, "--no-open", "--legacy", "--force")
        out = capsys.readouterr().out
        assert "--force 模式: 覆盖 1 条冲突" in out

    def test_yes_skips_conflicts(self, main_env, capsys, monkeypatch):
        self._seed_conflict(main_env, monkeypatch)
        run_main(monkeypatch, "--no-open", "--legacy", "--yes")
        out = capsys.readouterr().out
        assert "跳过 1 条冲突" in out
        assert "1 条冲突" in out.split("=" * 20)[-1]  # 汇总

    def test_interactive_skip_one(self, main_env, capsys, monkeypatch):
        self._seed_conflict(main_env, monkeypatch)
        run_main(monkeypatch, "--no-open", "--legacy", inputs=["n"])
        out = capsys.readouterr().out
        assert "冲突 1/1" in out
        assert "本次: tokens=9,999" in out

    def test_interactive_overwrite_one(self, main_env, capsys, monkeypatch):
        self._seed_conflict(main_env, monkeypatch)
        run_main(monkeypatch, "--no-open", "--legacy", inputs=["y"])
        out = capsys.readouterr().out
        assert "已写入" in out

    def test_interactive_overwrite_all(self, main_env, capsys, monkeypatch):
        self._seed_conflict(main_env, monkeypatch)
        run_main(monkeypatch, "--no-open", "--legacy", inputs=["a"])
        out = capsys.readouterr().out
        assert "覆盖剩余 1 条冲突" in out

    def test_interactive_skip_all(self, main_env, capsys, monkeypatch):
        self._seed_conflict(main_env, monkeypatch)
        run_main(monkeypatch, "--no-open", "--legacy", inputs=["s"])
        out = capsys.readouterr().out
        assert "跳过剩余 1 条冲突" in out

    def test_interactive_abort(self, main_env, capsys, monkeypatch):
        (input_dir, factory) = self._seed_conflict(main_env, monkeypatch)
        run_main(monkeypatch, "--no-open", "--legacy", inputs=["q"])
        out = capsys.readouterr().out
        assert "已中止导入" in out
        # 文件未归档, 仍在 input/ 中
        assert os.path.exists(os.path.join(input_dir, "paratera_2026-08-15_2026-08-31.csv"))

    def test_invalid_then_valid_input(self, main_env, capsys, monkeypatch):
        self._seed_conflict(main_env, monkeypatch)
        run_main(monkeypatch, "--no-open", "--legacy", inputs=["x", "n"])
        out = capsys.readouterr().out
        assert "无效输入" in out
