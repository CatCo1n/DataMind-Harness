"""Schema-Map 纯单元测试（0 外部依赖，不连数据库/Redis/Qdrant）"""
from __future__ import annotations

import pytest
from src.agent.clients.schema_map import SchemaMapEngine


@pytest.mark.schema
@pytest.mark.unit
class TestSchemaMapUnit:
    def test_canonical_4tuple_is_order_independent(self):
        """正反顺序的四元组必须归一化为完全一致的 Key"""
        forward = SchemaMapEngine._canonical_4tuple(
            "fact_orders", "customer_id", "dim_customers", "customer_id"
        )
        backward = SchemaMapEngine._canonical_4tuple(
            "dim_customers", "customer_id", "fact_orders", "customer_id"
        )
        assert forward == backward
        assert forward == ("dim_customers", "customer_id", "fact_orders", "customer_id")
