"""presets/siliconflow.py - 新版导出 (模型名称 + 功能) 解析、K tokens 换算、原始导出重命名"""

import pandas as pd
import pytest

from presets import (
    apply_column_mapping,
    detect_preset,
    get_preset_name,
    load_all_presets,
)

HEADERS = [
    "时间周期", "API Key", "API Key 描述", "模型名称", "功能", "原始用量",
    "资源包抵扣用量", "用量单位",
    "单价", "折扣优惠金额", "代金券抵扣金额", "账单金额",
]


def make_row(model="tencent/Hunyuan-MT-7B", func="input-tokens", usage="0.092000",
             unit="K tokens", price="0.000000", cost="0.000000",
             when="2026-12-02 00:00:00",
             api_key="5ad40e1a", api_key_desc="dsh(pk-w***epnwar)",
             voucher="0.000000", discount="0.000000"):
    return {
        "时间周期": when,
        "API Key": api_key,
        "API Key 描述": api_key_desc,
        "模型名称": model,
        "功能": func,
        "原始用量": usage,
        "资源包抵扣用量": "0.000000",
        "用量单位": unit,
        "单价": price,
        "折扣优惠金额": discount,
        "代金券抵扣金额": voucher,
        "账单金额": cost,
    }


@pytest.fixture
def siliconflow():
    """走引擎的真实加载路径取平台预设模块"""
    return next(m for m in load_all_presets() if get_preset_name(m) == "siliconflow")


def parse(siliconflow, raw, mapped=None):
    base = {"bill_start": "", "project": "", "cost": 0.0}
    base.update(mapped or {})
    return siliconflow.parse_row(raw, base)


class TestParseRow:
    def test_input_tokens(self, siliconflow):
        """0.092 K tokens → 92 tokens, 类型 输入, 模型取 模型名称 列"""
        row = parse(siliconflow, make_row(), {"bill_start": "2026-12-02 00:00:00"})
        assert row is not None
        assert row["model"] == "tencent/Hunyuan-MT-7B"
        assert row["type"] == "输入"
        assert row["tokens"] == 92
        assert "unit_price" not in row
        assert row["bill_start"] == "2026-12-02"

    def test_output_tokens(self, siliconflow):
        row = parse(siliconflow, make_row(func="output-tokens", usage="0.110000"))
        assert row["type"] == "输出" and row["tokens"] == 110

    @pytest.mark.parametrize("func,expect", [
        ("input-tokens", "输入"),
        ("output-tokens", "输出"),
        ("cache-input-tokens", "缓存输入"),
        ("cached-input-tokens", "缓存输入"),
        ("reasoning-tokens", "输出"),
    ])
    def test_function_classification(self, siliconflow, func, expect):
        assert parse(siliconflow, make_row(func=func))["type"] == expect

    def test_model_with_slash_and_dot(self, siliconflow):
        """模型名原样交给 MODEL_MAP 之前, parse_row 不改动它"""
        assert parse(siliconflow, make_row(
            model="deepseek-ai/DeepSeek-V4-Flash"
        ))["model"] == "deepseek-ai/DeepSeek-V4-Flash"

    def test_k_tokens_usage_scaled(self, siliconflow):
        """0.002 元/K tokens: 用量按 K→token 换算, 单价不入库"""
        row = parse(siliconflow, make_row(usage="1.500000", price="0.002000"))
        assert row["tokens"] == 1500
        assert "unit_price" not in row

    def test_raw_tokens_unit(self, siliconflow):
        """用量单位直接是 tokens 时不再乘 1000"""
        row = parse(siliconflow, make_row(usage="1500", unit="tokens", price="0.000002"))
        assert row["tokens"] == 1500
        assert "unit_price" not in row

    def test_cost_and_empty_usage(self, siliconflow):
        row = parse(siliconflow, make_row(usage="0.000000", cost="0.000000"))
        assert row["tokens"] == 0

    def test_image_cnt_imported_as_call(self, siliconflow):
        """生图按张计费: 张数不乘 1000, unit=call, 实付取账单金额"""
        row = parse(siliconflow, make_row(
            model="Kwai-Kolors/Kolors", func="image-cnt", usage="2.000000",
            unit="图片", price="0.500000", cost="1.000000",
        ), {"bill_start": "2026-11-30 00:00:00", "cost": 1.0})
        assert row["model"] == "Kwai-Kolors/Kolors"
        assert row["type"] == "图片生成"
        assert row["unit"] == "call"
        assert row["tokens"] == 2
        assert "unit_price" not in row
        assert row["cost"] == pytest.approx(1.0)
        assert row["bill_start"] == "2026-11-30"

    def test_image_cnt_cost_fallback_to_price_times_count(self, siliconflow):
        """账单实付为 0 但单价非 0 时 (如资源包抵扣), 金额按 单价×张数 兜底"""
        row = parse(siliconflow, make_row(
            func="image-cnt", usage="3", unit="图片", price="0.200000", cost="0.000000"
        ), {"cost": 0.0})
        assert row["tokens"] == 3
        assert row["cost"] == pytest.approx(0.6)

    def test_non_token_function_skipped(self, siliconflow):
        """无法识别的功能项跳过, 不猜测口径"""
        assert parse(siliconflow, make_row(func="audio-cnt")) is None
        assert parse(siliconflow, make_row(func="")) is None

    @pytest.mark.parametrize("desc,expect", [
        ("dsh(pk-w***epnwar)", "dsh"),
        ("translate(sk-j***rlqxyc)", "translate"),
        ("translate（pk-m***fxjaow）", "translate"),
        ("dsh", "dsh"),
        ("", ""),
    ])
    def test_project_from_api_key_description(self, siliconflow, desc, expect):
        """项目取 API Key 描述括号前的 key 名称, 与 deepseek 的 api_key_name 口径一致"""
        row = parse(siliconflow, make_row(), {"project": desc})
        assert row["project"] == expect

    def test_cost_includes_voucher(self, siliconflow):
        """账单金额只是实付; 代金券抵扣的用量也是真实消耗, 要计入总价"""
        row = parse(siliconflow, make_row(voucher="0.103512"), {"cost": 0.0})
        assert row["cost"] == pytest.approx(0.103512)

    def test_cost_excludes_discount(self, siliconflow):
        """折扣优惠不计入总价: 没有代金券时实付即总价"""
        row = parse(siliconflow, make_row(cost="0.500000", discount="0.100000"),
                    {"cost": 0.5})
        assert row["cost"] == pytest.approx(0.5)

    def test_image_cnt_cost_includes_voucher(self, siliconflow):
        """生图按次计费同样加回代金券抵扣"""
        row = parse(siliconflow, make_row(
            model="Kwai-Kolors/Kolors", func="image-cnt", usage="2.000000",
            unit="图片", price="0.500000", cost="0.000000", voucher="0.300000",
        ), {"cost": 0.0})
        assert row["cost"] == pytest.approx(0.3)

    def test_bad_date_left_to_importer(self, siliconflow):
        row = parse(siliconflow, make_row(), {"bill_start": ""})
        assert row["bill_start"] == ""

    def test_deepseek_alias_1017_until_1217(self, siliconflow):
        row = parse(
            siliconflow,
            make_row(model="deepseek-ai/DeepSeek-V4.1-Flash"),
            {"bill_start": "2026-12-17 00:00:00"},
        )
        assert row["model"] == "DeepSeek-V4.1-Flash-1017"

    def test_deepseek_alias_1214_from_1218(self, siliconflow):
        """账单按自然日聚合, 12-18 起整日归 1214"""
        row = parse(
            siliconflow,
            make_row(model="deepseek-ai/DeepSeek-V4.1-Flash"),
            {"bill_start": "2026-12-18 00:00:00"},
        )
        assert row["model"] == "DeepSeek-V4.1-Flash-1214"


class TestPresetContract:
    def test_match_headers(self, siliconflow):
        for keyword in ("模型名称", "功能", "账单金额"):
            assert keyword in siliconflow.MATCH_HEADERS

    def test_defaults(self, siliconflow):
        assert siliconflow.DEFAULTS["platform"] == "SiliconFlow"

    def test_model_alias(self, siliconflow):
        """新版显式模型名映射成统一展示名, 与既有报表保持一致"""
        assert siliconflow.MODEL_MAP["tencent/Hunyuan-MT-7B"] == "Hy-MT-7B"
        assert siliconflow.MODEL_MAP["Kwai-Kolors/Kolors"] == "Kolors"
        assert siliconflow.MODEL_MAP["PaddlePaddle/PaddleOCR-VL-1.5"] == "PaddleOCR-VL-1.5"
        assert "deepseek-ai/DeepSeek-V4.1-Flash" not in siliconflow.MODEL_MAP

    def test_detect_on_raw_and_canonical_filename(self, siliconflow):
        presets = load_all_presets()
        assert get_preset_name(detect_preset(
            "siliconflow_2026-12-01_2026-12-31.csv", HEADERS, presets
        )) == "siliconflow"
        # 表名命中但文件名不含关键词 → 未展开的原始导出不匹配, 需先 prepare_input
        assert detect_preset(
            "bills_x_bet_y_20261201000000_20261231235959.csv", HEADERS, presets
        ) is None

    def test_column_mapping(self, siliconflow):
        assert apply_column_mapping(siliconflow.COLUMN_MAPPING, HEADERS) == {
            "bill_start": "时间周期",
            "project": "API Key 描述",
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
            "bills_d8t4no1719ns73btglh0_bet_CrtyLjAxPMKQ_"
            "20261201000000_20261231235959.csv",
            [
                make_row(when="2026-12-01 10:00:00"),
                make_row(when="2026-12-02 00:00:00"),
            ],
        )
        assert siliconflow.prepare_input(ctx) == (
            "/input/siliconflow_2026-12-01_2026-12-31.csv"
        )
        assert ctx.prepared[0] == ctx.path

    def test_filename_dates_used_directly(self, siliconflow):
        """规范名区段只取文件名的日期部分, 不受数据计费日影响 (不截断/不回退)"""
        ctx = _PrepContext(
            "bills_x_bet_y_20261201000000_20261228235959.csv",
            [make_row(when="2026-12-02 00:00:00")],
        )
        assert siliconflow.prepare_input(ctx) == (
            "/input/siliconflow_2026-12-01_2026-12-28.csv"
        )

    def test_data_bounds_when_no_filename_dates(self, siliconflow):
        ctx = _PrepContext(
            "export.csv",
            [make_row(when="2026-12-02 10:00:00"), make_row(when="2026-12-06 10:00:00")],
        )
        assert siliconflow.prepare_input(ctx) == (
            "/input/siliconflow_2026-12-02_2026-12-06.csv"
        )

    def test_canonical_name_not_handled(self, siliconflow):
        ctx = _PrepContext(
            "siliconflow_2026-12-01_2026-12-31.csv", [make_row()]
        )
        assert siliconflow.prepare_input(ctx) is None

    def test_wrong_headers_not_handled(self, siliconflow):
        ctx = _PrepContext("bills_export.csv", [{"其他": "x"}])
        assert siliconflow.prepare_input(ctx) is None


class TestEndToEnd:
    def test_import_sample_rows(self, tmp_path):
        """新版账单: 输入/输出按 token, 生图按次 (unit=call), 模型名归一化"""
        from importer import parse_records_from_file

        path = tmp_path / "siliconflow_2026-12-01_2026-12-31.csv"
        pd.DataFrame([
            make_row(func="input-tokens", usage="0.092000"),
            make_row(func="output-tokens", usage="0.110000"),
            make_row(model="Kwai-Kolors/Kolors", func="image-cnt",
                     usage="1.000000", unit="图片", price="0.500000", cost="0.500000"),
        ], columns=HEADERS).to_csv(path, index=False, encoding="utf-8-sig")

        records = parse_records_from_file(str(path))
        assert len(records) == 3
        tokens = {r["type"]: r for r in records if r["unit"] == "token"}
        assert {t: r["tokens"] for t, r in tokens.items()} == {"输入": 92, "输出": 110}
        assert all(r["platform"] == "SiliconFlow" for r in records)
        assert all(r["project"] == "dsh" for r in records)
        assert all(r["bill_start"] == "2026-12-02" for r in records)

        image = next(r for r in records if r["unit"] == "call")
        assert image["model"] == "Kolors"
        assert image["type"] == "图片生成"
        assert image["tokens"] == 1
        assert "unit_price" not in image
        assert image["cost"] == pytest.approx(0.5)

    def test_voucher_counts_into_cost_end_to_end(self, tmp_path):
        """账单金额 0 + 代金券抵扣 0.103512 → cost 0.103512"""
        from importer import parse_records_from_file

        path = tmp_path / "siliconflow_2026-12-01_2026-12-31.csv"
        pd.DataFrame([
            make_row(model="deepseek-ai/DeepSeek-V4.1-Flash", usage="51.756000",
                     price="0.002000", cost="0.000000", voucher="0.103512"),
        ], columns=HEADERS).to_csv(path, index=False, encoding="utf-8-sig")

        records = parse_records_from_file(str(path))
        assert len(records) == 1
        assert records[0]["cost"] == pytest.approx(0.103512)
        assert records[0]["tokens"] == 51756
        assert "unit_price" not in records[0]
        assert records[0]["model"] == "DeepSeek-V4.1-Flash-1017"

    def test_api_key_project_and_deepseek_alias(self, tmp_path):
        """项目按 API Key 描述拆分, deepseek 原始模型名映射到统一快照名"""
        from importer import parse_records_from_file

        path = tmp_path / "siliconflow_2026-12-01_2026-12-31.csv"
        pd.DataFrame([
            make_row(model="deepseek-ai/DeepSeek-V4.1-Flash", usage="0.100000",
                     api_key_desc="dsh(pk-w***epnwar)"),
            make_row(model="deepseek-ai/DeepSeek-V4.1-Flash", usage="0.200000",
                     api_key_desc="translate(sk-j***rlqxyc)"),
        ], columns=HEADERS).to_csv(path, index=False, encoding="utf-8-sig")

        records = parse_records_from_file(str(path))
        assert {(r["project"], r["model"], r["tokens"]) for r in records} == {
            ("dsh", "DeepSeek-V4.1-Flash-1017", 100),
            ("translate", "DeepSeek-V4.1-Flash-1017", 200),
        }

    def test_deepseek_alias_1214_end_to_end(self, tmp_path):
        """parse_row 按日期映射后, importer 的 MODEL_MAP 不再改写"""
        from importer import parse_records_from_file

        path = tmp_path / "siliconflow_2026-12-18_2026-12-31.csv"
        pd.DataFrame([
            make_row(model="deepseek-ai/DeepSeek-V4.1-Flash", usage="0.100000",
                     when="2026-12-18 00:00:00"),
        ], columns=HEADERS).to_csv(path, index=False, encoding="utf-8-sig")

        records = parse_records_from_file(str(path))
        assert len(records) == 1
        assert records[0]["model"] == "DeepSeek-V4.1-Flash-1214"

    def test_minute_level_rows_collapse_to_daily(self, tmp_path):
        """同一天不同时刻的用量按日合并, 不保留小时/分钟粒度"""
        from importer import parse_records_from_file

        path = tmp_path / "siliconflow_2026-12-01_2026-12-31.csv"
        pd.DataFrame([
            make_row(when="2026-12-02 09:12:00", usage="0.100000"),
            make_row(when="2026-12-02 23:08:00", usage="0.200000"),
        ], columns=HEADERS).to_csv(path, index=False, encoding="utf-8-sig")

        records = parse_records_from_file(str(path))
        assert len(records) == 1
        assert records[0]["bill_start"] == "2026-12-02"
        assert records[0]["type"] == "输入"
        assert records[0]["tokens"] == 300
