"""presets/reverix.py - 输入列按单价拆分为缓存输入 / 输入 / 输出, 并识别原始导出"""

import pandas as pd
import pytest

from presets import (
    apply_column_mapping,
    detect_preset,
    get_preset_name,
    load_all_presets,
)

HEADERS = [
    "时间（北京时间） / Time (UTC+8)", "状态 / Status", "模型 / Model",
    "密钥名称 / Key name", "请求编号 / Request ID", "输入 tokens", "输出 tokens",
    "消费 CNY", "消费 USD", "成功次数 / Success", "失败次数 / Errors",
]

TIME_COL = "时间（北京时间） / Time (UTC+8)"
STATUS_COL = "状态 / Status"
MODEL_COL = "模型 / Model"
PROJECT_COL = "密钥名称 / Key name"
INPUT_COL = "输入 tokens"
OUTPUT_COL = "输出 tokens"
COST_COL = "消费 CNY"


def make_row(model="gpt-6.3-astra", inp="150000", out="1000", cost="0.126000",
             when="2026-12-17 23:00:00", status="成功 / Success",
             project="某人的dsh"):
    return {
        TIME_COL: when,
        STATUS_COL: status,
        MODEL_COL: model,
        PROJECT_COL: project,
        "请求编号 / Request ID": "req-1",
        INPUT_COL: inp,
        OUTPUT_COL: out,
        COST_COL: cost,
        "消费 USD": "",
        "成功次数 / Success": "",
        "失败次数 / Errors": "",
    }


@pytest.fixture
def reverix():
    """走引擎的真实加载路径取平台预设模块"""
    return next(m for m in load_all_presets() if get_preset_name(m) == "reverix")


def parse(reverix, raw, mapped=None):
    base = {
        "bill_start": raw.get(TIME_COL, ""),
        "platform": "Reverix",
        "project": raw.get(PROJECT_COL, ""),
        "model": raw.get(MODEL_COL, ""),
        "cost": float(raw.get(COST_COL) or 0),
    }
    base.update(mapped or {})
    return reverix.parse_row(raw, base)


class TestParseRow:
    def test_split_into_three_types(self, reverix):
        """缓存 100000 + 输入 50000 + 输出 1000 → 三条记录, 金额合计等于账单消费"""
        rows = parse(reverix, make_row())
        assert rows is not None
        by_type = {r["type"]: r for r in rows}
        assert set(by_type) == {"缓存输入", "输入", "输出"}
        assert by_type["缓存输入"]["tokens"] == 100000
        assert by_type["输入"]["tokens"] == 50000
        assert by_type["输出"]["tokens"] == 1000
        assert by_type["缓存输入"]["cost"] == pytest.approx(0.0105)
        assert by_type["输入"]["cost"] == pytest.approx(0.105)
        assert by_type["输出"]["cost"] == pytest.approx(0.0105)
        assert sum(r["cost"] for r in rows) == pytest.approx(0.126)
        assert all(r["model"] == "gpt-6.3-astra" for r in rows)
        assert all(r["bill_start"] == "2026-12-17" for r in rows)
        assert all(r["project"] == "dsh" for r in rows)

    def test_all_cached_input(self, reverix):
        """费用等于全缓存价时, 不产生「输入」记录"""
        rows = parse(reverix, make_row(inp="200000", out="500", cost="0.026250"))
        assert {r["type"] for r in rows} == {"缓存输入", "输出"}
        assert rows[0]["tokens"] == 200000
        assert sum(r["cost"] for r in rows) == pytest.approx(0.02625)

    def test_no_cached_input(self, reverix):
        """费用等于全输入价时, 不产生「缓存输入」记录"""
        rows = parse(reverix, make_row(inp="100000", out="1000", cost="0.220500"))
        assert {r["type"] for r in rows} == {"输入", "输出"}
        assert rows[0]["tokens"] == 100000

    def test_rounding_recovers_token_count(self, reverix):
        """账单消费四舍五入到 6 位小数后, 仍能还原整数缓存 token 数"""
        rows = parse(reverix, make_row(inp="80235", out="111", cost="0.145031"))
        by_type = {r["type"]: r for r in rows}
        assert by_type["缓存输入"]["tokens"] == 12345
        assert by_type["输入"]["tokens"] == 67890

    def test_discount_below_floor_keeps_bill_cost(self, reverix):
        """费用低于全缓存价时夹成全缓存, 金额按权重缩放且合计仍等于账单消费"""
        rows = parse(reverix, make_row(inp="10000", out="100", cost="0.001000"))
        assert {r["type"] for r in rows} == {"缓存输入", "输出"}
        assert sum(r["tokens"] for r in rows) == 10100
        assert sum(r["cost"] for r in rows) == pytest.approx(0.001)
        assert all(r["cost"] >= 0 for r in rows)

    def test_unknown_model_skipped(self, reverix):
        """未配置单价的模型无法拆分输入, 跳过不猜测"""
        assert parse(reverix, make_row(model="unknown-model")) is None

    def test_error_status_skipped(self, reverix):
        assert parse(reverix, make_row(status="错误 / Error")) is None

    def test_zero_tokens_skipped(self, reverix):
        assert parse(reverix, make_row(inp="0", out="0", cost="0")) is None

    def test_project_trimmed(self, reverix):
        rows = parse(reverix, make_row(project="  某人的dsh  "))
        assert rows and all(r["project"] == "dsh" for r in rows)

    def test_other_project_skipped(self, reverix):
        """只计入密钥名称为「某人的dsh」的记录, ji 等其他密钥跳过"""
        assert parse(reverix, make_row(project="ji")) is None
        assert parse(reverix, make_row(project="其他密钥")) is None

    def test_deepseek_flash_mapped_and_split(self, reverix):
        """deepseek-flash 按 0.02 / 1 / 4 拆分, 模型映射为 DeepSeek-V4.1-Flash-1214"""
        rows = parse(reverix, make_row(
            model="deepseek-flash", inp="150000", out="1000", cost="0.056000",
        ))
        by_type = {r["type"]: r for r in rows}
        assert set(by_type) == {"缓存输入", "输入", "输出"}
        assert by_type["缓存输入"]["tokens"] == 100000
        assert by_type["输入"]["tokens"] == 50000
        assert sum(r["cost"] for r in rows) == pytest.approx(0.056)


class TestPresetContract:
    def test_match_headers(self, reverix):
        for keyword in ("输入 tokens", "输出 tokens", "消费 CNY"):
            assert keyword in reverix.MATCH_HEADERS

    def test_defaults(self, reverix):
        assert reverix.DEFAULTS["platform"] == "Reverix"

    def test_model_map(self, reverix):
        assert reverix.MODEL_MAP == {
            "gpt-6.3-astra": "GPT-6.3-Astra",
            "deepseek-flash": "DeepSeek-V4.1-Flash-1214",
        }

    def test_prices(self, reverix):
        assert reverix.MODEL_PRICES == {
            "gpt-6.3-astra": {"缓存输入": 0.105, "输入": 2.1, "输出": 10.5},
            "deepseek-flash": {"缓存输入": 0.02, "输入": 1.0, "输出": 4.0},
        }

    def test_project_map(self, reverix):
        assert reverix.PROJECT_MAP == {"某人的dsh": "dsh"}

    def test_detect_on_canonical_filename(self):
        mod = detect_preset(
            "reverix_2026-12-17_2026-12-18.csv", HEADERS, load_all_presets()
        )
        assert get_preset_name(mod) == "reverix"

    def test_column_mapping(self, reverix):
        assert apply_column_mapping(reverix.COLUMN_MAPPING, HEADERS) == {
            "bill_start": TIME_COL,
            "project": PROJECT_COL,
            "model": MODEL_COL,
            "cost": COST_COL,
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
    def test_raw_export_renamed_by_data_dates(self, reverix):
        """usage-logs.xlsx 不含日期, 用数据里的最早 / 最晚计费日生成规范名"""
        ctx = _PrepContext(
            "usage-logs.xlsx",
            [
                make_row(when="2026-12-18 10:00:00"),
                make_row(when="2026-12-17 23:00:00"),
            ],
        )
        assert reverix.prepare_input(ctx) == (
            "/input/reverix_2026-12-17_2026-12-18.csv"
        )
        assert ctx.prepared[0] == ctx.path

    def test_canonical_name_not_handled(self, reverix):
        ctx = _PrepContext("reverix_2026-12-17_2026-12-18.csv", [make_row()])
        assert reverix.prepare_input(ctx) is None

    def test_wrong_headers_not_handled(self, reverix):
        ctx = _PrepContext("usage-logs.xlsx", [{"其他": "x"}])
        assert reverix.prepare_input(ctx) is None


class TestEndToEnd:
    def test_import_and_merge_by_day(self, tmp_path):
        """两条请求拆成三类, 同 key 按天合并; 模型名映射为 GPT-6.3-Astra"""
        from importer import parse_records_from_file

        path = tmp_path / "reverix_2026-12-17_2026-12-18.csv"
        pd.DataFrame([
            make_row(inp="150000", out="1000", cost="0.126000",
                     when="2026-12-17 10:00:00"),
            make_row(inp="200000", out="500", cost="0.026250",
                     when="2026-12-17 23:00:00"),
        ], columns=HEADERS).to_csv(path, index=False, encoding="utf-8-sig")

        records = parse_records_from_file(str(path))
        by_type = {r["type"]: r for r in records}
        assert set(by_type) == {"缓存输入", "输入", "输出"}
        assert by_type["缓存输入"]["tokens"] == 300000
        assert by_type["输入"]["tokens"] == 50000
        assert by_type["输出"]["tokens"] == 1500
        assert all(r["platform"] == "Reverix" for r in records)
        assert all(r["model"] == "GPT-6.3-Astra" for r in records)
        assert all(r["project"] == "dsh" for r in records)
        assert all(r["bill_start"] == "2026-12-17" for r in records)
        assert sum(r["cost"] for r in records) == pytest.approx(0.15225)

    def test_unknown_model_row_skipped_end_to_end(self, tmp_path):
        from importer import parse_records_from_file

        path = tmp_path / "reverix_2026-12-17_2026-12-18.csv"
        pd.DataFrame([
            make_row(model="gpt-6.3-astra", inp="100000", out="1000",
                     cost="0.220500"),
            make_row(model="unknown-model", when="2026-12-17 12:00:00"),
        ], columns=HEADERS).to_csv(path, index=False, encoding="utf-8-sig")

        records = parse_records_from_file(str(path))
        assert records
        assert all(r["model"] == "GPT-6.3-Astra" for r in records)

    def test_deepseek_and_ji_filter_end_to_end(self, tmp_path):
        """deepseek-flash 映射为展示名; ji 密钥记录不计入"""
        from importer import parse_records_from_file

        path = tmp_path / "reverix_2026-12-17_2026-12-17.csv"
        pd.DataFrame([
            make_row(model="deepseek-flash", inp="150000", out="1000",
                     cost="0.056000"),
            make_row(model="gpt-6.3-astra", project="ji",
                     inp="150000", out="1000", cost="0.126000"),
        ], columns=HEADERS).to_csv(path, index=False, encoding="utf-8-sig")

        records = parse_records_from_file(str(path))
        assert records
        assert all(r["project"] == "dsh" for r in records)
        assert all(r["model"] == "DeepSeek-V4.1-Flash-1214" for r in records)
        assert sum(r["cost"] for r in records) == pytest.approx(0.056)
