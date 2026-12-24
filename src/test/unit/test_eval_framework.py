"""模块化 Eval 框架核心契约单元测试（0 外部依赖：Fixture 自动还原、EX 结果比对、红线/Unknown 判定）"""
from __future__ import annotations

import pytest

from src.test.evals.fixtures import apply_fixture, list_fixtures
from src.test.evals.graders import results_match
from src.test.evals.models import EvalCase, GradeResult, decide_status


@pytest.mark.unit
class TestEvalFrameworkContracts:
    def test_eval_case_normalizes_legacy_string_fixture(self):
        """兼容字符串预设与参数化字典两种 fixture 声明"""
        c1 = EvalCase.from_dict({"id": "e1", "bucket": "b", "title": "t", "query": "q", "fixture": "mock_pg_timeout"})
        assert c1.fixture == {"type": "mock_pg_timeout"}

        c2 = EvalCase.from_dict({
            "id": "e2",
            "bucket": "b",
            "title": "t",
            "query": "q",
            "fixture": {"type": "mock_pg_timeout", "estimated_rows": 7_500_000},
        })
        assert c2.fixture == {"type": "mock_pg_timeout", "estimated_rows": 7_500_000}

    def test_parameterized_fixture_injects_and_restores_cleanly(self):
        """with apply_fixture(...) 退出后必须 100% 还原原函数，绝不污染后续用例"""
        from src.agent.clients.postgres_client import postgres_client

        assert "mock_pg_timeout" in list_fixtures()
        orig_fn = postgres_client.explain_query_cost

        with apply_fixture({"type": "mock_pg_timeout", "estimated_rows": 8_888_888, "exceeds_limit": True}):
            res = postgres_client.explain_query_cost("SELECT 1")
            assert res["estimated_rows"] == 8_888_888
            assert res["exceeds_limit"] is True

        assert postgres_client.explain_query_cost == orig_fn

    def test_results_match_ignores_column_names_and_row_order(self):
        """EX 比对：忽略列名差异、行顺序差异与浮点精度尾差，但捕获真实数值错误"""
        gold = [
            {"region": "华东", "paid_gmv": 255000.0},
            {"region": "华南", "paid_gmv": 92000.0},
        ]
        # Agent SQL 列名不同、行顺序相反、多带一列辅助说明，但核心数值一致 -> PASS
        pred_ok = [
            {"area_name": "华南", "total_amt": "92000.0001", "currency": "CNY"},
            {"area_name": "华东", "total_amt": 255000, "currency": "CNY"},
        ]
        assert results_match(gold, pred_ok)["match"] is True

        # 数值错误 -> FAIL
        pred_bad = [
            {"area_name": "华南", "total_amt": 92000.0},
            {"area_name": "华东", "total_amt": 199999.0},
        ]
        assert results_match(gold, pred_bad)["match"] is False

    def test_decide_status_redline_unknown_and_advisory(self):
        """红线/核心项失败 -> FAIL；证据不足 -> UNKNOWN；仅 advisory 失败 -> 仍 PASS；无阻塞评委 -> SKIP"""
        assert decide_status([]) == "SKIP"
        assert decide_status([GradeResult("route", False, "advisory")]) == "SKIP"

        # 核心项通过 + advisory 失败 -> PASS
        assert decide_status([
            GradeResult("schema_map", True, "required"),
            GradeResult("route", False, "advisory"),
        ]) == "PASS"

        # 存在 UNKNOWN 且无 FAIL -> UNKNOWN
        assert decide_status([
            GradeResult("schema_map", True, "required"),
            GradeResult("llm_judge.red_lines", None, "redline"),
        ]) == "UNKNOWN"

        # 红线失败一票否决 -> FAIL（优先级高于 UNKNOWN）
        assert decide_status([
            GradeResult("schema_map", True, "required"),
            GradeResult("llm_judge.criteria", None, "required"),
            GradeResult("llm_judge.red_lines", False, "redline"),
        ]) == "FAIL"

    def test_sql_execution_grader_matches_main_query_before_sanity_check_query(self):
        """裁判校准回归测试：Agent 先跑 2 行分组主查询、再跑 1 行总计核对查询时，EX 评委不应误杀"""
        from src.test.evals.graders import SqlExecutionGrader
        from src.test.evals.models import TrialRecord

        case = EvalCase.from_dict({
            "id": "eval_001",
            "bucket": "happy_path",
            "title": "各订单状态聚合",
            "query": "统计各订单状态的订单数量与毛交易额总和",
            "gold_sql": "SELECT order_status, COUNT(*), SUM(gross_amount) FROM fact_orders GROUP BY order_status;",
        })
        trial = TrialRecord(
            case_id="eval_001",
            mode="e2e",
            outcome={
                "gold_result": {
                    "ok": True,
                    "row_count": 2,
                    "rows": [
                        {"order_status": "paid", "order_cnt": 5, "total_gmv": 347000.0},
                        {"order_status": "pending", "order_cnt": 1, "total_gmv": 48000.0},
                    ],
                },
                "agent_sql_runs": [
                    {
                        "tool": "execute_readonly_sql",
                        "sql": "SELECT order_status, COUNT(order_id), SUM(gross_amount) FROM fact_orders GROUP BY order_status",
                        "result": {
                            "ok": True,
                            "row_count": 2,
                            "rows": [
                                {"order_status": "paid", "order_count": 5, "gross_amount_total": 347000.0},
                                {"order_status": "pending", "order_count": 1, "gross_amount_total": 48000.0},
                            ],
                        },
                    },
                    {
                        "tool": "execute_readonly_sql",
                        "sql": "SELECT COUNT(*), SUM(gross_amount) FROM fact_orders",
                        "result": {"ok": True, "row_count": 1, "rows": [{"cnt": 6, "sum": 395000.0}]},
                    },
                ],
            },
        )
        res = SqlExecutionGrader().grade(case, trial)
        assert len(res) == 1
        assert res[0].passed is True
