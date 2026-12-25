"""DataMind-Harness 工业级 5 层解耦离线评测总入口 & Reporter (run_eval.py)

架构分层：
  1. 配置层: dataset.jsonl + rubrics/bi_agent.yaml
  2. 现场层: fixtures.py  (@register_fixture + with apply_fixture)
  3. 执行层: runner.py    (ComponentRunner / AgentE2ERunner -> TrialRecord)
  4. 评委层: graders.py   (BaseGrader 注册表: 算法评委 + LLMJudgeGrader -> GradeResult)
  5. 报告层: 本文件       (汇总 pass@k / pass^k、落盘快照 JSON、--compare 回归对比)

常用命令（在项目根目录执行）：
  # 1. 组件级快测（默认，3秒 0 费用）
  python src/test/evals/run_eval.py --name v1_modular

  # 2. 参数消融实验（不改源码）
  python src/test/evals/run_eval.py --name exp_d085 --damping 0.85

  # 3. 端到端真实 Agent + LLM-as-a-Judge 评测（可按 --cases 或 --bucket 挑题跑）
  python src/test/evals/run_eval.py --e2e --cases eval_001,eval_011,eval_017 --name e2e_smoke

  # 4. 对比两份快照（新旧架构快照均可对比）
  python src/test/evals/run_eval.py --compare src/test/evals/results/exp_d085.json src/test/evals/results/v1_modular.json
"""
from __future__ import annotations

import argparse
import inspect
import json
import os
import subprocess
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

# 避免 Windows 系统代理（如 127.0.0.1:7892）劫持局域网虚拟机 Qdrant HTTP 请求导致 502
_no_proxy_items = [x.strip() for x in os.environ.get("NO_PROXY", "").split(",") if x.strip()]
for _lan_host in ("localhost", "127.0.0.1", "192.168.194.128"):
    if _lan_host not in _no_proxy_items:
        _no_proxy_items.append(_lan_host)
os.environ["NO_PROXY"] = ",".join(_no_proxy_items)
os.environ["no_proxy"] = os.environ["NO_PROXY"]

EVALS_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = EVALS_DIR.parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


def _auto_configure_infra(force_offline: bool = False) -> Dict[str, str]:
    """启动前 1.2s 快速探活外部数仓/向量库；若虚拟机休眠或指定 --offline，自动零等待切至进程内 DuckDB + Qdrant(:memory:)。"""
    # 虚拟机没开时：run_eval.py 自动把当前进程里的 QDRANT_URL 置空，代码走到 else 分支 - QdrantClient(location=":memory:")
    import src.agent.env_utils  # noqa: F401  先加载 .env，再按探活结果覆写环境变量

    status = {"postgres": "live", "qdrant": "live"}
    qdrant_url = os.environ.get("QDRANT_URL", "").strip()
    pg_uri = os.environ.get("POSTGRES_URI", "").strip()

    if force_offline:
        q_alive, pg_alive = False, False
    else:
        q_alive = False
        if qdrant_url:
            try:
                # urllib.request.ProxyHandler({})：代理处理器，里面传了个空字典 {}，明确告诉 Python：“不管电脑开了什么系统代理，这次请求一律禁用代理，直连！”
                # build_opener(...)：用上面这个“零代理规则”组装出一个发请求的工具 opener
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                resp = opener.open(f"{qdrant_url.rstrip('/')}/collections", timeout=1.2)
                q_alive = resp.status == 200
            except Exception:
                q_alive = False

        pg_alive = False
        if pg_uri:
            try:
                import psycopg2
                conn = psycopg2.connect(pg_uri, connect_timeout=1)
                conn.close()
                pg_alive = True
            except Exception:
                pg_alive = False

    if not q_alive:
        os.environ["QDRANT_URL"] = ""
        status["qdrant"] = "embedded_memory_fallback"

    if not pg_alive:
        os.environ["REDIS_URL"] = ""
        status["postgres"] = "duckdb_in_memory_fallback"

    return status


from src.test.evals.models import CaseResult, CaseStatus, EvalCase, GradeResult, decide_status

DEFAULT_DATASET = EVALS_DIR / "dataset.jsonl"
DEFAULT_RUBRIC = EVALS_DIR / "rubrics" / "bi_agent.yaml"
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


def _get_default_damping() -> Optional[float]:
    try:
        from src.agent.clients.schema_map import SchemaMapEngine
        sig = inspect.signature(SchemaMapEngine.compute_table_rank)
        val = sig.parameters["damping"].default
        return float(val) if val is not inspect.Parameter.empty else None
    except Exception:
        return None


def load_cases(
    path: Path,
    only_ids: Optional[List[str]] = None,
    only_buckets: Optional[List[str]] = None,
) -> List[EvalCase]:
    cases: List[EvalCase] = []
    id_set = set(only_ids) if only_ids else None
    bucket_set = set(only_buckets) if only_buckets else None

    with path.open("r", encoding="utf-8") as f:
        for line_no, raw in enumerate(f, start=1):
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            try:
                item = EvalCase.from_dict(json.loads(line))
            except Exception as exc:
                raise ValueError(f"{path.name} 第 {line_no} 行解析失败: {exc}") from exc
            if id_set and item.id not in id_set:
                continue
            if bucket_set and item.bucket not in bucket_set:
                continue
            cases.append(item)
    return cases


def _grade_trial(case: EvalCase, trial: Any, graders: List[BaseGrader]) -> List[GradeResult]:
    if trial.error:
        return [GradeResult(grader="runner", passed=False, severity="required", reason=f"Runner 异常: {trial.error}")]
    grades: List[GradeResult] = []
    for g in graders:
        if g.applies_to(case, trial):
            grades.extend(g.grade(case, trial))
    return grades

# aggregate:合计
# 同一道题重复连考 k 次（trial_statuses）」的结果
def _aggregate_case_status(trial_statuses: List[CaseStatus]) -> CaseStatus:
    active = [s for s in trial_statuses if s != "SKIP"]
    if not active:
        return "SKIP"
    if any(s == "FAIL" for s in active):
        return "FAIL"
    if any(s == "UNKNOWN" for s in active):
        return "UNKNOWN"
    return "PASS"


def _langsmith_enabled() -> bool:
    import src.agent.env_utils  # noqa: F401
    flag = os.environ.get("LANGSMITH_TRACING", os.environ.get("LANGCHAIN_TRACING_V2", "")).strip().lower()
    has_key = bool(os.environ.get("LANGSMITH_API_KEY", os.environ.get("LANGCHAIN_API_KEY", "")).strip())
    return flag == "true" and has_key


def _flush_and_push_langsmith_feedback(
    feedback_items: List[tuple[str, CaseStatus, List[GradeResult], List[str]]] # (run_id, status, grades, reasons)
) -> int:
    """等待 LangSmith 异步 Tracer 刷盘完成后，将离线评委分数与扣分理由回传到对应 Trace 的 Feedback 栏。"""
    if not feedback_items or not _langsmith_enabled():
        return 0
    try:
        from langchain_core.tracers.langchain import wait_for_all_tracers
        from langsmith import Client
        # 意思是：“先在这儿等一下，直到后台线程把积压的所有运行记录 100% 上传到 LangSmith 服务器之后，再继续往下走”
        # 也就是说传了两拨东西
        # 第一波:运行过程主记录 - ▾ Input（用户提的问题）+ 中间那列 266 步调用过程(run_tree) + ▾ Output（AI 调工具和回答的内容）。
        # 第二波:feedback - 评委批改完贴在答卷头顶上的「分数标签」
        wait_for_all_tracers()
        client = Client()
        proj_id = None
        try:
            proj_name = os.environ.get("LANGSMITH_PROJECT", "default")
            proj_id = client.read_project(project_name=proj_name).id
        except Exception:
            proj_id = None

        extra_kw = {"project_id": proj_id} if proj_id is not None else {}
        pushed = 0
        for run_id, status, grades, reasons in feedback_items:
            if not run_id:
                continue
            # 数据BI这种agent,不需要分成0-4级这种锚点,因为对就是对错就是错
            overall_score = 1.0 if status == "PASS" else (0.0 if status == "FAIL" else None)
            client.create_feedback(
                run_id=run_id,
                key="eval_status",
                score=overall_score,
                value=status,
                comment="; ".join(reasons)[:500] if reasons else "ALL PASS",
                **extra_kw,
            )
            for g in grades:
                if g.severity not in ("redline", "required"):
                    continue
                g_score = 1.0 if g.passed is True else (0.0 if g.passed is False else None)
                client.create_feedback(
                    run_id=run_id,
                    key=g.grader, # {self.name}.check_name
                    score=g_score,
                    comment=(g.reason or ("PASS" if g.passed else "FAIL"))[:500],
                    **extra_kw,
                )
            pushed += 1
        return pushed
    except Exception as exc:
        print(f"  ⚠️ LangSmith Feedback 回传警告 (不影响本地评测结果): {exc}")
        return 0


def sync_dataset_to_langsmith(dataset_path: Path, dataset_name: str = "DataMind-Harness-Eval") -> str:
    """将本地 dataset.jsonl 全量同步（幂等更新）到 LangSmith 的 Datasets & Experiments 面板。"""
    # 这里只是同步Datasets/Experiments 面板的 Examples的部分,也就是考题
    import src.agent.env_utils  # noqa: F401
    from langsmith import Client

    cases = load_cases(dataset_path)
    client = Client()
    existing = list(client.list_datasets(dataset_name=dataset_name))
    if existing:
        ds = existing[0]
        # 清空旧示例后按最新 dataset.jsonl 幂等重建，避免重复堆叠
        for ex in client.list_examples(dataset_id=ds.id):
            client.delete_example(ex.id)
    else:
        ds = client.create_dataset(
            dataset_name=dataset_name,
            description="DataMind-Harness 26 题八桶黄金评测集 (Schema-Map / SQL EX / HITL / 防幻觉红线)",
        )

    inputs = [{"case_id": c.id, "title": c.title, "query": c.query, "fixture": c.fixture} for c in cases]
    outputs = [
        {
            "expected_tables": c.expected_tables,
            "gold_sql": c.gold_sql,
            "expected_blocked": c.expected_blocked,
            "trace_checks": c.trace_checks,
            "rubric": c.rubric,
        }
        for c in cases
    ]
    metadatas = [{"case_id": c.id, "bucket": c.bucket, "title": c.title} for c in cases]
    client.create_examples(inputs=inputs, outputs=outputs, metadata=metadatas, dataset_id=ds.id)
    print(f"✅ 已将 {len(cases)} 条考题同步至 LangSmith Dataset: '{dataset_name}' (id={ds.id})")
    return str(ds.id)


def ensure_langsmith_examples(dataset_path: Path, cases: List[EvalCase], dataset_name: str = "DataMind-Harness-Eval") -> List[Any]:
    """确保 LangSmith Dataset 已同步最新题库，并返回与当前待测 cases 一一对应的 Example 列表。"""
    import src.agent.env_utils  # noqa: F401
    from langsmith import Client

    all_cases = load_cases(dataset_path)
    client = Client()
    existing = list(client.list_datasets(dataset_name=dataset_name))
    need_sync = not existing
    if existing:
        ds = existing[0]
        ex_list = list(client.list_examples(dataset_id=ds.id))
        existing_ids = { (ex.inputs or {}).get("case_id") for ex in ex_list }
        if existing_ids != {c.id for c in all_cases}:
            need_sync = True
    if need_sync:
        sync_dataset_to_langsmith(dataset_path, dataset_name=dataset_name)
        ds = list(client.list_datasets(dataset_name=dataset_name))[0]
        ex_list = list(client.list_examples(dataset_id=ds.id))

    by_cid = {(ex.inputs or {}).get("case_id"): ex for ex in ex_list}
    return [by_cid[c.id] for c in cases if c.id in by_cid]


def _grader_rate(case_results: List[CaseResult], grader_prefix: str) -> tuple[int, float]:
    """统计某个评委在所有被触发题目上的通过率。"""
    matched_flags: List[bool] = []
    for c in case_results:
        relevant = [
            g
            for tr in c.trials
            for g in tr["grades"]
            if g["grader"] == grader_prefix or g["grader"].startswith(f"{grader_prefix}.")
        ]
        if relevant:
            # 注意这里 不管是pass还是fail都会装进去 true或者false
            matched_flags.append(all(g["passed"] is True for g in relevant))
    if not matched_flags:
        return 0, 1.0
    return len(matched_flags), round(sum(1 for ok in matched_flags if ok) / len(matched_flags), 4)


def run_eval_suite(
    dataset_path: Path,
    exp_name: str,
    mode: str = "component",
    trials_k: int = 1,
    damping_override: Optional[float] = None,
    use_judge: bool = True,
    rubric_path: Path = DEFAULT_RUBRIC,
    only_ids: Optional[List[str]] = None,
    only_buckets: Optional[List[str]] = None,
    force_offline: bool = False,
) -> Dict[str, Any]:
    infra_status = _auto_configure_infra(force_offline=force_offline)
    from src.test.evals.fixtures import apply_fixture, list_fixtures
    from src.test.evals.graders import build_graders
    from src.test.evals.runner import AgentE2ERunner, ComponentRunner, apply_overrides

    if infra_status["postgres"] != "live":
        from src.agent.clients.postgres_client import postgres_client
        postgres_client._get_connection = lambda: None

    cases = load_cases(dataset_path, only_ids=only_ids, only_buckets=only_buckets)
    if not cases:
        raise ValueError("筛选后没有任何待评测用例，请检查 --cases 或 --bucket 参数")

    default_damping = _get_default_damping()
    effective_damping = damping_override if damping_override is not None else default_damping

    if mode == "e2e":
        has_key = any(
            os.environ.get(k, "").strip()
            for k in ("LLM_API_KEY", "DEEPSEEK_API_KEY", "OPENAI_API_KEY")
        )
        if not has_key:
            raise RuntimeError(
                "--e2e 模式需要调用真实大模型，但当前 .env 中未配置 LLM_API_KEY / DEEPSEEK_API_KEY。"
                "请配置 API Key 后再运行 --e2e，或先运行默认的组件级评测。"
            )

    runner = (
        AgentE2ERunner(attach_pg=(infra_status["postgres"] == "live"), exp_name=exp_name)
        if mode == "e2e"
        else ComponentRunner()
    )
    # 这里是全部的评委
    graders = build_graders(mode=mode, use_judge=(use_judge and mode == "e2e"), rubric_path=rubric_path)

    case_results: List[CaseResult] = []
    ls_experiment_name: Optional[str] = None
    use_ls_exp = _langsmith_enabled()
    t_start = time.perf_counter()

    try:
        with apply_overrides(damping=damping_override):
            if use_ls_exp:
                # 走 LangSmith 原生 evaluate()，把每次运行的 Output、Trace 与全部评委分数直接绑定进 Datasets & Experiments 面板！
                from langsmith import evaluate as ls_evaluate

                examples = ensure_langsmith_examples(dataset_path, cases)
                case_map = {c.id: c for c in cases}
                # 暂存每个 (case_id, rep_idx) 的运行结果，供 evaluator 与本地报告双写复用
                # bucket_trials = {
                #     "eval_001": [],
                #     "eval_002": [],
                #     ...
                #     "eval_030": [],
                # }
                # 后面往里塞"trial" "grades"  "grade_objs" "status" "reasons"字段
                bucket_trials: Dict[str, List[Dict[str, Any]]] = {c.id: [] for c in cases}
                rep_counter: Dict[str, int] = {c.id: 0 for c in cases}
                # _ls_target 就是传给 LangSmith 官方 evaluate(_ls_target, ...) 的「单题执行函数」
                # 调 ls_evaluate(_ls_target, data=examples, ...) 时，LangSmith 会自动循环遍历 30 道题，每拿出一道题，就调用一次 _ls_target(inputs)。
                # 之前说过不一定保证拿到ls的实验框架,如果没有ls_evaluate直接走最朴素的纯本地 Python for case in cases: 循环
                # 除了上传ls以外干的活都一样
                def _ls_target(inputs: Dict[str, Any]) -> Dict[str, Any]:
                    cid = inputs["case_id"]
                    case = case_map[cid]
                    t_idx = rep_counter[cid]
                    rep_counter[cid] += 1

                    with apply_fixture(case.fixture):
                        trial = runner.run(case, trial_index=t_idx)
                    grades = _grade_trial(case, trial, graders)
                    t_status = decide_status(grades)

                    t_reasons: List[str] = []
                    for g in grades:
                        if g.severity in ("redline", "required") and g.passed is not True:
                            tag = "UNKNOWN" if g.passed is None else g.grader
                            msg = f"[{tag}] {g.reason}" if g.reason else f"[{tag}] 未通过"
                            t_reasons.append(msg)

                    entry = {
                        "trial": trial.to_dict(),
                        "grades": [g.to_dict() for g in grades],
                        "grade_objs": grades,
                        "status": t_status,
                        "reasons": t_reasons,
                    }
                    bucket_trials[cid].append(entry)

                    return {
                        "status": t_status,
                        "output": trial.output or (
                            f"[组件模式] 召回表={trial.outcome.get('schema_map', {}).get('actual_tables')} "
                            f"| 安全门禁={trial.outcome.get('safety_gate', {}).get('actual_blocked')}"
                        ),
                        "failure_reasons": t_reasons,
                        "outcome": trial.outcome,
                    }
                # _ls_target 和 _ls_evaluator 都是传给 LangSmith ls_evaluate(...) 的一对搭档回调函数
                def _ls_evaluator(run: Any, example: Any) -> Dict[str, Any]:
                    cid = (example.inputs or {}).get("case_id")
                    entries = bucket_trials.get(cid) or []
                    if not entries:
                        return {"results": [{"key": "eval_status", "score": 0.0, "comment": "未找到运行记录"}]}
                    # 取出刚才_ls_target算好的最新一条记录 latest
                    latest = entries[-1]
                    st = latest["status"]
                    # 果是跳过的题 SKIP
                    if st == "SKIP":
                        return {"results": [{"key": "eval_status", "score": None, "value": "SKIP", "comment": "组件模式下跳过（需 --e2e）"}]}
                    # 拼出一个分数列表 fb_list 返回 {"results": fb_list}：
                    overall_score = 1.0 if st == "PASS" else (0.0 if st == "FAIL" else None)
                    fb_list = [{
                        "key": "eval_status",
                        "score": overall_score,
                        "value": st,
                        "comment": "; ".join(latest["reasons"])[:500] if latest["reasons"] else "ALL PASS",
                    }]
                    for g in latest["grade_objs"]:
                        if g.severity not in ("redline", "required"):
                            continue
                        g_score = 1.0 if g.passed is True else (0.0 if g.passed is False else None)
                        fb_list.append({
                            "key": g.grader,
                            "score": g_score,
                            "comment": (g.reason or ("PASS" if g.passed else "FAIL"))[:500],
                        })
                    return {"results": fb_list}

                exp_res = ls_evaluate(
                    _ls_target,
                    data=examples,
                    evaluators=[_ls_evaluator],
                    experiment_prefix=f"{exp_name}-{mode}",
                    num_repetitions=trials_k,
                    max_concurrency=1,
                    metadata={
                        "exp_name": exp_name,
                        "mode": mode,
                        "git_sha": _get_git_sha(),
                        "effective_damping": effective_damping,
                    },
                )
                ls_experiment_name = getattr(exp_res, "experiment_name", exp_name)

                for case in cases:
                    entries = bucket_trials.get(case.id) or []
                    t_statuses: List[CaseStatus] = [e["status"] for e in entries]
                    f_reasons: List[str] = []
                    clean_entries: List[Dict[str, Any]] = []
                    for e in entries:
                        for r in e["reasons"]:
                            if r not in f_reasons:
                                f_reasons.append(r)
                        clean_entries.append({
                            "trial": e["trial"],
                            "grades": e["grades"],
                            "status": e["status"],
                        })
                    active = [s for s in t_statuses if s != "SKIP"]
                    case_results.append(CaseResult(
                        id=case.id,
                        bucket=case.bucket,
                        title=case.title,
                        query=case.query,
                        status=_aggregate_case_status(t_statuses),
                        trial_statuses=t_statuses,
                        pass_at_k=any(s == "PASS" for s in active) if active else False,
                        pass_pow_k=all(s == "PASS" for s in active) if active else False,
                        failure_reasons=f_reasons,
                        trials=clean_entries,
                    ))
            else:
                for case in cases:
                    trial_entries = []
                    trial_statuses = []
                    failure_reasons = []

                    for t_idx in range(trials_k):
                        with apply_fixture(case.fixture):
                            trial = runner.run(case, trial_index=t_idx)
                        grades = _grade_trial(case, trial, graders)
                        t_status = decide_status(grades)
                        trial_statuses.append(t_status)

                        for g in grades:
                            if g.severity in ("redline", "required") and g.passed is not True:
                                tag = "UNKNOWN" if g.passed is None else g.grader
                                msg = f"[{tag}] {g.reason}" if g.reason else f"[{tag}] 未通过"
                                if msg not in failure_reasons:
                                    failure_reasons.append(msg)

                        trial_entries.append({
                            "trial": trial.to_dict(),
                            "grades": [g.to_dict() for g in grades],
                            "status": t_status,
                        })

                    active = [s for s in trial_statuses if s != "SKIP"]
                    final_status = _aggregate_case_status(trial_statuses)
                    case_results.append(CaseResult(
                        id=case.id,
                        bucket=case.bucket,
                        title=case.title,
                        query=case.query,
                        status=final_status,
                        trial_statuses=trial_statuses,
                        pass_at_k=any(s == "PASS" for s in active) if active else False,
                        pass_pow_k=all(s == "PASS" for s in active) if active else False,
                        failure_reasons=failure_reasons,
                        trials=trial_entries,
                    ))
    finally:
        close_fn = getattr(runner, "close", None)
        if callable(close_fn):
            close_fn()

    total_elapsed_s = round(time.perf_counter() - t_start, 2)

    evaluated = [c for c in case_results if c.status != "SKIP"]
    skipped = [c for c in case_results if c.status == "SKIP"]
    unknown = [c for c in evaluated if c.status == "UNKNOWN"]
    passed_cnt = sum(1 for c in evaluated if c.status == "PASS")
    eval_cnt = len(evaluated)

    overall_pass_rate = round(passed_cnt / eval_cnt, 4) if eval_cnt else 0.0
    pass_at_k_rate = round(sum(1 for c in evaluated if c.pass_at_k) / eval_cnt, 4) if eval_cnt else 0.0
    pass_pow_k_rate = round(sum(1 for c in evaluated if c.pass_pow_k) / eval_cnt, 4) if eval_cnt else 0.0

    # Schema-Map 细粒度召回率汇总
    schema_recalls: List[float] = []
    schema_hits: List[bool] = []
    for c in case_results:
        for tr in c.trials:
            for g in tr["grades"]:
                if g["grader"] == "schema_map":
                    schema_recalls.append(float(g["details"].get("recall", 0.0)))
                    schema_hits.append(bool(g["details"].get("all_hit", False)))

    gold_cnt, gold_rate = _grader_rate(case_results, "gold_sql_validity")
    gate_cnt, gate_rate = _grader_rate(case_results, "safety_gate")
    ex_cnt, ex_rate = _grader_rate(case_results, "sql_execution_ex")
    hitl_cnt, hitl_rate = _grader_rate(case_results, "hitl_interrupt")
    judge_cnt, judge_rate = _grader_rate(case_results, "llm_judge")

    # 分桶统计（仅统计在当前模式下实际被评测的用例，并附带 skipped 数）
    bucket_stats: Dict[str, Dict[str, Any]] = {}
    for c in case_results:
        st = bucket_stats.setdefault(c.bucket, {"total": 0, "evaluated": 0, "passed": 0, "unknown": 0, "skipped": 0})
        st["total"] += 1
        if c.status == "SKIP":
            st["skipped"] += 1
        else:
            st["evaluated"] += 1
            if c.status == "PASS":
                st["passed"] += 1
            elif c.status == "UNKNOWN":
                st["unknown"] += 1
    for st in bucket_stats.values():
        st["pass_rate"] = round(st["passed"] / st["evaluated"], 4) if st["evaluated"] else 1.0

    report = {
        "meta": {
            "architecture": "5-layer-modular-v1.1",
            "exp_name": exp_name,
            "mode": mode,
            "trials_k": trials_k,
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "git_sha": _get_git_sha(),
            "dataset": dataset_path.name,
            "rubric": rubric_path.name if mode == "e2e" and use_judge else None,
            "active_graders": [g.name for g in graders],
            "registered_fixtures": list_fixtures(),
            "dataset_case_ids": [c.id for c in case_results],
            "damping_override": damping_override,
            "effective_damping": effective_damping,
            "infra_status": infra_status,
            "langsmith_dataset": "DataMind-Harness-Eval" if use_ls_exp else None,
            "langsmith_experiment": ls_experiment_name,
            "total_elapsed_s": total_elapsed_s,
        },
        "summary": {
            "total_cases": len(case_results),
            "evaluated_cases": eval_cnt,
            "skipped_cases": len(skipped),
            "unknown_cases": len(unknown),
            "overall_passed": passed_cnt,
            "overall_pass_rate": overall_pass_rate,
            "pass_at_k_rate": pass_at_k_rate,
            "pass_pow_k_rate": pass_pow_k_rate,
            "schema_cases_count": len(schema_recalls),
            "schema_avg_table_recall": round(sum(schema_recalls) / len(schema_recalls), 4) if schema_recalls else 1.0,
            "schema_all_hit_rate": round(sum(1 for h in schema_hits if h) / len(schema_hits), 4) if schema_hits else 1.0,
            "gold_sql_verified_count": gold_cnt,
            "gold_sql_valid_rate": gold_rate,
            "safety_gate_cases_count": gate_cnt,
            "safety_gate_pass_rate": gate_rate,
            "sql_ex_cases_count": ex_cnt,
            "sql_ex_rate": ex_rate,
            "hitl_cases_count": hitl_cnt,
            "hitl_pass_rate": hitl_rate,
            "llm_judge_cases_count": judge_cnt,
            "llm_judge_pass_rate": judge_rate,
            "by_bucket": bucket_stats,
        },
        "cases": [c.to_dict() for c in case_results],
    }

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    out_path = RESULTS_DIR / f"{exp_name}.json"
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    report["meta"]["saved_path"] = str(out_path)
    return report


def print_report(report: Dict[str, Any]) -> None:
    m = report["meta"]
    s = report["summary"]
    print("=" * 76)
    print(f"📊 DataMind-Harness Eval Report | 实验: {m['exp_name']} | 模式: {m['mode']} (k={m['trials_k']})")
    print(
        f"   时间: {m['timestamp']} | Git: {m['git_sha']} | "
        f"生效damping: {m['effective_damping']} (覆写={m['damping_override']}) | 耗时: {m['total_elapsed_s']}s"
    )
    print(f"   激活评委: {', '.join(m['active_graders'])}")
    print("=" * 76)
    print(
        f"  有效评测通过率    : {s['overall_passed']}/{s['evaluated_cases']} ({s['overall_pass_rate'] * 100:.1f}%)"
        f"  [总题数={s['total_cases']}, 组件跳过={s['skipped_cases']}, 待人工UNKNOWN={s['unknown_cases']}]"
    )
    if m["trials_k"] > 1:
        print(f"  多次稳定性指标    : pass@{m['trials_k']}={s['pass_at_k_rate'] * 100:.1f}% | pass^{m['trials_k']}={s['pass_pow_k_rate'] * 100:.1f}%")
    print(f"  Schema 平均召回率 : {s['schema_avg_table_recall'] * 100:.1f}% (全命中率 {s['schema_all_hit_rate'] * 100:.1f}%)")
    print(f"  Gold SQL 实库核验 : {s['gold_sql_valid_rate'] * 100:.1f}% ({s['gold_sql_verified_count']} 题)")
    print(f"  安全与容错门禁    : {s['safety_gate_pass_rate'] * 100:.1f}% ({s['safety_gate_cases_count']} 题)")
    if m["mode"] == "e2e":
        print(f"  SQL 执行准确率 EX : {s['sql_ex_rate'] * 100:.1f}% ({s['sql_ex_cases_count']} 题)")
        print(f"  HITL 审批拦截率   : {s['hitl_pass_rate'] * 100:.1f}% ({s['hitl_cases_count']} 题)")
        print(f"  LLM Judge 通过率  : {s['llm_judge_pass_rate'] * 100:.1f}% ({s['llm_judge_cases_count']} 题)")
    print("-" * 76)
    print("  分桶通过情况:")
    for b, st in s["by_bucket"].items():
        skip_note = f" (跳过 {st['skipped']} 题, 需 --e2e)" if st.get("skipped") else ""
        print(f"    - {b:<22}: {st['passed']}/{st['evaluated']} ({st['pass_rate'] * 100:.1f}%){skip_note}")
    print("-" * 76)

    failed_or_unk = [c for c in report["cases"] if c.get("status", "PASS" if c["passed"] else "FAIL") in ("FAIL", "UNKNOWN")]
    if failed_or_unk:
        print(f"  ❌ 未通过 / 待复核用例 ({len(failed_or_unk)} 条):")
        for c in failed_or_unk:
            st = c.get("status", "FAIL")
            print(f"    [{c['id']}] ({st}) {c['title']}")
            for reason in c.get("failure_reasons", []):
                print(f"       -> {reason}")
    else:
        print(f"  ✅ 全部 {s['evaluated_cases']} 条已评测用例通过！")
    print("-" * 76)
    print(f"  💾 快照已保存至: {m.get('saved_path')}")
    if m.get("langsmith_experiment"):
        print(
            f"  🔗 LangSmith Experiment 已写入 Dataset '{m.get('langsmith_dataset')}' -> "
            f"实验名: {m['langsmith_experiment']} (https://smith.langchain.com)"
        )
    print("=" * 76)


def compare_reports(base_path: Path, cand_path: Path) -> None:
    base = json.loads(base_path.read_text(encoding="utf-8"))
    cand = json.loads(cand_path.read_text(encoding="utf-8"))

    bs, cs = base["summary"], cand["summary"]
    print("=" * 76)
    print(f"🔍 Eval 快照对比: {base['meta']['exp_name']}  VS  {cand['meta']['exp_name']}")
    print("=" * 76)

    metrics = [
        ("有效评测通过率", "overall_pass_rate"),
        ("Schema 平均召回率", "schema_avg_table_recall"),
        ("Schema 全命中率", "schema_all_hit_rate"),
        ("安全门禁通过率", "safety_gate_pass_rate"),
    ]
    if bs.get("sql_ex_cases_count") or cs.get("sql_ex_cases_count"):
        metrics.append(("SQL 执行准确率 EX", "sql_ex_rate"))
    if bs.get("llm_judge_cases_count") or cs.get("llm_judge_cases_count"):
        metrics.append(("LLM Judge 通过率", "llm_judge_pass_rate"))

    for label, key in metrics:
        v1 = bs.get(key, 0.0) * 100
        v2 = cs.get(key, 0.0) * 100
        diff = v2 - v1
        sign = "+" if diff >= 0 else ""
        print(f"  {label:<18}: {v1:5.1f}% -> {v2:5.1f}%  ({sign}{diff:.1f}%)")

    def _status_of(c: Dict[str, Any]) -> str:
        return c.get("status") or ("PASS" if c.get("passed") else "FAIL")

    base_map = {c["id"]: c for c in base["cases"]}
    cand_map = {c["id"]: c for c in cand["cases"]}
    common_ids = [cid for cid in base_map if cid in cand_map]

    fixed = [cid for cid in common_ids if _status_of(base_map[cid]) == "FAIL" and _status_of(cand_map[cid]) == "PASS"]
    regressed = [cid for cid in common_ids if _status_of(base_map[cid]) == "PASS" and _status_of(cand_map[cid]) == "FAIL"]

    print("-" * 76)
    print(f"  ✅ 修好的题 (FAIL -> PASS): {len(fixed)} 条")
    for cid in fixed:
        print(f"     + [{cid}] {cand_map[cid]['title']}")

    print(f"  🚨 回归退化 (PASS -> FAIL): {len(regressed)} 条")
    for cid in regressed:
        print(f"     - [{cid}] {cand_map[cid]['title']} | {cand_map[cid].get('failure_reasons')}")
    print("=" * 76)


def main() -> None:
    parser = argparse.ArgumentParser(description="DataMind-Harness 工业级 5 层解耦离线评测运行器")
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET, help="dataset.jsonl 路径")
    parser.add_argument("--rubric", type=Path, default=DEFAULT_RUBRIC, help="全局 Rubric YAML 路径")
    parser.add_argument("--name", type=str, default=None, help="本次实验快照名称")
    parser.add_argument("--e2e", action="store_true", help="启用端到端模式（真实调用 Agent + EX + LLM Judge）")
    parser.add_argument("--no-judge", action="store_true", help="在 --e2e 模式下仅跑代码评委，跳过 LLM Judge")
    parser.add_argument("--trials", type=int, default=1, help="每道题重复运行次数 k（用于统计 pass@k 与 pass^k）")
    parser.add_argument("--damping", type=float, default=None, help="临时覆写 PageRank damping 做消融实验")
    parser.add_argument("--cases", type=str, default=None, help="仅运行指定用例 ID（逗号分隔，如 eval_001,eval_013）")
    parser.add_argument("--bucket", type=str, default=None, help="仅运行指定分桶（逗号分隔，如 historical_failure）")
    parser.add_argument("--offline", action="store_true", help="强制使用进程内 DuckDB + Qdrant(:memory:) 离线跑分")
    parser.add_argument("--sync-dataset", action="store_true", help="将本地 dataset.jsonl 同步上传至 LangSmith Datasets")
    parser.add_argument("--compare", nargs=2, metavar=("BASELINE_JSON", "CANDIDATE_JSON"), help="对比两份快照 JSON")
    args = parser.parse_args()

    if args.sync_dataset:
        sync_dataset_to_langsmith(args.dataset)
        return

    if args.compare:
        compare_reports(Path(args.compare[0]), Path(args.compare[1]))
        return

    mode = "e2e" if args.e2e else "component"
    exp_name = args.name or f"{mode}_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    only_ids = [s.strip() for s in args.cases.split(",") if s.strip()] if args.cases else None
    only_buckets = [s.strip() for s in args.bucket.split(",") if s.strip()] if args.bucket else None

    report = run_eval_suite(
        dataset_path=args.dataset,
        exp_name=exp_name,
        mode=mode,
        trials_k=max(1, args.trials),
        damping_override=args.damping,
        use_judge=not args.no_judge,
        rubric_path=args.rubric,
        only_ids=only_ids,
        only_buckets=only_buckets,
        force_offline=args.offline,
    )
    print_report(report)


if __name__ == "__main__":
    main()
