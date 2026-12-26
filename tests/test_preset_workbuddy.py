"""presets/workbuddy.py - 新格式 (时间 / 模型 / token / 积分消耗 / 等价账单, 可选单价列)"""

import pandas as pd
import pytest

from presets import (
    apply_column_mapping,
    detect_preset,
    get_preset_name,
    load_all_presets,
)

HEADERS = [
    "时间", "模型", "缓存输入", "输入", "输出", "缓存写入token数", "积分消耗", "等价账单",
]
# 旧长列名仍被预设的候选列名列表兼容 (缓存写入上游已不再输出, 保留兼容列)
LEGACY_HEADERS = [
    "时间", "模型", "缓存输入token数", "输入token数（不包括缓存输入）",
    "输出token数", "缓存写入token数", "积分消耗", "等价账单",
]
PRICE_HEADERS = HEADERS + ["缓存输入单价", "输入单价", "输出单价", "缓存写入单价"]

TOTAL_ROW = {
    "时间": "合计",
    "模型": "",
    "缓存输入": "53663360",
    "输入": "1902890",
    "输出": "450693",
    "缓存写入token数": "0",
    "积分消耗": "149.5",
    "等价账单": "10.0",
}


def make_row(time="2026-12-20T10:00", model="deepseek-v4.1-flash",
             cache_input="53663360", inp="1902890", out="450693",
             cache_write="0", credits="149.5", equiv="10.0",
             p_cache=None, p_in=None, p_out=None, p_cw=None):
    row = {
        "时间": time,
        "模型": model,
        "缓存输入": cache_input,
        "输入": inp,
        "输出": out,
        "缓存写入token数": cache_write,
        "积分消耗": credits,
        "等价账单": equiv,
    }
    if p_cache is not None:
        row.update({
            "缓存输入单价": p_cache, "输入单价": p_in,
            "输出单价": p_out, "缓存写入单价": p_cw,
        })
    return row


@pytest.fixture
def workbuddy():
    """走引擎的真实加载路径取平台预设模块"""
    return next(m for m in load_all_presets() if get_preset_name(m) == "workbuddy")


def parse(workbuddy, raw, mapped=None):
    base = {
        "bill_start": raw.get("时间", ""),
        "platform": "Workbuddy",
        "project": "dsh",
        "model": raw.get("模型", ""),
    }
    base.update(mapped or {})
    return workbuddy.parse_row(raw, base)


class TestParseRow:
    def test_unit_prices_split_cost(self, workbuddy):
        """有单价列: cost = tokens × 单价 / 1e6 (元/百万 tokens)"""
        raw = make_row(p_cache="0.2", p_in="2", p_out="8", p_cw="2",
                       cache_write="1000",
                       equiv=str(53663360 * 0.2 / 1e6 + 1902890 * 2 / 1e6
                                 + 450693 * 8 / 1e6 + 1000 * 2 / 1e6))
        rows = parse(workbuddy, raw)
        by_type = {r["type"]: r for r in rows}
        assert set(by_type) == {"缓存输入", "输入", "输出", "缓存写入"}
        assert by_type["缓存输入"]["cost"] == pytest.approx(53663360 * 0.2 / 1e6)
        assert by_type["输入"]["cost"] == pytest.approx(1902890 * 2 / 1e6)
        assert by_type["输出"]["cost"] == pytest.approx(450693 * 8 / 1e6)
        assert by_type["缓存写入"]["cost"] == pytest.approx(1000 * 2 / 1e6)
        assert sum(r["cost"] for r in rows) == pytest.approx(float(raw["等价账单"]))

    def test_without_unit_prices_fallback_ratio(self, workbuddy, capsys):
        """无单价列: 按参考比例 0.02:1:4:1 分摊等价账单并告警"""
        rows = parse(workbuddy, make_row(equiv="10.0"))
        by_type = {r["type"]: r for r in rows}
        ref = 53663360 * 0.02 + 1902890 * 1 + 450693 * 4
        assert {t: r["tokens"] for t, r in by_type.items()} == {
            "缓存输入": 53663360, "输入": 1902890, "输出": 450693,
        }
        assert by_type["输入"]["cost"] == pytest.approx(10.0 * 1902890 / ref)
        assert by_type["输出"]["cost"] == pytest.approx(10.0 * 450693 * 4 / ref)
        assert sum(r["cost"] for r in rows) == pytest.approx(10.0)
        assert "缺少单价列" in capsys.readouterr().out

    def test_three_price_columns_without_cache_write(self, workbuddy):
        """上游只输出缓存输入 / 输入 / 输出三个单价列时也按单价拆分费用"""
        raw = {
            "时间": "2026-12-21T11:00",
            "模型": "glm-5.3-flash",
            "缓存输入": "591488",
            "输入": "120208",
            "输出": "4856",
            "缓存输入单价": "0.23",
            "输入单价": "0.8",
            "输出单价": "2.8",
            "积分消耗": "4.51",
            "等价账单": "0.2458",
        }
        rows = parse(workbuddy, raw)
        by_type = {r["type"]: r for r in rows}
        assert set(by_type) == {"缓存输入", "输入", "输出"}
        assert by_type["缓存输入"]["cost"] == pytest.approx(591488 * 0.23 / 1e6)
        assert by_type["输入"]["cost"] == pytest.approx(120208 * 0.8 / 1e6)
        assert by_type["输出"]["cost"] == pytest.approx(4856 * 2.8 / 1e6)

    def test_blank_price_falls_back(self, workbuddy, capsys):
        """单价单元格为空时视为缺少单价, 走等价账单兜底"""
        raw = {
            "时间": "2026-12-21T11:00",
            "模型": "glm-5.3-flash",
            "缓存输入": "1000",
            "输入": "0",
            "输出": "0",
            "缓存输入单价": "",
            "输入单价": "0.8",
            "输出单价": "2.8",
            "积分消耗": "0",
            "等价账单": "1.0",
        }
        rows = parse(workbuddy, raw)
        assert sum(r["cost"] for r in rows) == pytest.approx(1.0)
        assert "缺少单价列" in capsys.readouterr().out

    def test_equiv_mismatch_warns(self, workbuddy, capsys):
        """Σ(tokens×单价) 与等价账单相差 ≥ 0.01 时告警"""
        raw = make_row(p_cache="0.2", p_in="2", p_out="8", p_cw="2", equiv="99")
        parse(workbuddy, raw)
        assert "等价账单" in capsys.readouterr().out

    def test_credits_not_in_records(self, workbuddy):
        """积分消耗不变成 api_records 行, 记录里没有积分字段"""
        rows = parse(workbuddy, make_row(credits="372.72"))
        assert rows
        assert all(r["type"] in ("缓存输入", "输入", "输出", "缓存写入") for r in rows)
        assert all("credits" not in r for r in rows)

    def test_total_row_skipped(self, workbuddy):
        """合计行时间解析失败, 跳过"""
        assert parse(workbuddy, TOTAL_ROW) is None

    def test_empty_model_skipped(self, workbuddy):
        assert parse(workbuddy, make_row(model="")) is None

    def test_zero_tokens_skipped(self, workbuddy):
        """token 全 0 的网页独有行: token 记录跳过 (积分由积分库单独写入)"""
        assert parse(workbuddy, make_row(
            cache_input="0", inp="0", out="0", cache_write="0", equiv="0",
        )) is None

    def test_time_truncated_in_parse(self, workbuddy):
        """parse_row 返回日期 (YYYY-MM-DD), 小时由上游计价"""
        rows = parse(workbuddy, make_row(time="2026-12-20T10:00"))
        assert all(r["bill_start"] == "2026-12-20" for r in rows)

    def test_legacy_long_headers_still_parse(self, workbuddy):
        """旧长列名仍走候选列名列表, token 不会读成 0"""
        raw = make_row()
        raw = {
            "时间": raw["时间"],
            "模型": raw["模型"],
            "缓存输入token数": raw["缓存输入"],
            "输入token数（不包括缓存输入）": raw["输入"],
            "输出token数": raw["输出"],
            "缓存写入token数": raw["缓存写入token数"],
            "积分消耗": raw["积分消耗"],
            "等价账单": raw["等价账单"],
        }
        by_type = {r["type"]: r for r in parse(workbuddy, raw)}
        assert {t: r["tokens"] for t, r in by_type.items()} == {
            "缓存输入": 53663360, "输入": 1902890, "输出": 450693,
        }


class TestPresetContract:
    def test_match_headers(self, workbuddy):
        for keyword in ("缓存输入", "输入", "输出", "积分消耗", "等价账单"):
            assert keyword in workbuddy.MATCH_HEADERS

    def test_defaults(self, workbuddy):
        assert workbuddy.DEFAULTS["platform"] == "Workbuddy"
        assert workbuddy.DEFAULTS["project"] == "dsh"

    def test_model_map(self, workbuddy):
        assert workbuddy.MODEL_MAP == {
            "deepseek-v4.1-flash": "DeepSeek-V4.1-Flash-1214",
            "hy4flash-free": "HY-4-Flash",
            "hy4flash": "HY-4-Flash",
            "hy4-flash-free": "HY-4-Flash",
            "hy4.1-flash": "Hy-4.1-Flash",
            "glm-5.3-flash": "GLM-5.3-Flash",
            "kimi-k3.2-flash": "Kimi-K3.2-Flash",
        }

    def test_no_credit_price_table(self, workbuddy):
        """不再内置 1 积分 = 0.03 元的换算"""
        assert not hasattr(workbuddy, "CREDITS_TO_CNY")

    def test_detect_new_and_old_headers(self):
        presets = load_all_presets()
        assert get_preset_name(detect_preset(
            "workbuddy_2026-12-20_2026-12-20.csv", HEADERS, presets
        )) == "workbuddy"
        # 原始导出名也含 workbuddy 关键词, 未展开时同样能识别表头
        assert get_preset_name(detect_preset(
            "workbuddy_bill_2026-12_20261220_223149.csv", HEADERS, presets
        )) == "workbuddy"
        # 旧格式 (只有「积分」没有「积分消耗」/「等价账单」) 不再匹配
        old = ["日期", "模型名称", "缓存输入", "输入", "输出",
               "调用次数", "缓存写入token数", "积分", "总token数"]
        assert detect_preset("workbuddy_old.csv", old, presets) is None

    def test_detect_legacy_long_headers(self):
        """旧长列名 + 积分消耗/等价账单 仍识别为 workbuddy, 向后兼容"""
        presets = load_all_presets()
        assert get_preset_name(detect_preset(
            "workbuddy_2026-12-20_2026-12-20.csv", LEGACY_HEADERS, presets
        )) == "workbuddy"

    def test_column_mapping(self, workbuddy):
        assert apply_column_mapping(workbuddy.COLUMN_MAPPING, HEADERS) == {
            "bill_start": "时间",
            "model": "模型",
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
        """workbuddy_bill_2026-12_... 按数据里的最早 / 最晚日期改名"""
        ctx = _PrepContext(
            "workbuddy_bill_2026-12_20261220_223149.csv",
            [
                make_row(time="2026-12-20T23:00"),
                make_row(time="2026-12-18T00:00"),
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
    def write(self, tmp_path, rows, headers=HEADERS):
        path = tmp_path / "workbuddy_2026-12-20_2026-12-20.csv"
        pd.DataFrame(rows, columns=headers).to_csv(
            path, index=False, encoding="utf-8-sig"
        )
        return str(path)

    def test_import_sample_with_total_row(self, tmp_path):
        """时间截断到日 + 合计行跳过 + 模型名归一 + 等价账单按单价拆分"""
        from importer import parse_credit_records_from_file, parse_records_from_file

        raw = make_row(time="2026-12-20T10:00", p_cache="0.2", p_in="2",
                       p_out="8", p_cw="2",
                       equiv=str(53663360 * 0.2 / 1e6 + 1902890 * 2 / 1e6
                                 + 450693 * 8 / 1e6))
        path = self.write(tmp_path, [raw, TOTAL_ROW], PRICE_HEADERS)

        records = parse_records_from_file(path)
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
        assert sum(r["cost"] for r in records) == pytest.approx(float(raw["等价账单"]))

        credits = parse_credit_records_from_file(path)
        assert len(credits) == 1
        c = credits[0]
        assert c["time"] == "2026-12-20T10:00"
        assert c["model"] == "DeepSeek-V4.1-Flash-1214"
        assert c["credits"] == pytest.approx(149.5)
        assert c["platform"] == "Workbuddy" and c["project"] == "dsh"

    def test_hours_merged_in_records_but_kept_in_credits(self, tmp_path):
        """同一天多个小时: token 记录按日合并, 积分保留小时粒度"""
        from importer import parse_credit_records_from_file, parse_records_from_file

        rows = [
            make_row(time="2026-12-20T10:00", cache_input="1000", inp="0", out="0",
                     cache_write="0", credits="1.5", equiv="0.001",
                     p_cache="1", p_in="2", p_out="8", p_cw="2"),
            make_row(time="2026-12-20T11:00", cache_input="2000", inp="0", out="0",
                     cache_write="0", credits="2.5", equiv="0.002",
                     p_cache="1", p_in="2", p_out="8", p_cw="2"),
        ]
        path = self.write(tmp_path, rows, PRICE_HEADERS)
        records = parse_records_from_file(path)
        assert len(records) == 1
        assert records[0]["tokens"] == 3000
        assert records[0]["cost"] == pytest.approx(0.003)
        credits = parse_credit_records_from_file(path)
        assert [c["time"] for c in credits] == ["2026-12-20T10:00", "2026-12-20T11:00"]
        assert sum(c["credits"] for c in credits) == pytest.approx(4.0)

    def test_web_only_row_credit_kept(self, tmp_path):
        """token 全 0 的网页独有行: 不产生 token 记录, 积分照常进入积分记录"""
        from importer import parse_credit_records_from_file, parse_records_from_file

        row = make_row(model="hy4flash-ranked", cache_input="0", inp="0", out="0",
                       cache_write="0", credits="3.0", equiv="0")
        path = self.write(tmp_path, [row])
        assert parse_records_from_file(path) == []
        credits = parse_credit_records_from_file(path)
        assert len(credits) == 1
        assert credits[0]["credits"] == pytest.approx(3.0)
        assert credits[0]["model"] == "hy4flash-ranked"

    def test_hy4_model_mapping(self, tmp_path):
        from importer import parse_records_from_file

        rows = [
            make_row(time="2026-12-20T01:00", model="hy4flash-free",
                     cache_input="100", inp="0", out="0", cache_write="0",
                     credits="0", equiv="0.0001", p_cache="1", p_in="2",
                     p_out="8", p_cw="2"),
            make_row(time="2026-12-20T02:00", model="hy4flash",
                     cache_input="200", inp="0", out="0", cache_write="0",
                     credits="2", equiv="0.0002", p_cache="1", p_in="2",
                     p_out="8", p_cw="2"),
        ]
        path = self.write(tmp_path, rows, PRICE_HEADERS)
        records = parse_records_from_file(path)
        assert len(records) == 1      # 同模型按日聚合
        assert records[0]["model"] == "HY-4-Flash"
        assert records[0]["tokens"] == 300
        assert records[0]["cost"] == pytest.approx(300 * 1 / 1e6)

    def test_kimi_model_mapping(self, tmp_path):
        """kimi-k3.2-flash 在主库与积分库统一映射为 Kimi-K3.2-Flash"""
        from importer import parse_credit_records_from_file, parse_records_from_file

        row = make_row(time="2026-12-20T01:00", model="kimi-k3.2-flash",
                       cache_input="1000", inp="2000", out="3000", cache_write="0",
                       credits="5", equiv="0.028", p_cache="0.04", p_in="2",
                       p_out="8", p_cw="2")
        path = self.write(tmp_path, [row], PRICE_HEADERS)
        records = parse_records_from_file(path)
        assert {r["model"] for r in records} == {"Kimi-K3.2-Flash"}
        assert sum(r["cost"] for r in records) == pytest.approx(0.02804)
        credits = parse_credit_records_from_file(path)
        assert [c["model"] for c in credits] == ["Kimi-K3.2-Flash"]

    def test_hy41_model_mapping(self, tmp_path):
        """hy4.1-flash 映射为 Hy-4.1-Flash, 主库与积分库同步生效, 费用按单价列拆分"""
        from importer import parse_credit_records_from_file, parse_records_from_file

        row = make_row(time="2026-12-20T01:00", model="hy4.1-flash",
                       cache_input="1000", inp="2000", out="3000", cache_write="0",
                       credits="5", equiv="0.00702", p_cache="0.02", p_in="0.5",
                       p_out="2", p_cw="0.5")
        path = self.write(tmp_path, [row], PRICE_HEADERS)
        records = parse_records_from_file(path)
        by_type = {r["type"]: r for r in records}
        assert {r["model"] for r in records} == {"Hy-4.1-Flash"}
        assert {t: r["cost"] for t, r in by_type.items()} == pytest.approx(
            {"缓存输入": 1000 * 0.02 / 1e6, "输入": 2000 * 0.5 / 1e6,
             "输出": 3000 * 2 / 1e6}
        )
        credits = parse_credit_records_from_file(path)
        assert [c["model"] for c in credits] == ["Hy-4.1-Flash"]

    def test_total_row_only_skipped_end_to_end(self, tmp_path):
        from importer import parse_records_from_file

        path = self.write(tmp_path, [TOTAL_ROW])
        assert parse_records_from_file(path) == []
