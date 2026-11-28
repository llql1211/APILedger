"""presets/siliconflow.py - 计费项解析、K tokens 换算、原始导出重命名"""

import pandas as pd
import pytest

from presets import (
    apply_column_mapping,
    detect_preset,
    get_preset_name,
    load_all_presets,
)

HEADERS = [
    "计费周期", "费用流水ID", "费用发生时间", "计费项", "计费项原始用量",
    "资源包抵扣用量", "资源包抵扣后余量", "用量单位", "计费项单价",
    "计费金额", "折扣优惠金额", "代金券抵扣金额", "账单金额",
]


def make_row(item="free-text-model.online.input-tokens", usage="0.146000",
             unit="K tokens", price="0.000000", cost="0.000000",
             when="2026-11-27 23:08:00"):
    return {
        "计费周期": "2026-11-27 23:09:17",
        "费用流水ID": "B202611272309170532000004165325_0",
        "费用发生时间": when,
        "计费项": item,
        "计费项原始用量": usage,
        "资源包抵扣用量": "0.000000",
        "资源包抵扣后余量": usage,
        "用量单位": unit,
        "计费项单价": price,
        "计费金额": cost,
        "折扣优惠金额": "0.000000",
        "代金券抵扣金额": "0.000000",
        "账单金额": cost,
    }


@pytest.fixture
def siliconflow():
    """走引擎的真实加载路径取平台预设模块"""
    return next(m for m in load_all_presets() if get_preset_name(m) == "siliconflow")


def parse(siliconflow, raw, mapped=None):
    base = {"bill_start": "", "cost": 0.0}
    base.update(mapped or {})
    return siliconflow.parse_row(raw, base)


class TestParseRow:
    def test_input_tokens(self, siliconflow):
        """0.146 K tokens → 146 tokens, 类型 输入, 模型取计费项前缀"""
        row = parse(siliconflow, make_row(), {"bill_start": "2026-11-27 23:08:00"})
        assert row is not None
        assert row["model"] == "free-text-model.online"
        assert row["type"] == "输入"
        assert row["tokens"] == 146
        assert row["bill_start"] == "2026-11-27"

    def test_output_tokens(self, siliconflow):
        raw = make_row(item="free-text-model.online.output-tokens", usage="0.122000")
        row = parse(siliconflow, raw, {"bill_start": "2026-11-27 23:08:00"})
        assert row["type"] == "输出" and row["tokens"] == 122

    @pytest.mark.parametrize("suffix,expect", [
        ("input-tokens", "输入"),
        ("output-tokens", "输出"),
        ("cache-input-tokens", "缓存输入"),
        ("cached-input-tokens", "缓存输入"),
        ("reasoning-tokens", "输出"),
    ])
    def test_kind_classification(self, siliconflow, suffix, expect):
        raw = make_row(item=f"some-model.{suffix}")
        assert parse(siliconflow, raw)["type"] == expect

    def test_model_with_slash_and_dot(self, siliconflow):
        raw = make_row(item="deepseek-ai/DeepSeek-V4-Flash.input-tokens")
        assert parse(siliconflow, raw)["model"] == "deepseek-ai/DeepSeek-V4-Flash"

    def test_k_tokens_price_converted_to_per_million(self, siliconflow):
        """0.002 元/K tokens → 2 元/百万tokens"""
        raw = make_row(usage="1.500000", unit="K tokens", price="0.002000")
        row = parse(siliconflow, raw)
        assert row["tokens"] == 1500
        assert row["unit_price"] == pytest.approx(2.0)

    def test_raw_tokens_unit(self, siliconflow):
        """用量单位直接是 tokens 时不再乘 1000, 单价按 元/token ×1e6"""
        raw = make_row(usage="1500", unit="tokens", price="0.000002")
        row = parse(siliconflow, raw)
        assert row["tokens"] == 1500
        assert row["unit_price"] == pytest.approx(2.0)

    def test_cost_and_empty_usage(self, siliconflow):
        raw = make_row(usage="0.000000", cost="0.000000")
        assert parse(siliconflow, raw)["tokens"] == 0

    def test_non_token_item_skipped(self, siliconflow):
        for item in ("free-asr-model.online.utf8-bytes", "garbage", "model.calls"):
            assert parse(siliconflow, make_row(item=item)) is None

    def test_bad_date_left_to_importer(self, siliconflow):
        row = parse(siliconflow, make_row(), {"bill_start": ""})
        assert row["bill_start"] == ""


class TestPresetContract:
    def test_match_headers(self, siliconflow):
        for keyword in ("计费项", "计费项原始用量", "账单金额"):
            assert keyword in siliconflow.MATCH_HEADERS

    def test_defaults(self, siliconflow):
        assert siliconflow.DEFAULTS["platform"] == "SiliconFlow"

    def test_free_model_alias(self, siliconflow):
        """账单里的通用免费模型计费标识映射成实际调用的模型名"""
        assert siliconflow.MODEL_MAP["free-text-model.online"] == "Hy-MT-7B"

    def test_detect_on_raw_and_canonical_filename(self, siliconflow):
        presets = load_all_presets()
        assert get_preset_name(detect_preset(
            "siliconflow_2026-11-01_2026-11-30.csv", HEADERS, presets
        )) == "siliconflow"
        # 表名命中但文件名不含关键词 → 未展开的原始导出不匹配, 需先 prepare_input
        assert detect_preset(
            "bills_x_bet_y_20261101000000_20261130235959.csv", HEADERS, presets
        ) is None

    def test_column_mapping(self, siliconflow):
        assert apply_column_mapping(siliconflow.COLUMN_MAPPING, HEADERS) == {
            "bill_start": "费用发生时间",
            "cost": "账单金额",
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
    def test_raw_export_renamed(self, siliconflow):
        ctx = _PrepContext(
            "bills_d8t4no1719ns73btglh0_bet_yuoQmiDLGAUf_"
            "20261101000000_20261130235959.csv",
            [
                make_row(when="2026-11-01 10:00:00"),
                make_row(when="2026-11-27 23:08:00"),
            ],
        )
        assert siliconflow.prepare_input(ctx) == (
            "/input/siliconflow_2026-11-01_2026-11-30.csv"
        )
        assert ctx.prepared[0] == ctx.path

    def test_filename_dates_used_directly(self, siliconflow):
        """规范名区段只取文件名的日期部分, 不受数据计费日影响 (不截断/不回退)"""
        ctx = _PrepContext(
            "bills_x_bet_y_20261101000000_20261128235959.csv",
            [make_row(when="2026-11-27 23:08:00")],
        )
        assert siliconflow.prepare_input(ctx) == (
            "/input/siliconflow_2026-11-01_2026-11-28.csv"
        )

    def test_data_bounds_when_no_filename_dates(self, siliconflow):
        ctx = _PrepContext(
            "export.csv",
            [make_row(when="2026-11-02 10:00:00"), make_row(when="2026-11-06 10:00:00")],
        )
        assert siliconflow.prepare_input(ctx) == (
            "/input/siliconflow_2026-11-02_2026-11-06.csv"
        )

    def test_canonical_name_not_handled(self, siliconflow):
        ctx = _PrepContext(
            "siliconflow_2026-11-01_2026-11-30.csv", [make_row()]
        )
        assert siliconflow.prepare_input(ctx) is None

    def test_wrong_headers_not_handled(self, siliconflow):
        ctx = _PrepContext("bills_export.csv", [{"其他": "x"}])
        assert siliconflow.prepare_input(ctx) is None


class TestEndToEnd:
    def test_import_sample_rows(self, tmp_path):
        """真实格式的两行免费模型账单 → 输入/输出各一条, tokens 正确换算"""
        from importer import parse_records_from_file

        path = tmp_path / "siliconflow_2026-11-01_2026-11-30.csv"
        pd.DataFrame([
            make_row(item="free-text-model.online.output-tokens", usage="0.146000"),
            make_row(item="free-text-model.online.input-tokens", usage="0.122000"),
        ], columns=HEADERS).to_csv(path, index=False, encoding="utf-8-sig")

        records = parse_records_from_file(str(path))
        assert len(records) == 2
        by_type = {r["type"]: r for r in records}
        assert by_type["输入"]["tokens"] == 122
        assert by_type["输出"]["tokens"] == 146
        assert all(r["platform"] == "SiliconFlow" for r in records)
        assert all(r["model"] == "Hy-MT-7B" for r in records)
        assert all(r["bill_start"] == "2026-11-27" for r in records)
        assert all(r["unit"] == "token" for r in records)

    def test_minute_level_rows_collapse_to_daily(self, tmp_path):
        """同一天不同时刻的用量按日合并, 不保留小时/分钟粒度"""
        from importer import parse_records_from_file

        path = tmp_path / "siliconflow_2026-11-01_2026-11-30.csv"
        pd.DataFrame([
            make_row(when="2026-11-27 09:12:00", usage="0.100000"),
            make_row(when="2026-11-27 23:08:00", usage="0.200000"),
        ], columns=HEADERS).to_csv(path, index=False, encoding="utf-8-sig")

        records = parse_records_from_file(str(path))
        assert len(records) == 1
        assert records[0]["bill_start"] == "2026-11-27"
        assert records[0]["type"] == "输入"
        assert records[0]["tokens"] == 300
