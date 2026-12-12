"""src/models.py - 标准字段定义"""

from models import STANDARD_FIELDS


def test_standard_fields_complete():
    # 数据库唯一键依赖这五个字段
    for field in ["bill_start", "platform", "project", "model", "type"]:
        assert field in STANDARD_FIELDS
    # 数值字段 (单价不入库, 展示层按 cost/tokens 实时折算)
    for field in ["tokens", "cost"]:
        assert field in STANDARD_FIELDS
    assert "unit_price" not in STANDARD_FIELDS
