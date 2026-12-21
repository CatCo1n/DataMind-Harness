"""Schema-Map 血缘图、子图补桥与二分控预算单元测试"""
from __future__ import annotations

import pytest
from src.agent.clients.schema_map import SchemaMapEngine, schema_map_engine


@pytest.mark.schema
@pytest.mark.unit
class TestSchemaMapEngine:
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

    def test_binary_search_keeps_join_paths_intact(self):
        """二分查找控预算时，宁可少选表也绝不截断底部的 JOIN ON 路径"""
        # 这里有bug,最终选取的表里没有dim_customers,导致查询不了地区
        # 本质原因是dim_customers不是桥接表,他是一个叶子节点,所以如果tok里没有这张表的话,bfs的时候也不会拉进来
        # 之所以topk里没有是因为damping=0.85 把本该排前 3 的 dim_customers 挤到了第 4 名，刚好被 k=3 截在了门外
        # damping 叫 PageRank 阻尼系数（0 到 1 之间），本质上就是移动加权：
        # 最终得分=(1−damping)×用户提问语义分+damping×沿外键游走传过来的图分
        # 公式也可以理解为全概率公式,下一步停在u的概率P(u) = 空降概率*空降到u的概率 + 沿着边概率*走到u的概率
        # 现在damping太大,导致用户提问语义分占比非常小,又因为dim_products关联分比较大,分数排在dim_customers前面,top3的时候给他挤出去了
        # damping调小一点就行了
        # 还记得之前说过每走一步,会有概率空降到某一个节点吗,就是这个damping决定的
        # 动作 A（概率 = 1 - damping）：按用户提问“空降”到某张表
        # 动作 B（概率 = damping）：顺着当前表的外键，走去相邻的下一张表
        result = schema_map_engine.build_schema_map_prompt(
            query="查询华东区客户的订单与退货金额",
            top_k=5,
            token_budget_chars=1800,
        )
        md = result["schema_map_markdown"]
        ranked_tables = result["ranked_tables"]
        # 在 pytest 测试函数里写 print(...) 时，默认会被 pytest 吞掉输出；运行命令时加上 -s，比如 pytest -m schema -s，就能在终端实时看到所有 print 内容
        print(md)
        print(ranked_tables)

        assert len(result["ranked_tables"]) >= 1
        assert "数仓血缘骨架图" in md
        for edge in result["backbone_edges"]:
            assert edge in md

    def test_resolve_connected_subgraph_bridges_disconnected_tables(self):
        """只传两个无直接外键的表时，多源 BFS 必须自动拉入中间桥表连通"""
        schema_map_engine.load_schema()
        sub = schema_map_engine.resolve_connected_subgraph(
            ["dim_customers", "fact_returns"]
        )
        print(sub)
        # 客户表与退货表没有直接外键，必须通过 fact_orders 桥接
        assert "fact_orders" in sub["final_tables"]
        assert "fact_orders" in sub["bridge_tables"]
        assert len(sub["backbone_edges"]) >= 2

    def test_qdrant_table_card_and_golden_sql_semantic_recall(self):
        """口语化查询（如'赚了多少钱'、'违约金罚款'）通过离线表画像 + Qdrant 向量检索精准召回目标表"""
        ranked_profit = dict(schema_map_engine.compute_table_rank("上个月各商品赚了多少钱"))
        ranked_claim = dict(schema_map_engine.compute_table_rank("供应商违约金罚款扣款"))

        top3_profit = list(ranked_profit.keys())[:3]
        top3_claim = list(ranked_claim.keys())[:3]

        assert "fact_order_items" in top3_profit
        assert "fact_quality_claims" in top3_claim

