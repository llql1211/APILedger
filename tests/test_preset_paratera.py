"""presets/paratera.py - 配置描述列解析与新旧格式兼容"""

import pytest

from presets import get_preset_name, load_all_presets


@pytest.fixture
def paratera():
    """走引擎的真实加载路径取平台预设模块 (src/presets.py 是引擎, 同名不要混)"""
    return next(m for m in load_all_presets() if get_preset_name(m) == "paratera")


class TestParseRow:
    @pytest.mark.parametrize("desc_col", ["规格", "配置描述"])
    @pytest.mark.parametrize("desc,expect_type,expect_tokens", [
        # 旧版 (2026-07 及以前)
        ("输入:52,110tokens", "输入", 52110),
        ("输出:1,234tokens", "输出", 1234),
        ("缓存输入:997,376tokens", "缓存输入", 997376),
        # 新版 (2026-08 起)
        ("文本输入:61,444tokens", "输入", 61444),
        ("文本输出:9,876tokens", "输出", 9876),
    ])
    def test_known_formats(self, paratera, desc_col, desc, expect_type, expect_tokens):
        """新旧两种明细列名 ("规格" / "配置描述") 都能解析"""
        row = paratera.parse_row({desc_col: desc}, {"cost": 1.0})
        assert row is not None
        assert row["type"] == expect_type
        assert row["tokens"] == expect_tokens

    def test_new_header_preferred_when_both_present(self, paratera):
        """同一行两列都在时取 "规格" (新表头)"""
        row = paratera.parse_row(
            {"规格": "文本输入:2,000tokens", "配置描述": "输入:1,000tokens"},
            {"cost": 1.0},
        )
        assert row["type"] == "输入" and row["tokens"] == 2000

    def test_empty_new_header_falls_back(self, paratera):
        """新列存在但为空时回退到旧列"""
        row = paratera.parse_row({"规格": "", "配置描述": "输出:1,000tokens"}, {"cost": 1.0})
        assert row["type"] == "输出" and row["tokens"] == 1000

    @pytest.mark.parametrize("desc_col", ["规格", "配置描述"])
    def test_cached_output_maps_to_output(self, paratera, desc_col):
        """缓存输出收费 (¥9/百万), 必须归入输出而不是跳过"""
        row = paratera.parse_row({desc_col: "缓存输出:500tokens"}, {"cost": 1.0})
        assert row["type"] == "输出" and row["tokens"] == 500

    def test_cached_storage_skipped(self, paratera):
        """缓存存储免费, 不导入"""
        assert paratera.parse_row({"配置描述": "缓存存储:123tokens"}, {"cost": 0.0}) is None
        assert paratera.parse_row({"规格": "缓存存储:123tokens"}, {"cost": 0.0}) is None

    @pytest.mark.parametrize("status", ["未结算", "结算中"])
    def test_unsettled_status_skipped(self, paratera, status):
        """结算状态不是 已结算 的行不导入 (金额为 0, 避免污染统计)"""
        base = {"配置描述": "输入:1,000tokens", "费用(元)": "0.0", "结算状态": status}
        assert paratera.parse_row(base, {"cost": 0.0}) is None

    def test_settled_status_imported(self, paratera):
        """已结算正常导入 (新表头)"""
        settled = {"规格": "输入:1,000tokens", "费用(元)": "0.5", "结算状态": "已结算"}
        row = paratera.parse_row(settled, {"cost": 0.5})
        assert row is not None and row["tokens"] == 1000

    def test_missing_status_column_imported(self, paratera):
        """老账单没有 结算状态 列时按已结算处理"""
        row = paratera.parse_row({"配置描述": "输入:1,000tokens"}, {"cost": 0.5})
        assert row is not None and row["tokens"] == 1000

    def test_unparseable_desc_skipped(self, paratera):
        assert paratera.parse_row({"配置描述": "garbage"}, {"cost": 0.0}) is None
        assert paratera.parse_row({"配置描述": ""}, {"cost": 0.0}) is None
        # 视频类型按 "个" 计费, 非 tokens 单位, 自然跳过
        assert paratera.parse_row({"配置描述": "视频输入:3个"}, {"cost": 0.0}) is None

    def test_image_types_reserved(self, paratera):
        """图片类型与文本同价, 预留映射"""
        assert paratera.TYPE_MAP["图片输入"] == "输入"
        assert paratera.TYPE_MAP["图片输出"] == "输出"


class TestPresetContract:
    def test_type_map_covers_all_three_standards(self, paratera):
        values = set(paratera.TYPE_MAP.values())
        assert values == {"输入", "输出", "缓存输入"}

    def test_skip_types(self, paratera):
        assert "缓存存储" in paratera.SKIP_TYPES

    def test_defaults(self, paratera):
        assert paratera.DEFAULTS["platform"] == "Paratera"

    def test_match_headers(self, paratera):
        # 只用新旧账单共有的稳定列, 明细列名 (规格/配置描述) 不参与匹配
        assert "资源名称" in paratera.MATCH_HEADERS
        assert "费用(元)" in paratera.MATCH_HEADERS

    def test_desc_columns_cover_both_versions(self, paratera):
        assert paratera.DESC_COLUMNS == ("规格", "配置描述")

    def test_model_map_hy4_flash(self, paratera):
        assert paratera.MODEL_MAP["Hy4-Flash"] == "HY-4-Flash"

    def test_model_map_hy41_flash(self, paratera):
        assert paratera.MODEL_MAP["Hy4.1-Flash"] == "Hy-4.1-Flash"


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
    def test_raw_export_renamed(self, paratera):
        ctx = _PrepContext(
            "明细账单_2026-11-01_2026-11-07_1794021714455_按扣费周期.csv",
            [
                {"资源名称": "p", "费用(元)": "0.1", "账单开始时间": "2026-11-01 14:00:00"},
                {"资源名称": "p", "费用(元)": "0.2", "账单开始时间": "2026-11-06 23:00:00"},
            ],
        )
        result = paratera.prepare_input(ctx)
        assert result == "/input/paratera_2026-11-01_2026-11-06.csv"
        assert ctx.prepared[0] == ctx.path

    def test_normal_canonical_name_not_handled(self, paratera):
        ctx = _PrepContext(
            "paratera_2026-11-01_2026-11-06.csv",
            [{"资源名称": "p", "费用(元)": "0.1", "账单开始时间": "2026-11-01"}],
        )
        assert paratera.prepare_input(ctx) is None

    def test_wrong_headers_not_handled(self, paratera):
        ctx = _PrepContext(
            "明细账单_2026-11-01_2026-11-07_1_按扣费周期.csv",
            [{"其他": "x"}],
        )
        assert paratera.prepare_input(ctx) is None

    def test_renamed_export_matched_by_headers(self, paratera):
        """平台改了导出名 (无中文关键词) 时, 仍按表头识别"""
        ctx = _PrepContext(
            "export.csv",
            [
                {"资源名称": "p", "费用(元)": "0.1", "账单开始时间": "2026-11-01"},
                {"资源名称": "p", "费用(元)": "0.2", "账单开始时间": "2026-11-06"},
            ],
        )
        assert paratera.prepare_input(ctx) == (
            "/input/paratera_2026-11-01_2026-11-06.csv"
        )
