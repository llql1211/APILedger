"""presets/workbuddy.py - 积分账单拆分四类 token、积分换算与原始导出重命名"""

import pandas as pd
import pytest

from presets import (
    apply_column_mapping,
    detect_preset,
    get_preset_name,
    load_all_presets,
)

HEADERS = [
    "日期", "模型名称", "缓存输入token数", "输入token数（不包括缓存输入）",
    "输出token数", "调用次数", "缓存写入token数", "积分", "总token数",
]

TOTAL_ROW = {
    "日期": "合计（调用 564 次）",
    "模型名称": "",
    "缓存输入token数": "53663360",
    "输入token数（不包括缓存输入）": "1902890",
    "输出token数": "450693",
    "调用次数": "564",
    "缓存写入token数": "0",
    "积分": "149.5",
    "总token数": "56016943",
}


def make_row(date="2026-12-20", model="deepseek-v4.1-flash",
             cache_input="53663360", inp="1902890", out="450693",
             calls="564", cache_write="0", credits="149.5",
             total="56016943"):
    return {
        "日期": date,
        "模型名称": model,
        "缓存输入token数": cache_input,
        "输入token数（不包括缓存输入）": inp,
        "输出token数": out,
        "调用次数": calls,
        "缓存写入token数": cache_write,
        "积分": credits,
        "总token数": total,
    }


@pytest.fixture
def workbuddy():
    """走引擎的真实加载路径取平台预设模块"""
    return next(m for m in load_all_presets() if get_preset_name(m) == "workbuddy")


def parse(workbuddy, raw, mapped=None):
    base = {
        "bill_start": raw.get("日期", ""),
        "platform": "Workbuddy",
        "project": "dsh",
        "model": raw.get("模型名称", ""),
        "_price": float(raw.get("积分") or 0),
    }
    base.update(mapped or {})
    return workbuddy.parse_row(raw, base)


class TestParseRow:
    def test_split_tokens_and_convert_credits(self, workbuddy):
        """整行积分 × 0.03 换算成费用, 按 0.02:1:4 参考价比例缩放到费用"""
        rows = parse(workbuddy, make_row())
        assert rows is not None
        by_type = {r["type"]: r for r in rows}
        assert set(by_type) == {"缓存输入", "输入", "输出"}
        assert by_type["缓存输入"]["tokens"] == 53663360
        assert by_type["输入"]["tokens"] == 1902890
        assert by_type["输出"]["tokens"] == 450693
        assert all(r["platform"] == "Workbuddy" for r in rows)
        assert all(r["project"] == "dsh" for r in rows)
        assert all(r["bill_start"] == "2026-12-20" for r in rows)
        assert all(r["model"] == "deepseek-v4.1-flash" for r in rows)
        assert sum(r["cost"] for r in rows) == pytest.approx(149.5 * 0.03)
        reference_total = (
            53663360 * 0.02 + 1902890 * 1 + 450693 * 4
        )
        assert by_type["缓存输入"]["cost"] == pytest.approx(
            149.5 * 0.03 * 53663360 * 0.02 / reference_total
        )
        assert by_type["输入"]["cost"] == pytest.approx(
            149.5 * 0.03 * 1902890 * 1 / reference_total
        )
        assert by_type["输出"]["cost"] == pytest.approx(
            149.5 * 0.03 * 450693 * 4 / reference_total
        )
        # 各类型折算后的每 1M token 单价保持 0.02 : 1 : 4
        rates = {
            typ: r["cost"] * 1_000_000 / r["tokens"]
            for typ, r in by_type.items()
        }
        assert rates["输入"] / rates["缓存输入"] == pytest.approx(50)
        assert rates["输出"] / rates["输入"] == pytest.approx(4)

    def test_cache_write_imported(self, workbuddy):
        """缓存写入单独成条记录, 同样参与费用分摊"""
        rows = parse(workbuddy, make_row(
            cache_write="1000", total="56017943",
        ))
        by_type = {r["type"]: r for r in rows}
        assert set(by_type) == {"缓存输入", "输入", "输出", "缓存写入"}
        assert by_type["缓存写入"]["tokens"] == 1000
        assert sum(r["cost"] for r in rows) == pytest.approx(149.5 * 0.03)

    def test_total_row_skipped(self, workbuddy):
        """合计行日期解析失败, 跳过"""
        assert parse(workbuddy, TOTAL_ROW) is None

    def test_empty_model_skipped(self, workbuddy):
        assert parse(workbuddy, make_row(model="")) is None

    def test_zero_tokens_skipped(self, workbuddy):
        assert parse(workbuddy, make_row(
            cache_input="0", inp="0", out="0", cache_write="0", total="0",
        )) is None

    def test_free_row_still_imported(self, workbuddy):
        """积分为 0 但 token 非 0 的行保留用量, 费用为 0"""
        rows = parse(workbuddy, make_row(credits="0"))
        assert rows
        assert sum(r["cost"] for r in rows) == pytest.approx(0)


class TestPresetContract:
    def test_match_headers(self, workbuddy):
        for keyword in ("缓存输入token数", "输入token数", "输出token数", "积分"):
            assert keyword in workbuddy.MATCH_HEADERS

    def test_defaults(self, workbuddy):
        assert workbuddy.DEFAULTS["platform"] == "Workbuddy"
        assert workbuddy.DEFAULTS["project"] == "dsh"

    def test_model_map(self, workbuddy):
        assert workbuddy.MODEL_MAP == {
            "deepseek-v4.1-flash": "DeepSeek-V4.1-Flash-1214",
        }

    def test_detect_on_canonical_and_raw_filename(self):
        presets = load_all_presets()
        assert get_preset_name(detect_preset(
            "workbuddy_2026-12-20_2026-12-20.csv", HEADERS, presets
        )) == "workbuddy"
        # 原始导出名也含 workbuddy 关键词, 未展开时同样能识别表头
        assert get_preset_name(detect_preset(
            "workbuddy_bill_2026-12_20261220_223149.csv", HEADERS, presets
        )) == "workbuddy"

    def test_column_mapping(self, workbuddy):
        assert apply_column_mapping(workbuddy.COLUMN_MAPPING, HEADERS) == {
            "bill_start": "日期",
            "model": "模型名称",
            "_price": "积分",
        }


class _PrepContext:
    """prepare_input 钩子的最小桩件"""

    def __init__(self, filename, rows):
        self.filename = filename
        self.path = "/raw/" + filename
        self._rows = rows
        self.prepared = None

    def read_table(self):
        return self._rows

    def prepare_file(self, src_path, filename):
        self.prepared = (src_path, filename)
        return "/input/" + filename


class TestPrepareInput:
    def test_raw_export_renamed_by_data_dates(self, workbuddy):
        """workbuddy_bill_2026-12_... 按数据里的最早 / 最晚计费日改名"""
        ctx = _PrepContext(
            "workbuddy_bill_2026-12_20261220_223149.csv",
            [
                make_row(date="2026-12-20"),
                make_row(date="2026-12-18"),
                TOTAL_ROW,
            ],
        )
        assert workbuddy.prepare_input(ctx) == (
            "/input/workbuddy_2026-12-18_2026-12-20.csv"
        )
        assert ctx.prepared[0] == ctx.path

    def test_canonical_name_not_handled(self, workbuddy):
        ctx = _PrepContext(
            "workbuddy_2026-12-20_2026-12-20.csv", [make_row()]
        )
        assert workbuddy.prepare_input(ctx) is None

    def test_wrong_headers_not_handled(self, workbuddy):
        ctx = _PrepContext("workbuddy_bill_2026-12_20261220.csv", [{"其他": "x"}])
        assert workbuddy.prepare_input(ctx) is None

    def test_no_valid_dates_not_handled(self, workbuddy):
        ctx = _PrepContext("workbuddy_bill.csv", [TOTAL_ROW])
        assert workbuddy.prepare_input(ctx) is None


class TestEndToEnd:
    def test_import_sample_with_total_row(self, tmp_path):
        """真实导出结构: 明细行拆三类 + 合计行跳过 + 模型名归一"""
        from importer import parse_records_from_file

        path = tmp_path / "workbuddy_2026-12-20_2026-12-20.csv"
        pd.DataFrame(
            [make_row(), TOTAL_ROW], columns=HEADERS
        ).to_csv(path, index=False, encoding="utf-8-sig")

        records = parse_records_from_file(str(path))
        assert len(records) == 3
        by_type = {r["type"]: r for r in records}
        assert {t: r["tokens"] for t, r in by_type.items()} == {
            "缓存输入": 53663360,
            "输入": 1902890,
            "输出": 450693,
        }
        assert all(r["platform"] == "Workbuddy" for r in records)
        assert all(r["project"] == "dsh" for r in records)
        assert all(r["model"] == "DeepSeek-V4.1-Flash-1214" for r in records)
        assert all(r["bill_start"] == "2026-12-20" for r in records)
        assert all(r["unit"] == "token" for r in records)
        assert all("_price" not in r for r in records)
        assert sum(r["cost"] for r in records) == pytest.approx(149.5 * 0.03)

    def test_total_row_only_skipped_end_to_end(self, tmp_path):
        from importer import parse_records_from_file

        path = tmp_path / "workbuddy_2026-12-20_2026-12-20.csv"
        pd.DataFrame([TOTAL_ROW], columns=HEADERS).to_csv(
            path, index=False, encoding="utf-8-sig"
        )
        assert parse_records_from_file(str(path)) == []
