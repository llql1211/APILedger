"""
APILedger - 项目路径解析

所有模块的目录常量统一从这里取, 避免每个模块各自 dirname(__file__) 猜项目根。

项目根 = 本文件所在目录 (src/) 的上一级; 可用环境变量 APILEDGER_ROOT 覆盖,
便于从别处调用或让测试指向临时目录。

目录约定:
  data/    用户数据与产物 (input 账单 / archive 归档 / old 旧归档 / raw 原始下载 / 数据库 / report.html)
  presets/ 平台导入预设 (每平台一个 .py, 属于代码, 纳入版本控制)
  .cache/  运行时第三方下载缓存 (echarts.min.js), 不入库
"""

import os

SRC_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.abspath(
    os.environ.get("APILEDGER_ROOT") or os.path.dirname(SRC_DIR)
)

DATA_DIR = os.path.join(PROJECT_ROOT, "data")
INPUT_DIR = os.path.join(DATA_DIR, "input")
ARCHIVE_DIR = os.path.join(DATA_DIR, "archive")
OLD_DIR = os.path.join(DATA_DIR, "old")
RAW_DIR = os.path.join(DATA_DIR, "raw")
DB_PATH = os.path.join(DATA_DIR, "api_ledger.db")
# WorkBuddy 积分独立库 (与 api_ledger.db 分开, 不参与 api_records)
CREDIT_DB_PATH = os.path.join(DATA_DIR, "workbuddy_credit.db")
# 自定义项目映射 (用户配置, 原始项目名 -> 报告展示名); 文件不存在时报告不映射
PROJECT_MAP_PATH = os.path.join(DATA_DIR, "project_map.json")

PRESETS_DIR = os.path.join(PROJECT_ROOT, "presets")

CACHE_DIR = os.path.join(PROJECT_ROOT, ".cache")
ECHARTS_PATH = os.path.join(CACHE_DIR, "echarts.min.js")

TEMPLATE_PATH = os.path.join(SRC_DIR, "report_template.html")
# 通用报告前端逻辑 (JS), 由 report.py 注入模板的 __REPORT_JS__ 占位符
REPORT_JS_PATH = os.path.join(SRC_DIR, "report.js")
# 两份报告共用的前端逻辑 (主题 / 格式化 / 图表辅助)
COMMON_REPORT_JS_PATH = os.path.join(SRC_DIR, "report_common.js")
# WorkBuddy 专题报告模板与前端逻辑
WORKBUDDY_TEMPLATE_PATH = os.path.join(SRC_DIR, "workbuddy_report_template.html")
WORKBUDDY_REPORT_JS_PATH = os.path.join(SRC_DIR, "workbuddy_report.js")
