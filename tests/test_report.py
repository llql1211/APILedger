"""src/report.py - HTML 报告生成"""

import json
import os
from datetime import datetime

import pytest

from db import Database
from report import (
    CHART_COLORS, CHART_COLORS_DARK, REPORT_JS_PATH, TEMPLATE_PATH,
    WORKBUDDY_REPORT_JS_PATH, WORKBUDDY_TEMPLATE_PATH,
    build_html, build_workbuddy_html, export_report, export_workbuddy_report,
)


@pytest.fixture(autouse=True)
def isolated_project_map(tmp_path, monkeypatch):
    """默认隔离真实 data/project_map.json, 避免本机自定义映射影响断言"""
    import report as report_module
    monkeypatch.setattr(
        report_module, "PROJECT_MAP_PATH",
        str(tmp_path / "missing_project_map.json"),
    )


@pytest.fixture
def seeded_db(tmp_path):
    db = Database(str(tmp_path / "report.db"))
    db.connect()
    db.upsert_batch([
        {"bill_start": "2026-08-01", "platform": "Paratera", "project": "vscode",
         "model": "GLM-5", "type": "输入", "tokens": 1000,
         "cost": 58.73289999999, "source_file": "a.csv"},
        {"bill_start": "2026-08-02", "platform": "DeepSeek", "project": "prod",
         "model": "DeepSeek-V3", "type": "输出", "tokens": 2000,
         "cost": 1.41060000001, "source_file": "b.csv"},
    ])
    yield db
    db.close()


@pytest.fixture
def call_db(tmp_path):
    """含按次计费 (网页搜索) 的库: tokens 列是次数, 不能混入总 Tokens"""
    db = Database(str(tmp_path / "report_call.db"))
    db.connect()
    db.upsert_batch([
        {"bill_start": "2026-11-02", "platform": "DeepSeek", "project": "dsh",
         "model": "DeepSeek-V4.1-Flash", "type": "输入", "tokens": 1000,
         "cost": 10.0, "source_file": "a.csv"},
        {"bill_start": "2026-11-02", "platform": "DeepSeek", "project": "dsh",
         "model": "server-tool-search", "type": "网页搜索", "tokens": 2,
         "cost": 0.01, "unit": "call", "source_file": "a.csv"},
    ])
    yield db
    db.close()


class TestBuildHtml:
    def test_placeholders_replaced(self, seeded_db):
        html = build_html(seeded_db)
        assert "__DATA_JSON__" not in html
        assert "__CHART_COLORS__" not in html
        assert "__ECHARTS_TAG__" not in html

    def test_template_file_exists(self):
        assert os.path.exists(TEMPLATE_PATH)

    def test_report_js_injected(self, seeded_db):
        """报告脚本外置到 src/report.js, 由 __REPORT_JS__ 注入, 产物仍是单文件"""
        html = build_html(seeded_db)
        assert "__REPORT_JS__" not in html
        assert html.count("function renderTrend") == 1   # 只注入一次
        assert html.count("window.__reportTest") == 1
        assert "window.__reportTest" in html

        with open(REPORT_JS_PATH, encoding="utf-8") as f:
            assert "function renderTrend" in f.read()

    def test_template_keeps_only_placeholders(self):
        """模板不再内嵌图表/筛选逻辑, 只留 HTML/CSS 与数据占位"""
        with open(TEMPLATE_PATH, encoding="utf-8") as f:
            template = f.read()
        assert template.count("__REPORT_JS__") == 1      # 出现两次会把脚本注入两遍
        assert template.count("__REPORT_COMMON_JS__") == 1
        assert "__DATA_JSON__" in template
        assert "function renderTrend" not in template
        assert "function applyFilters" not in template

    def test_summary_cost_rounded(self, seeded_db):
        data = json.loads(_extract_data(build_html(seeded_db)))
        # 总费用四舍五入到 2 位
        assert data["summary"]["total_cost"] == pytest.approx(60.14)

    def test_records_embedded(self, seeded_db):
        """全量明细内嵌, 字段完整"""
        data = json.loads(_extract_data(build_html(seeded_db)))
        records = data["records"]
        assert len(records) == 2
        by_model = {r["model"]: r for r in records}
        assert by_model["GLM-5"]["project"] == "vscode"
        assert by_model["GLM-5"]["tokens"] == 1000
        assert by_model["GLM-5"]["source_file"] == "a.csv"
        assert by_model["GLM-5"]["unit"] == "token"
        assert by_model["DeepSeek-V3"]["cost"] == pytest.approx(1.41060000001)

    def test_call_rows_excluded_from_token_summary(self, call_db):
        data = json.loads(_extract_data(build_html(call_db)))
        assert data["summary"]["record_count"] == 2
        assert data["summary"]["total_tokens"] == 1000      # 不含搜索的 2 次
        assert data["summary"]["total_cost"] == pytest.approx(10.01)  # 含搜索费用
        assert data["summary"]["model_count"] == 1          # server-tool-search 不计数

        by_type = {r["type"]: r for r in data["records"]}
        call = by_type["网页搜索"]
        assert call["unit"] == "call"
        assert call["tokens"] == 2
        assert "unit_price" not in call

    def test_cost_formatting_capped_at_4_decimals(self, seeded_db):
        """金额展示使用 fmtCost (4 位小数) / fmtCost2 (2 位小数), 不出现原始 {c} 占位"""
        html = build_html(seeded_db)
        assert "maximumFractionDigits: 4" in html
        # ECharts 的 {c} 原始值输出已全部替换为 fmtCost
        assert "'{b}: ¥{c} ({d}%)'" not in html
        assert html.count("fmtCost(p.value)") >= 1

    def test_detail_table_note_and_price_precision(self, seeded_db):
        """明细表不再解释单价折算口径; 单价改用自适应精度 fmtPrice"""
        html = build_html(seeded_db)
        assert "单价 = 金额 / 用量实时折算" not in html
        assert "function fmtPrice" in html
        assert "return fmtPrice(v);" in html

    def test_filter_fields_present(self, seeded_db):
        """筛选栏包含平台 / 项目 / 模型 / 类型下拉"""
        html = build_html(seeded_db)
        for fid in ("f-platform", "f-project", "f-model", "f-type", "f-start", "f-end"):
            assert f'id="{fid}"' in html

    def test_chart_containers_present(self, seeded_db):
        """全部图表容器齐全 (趋势/模型双条/构成堆叠/每日用量/每日均价)"""
        html = build_html(seeded_db)
        for cid in ("chart-trend", "chart-model", "chart-stack", "chart-usage", "chart-price"):
            assert f'id="{cid}"' in html
        # 类型分布饼图、模型分布饼图、平台占比饼图已删除
        assert 'chart-typepie' not in html
        assert 'chart-modelpie' not in html
        assert 'id="chart-platform"' not in html

    def test_project_chart_wired(self, seeded_db):
        """项目 Token / 费用排序图: 容器与渲染流程齐全, 位于模型构成对比下方, 无排序切换按钮"""
        html = build_html(seeded_db)
        assert 'id="chart-project"' in html
        assert 'id="tabs-project"' not in html
        assert "function renderProjectBar" in html
        assert html.count("renderProjectBar") >= 2      # 定义 + renderCharts
        assert html.index('id="chart-stack"') < html.index('id="chart-project"')
        assert html.index('id="chart-project"') < html.index('id="chart-usage"')
        assert "function projectGroups" in html
        assert "projectGroups, callToolGroups" in html

    def test_call_chart_wired(self, seeded_db):
        """按次调用工具 费用 / 次数排序图: 与项目图左右并排, 接入渲染流程, 无排序切换按钮"""
        html = build_html(seeded_db)
        assert 'id="chart-call"' in html
        assert 'id="tabs-call"' not in html
        assert "function renderCallBar" in html
        assert html.count("renderCallBar") >= 2      # 定义 + renderCharts
        assert html.index('id="chart-project"') < html.index('id="chart-call"')
        assert html.index('id="chart-call"') < html.index('id="chart-usage"')
        assert "function callToolGroups" in html

    def test_platform_bar_chart_wired(self, seeded_db):
        """各平台 Token / 费用对比图: 位于每日模型用量之前, 接入渲染流程"""
        html = build_html(seeded_db)
        assert 'id="chart-platform-bar"' in html
        assert "function renderPlatformBar" in html
        assert html.count("renderPlatformBar") >= 2      # 定义 + renderCharts
        assert html.index('id="chart-platform-bar"') < html.index('id="chart-usage"')
        assert html.index('id="chart-call"') < html.index('id="chart-platform-bar"')
        assert "function platformGroups" in html
        assert "projectGroups, callToolGroups, platformGroups" in html

    def test_avg_price_chart_wired_and_formats(self, seeded_db):
        """每日均价曲线: 接入渲染流程 (含 resize 重算), 图例平铺非翻页, 纵轴刻度去多余小数"""
        html = build_html(seeded_db)
        assert html.count("renderAvgPrice") >= 3      # 定义 + renderCharts + resize
        assert "legend: { bottom: 0, type: 'plain'" in html
        assert "minimumFractionDigits: 3, maximumFractionDigits: 3" in html   # 均价 3 位小数
        assert "Number(v).toFixed(3)" not in html     # 刻度不再强制小数点

    def test_daily_usage_chart_wired(self, seeded_db):
        """每日模型用量: 堆叠柱接入渲染流程, Token/费用切换默认 Token, 位于均价图之前"""
        html = build_html(seeded_db)
        assert html.count("renderUsageTrend") >= 4    # 定义 + renderCharts + 切 tab + resize
        assert 'id="tabs-usage"' in html
        assert '<button data-m="tokens" class="active">Token</button>' in html
        assert '<button data-m="cost">费用</button>' in html
        assert html.index('id="chart-usage"') < html.index('id="chart-price"')

    def test_daily_usage_groups_not_limited_to_top15(self):
        """每日模型 / 平台用量趋势展示全部分组, 不再截断为前 15 个"""
        with open(REPORT_JS_PATH, encoding="utf-8") as f:
            js = f.read()
        start = js.index("function dailyUsageGroupsBy")
        end = js.index("// 每日 × 平台·模型用量", start)
        assert ".slice(0, 15)" not in js[start:end]

    def test_daily_platform_usage_chart_wired(self, seeded_db):
        """每日平台用量: 位于每日模型用量下方, 同样支持 Token/费用切换"""
        html = build_html(seeded_db)
        assert html.count("renderPlatformUsageTrend") >= 4  # 定义 + renderCharts + 切 tab + resize
        assert 'id="chart-platform-usage"' in html
        assert 'id="tabs-platform-usage"' in html
        assert '<h3>每日平台用量变化趋势</h3>' in html
        assert html.index('id="chart-usage"') < html.index('id="chart-platform-usage"')
        assert html.index('id="chart-platform-usage"') < html.index('id="chart-price"')
        assert "function dailyPlatformUsageGroups" in html
        assert "dailyPlatformUsageGroups," in html

    def test_trend_has_no_average_line(self):
        """使用趋势图不再绘制费用均值线"""
        with open(REPORT_JS_PATH, encoding="utf-8") as f:
            js = f.read()
        assert "markLine" not in js
        assert "avgLine" not in js

    def test_stack_tooltip_shows_per_type_average(self, seeded_db):
        """构成对比 tooltip: 各类型行显示自身加权均价 (2 位小数), 不展示调价过程;
        底部整行均价移除, 条形右侧模型整体均价保留"""
        html = build_html(seeded_db)
        assert "function fmtRateSeq" not in html
        assert "· 单价 " not in html
        assert "const typeRateText = (g, type)" in html
        assert "minimumFractionDigits: 2, maximumFractionDigits: 2 }) + '/M'" in html
        assert "均价：" not in html               # 类型行价格不带「均价：」前缀
        assert "'均价: '" not in html            # 底部整行均价已移除
        assert "avgRateText(g)" in html          # 条形右侧仍标注模型整体均价

    def test_theme_switching_wired(self, seeded_db):
        """浅色/暗色双主题: 声明支持两套配色, 图表按主题注册并重建, 选择可记忆
        (图表文字画在 canvas 里, 浏览器强制暗色反色不到 → 必须自带暗色主题)"""
        html = build_html(seeded_db)
        assert '<meta name="color-scheme" content="light dark">' in html
        assert '<body data-theme' not in html               # 主题写在 <html> 上, CSS 变量才好覆盖
        assert html.count('data-theme="dark"') >= 1         # 暗色变量块
        assert "document.documentElement.dataset.theme" in html
        assert "'apiLedgerLight'" in html and "'apiLedgerDark'" in html
        assert "echarts.init(el, 'apiLedger' + (themeName === 'dark' ? 'Dark' : 'Light'))" in html
        assert "localStorage.setItem(THEME_KEY, themeName)" in html
        assert 'id="btn-theme"' in html

    def test_dark_palette_injected(self, seeded_db):
        """暗色系列配色: 与浅色同色序、等长、无重复, 且不含浅色里的深色"""
        html = build_html(seeded_db)
        assert "__CHART_COLORS_DARK__" not in html
        assert json.dumps(CHART_COLORS_DARK, ensure_ascii=False) in html
        assert len(CHART_COLORS_DARK) == len(CHART_COLORS)
        assert len(set(CHART_COLORS_DARK)) == len(CHART_COLORS_DARK)
        assert not (set(CHART_COLORS_DARK) & set(CHART_COLORS))

    def test_theme_colors_single_source(self, seeded_db):
        """主题色单一来源: 模板 CSS 变量与注入的图表 PALETTE 都由 report.py 的 THEMES 生成"""
        from report import THEMES, _chart_palettes
        html = build_html(seeded_db)
        assert "__THEME_CSS_LIGHT__" not in html
        assert "__THEME_CSS_DARK__" not in html
        assert "__PALETTE__" not in html
        for theme in THEMES.values():
            assert f"--card: {theme['card']};" in html
            assert f"--muted: {theme['muted']};" in html
        palettes = _chart_palettes()
        for name, theme in THEMES.items():
            assert palettes[name]["canvas"] == theme["card"]
            assert palettes[name]["note"] == theme["muted"]
            assert palettes[name]["border"] == theme["border"]
        assert json.dumps(palettes, ensure_ascii=False) in html


class TestProjectMap:
    """自定义项目映射: data/project_map.json (原始项目名 -> 报告展示名)"""

    def test_project_map_applied_to_records(self, seeded_db, tmp_path, monkeypatch):
        import report as report_module

        map_path = tmp_path / "project_map.json"
        map_path.write_text(
            json.dumps({"vscode": "dev", "prod": "dev"}, ensure_ascii=False),
            encoding="utf-8",
        )
        monkeypatch.setattr(report_module, "PROJECT_MAP_PATH", str(map_path))

        data = json.loads(_extract_data(build_html(seeded_db)))
        assert {r["project"] for r in data["records"]} == {"dev"}
        # 原始项目名不丢失在明细中: 两个项目合并为同一条映射后的展示名
        assert len(data["records"]) == 2

    def test_project_map_merges_rows_with_same_key(self, seeded_db, tmp_path, monkeypatch):
        """多个原始项目映射到同一展示名后, 同 key 行应合并为一条明细"""
        import report as report_module

        seeded_db.upsert_batch([
            {"bill_start": "2026-08-01", "platform": "Paratera", "project": "other",
             "model": "GLM-5", "type": "输入", "tokens": 500,
             "cost": 2.0, "source_file": "c.csv"},
        ])
        map_path = tmp_path / "project_map.json"
        map_path.write_text(
            json.dumps({"vscode": "dev", "other": "dev", "prod": "dev"},
                       ensure_ascii=False),
            encoding="utf-8",
        )
        monkeypatch.setattr(report_module, "PROJECT_MAP_PATH", str(map_path))

        data = json.loads(_extract_data(build_html(seeded_db)))
        paratera = [r for r in data["records"] if r["platform"] == "Paratera"]
        assert len(paratera) == 1
        row = paratera[0]
        assert row["project"] == "dev"
        assert row["tokens"] == 1500
        assert row["cost"] == pytest.approx(58.73289999999 + 2.0)
        assert set(row["source_file"].split(",")) == {"a.csv", "c.csv"}
        # 记录数按合并后的报告明细统计, 费用 / Tokens 汇总不变
        assert data["summary"]["record_count"] == 2
        assert data["summary"]["total_tokens"] == 3500
        assert data["summary"]["total_cost"] == pytest.approx(60.14 + 2.0)

    def test_project_map_missing_file_is_noop(self, seeded_db):
        data = json.loads(_extract_data(build_html(seeded_db)))
        assert {r["project"] for r in data["records"]} == {"vscode", "prod"}

    def test_project_map_invalid_file_is_noop(self, seeded_db, tmp_path, monkeypatch):
        import report as report_module

        map_path = tmp_path / "project_map.json"
        map_path.write_text("not json", encoding="utf-8")
        monkeypatch.setattr(report_module, "PROJECT_MAP_PATH", str(map_path))
        data = json.loads(_extract_data(build_html(seeded_db)))
        assert {r["project"] for r in data["records"]} == {"vscode", "prod"}

    def test_project_map_ignores_invalid_entries(self, tmp_path):
        from report import _load_project_map

        map_path = tmp_path / "project_map.json"
        map_path.write_text(
            json.dumps({
                " a ": " b ", "bad": 1, "": "x", "empty": " ",
                "gone": None,
                "_comment": "说明", "_example": {"raw": "展示"},
            }, ensure_ascii=False),
            encoding="utf-8",
        )
        assert _load_project_map(str(map_path)) == {"a": "b", "gone": None}

    def test_project_map_null_hides_records(self, seeded_db, tmp_path, monkeypatch):
        """值为 null 时隐藏该项目: 明细与汇总都不包含它"""
        import report as report_module

        map_path = tmp_path / "project_map.json"
        map_path.write_text(
            json.dumps({"vscode": None}, ensure_ascii=False),
            encoding="utf-8",
        )
        monkeypatch.setattr(report_module, "PROJECT_MAP_PATH", str(map_path))
        data = json.loads(_extract_data(build_html(seeded_db)))
        assert len(data["records"]) == 1
        assert data["records"][0]["project"] == "prod"
        assert data["summary"]["record_count"] == 1
        assert data["summary"]["total_tokens"] == 2000
        assert data["summary"]["total_cost"] == pytest.approx(1.41)

    def test_project_map_null_hides_workbuddy_credits(self, tmp_path, monkeypatch):
        """隐藏项目时 WorkBuddy 专题报告里的记录与积分一并排除"""
        import report as report_module
        from credit_db import CreditDatabase

        db = Database(str(tmp_path / "hide.db"))
        db.connect()
        db.upsert_batch([
            {"bill_start": "2026-12-20", "platform": "Workbuddy", "project": "keep",
             "model": "M", "type": "输入", "tokens": 100, "cost": 1.0,
             "source_file": "a.csv"},
            {"bill_start": "2026-12-20", "platform": "Workbuddy", "project": "hide",
             "model": "M", "type": "输入", "tokens": 200, "cost": 2.0,
             "source_file": "a.csv"},
        ])
        cdb = CreditDatabase(str(tmp_path / "hide_credit.db"))
        cdb.connect()
        cdb.merge_import([
            {"time": "2026-12-20T10:00", "platform": "Workbuddy", "project": "keep",
             "model": "M", "credits": 10.0, "source_file": "a.csv"},
            {"time": "2026-12-20T10:00", "platform": "Workbuddy", "project": "hide",
             "model": "M", "credits": 20.0, "source_file": "a.csv"},
        ])
        try:
            map_path = tmp_path / "project_map.json"
            map_path.write_text(
                json.dumps({"hide": None}, ensure_ascii=False), encoding="utf-8"
            )
            monkeypatch.setattr(report_module, "PROJECT_MAP_PATH", str(map_path))
            data = json.loads(_extract_data(build_workbuddy_html(db, credit_db=cdb)))
            assert {r["project"] for r in data["records"]} == {"keep"}
            credits = data["workbuddyCredits"]["records"]
            assert {c["project"] for c in credits} == {"keep"}
            assert credits[0]["credits"] == pytest.approx(10.0)
        finally:
            cdb.close()
            db.close()

    def test_example_project_map_is_valid_and_comment_only(self):
        from paths import PROJECT_ROOT
        from report import _load_project_map

        example_path = os.path.join(
            PROJECT_ROOT, "data", "project_map.example.json"
        )
        assert os.path.isfile(example_path)
        with open(example_path, encoding="utf-8") as f:
            json.load(f)
        assert _load_project_map(example_path) == {}


class TestExportReport:
    def test_export_writes_file(self, seeded_db, tmp_path):
        path = export_report(seeded_db, str(tmp_path / "out.html"))
        assert os.path.exists(path)
        with open(path, encoding="utf-8") as f:
            assert "<!DOCTYPE html>" in f.read()

    def test_export_default_output_dir(self, seeded_db, tmp_path, monkeypatch):
        import report as report
        out_dir = tmp_path / "data"
        monkeypatch.setattr(report, "DATA_DIR", str(out_dir))
        path = export_report(seeded_db)
        assert os.path.basename(path) == "report.html"
        assert os.path.exists(path)

    def test_export_workbuddy_default_output(self, seeded_db, tmp_path, monkeypatch):
        import report as report
        out_dir = tmp_path / "data"
        monkeypatch.setattr(report, "DATA_DIR", str(out_dir))
        monkeypatch.setattr(report, "CREDIT_DB_PATH", str(tmp_path / "missing_credit.db"))
        path = export_workbuddy_report(seeded_db)
        assert os.path.basename(path) == "workbuddy_report.html"
        assert os.path.exists(path)
        with open(path, encoding="utf-8") as f:
            content = f.read()
        assert "WorkBuddy 积分专题报告" in content
        assert "chart-wb-daily-total" in content


class TestBillLastUpdated:
    """账单最后更新: 取当前有效来源文件的最新修改时间, 非报告生成时间"""

    def test_placeholder_replaced_in_both_reports(self, seeded_db):
        html = build_html(seeded_db)
        assert "__BILL_LAST_UPDATED__" not in html
        assert "账单最后更新：" in html
        assert "账单最后更新：—" not in html

    def test_uses_latest_active_source_mtime(self, tmp_path, monkeypatch):
        import report as report_module

        archive = tmp_path / "archive"
        raw = tmp_path / "raw"
        archive.mkdir()
        raw.mkdir()
        monkeypatch.setattr(report_module, "ARCHIVE_DIR", str(archive))
        monkeypatch.setattr(report_module, "RAW_DIR", str(raw))
        (archive / "a.csv").write_text("a", encoding="utf-8")
        (raw / "b.csv").write_text("b", encoding="utf-8")
        (archive / "inactive.csv").write_text("c", encoding="utf-8")
        t1, t2, t3 = 1_700_000_000, 1_700_000_100, 1_800_000_000
        os.utime(archive / "a.csv", (t1, t1))
        os.utime(raw / "b.csv", (t2, t2))
        os.utime(archive / "inactive.csv", (t3, t3))
        fallback = tmp_path / "db.sqlite"
        fallback.write_text("", encoding="utf-8")
        os.utime(fallback, (t2 + 100, t2 + 100))

        got = report_module._infer_bill_last_updated(
            ["a.csv", "b.csv"], [str(fallback)]
        )
        expected = datetime.fromtimestamp(t2).astimezone().strftime("%Y-%m-%d %H:%M")
        assert got == expected

    def test_falls_back_to_db_mtime(self, tmp_path, monkeypatch):
        import report as report_module

        archive = tmp_path / "archive"
        raw = tmp_path / "raw"
        archive.mkdir()
        raw.mkdir()
        monkeypatch.setattr(report_module, "ARCHIVE_DIR", str(archive))
        monkeypatch.setattr(report_module, "RAW_DIR", str(raw))
        fallback = tmp_path / "db.sqlite"
        fallback.write_text("", encoding="utf-8")
        t = 1_700_000_000
        os.utime(fallback, (t, t))

        got = report_module._infer_bill_last_updated(
            ["missing.csv"], [str(fallback)]
        )
        expected = datetime.fromtimestamp(t).astimezone().strftime("%Y-%m-%d %H:%M")
        assert got == expected
        assert report_module._infer_bill_last_updated([], []) == ""

    def test_report_html_uses_source_mtime_not_generation_time(
        self, seeded_db, tmp_path, monkeypatch
    ):
        import report as report_module

        archive = tmp_path / "archive"
        raw = tmp_path / "raw"
        archive.mkdir()
        raw.mkdir()
        monkeypatch.setattr(report_module, "ARCHIVE_DIR", str(archive))
        monkeypatch.setattr(report_module, "RAW_DIR", str(raw))
        (archive / "a.csv").write_text("a", encoding="utf-8")
        (archive / "b.csv").write_text("b", encoding="utf-8")
        t1, t2 = 1_700_000_000, 1_700_000_100
        os.utime(archive / "a.csv", (t1, t1))
        os.utime(archive / "b.csv", (t2, t2))
        expected = datetime.fromtimestamp(t2).astimezone().strftime("%Y-%m-%d %H:%M")

        html = build_html(seeded_db)
        assert f"账单最后更新：{expected}" in html





class TestComputedPriceDisplay:
    """单价不入库: 报告内嵌数据无单价/价表, 展示层按 费用/用量 现算"""

    def test_no_unit_price_or_pricing_embedded(self, seeded_db):
        data = json.loads(_extract_data(build_html(seeded_db)))
        assert "pricing" not in data
        assert all("unit_price" not in r for r in data["records"])

    def test_frontend_computes_price_from_cost_and_tokens(self, seeded_db):
        html = build_html(seeded_db)
        assert "function effectiveUnitPrice" in html
        assert "cost * 1_000_000 / tokens" in html
        assert "snapUnitPrice" not in html
        assert "只看未吸附" not in html

    def test_history_records_title(self, seeded_db):
        html = build_html(seeded_db)
        assert '<h3 class="table-title">历史记录</h3>' in html
        assert html.index('<div class="table-wrap">') < html.index(
            '<h3 class="table-title">历史记录</h3>'
        )
        assert html.index('id="table-count"') < html.index('class="table-note"') < html.index(
            'id="btn-prev"'
        )
        assert 'class="table-meta"' not in html


class TestTokenUsageDisplay:
    """token 用量自适应单位: 不再强制折算成 M + 3 位小数"""

    def test_adaptive_token_units_wired(self, seeded_db):
        html = build_html(seeded_db)
        assert "function tokenUnit(v)" in html
        assert "function fmtTokens(v)" in html
        assert "function tokenAxis(values)" in html
        assert "fmtTokensM" not in html
        assert "Tokens(M)" not in html


def _extract_data(html: str) -> str:
    """从生成的 HTML 中取回内嵌的 DATA JSON"""
    marker = "const DATA = "
    start = html.index(marker) + len(marker)
    end = html.index(";\n  const CHART_COLORS")
    return html[start:end]


class TestWorkbuddyReport:
    def _credit_db(self, tmp_path, rows):
        from credit_db import CreditDatabase

        cdb = CreditDatabase(str(tmp_path / "credit.db"))
        cdb.connect()
        cdb.merge_import(rows)
        return cdb

    @pytest.fixture
    def wb_db(self, tmp_path):
        db = Database(str(tmp_path / "wb.db"))
        db.connect()
        db.upsert_batch([
            {"bill_start": "2026-12-20", "platform": "Workbuddy", "project": "dsh",
             "model": "DeepSeek-V4.1-Flash-1214", "type": "输入", "tokens": 1000,
             "cost": 10.0, "source_file": "workbuddy_2026-12-20_2026-12-20.csv"},
            {"bill_start": "2026-12-20", "platform": "Workbuddy", "project": "dsh",
             "model": "HY-4-Flash", "type": "输入", "tokens": 2000,
             "cost": 0.0, "source_file": "workbuddy_2026-12-20_2026-12-20.csv"},
        ])
        yield db
        db.close()

    def test_general_report_has_no_credit_content(self, wb_db):
        """通用报告不含任何积分文案 / 数据 / 图表 / 积分库读取"""
        html = build_html(wb_db)
        data = json.loads(_extract_data(html))
        assert "workbuddyCredits" not in data
        assert "积分" not in html
        assert "chart-wb" not in html
        assert all("credits" not in r for r in data["records"])

    def test_general_report_does_not_read_credit_db(self, wb_db, monkeypatch):
        import report as report_module

        def fail(*args, **kwargs):
            raise AssertionError("通用报告不应读取积分库")

        monkeypatch.setattr(report_module, "_load_workbuddy_credits", fail)
        html = build_html(wb_db)
        assert "<!DOCTYPE html>" in html  # 能生成即说明未触发积分库读取

    def test_enabled_injects_daily_credits(self, wb_db, tmp_path):
        cdb = self._credit_db(tmp_path, [
            {"time": "2026-12-20T10:00", "platform": "Workbuddy", "project": "dsh",
             "model": "DeepSeek-V4.1-Flash-1214", "credits": 20.0,
             "source_file": "a.csv"},
            {"time": "2026-12-20T11:00", "platform": "Workbuddy", "project": "dsh",
             "model": "DeepSeek-V4.1-Flash-1214", "credits": 5.0,
             "source_file": "a.csv"},
        ])
        data = json.loads(_extract_data(build_workbuddy_html(wb_db, credit_db=cdb)))
        wc = data["workbuddyCredits"]
        assert wc["enabled"] is True
        assert len(wc["records"]) == 1                 # 小时按天聚合
        rec = wc["records"][0]
        assert rec["date"] == "2026-12-20"
        assert rec["model"] == "DeepSeek-V4.1-Flash-1214"
        assert rec["credits"] == pytest.approx(25.0)
        # DATA.records 不混入积分
        assert all("credits" not in r for r in data["records"])

    def test_missing_credit_db_gives_empty_list(self, wb_db, tmp_path):
        import report as report_module
        monkeypatch = pytest.MonkeyPatch()
        monkeypatch.setattr(report_module, "CREDIT_DB_PATH", str(tmp_path / "nope.db"))
        try:
            data = json.loads(_extract_data(build_workbuddy_html(wb_db)))
            assert data["workbuddyCredits"] == {"enabled": True, "records": []}
        finally:
            monkeypatch.undo()

    def test_workbuddy_report_contains_only_workbuddy(self, wb_db, tmp_path):
        wb_db.upsert_batch([
            {"bill_start": "2026-12-21", "platform": "DeepSeek", "project": "dsh",
             "model": "X", "type": "输入", "tokens": 500, "cost": 1.0,
             "source_file": "deepseek.csv"},
        ])
        cdb = self._credit_db(tmp_path, [
            {"time": "2026-12-20T10:00", "platform": "Workbuddy", "project": "dsh",
             "model": "HY-4-Flash", "credits": 2.0, "source_file": "wb.csv"},
            {"time": "2026-12-20T10:00", "platform": "Other", "project": "dsh",
             "model": "HY-4-Flash", "credits": 99.0, "source_file": "other.csv"},
        ])
        try:
            data = json.loads(_extract_data(build_workbuddy_html(wb_db, credit_db=cdb)))
            assert {r["platform"] for r in data["records"]} == {"Workbuddy"}
            credits = data["workbuddyCredits"]["records"]
            assert {c["platform"] for c in credits} == {"Workbuddy"}
            assert sum(c["credits"] for c in credits) == pytest.approx(2.0)
            assert all("credits" not in r for r in data["records"])
        finally:
            cdb.close()

    def test_workbuddy_template_wiring(self, wb_db, tmp_path, monkeypatch):
        import report as report_module
        monkeypatch.setattr(
            report_module, "CREDIT_DB_PATH", str(tmp_path / "missing_credit.db")
        )
        html = build_workbuddy_html(wb_db)
        for cid in (
            "chart-wb-daily-total", "chart-wb-model-total",
            "chart-wb-model-composition", "chart-wb-credit-rate",
            "chart-wb-daily-usage",
        ):
            assert f'id="{cid}"' in html
        for tid in ("tabs-wb-gran", "tabs-wb-stack", "tabs-wb-usage"):
            assert f'id="{tid}"' in html
        assert 'id="f-keyword"' in html
        assert '<button data-g="日" class="active">日</button>' in html
        assert 'data-k="credit_price"' in html
        assert 'data-k="credit_rate"' in html
        assert '汇率(1积分=¥)' in html
        assert 'class="rate-head"' in html
        assert "rowspan=" in html
        assert html.index('<div class="table-wrap">') < html.index(
            '<h3 class="table-title">历史记录</h3>'
        )
        assert html.index('id="table-count"') < html.index('class="table-note"') < html.index(
            'id="btn-prev"'
        )
        assert 'class="table-meta"' not in html
        assert 'color: inherit; font-weight: 600' in html
        assert '<span style="color:var(--warn);">「数据异常」</span>' not in html
        assert "积分单价 &lt;10 保留 2 位" not in html
        assert "末列按「模型×天」合并显示汇率" not in html
        assert "__REPORT_COMMON_JS__" not in html
        assert "__REPORT_JS__" not in html
        assert "__BILL_LAST_UPDATED__" not in html
        assert "账单最后更新：" in html
        assert "function renderWbDailyTotal" in html
        assert "function renderWbModelTotal" in html
        assert "function renderWbModelComposition" in html
        assert "function renderWbCreditRate" in html
        assert "function renderWbDailyUsage" in html
        assert "function wbAggregate" in html
        assert "wbHistoryRows" in html
        assert os.path.exists(WORKBUDDY_TEMPLATE_PATH)
        assert os.path.exists(WORKBUDDY_REPORT_JS_PATH)

    def test_no_credit_rows_created_by_report(self, wb_db):
        data = json.loads(_extract_data(build_html(wb_db)))
        assert all(r["type"] != "积分" for r in data["records"])
