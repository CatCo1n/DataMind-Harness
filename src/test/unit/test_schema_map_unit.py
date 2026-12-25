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

    def test_weighted_bridge_prefers_core_hub_on_equal_hops(self, monkeypatch):
        """同为 2 跳桥接路径时，必须优先选累计验证边权与度数更高的核心主干表（fact_orders vs fact_service_tickets）"""
        engine = SchemaMapEngine()
        fake_schema = {
            t: {"columns": [{"name": "id"}]}
            for t in (
                "dim_customers",
                "fact_returns",
                "fact_orders",
                "fact_service_tickets",
                "fact_order_items",
            )
        }
        monkeypatch.setattr(engine, "load_schema", lambda force_refresh=False: fake_schema)
        engine._relationships = {
            # 边缘路径：dim_customers -> fact_service_tickets -> fact_returns (verified_count=1，字典序更靠前但权重低)
            SchemaMapEngine._canonical_4tuple(
                "dim_customers", "customer_id", "fact_service_tickets", "customer_id"
            ): {"verified_count": 1},
            SchemaMapEngine._canonical_4tuple(
                "fact_service_tickets", "return_id", "fact_returns", "return_id"
            ): {"verified_count": 1},
            # 核心主干路径：dim_customers -> fact_orders -> fact_returns (verified_count=7/5，且连接 fact_order_items 枢纽度更高)
            SchemaMapEngine._canonical_4tuple(
                "dim_customers", "customer_id", "fact_orders", "customer_id"
            ): {"verified_count": 7},
            SchemaMapEngine._canonical_4tuple(
                "fact_orders", "order_id", "fact_returns", "order_id"
            ): {"verified_count": 5},
            SchemaMapEngine._canonical_4tuple(
                "fact_orders", "order_id", "fact_order_items", "order_id"
            ): {"verified_count": 6},
        }

        res = engine.resolve_connected_subgraph(["dim_customers", "fact_returns"])
        assert res["bridge_tables"] == ["fact_orders"]
        assert "fact_orders" in res["final_tables"]
        assert "fact_service_tickets" not in res["final_tables"]
