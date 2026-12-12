"""src/presets.py - 预设引擎: 加载、匹配、列映射、表达式"""

import pytest

import presets
from presets import (
    apply_column_mapping,
    apply_computed_fields,
    bill_date_bounds,
    build_canonical_filename,
    compute_field,
    detect_preset,
    get_model_map,
    get_preset_name,
    load_all_presets,
    normalize_bill_date,
    parse_filename_dates,
    resolve_bill_period,
)


# ── 模块加载 ──────────────────────────────────────────

class TestLoadPresets:
    def test_loads_real_presets(self):
        mods = load_all_presets()
        names = {get_preset_name(m) for m in mods}
        assert "paratera" in names and "deepseek" in names

    def test_every_preset_has_required_fields(self):
        for mod in load_all_presets():
            assert hasattr(mod, "MATCH_FILENAME")
            assert hasattr(mod, "COLUMN_MAPPING")


# ── 预设匹配 ──────────────────────────────────────────

PARATERA_HEADERS = [
    "资源名称", "资源ID", "计费方式", "资源类型", "模型", "配置描述", "站点",
    "交易类型", "交易时间", "账单开始时间", "账单结束时间", "服务费(元)",
    "费用(元)", "结算状态",
]

# 2026-10 起明细列 "配置描述" 更名为 "规格"
PARATERA_HEADERS_NEW = [
    "规格" if h == "配置描述" else h for h in PARATERA_HEADERS
]


class TestDetectPreset:
    @pytest.mark.parametrize("headers", [PARATERA_HEADERS, PARATERA_HEADERS_NEW],
                             ids=["old_配置描述", "new_规格"])
    def test_paratera_match(self, headers):
        mod = detect_preset("paratera_2026-08-01_2026-08-31.csv", headers)
        assert get_preset_name(mod) == "paratera"

    def test_match_is_case_and_space_insensitive(self):
        mod = detect_preset("PARATERA 2026-08.csv", PARATERA_HEADERS)
        assert get_preset_name(mod) == "paratera"

    def test_no_match_without_header_keywords(self):
        # 文件名命中但表头缺 "资源名称"/"费用(元)"
        mod = detect_preset("paratera_x.csv", ["模型", "金额"])
        assert mod is None

    def test_no_match_wrong_filename(self):
        mod = detect_preset("unknown_platform.csv", PARATERA_HEADERS)
        assert mod is None

    def test_deepseek_match(self):
        headers = ["user_id", "utc_date", "model", "api_key_name", "type", "price", "amount"]
        mod = detect_preset("deepseek_2026-06-01_2026-07-01.csv", headers)
        assert get_preset_name(mod) == "deepseek"


# ── 列名映射 ──────────────────────────────────────────

class TestApplyColumnMapping:
    def test_basic_mapping(self):
        mapping = {"model": ["模型"], "cost": ["费用"]}
        assert apply_column_mapping(mapping, ["模型", "费用(元)"]) == {
            "model": "模型", "cost": "费用(元)",
        }

    def test_longest_keyword_wins(self):
        mapping = {"bill_start": ["时间", "账单开始时间"]}
        matched = apply_column_mapping(mapping, ["账单开始时间", "交易时间"])
        assert matched["bill_start"] == "账单开始时间"

    def test_each_header_used_once(self):
        mapping = {"a": ["模型"], "b": ["模型"]}
        matched = apply_column_mapping(mapping, ["模型"])
        # 只有一个表头, 只能匹配一个字段
        assert len(matched) == 1

    def test_substring_match_normalized(self):
        mapping = {"cost": ["费用(元)"]}
        assert apply_column_mapping(mapping, ["费用 (元)"]) == {"cost": "费用 (元)"}


# ── 表达式计算 ────────────────────────────────────────

class TestComputeField:
    def test_arithmetic(self):
        assert compute_field("_price * tokens", {"_price": 2, "tokens": 3}) == 6.0
        assert compute_field("a + b", {"a": 1.5, "b": 2}) == 3.5

    def test_missing_field_defaults_zero(self):
        assert compute_field("a + b", {"a": 5}) == 5.0

    def test_non_numeric_value_defaults_zero(self):
        assert compute_field("a * 2", {"a": "abc"}) == 0.0

    def test_dangerous_expr_rejected(self):
        assert compute_field("__import__('os')", {}) is None
        assert compute_field("", {}) is None

    def test_invalid_expr_returns_none(self):
        assert compute_field("a +", {"a": 1}) is None


class TestApplyComputedFields:
    def test_sequential_visibility(self):
        """后计算的字段可引用先计算的结果"""
        computed = {"cost": "_price * tokens", "double": "cost * 2"}
        row = {"_price": 2, "tokens": 3}
        apply_computed_fields(computed, row)
        assert row["cost"] == 6.0
        assert row["double"] == 12.0

    def test_failed_expr_skipped(self):
        row = {"a": 1}
        apply_computed_fields({"b": "unknown_var + 1/'x'"}, row)
        assert "b" not in row


# ── 取值 helpers ──────────────────────────────────────

def test_get_model_map():
    mod = load_all_presets()[0]
    assert isinstance(get_model_map(mod), dict)


# ── 原始账单展开 / 重命名 ─────────────────────────────

class TestParseFilenameDates:
    def test_chinese_export_name_ignores_order_id(self):
        name = "明细账单_2026-11-01_2026-11-07_1794021714455_按扣费周期.csv"
        assert parse_filename_dates(name) == ("2026-11-01", "2026-11-07")

    def test_zip_name(self):
        assert parse_filename_dates("usage_data_2026-11-01_2026-11-07.zip") == (
            "2026-11-01", "2026-11-07"
        )

    def test_no_date(self):
        assert parse_filename_dates("paratera_export.csv") is None

    def test_single_date(self):
        assert parse_filename_dates("bill_2026-11-06.csv") == ("2026-11-06", "2026-11-06")

    def test_invalid_date_ignored(self):
        assert parse_filename_dates("bill_2026-13-40.csv") is None


class TestNormalizeBillDate:
    @pytest.mark.parametrize("value,expected", [
        ("20260621", "2026-06-21"),
        (" 20260621 ", "2026-06-21"),
        ("2026-06-21", "2026-06-21"),
        ("2026-11-02T00:00:00+08:00", "2026-11-02"),
        ("2026-11-01 14:00:00", "2026-11-01"),
    ])
    def test_supported_formats(self, value, expected):
        assert normalize_bill_date(value) == expected

    @pytest.mark.parametrize("value", ["", None, "abc", "2026-13-01", "2026-02-30"])
    def test_invalid_values(self, value):
        assert normalize_bill_date(value) is None


class TestBillDateBounds:
    def test_min_max_and_column_fallback(self):
        rows = [
            {"start_time_iso": "2026-11-05T00:00:00+08:00"},
            {"utc_date": "20261102"},
            {"start_time_iso": "2026-11-06T00:00:00+08:00"},
            {"start_time_iso": ""},
        ]
        assert bill_date_bounds(rows, ["start_time_iso", "utc_date"]) == (
            "2026-11-02", "2026-11-06"
        )

    def test_no_dates(self):
        assert bill_date_bounds([{"d": "x"}], ["d"]) == (None, None)


class TestResolveBillPeriod:
    def test_export_includes_empty_today(self):
        """导出区间到 11-07, 但数据只到 11-06 → 归档名回退到 11-06"""
        assert resolve_bill_period(
            "usage_data_2026-11-01_2026-11-07.zip", ("2026-11-02", "2026-11-06")
        ) == ("2026-11-01", "2026-11-06")

    def test_monthly_export_keeps_period_end(self):
        """整月导出数据只到 10-28, 仍保留导出区间截止 10-31"""
        assert resolve_bill_period(
            "paratera_2026-10-01_2026-10-31.csv", ("2026-09-30", "2026-10-28")
        ) == ("2026-10-01", "2026-10-31")

    def test_no_filename_dates_uses_bill_dates(self):
        assert resolve_bill_period("export.csv", ("2026-11-02", "2026-11-06")) == (
            "2026-11-02", "2026-11-06"
        )

    def test_no_dates_at_all(self):
        assert resolve_bill_period("export.csv", (None, None)) is None


class TestBuildCanonicalFilename:
    def test_paratera_raw_export(self):
        name = "明细账单_2026-11-01_2026-11-07_1794021714455_按扣费周期.csv"
        assert build_canonical_filename(
            "Paratera", name, ("2026-11-01", "2026-11-06")
        ) == "paratera_2026-11-01_2026-11-06.csv"

    def test_deepseek_zip(self):
        name = "usage_data_2026-11-01_2026-11-07.zip amount-2026-11-01_2026-11-07.csv"
        assert build_canonical_filename(
            "DeepSeek", name, ("2026-11-02", "2026-11-06")
        ) == "deepseek_2026-11-01_2026-11-06.csv"

    def test_no_dates(self):
        assert build_canonical_filename("X", "export.csv", (None, None)) is None
