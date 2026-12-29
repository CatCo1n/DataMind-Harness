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

    def test_swr_refresh_skips_unchanged_and_reconciles_on_change(self, monkeypatch):
        """SWR 后台刷新：表结构 MD5 不变时仅续期 Redis 跳过对账；变化时覆盖 Redis 并触发对账；空返回时保护旧缓存"""
        import src.agent.clients.schema_map as sm_mod

        engine = SchemaMapEngine()
        v1_schema = {
            "fact_orders": {"columns": [{"name": "order_id", "type": "int"}], "foreign_keys": []}
        }
        v2_schema = {
            "fact_orders": {
                "columns": [
                    {"name": "order_id", "type": "int"},
                    {"name": "discount_amt", "type": "numeric"},
                ],
                "foreign_keys": [],
            }
        }
        engine._schema = v1_schema
        engine._bootstrapped_schema_hash = engine._compute_schema_hash(v1_schema)

        redis_writes = []
        funnel_calls = []
        monkeypatch.setattr(
            sm_mod.redis_client,
            "set_schema_graph_cache",
            lambda schema, key="warehouse_v1": redis_writes.append((key, schema)),
        )
        monkeypatch.setattr(
            engine,
            "_run_phase1_discovery_funnel",
            lambda force_reconcile=False: funnel_calls.append(force_reconcile),
        )

        # 1. 未变化：返回 False，仅续期 Redis，不跑三步对账
        monkeypatch.setattr(sm_mod.postgres_client, "fetch_schema_metadata", lambda: v1_schema)
        assert engine.refresh_schema_if_changed() is False
        assert len(redis_writes) == 1
        assert funnel_calls == []

        # 2. PG 临时不可达返回空：保护现有缓存，不覆盖 Redis 也不跑对账
        monkeypatch.setattr(sm_mod.postgres_client, "fetch_schema_metadata", lambda: {})
        assert engine.refresh_schema_if_changed() is False
        assert engine._schema == v1_schema
        assert len(redis_writes) == 1
        assert funnel_calls == []

        # 3. 表结构变更（新增列）：返回 True，覆盖 Redis，并强制触发三步对账
        monkeypatch.setattr(sm_mod.postgres_client, "fetch_schema_metadata", lambda: v2_schema)
        assert engine.refresh_schema_if_changed() is True
        assert engine._schema == v2_schema
        assert len(redis_writes) == 2
        assert funnel_calls == [True]
