"""presets/deepseek.py - 新旧账单日期、表头匹配、调用量跳过、COMPUTED 字段"""

import pytest

from presets import (
    apply_column_mapping,
    apply_computed_fields,
    detect_preset,
    get_preset_name,
    load_all_presets,
)

# 新版 (2026-09 起) / 旧版账单表头
NEW_HEADERS = [
    "user_id", "start_time_iso", "end_time_iso", "model", "name",
    "api_key_name", "api_key", "type", "price", "amount",
]
OLD_HEADERS = [
    "user_id", "utc_date", "model", "api_key_name", "api_key",
    "type", "price", "amount",
]


@pytest.fixture
def deepseek():
    """走引擎的真实加载路径取平台预设模块 (src/presets.py 是引擎, 同名不要混)"""
    return next(m for m in load_all_presets() if get_preset_name(m) == "deepseek")


class TestParseRow:
    def test_iso_datetime_kept_as_date(self, deepseek):
        row = deepseek.parse_row({}, {"bill_start": "2026-06-22T00:00:00+08:00"})
        assert row["bill_start"] == "2026-06-22"

    def test_yyyymmdd_converted_to_iso(self, deepseek):
        row = deepseek.parse_row({}, {"bill_start": "20260621"})
        assert row["bill_start"] == "2026-06-21"

    def test_iso_date_unchanged(self, deepseek):
        row = deepseek.parse_row({}, {"bill_start": "2026-06-21"})
        assert row["bill_start"] == "2026-06-21"

    def test_request_count_skipped(self, deepseek):
        # 新版账单里 OCR 的 request_count 行与 function_call 行相邻, 仍整行跳过
        row = deepseek.parse_row(
            {"name": "tools-ocr"},
            {"type": "request_count", "bill_start": "2026-06-22T00:00:00+08:00"},
        )
        assert row is None

    def test_function_call_search_imported_as_call(self, deepseek):
        """工具调用行 amount 是次数, price 是每次单价 → 按次计费导入"""
        row = deepseek.parse_row(
            {"name": "server-tool-search"},
            {"type": "function_call", "model": "", "tokens": 2,
             "_price": 0.005, "bill_start": "2026-11-02T00:00:00+08:00"},
        )
        assert row["type"] == "网页搜索"
        assert row["unit"] == "call"
        assert row["tokens"] == 2
        assert row["cost"] == pytest.approx(0.01)
        assert "unit_price" not in row
        assert row["model"] == "server-tool-search"
        assert row["bill_start"] == "2026-11-02"

    def test_function_call_fetch_imported_as_call(self, deepseek):
        row = deepseek.parse_row(
            {"name": "server-tool-fetch"},
            {"type": "function_call", "model": "", "tokens": 3,
             "_price": 0.005, "bill_start": "2026-11-02T00:00:00+08:00"},
        )
        assert row["type"] == "网页抓取"
        assert row["unit"] == "call"
        assert row["tokens"] == 3
        assert row["cost"] == pytest.approx(0.015)

    def test_function_call_ocr_imported_as_call(self, deepseek):
        """新增的 OCR 计费项 (tools-ocr): 0.0015 元/次, 不按 1M tokens 换算"""
        row = deepseek.parse_row(
            {"name": "tools-ocr"},
            {"type": "function_call", "model": "", "tokens": 7,
             "_price": 0.0015, "bill_start": "2026-12-01T00:00:00+08:00"},
        )
        assert row["type"] == "OCR识别"
        assert row["unit"] == "call"
        assert row["tokens"] == 7
        assert row["cost"] == pytest.approx(0.0105)
        assert "unit_price" not in row
        assert row["model"] == "tools-ocr"
        assert row["bill_start"] == "2026-12-01"

    def test_unknown_function_call_skipped(self, deepseek):
        """未识别的工具调用口径未知, 继续跳过"""
        row = deepseek.parse_row(
            {"name": "server-tool-unknown"},
            {"type": "function_call", "tokens": 2, "_price": 0.005,
             "bill_start": "2026-11-02T00:00:00+08:00"},
        )
        assert row is None

    def test_whitespace_tolerated(self, deepseek):
        row = deepseek.parse_row({}, {"bill_start": " 20260621 "})
        assert row["bill_start"] == "2026-06-21"


class TestModelAlias:
    def _model(self, deepseek, model, bill_start):
        return deepseek.parse_row({}, {"model": model, "bill_start": bill_start})["model"]

    def test_flash_maps_to_v41_until_1016(self, deepseek):
        assert self._model(
            deepseek, "deepseek-flash", "2026-10-16T00:00:00+08:00"
        ) == "DeepSeek-V4.1-Flash"

    def test_flash_maps_to_1017_from_1017(self, deepseek):
        assert self._model(
            deepseek, "deepseek-flash", "2026-10-17T00:00:00+08:00"
        ) == "DeepSeek-V4.1-Flash-1017"
        assert self._model(
            deepseek, "deepseek-flash", "2026-11-02T00:00:00+08:00"
        ) == "DeepSeek-V4.1-Flash-1017"

    def test_flash_1017_until_1213(self, deepseek):
        assert self._model(
            deepseek, "deepseek-flash", "2026-12-13T00:00:00+08:00"
        ) == "DeepSeek-V4.1-Flash-1017"

    def test_flash_transition_day_maps_to_1214(self, deepseek):
        """账单按自然日聚合, 12-14 起整日归 1214"""
        assert self._model(
            deepseek, "deepseek-flash", "2026-12-14T00:00:00+08:00"
        ) == "DeepSeek-V4.1-Flash-1214"

    def test_flash_before_v41_is_v4(self, deepseek):
        assert self._model(
            deepseek, "deepseek-flash", "2026-06-22T00:00:00+08:00"
        ) == "DeepSeek-V4-Flash"

    def test_versioned_names_left_to_model_map(self, deepseek):
        row = deepseek.parse_row(
            {}, {"model": "deepseek-v4-flash", "bill_start": "2026-06-22T00:00:00+08:00"}
        )
        assert row["model"] == "deepseek-v4-flash"


class TestHeaderMatch:
    def test_new_bill_headers_matched(self, deepseek):
        filename = "deepseek_2026-10-01_2026-10-31.csv"
        assert get_preset_name(detect_preset(filename, NEW_HEADERS)) == "deepseek"

        mapping = apply_column_mapping(deepseek.COLUMN_MAPPING, NEW_HEADERS)
        # start_time_iso 不能误取 end_time_iso; name 列忽略
        assert mapping["bill_start"] == "start_time_iso"
        assert "name" not in mapping.values()

    def test_old_bill_headers_still_matched(self, deepseek):
        filename = "deepseek_2026-06-01_2026-06-30.csv"
        assert get_preset_name(detect_preset(filename, OLD_HEADERS)) == "deepseek"

        mapping = apply_column_mapping(deepseek.COLUMN_MAPPING, OLD_HEADERS)
        assert mapping["bill_start"] == "utc_date"


class TestComputed:
    def test_cost_from_internal_price(self, deepseek):
        """cost = 内部 _price × tokens, 单价不写入记录"""
        row = {"_price": 0.002, "tokens": 5000}
        apply_computed_fields(deepseek.COMPUTED, row)
        assert row["cost"] == pytest.approx(10.0)
        assert "unit_price" not in row


class TestPresetContract:
    def test_type_map_standards(self, deepseek):
        assert set(deepseek.TYPE_MAP.values()) == {"输入", "输出", "缓存输入"}

    def test_defaults(self, deepseek):
        assert deepseek.DEFAULTS["platform"] == "DeepSeek"

    def test_model_map(self, deepseek):
        assert deepseek.MODEL_MAP["deepseek-chat"] == "DeepSeek-V3"
        assert deepseek.MODEL_MAP["deepseek-reasoner"] == "DeepSeek-R1"


class _ZipContext:
    """prepare_input 钩子的最小桩件: 模拟 zip 内的 cost/amount 两个 CSV"""

    def __init__(self, filename, tables):
        self.filename = filename
        self.path = "/raw/" + filename
        self._tables = tables
        self.written = None

    def zip_entries(self):
        return list(self._tables)

    def read_zip_table(self, entry):
        return self._tables[entry]

    def read_zip_bytes(self, entry):
        return ("bytes:" + entry).encode()

    def prepare_bytes(self, data, filename):
        self.written = (data, filename)
        return "/input/" + filename


AMOUNT_ROWS = [
    {"user_id": "u", "price": "0.000001", "amount": "100",
     "start_time_iso": "2026-11-02T00:00:00+08:00"},
    {"user_id": "u", "price": "0.000004", "amount": "50",
     "start_time_iso": "2026-11-06T00:00:00+08:00"},
]
COST_ROWS = [
    {"user_id": "u", "cost": "0.1", "wallet_type": "Paid",
     "start_time_iso": "2026-11-02T00:00:00+08:00"},
]


class TestPrepareInput:
    def test_amount_csv_selected_and_renamed(self, deepseek):
        ctx = _ZipContext(
            "usage_data_2026-11-01_2026-11-07.zip",
            {
                "cost-2026-11-01_2026-11-07.csv": COST_ROWS,
                "amount-2026-11-01_2026-11-07.csv": AMOUNT_ROWS,
            },
        )
        result = deepseek.prepare_input(ctx)
        assert result == "/input/deepseek_2026-11-01_2026-11-06.csv"
        assert ctx.written[0] == b"bytes:amount-2026-11-01_2026-11-07.csv"

    def test_headers_select_amount_without_keyword(self, deepseek):
        """平台改名后没有 amount 关键词时, 按表头选中用量明细"""
        ctx = _ZipContext(
            "usage_data_2026-11-01_2026-11-07.zip",
            {
                "summary.csv": COST_ROWS,
                "detail.csv": AMOUNT_ROWS,
            },
        )
        assert deepseek.prepare_input(ctx) == (
            "/input/deepseek_2026-11-01_2026-11-06.csv"
        )

    def test_non_zip_not_handled(self, deepseek):
        ctx = _ZipContext(
            "deepseek_2026-11-01_2026-11-06.csv",
            {"amount.csv": AMOUNT_ROWS},
        )
        assert deepseek.prepare_input(ctx) is None

    def test_zip_without_matching_csv_not_handled(self, deepseek):
        ctx = _ZipContext(
            "usage_data_2026-11-01_2026-11-07.zip",
            {"cost-2026-11-01_2026-11-07.csv": COST_ROWS},
        )
        assert deepseek.prepare_input(ctx) is None
