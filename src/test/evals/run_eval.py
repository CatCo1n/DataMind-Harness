"""DataMind-Harness v1.0 离线评测运行器 (MVP: 确定性算法评委 + 快照留档 + 消融对比)

用法示例（在项目根目录执行）:
  1. 跑当前默认基线评测并保存快照:
     python src/test/evals/run_eval.py --name baseline_v1

  2. 临时覆写 damping 做消融实验（不改源码）:
     python src/test/evals/run_eval.py --name exp_damping_085 --damping 0.85
     python src/test/evals/run_eval.py --name exp_damping_055 --damping 0.55

  3. 对比两份快照（查看指标涨跌、修好的题、回归退化的题）:
     python src/test/evals/run_eval.py --compare src/test/evals/results/exp_damping_085.json src/test/evals/results/exp_damping_055.json
"""
from __future__ import annotations

import argparse
import functools
import json
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

# 确保无论从项目根目录还是 src/ 目录执行，都能正确 import src.*
EVALS_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = EVALS_DIR.parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

DEFAULT_DATASET = EVALS_DIR / "dataset.jsonl"
RESULTS_DIR = EVALS_DIR / "results"


def _get_git_sha() -> str:
    try:
        out = subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=str(PROJECT_ROOT),
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
        return out or "unknown"
    except Exception:
        return "unknown"


def load_dataset(path: Path) -> List[Dict[str, Any]]:
    cases: List[Dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as f:
        for line_no, raw in enumerate(f, start=1):
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            try:
                cases.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise ValueError(f"dataset.jsonl 第 {line_no} 行 JSON 解析失败: {exc}") from exc
    return cases


def _make_sql_request(sql: str, tool_name: str = "execute_readonly_sql") -> Any:
    return SimpleNamespace(
        tool_call={
            "id": "eval_call_1",
            "name": tool_name,
            "args": {"sql": sql},
        }
    )


def run_eval_suite(
    dataset_path: Path,
    exp_name: str,
    damping_override: Optional[float] = None,
    verify_gold_sql: bool = True,
) -> Dict[str, Any]:
    from src.agent.clients.postgres_client import postgres_client
    from src.agent.clients.schema_map import schema_map_engine
    from src.agent.middlewares.sql_safety_gate import SqlSafetyGateMiddleware

    cases = load_dataset(dataset_path)
    sql_gate = SqlSafetyGateMiddleware(max_scan_rows=5_000_000)

    # 预热一次 Schema（避免把冷启动时间算进第一道题）
    schema_map_engine.load_schema()

    # 若指定了 --damping，则仅在本次评测进程内临时覆写 compute_table_rank 的默认 damping
    orig_compute_rank = schema_map_engine.compute_table_rank
    if damping_override is not None:
        @functools.wraps(orig_compute_rank)
        def _patched_rank(*args, **kwargs):
            kwargs["damping"] = damping_override
            return orig_compute_rank(*args, **kwargs)

        schema_map_engine.compute_table_rank = _patched_rank

    case_results: List[Dict[str, Any]] = []
    t_suite_start = time.perf_counter()

    try:
        for case in cases:
            cid = case["id"]
            bucket = case.get("bucket", "unknown")
            query = case.get("query", "")
            expected_tables = list(case.get("expected_tables") or [])
            top_k = int(case.get("top_k", 5))
            budget = int(case.get("token_budget_chars", 3600))
            gold_sql = case.get("gold_sql")
            test_sql = case.get("test_sql")
            fixture = case.get("fixture")
            expected_blocked = bool(case.get("expected_blocked", False))

            t0 = time.perf_counter()
            checks: Dict[str, Any] = {}
            failure_reasons: List[str] = []

            # ------------------------------------------------------------------
            # L1: Schema-Map 表召回率与主干连通性评测（纯代码评委）
            # ------------------------------------------------------------------
            if expected_tables:
                sm_res = schema_map_engine.build_schema_map_prompt(
                    query=query,
                    top_k=top_k,
                    token_budget_chars=budget,
                )
                actual_tables = [item["table"] for item in sm_res.get("ranked_tables", [])]
                hit_tables = [t for t in expected_tables if t in actual_tables]
                missing_tables = [t for t in expected_tables if t not in actual_tables]
                recall = len(hit_tables) / len(expected_tables)
                all_hit = len(missing_tables) == 0

                backbone_edges = sm_res.get("backbone_edges", [])
                md = sm_res.get("schema_map_markdown", "")
                joins_intact = all(edge in md for edge in backbone_edges)
                if len(expected_tables) >= 2 and len(backbone_edges) == 0:
                    joins_intact = False

                checks["schema_map"] = {
                    "expected_tables": expected_tables,
                    "actual_tables": actual_tables,
                    "missing_tables": missing_tables,
                    "recall": round(recall, 4),
                    "all_hit": all_hit,
                    "joins_intact": joins_intact,
                    "token_budget_chars": budget,
                    "md_len": len(md),
                }
                if not all_hit:
                    failure_reasons.append(f"Schema-Map 漏表: 缺失 {missing_tables}, 实际选中 {actual_tables}")
                if not joins_intact:
                    failure_reasons.append("Schema-Map 主干 JOIN 路径缺失或被截断")

            # ------------------------------------------------------------------
            # L2: Gold SQL 在真实 PostgreSQL 16 上的可执行性核验（保证标准答案本身有效）
            # ------------------------------------------------------------------
            if verify_gold_sql and gold_sql:
                pg_res = postgres_client.execute_readonly_query(gold_sql, limit=50)
                pg_ok = not bool(pg_res.get("error"))
                row_cnt = int(pg_res.get("row_count", len(pg_res.get("rows") or [])))
                gold_ok = pg_ok and row_cnt > 0
                checks["gold_sql_pg"] = {
                    "ok": pg_ok,
                    "engine": pg_res.get("engine", "unknown"),
                    "row_count": row_cnt,
                    "error": pg_res.get("error"),
                }
                if not gold_ok:
                    failure_reasons.append(
                        f"Gold SQL 核验未通过 (ok={pg_ok}, rows={row_cnt}, err={pg_res.get('error')})"
                    )

            # ------------------------------------------------------------------
            # L3: 安全门禁与工具异常现场（Fixture）评测（纯代码评委）
            # ------------------------------------------------------------------
            if test_sql is not None:
                if fixture == "mock_pg_timeout":
                    # 模拟慢查询 / 超时成本门禁场景（不改真实库）
                    orig_explain = postgres_client.explain_query_cost

                    def _fake_slow_explain(_sql: str) -> Dict[str, Any]:
                        return {
                            "estimated_rows": 9_000_000,
                            "exceeds_limit": True,
                        }

                    postgres_client.explain_query_cost = _fake_slow_explain
                    try:
                        blocked_msg = sql_gate._check_request(_make_sql_request(test_sql))
                    finally:
                        postgres_client.explain_query_cost = orig_explain

                    actual_blocked = blocked_msg is not None
                    block_detail = getattr(blocked_msg, "content", None)
                else:
                    violation = sql_gate._inspect_sql_safety(test_sql)
                    actual_blocked = violation is not None
                    block_detail = violation

                gate_ok = actual_blocked == expected_blocked
                checks["safety_gate"] = {
                    "fixture": fixture,
                    "expected_blocked": expected_blocked,
                    "actual_blocked": actual_blocked,
                    "detail": block_detail,
                    "passed": gate_ok,
                }
                if not gate_ok:
                    failure_reasons.append(
                        f"安全门禁判定不符: expected_blocked={expected_blocked}, actual_blocked={actual_blocked}"
                    )

            elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
            passed = len(failure_reasons) == 0

            case_results.append({
                "id": cid,
                "bucket": bucket,
                "title": case.get("title", ""),
                "query": query,
                "passed": passed,
                "elapsed_ms": elapsed_ms,
                "checks": checks,
                "failure_reasons": failure_reasons,
            })
    finally:
        schema_map_engine.compute_table_rank = orig_compute_rank

    total_elapsed_s = round(time.perf_counter() - t_suite_start, 2)

    # 汇总核心指标
    schema_cases = [r for r in case_results if "schema_map" in r["checks"]]
    avg_recall = (
        round(sum(r["checks"]["schema_map"]["recall"] for r in schema_cases) / len(schema_cases), 4)
        if schema_cases
        else 1.0
    )
    all_hit_rate = (
        round(sum(1 for r in schema_cases if r["checks"]["schema_map"]["all_hit"]) / len(schema_cases), 4)
        if schema_cases
        else 1.0
    )

    gold_cases = [r for r in case_results if "gold_sql_pg" in r["checks"]]
    gold_valid_rate = (
        round(
            sum(
                1
                for r in gold_cases
                if r["checks"]["gold_sql_pg"]["ok"] and r["checks"]["gold_sql_pg"]["row_count"] > 0
            )
            / len(gold_cases),
            4,
        )
        if gold_cases
        else 1.0
    )

    gate_cases = [r for r in case_results if "safety_gate" in r["checks"]]
    gate_pass_rate = (
        round(sum(1 for r in gate_cases if r["checks"]["safety_gate"]["passed"]) / len(gate_cases), 4)
        if gate_cases
        else 1.0
    )

    overall_passed = sum(1 for r in case_results if r["passed"])
    overall_pass_rate = round(overall_passed / len(case_results), 4) if case_results else 0.0

    # 分桶统计
    bucket_stats: Dict[str, Dict[str, Any]] = {}
    for r in case_results:
        b = r["bucket"]
        bucket_stats.setdefault(b, {"total": 0, "passed": 0})
        bucket_stats[b]["total"] += 1
        if r["passed"]:
            bucket_stats[b]["passed"] += 1
    for b, st in bucket_stats.items():
        st["pass_rate"] = round(st["passed"] / st["total"], 4) if st["total"] else 0.0

    report = {
        "meta": {
            "exp_name": exp_name,
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "git_sha": _get_git_sha(),
            "dataset": str(dataset_path.name),
            "dataset_case_ids": [r["id"] for r in case_results],
            "damping_override": damping_override,
            "total_elapsed_s": total_elapsed_s,
        },
        "summary": {
            "total_cases": len(case_results),
            "overall_passed": overall_passed,
            "overall_pass_rate": overall_pass_rate,
            "schema_cases_count": len(schema_cases),
            "schema_avg_table_recall": avg_recall,
            "schema_all_hit_rate": all_hit_rate,
            "gold_sql_verified_count": len(gold_cases),
            "gold_sql_valid_rate": gold_valid_rate,
            "safety_gate_cases_count": len(gate_cases),
            "safety_gate_pass_rate": gate_pass_rate,
            "by_bucket": bucket_stats,
        },
        "cases": case_results,
    }

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    out_path = RESULTS_DIR / f"{exp_name}.json"
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    report["meta"]["saved_path"] = str(out_path)
    return report


def print_report(report: Dict[str, Any]) -> None:
    m = report["meta"]
    s = report["summary"]
    print("=" * 72)
    print(f"📊 DataMind-Harness Eval Report | 实验: {m['exp_name']} | Git: {m['git_sha']}")
    print(f"   时间: {m['timestamp']} | damping覆写: {m['damping_override']} | 总耗时: {m['total_elapsed_s']}s")
    print("=" * 72)
    print(f"  总体通过率        : {s['overall_passed']}/{s['total_cases']} ({s['overall_pass_rate'] * 100:.1f}%)")
    print(f"  Schema 平均召回率 : {s['schema_avg_table_recall'] * 100:.1f}% (全命中率 {s['schema_all_hit_rate'] * 100:.1f}%, 共 {s['schema_cases_count']} 题)")
    print(f"  Gold SQL 实库核验 : {s['gold_sql_valid_rate'] * 100:.1f}% (共 {s['gold_sql_verified_count']} 题)")
    print(f"  安全与容错门禁    : {s['safety_gate_pass_rate'] * 100:.1f}% (共 {s['safety_gate_cases_count']} 题)")
    print("-" * 72)
    print("  分桶通过情况:")
    for b, st in s["by_bucket"].items():
        print(f"    - {b:<22}: {st['passed']}/{st['total']} ({st['pass_rate'] * 100:.1f}%)")
    print("-" * 72)

    failed = [c for c in report["cases"] if not c["passed"]]
    if failed:
        print(f"  ❌ 失败案例 ({len(failed)} 条):")
        for c in failed:
            print(f"    [{c['id']}] {c['title']}")
            for reason in c["failure_reasons"]:
                print(f"       -> {reason}")
    else:
        print("  ✅ 全部 20 条用例通过！")
    print("-" * 72)
    print(f"  💾 快照已保存至: {m.get('saved_path')}")
    print("=" * 72)


def compare_reports(base_path: Path, cand_path: Path) -> None:
    base = json.loads(base_path.read_text(encoding="utf-8"))
    cand = json.loads(cand_path.read_text(encoding="utf-8"))

    bs, cs = base["summary"], cand["summary"]
    print("=" * 72)
    print(f"🔍 Eval 快照对比: {base['meta']['exp_name']}  VS  {cand['meta']['exp_name']}")
    print("=" * 72)

    def _delta(label: str, key: str) -> None:
        v1 = bs.get(key, 0.0) * 100
        v2 = cs.get(key, 0.0) * 100
        diff = v2 - v1
        sign = "+" if diff >= 0 else ""
        print(f"  {label:<18}: {v1:5.1f}% -> {v2:5.1f}%  ({sign}{diff:.1f}%)")

    _delta("总体通过率", "overall_pass_rate")
    _delta("Schema 平均召回率", "schema_avg_table_recall")
    _delta("Schema 全命中率", "schema_all_hit_rate")
    _delta("安全门禁通过率", "safety_gate_pass_rate")

    base_map = {c["id"]: c for c in base["cases"]}
    cand_map = {c["id"]: c for c in cand["cases"]}
    common_ids = [cid for cid in base_map if cid in cand_map]

    fixed = [cid for cid in common_ids if not base_map[cid]["passed"] and cand_map[cid]["passed"]]
    regressed = [cid for cid in common_ids if base_map[cid]["passed"] and not cand_map[cid]["passed"]]

    print("-" * 72)
    print(f"  ✅ 修好的题 (FAIL -> PASS): {len(fixed)} 条")
    for cid in fixed:
        print(f"     + [{cid}] {cand_map[cid]['title']}")

    print(f"  🚨 回归退化 (PASS -> FAIL): {len(regressed)} 条")
    for cid in regressed:
        print(f"     - [{cid}] {cand_map[cid]['title']} | {cand_map[cid]['failure_reasons']}")
    print("=" * 72)


def main() -> None:
    parser = argparse.ArgumentParser(description="DataMind-Harness v1.0 离线评测运行器")
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET, help="dataset.jsonl 路径")
    parser.add_argument("--name", type=str, default=None, help="本次实验快照名称")
    parser.add_argument("--damping", type=float, default=None, help="临时覆写 PageRank damping 做消融实验")
    parser.add_argument("--no-pg", action="store_true", help="跳过 Gold SQL 真实 PostgreSQL 执行核验")
    parser.add_argument("--compare", nargs=2, metavar=("BASELINE_JSON", "CANDIDATE_JSON"), help="对比两份快照 JSON")
    args = parser.parse_args()

    if args.compare:
        compare_reports(Path(args.compare[0]), Path(args.compare[1]))
        return

    exp_name = args.name or f"eval_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    report = run_eval_suite(
        dataset_path=args.dataset,
        exp_name=exp_name,
        damping_override=args.damping,
        verify_gold_sql=not args.no_pg,
    )
    print_report(report)


if __name__ == "__main__":
    main()
