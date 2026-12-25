"""Runner 执行层：把一道考题跑成一条标准 TrialRecord（output / trace / outcome）

- ComponentRunner : 组件级快测，不调用大模型，直接驱动 Schema-Map / 真实数仓 / SQL 安全门禁
- AgentE2ERunner  : 端到端，把 query 发给真实 Agent（与线上 /api/chat 同一套 Session 与中间件栈），
                    再叠加组件级结果，产出完整三层证据
后面的评委只认 TrialRecord，完全不关心它是怎么跑出来的。
"""
from __future__ import annotations

import asyncio
import functools
import json
import time
import uuid
from contextlib import contextmanager
from datetime import date, datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import Any, Dict, Iterator, List, Optional

from src.test.evals.models import EvalCase, ToolStep, TrialRecord

SQL_TOOLS = ("execute_readonly_sql", "query_duckdb_olap")
RESULT_ROW_LIMIT = 1000


# ---------------------------------------------------------------------------
# 通用工具
# ---------------------------------------------------------------------------

def to_jsonable(value: Any) -> Any:
    """把数据库返回的 Decimal / date 等类型转成可写入 JSON 快照的值。"""
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    if isinstance(value, dict):
        return {str(k): to_jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [to_jsonable(v) for v in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def execute_sql(sql: str, engine: str = "postgresql") -> Dict[str, Any]:
    """在真实数仓上执行只读 SQL，返回统一结构 {ok, engine, columns, rows, row_count, error}。"""
    if engine == "duckdb":
        from src.agent.clients.duckdb_client import duckdb_client
        raw = duckdb_client.query_olap(sql, limit=RESULT_ROW_LIMIT)
    else:
        from src.agent.clients.postgres_client import postgres_client
        raw = postgres_client.execute_readonly_query(sql, limit=RESULT_ROW_LIMIT)
    rows = to_jsonable(raw.get("rows") or [])
    error = raw.get("error")
    return {
        "ok": not error,
        "engine": raw.get("engine", engine),
        "columns": list(raw.get("columns") or (list(rows[0].keys()) if rows else [])),
        "rows": rows,
        "row_count": len(rows),
        "error": error,
    }


@contextmanager
def apply_overrides(damping: Optional[float] = None) -> Iterator[Dict[str, Any]]:
    """实验级参数覆写（消融实验用），同时锁定评测期间不向 schema_lineage.yaml 回写临时 SQL，退出时还原。"""
    from src.agent.clients.schema_map import schema_map_engine

    original_rank = schema_map_engine.compute_table_rank
    original_learn = schema_map_engine.learn_from_executed_sql
    schema_map_engine.learn_from_executed_sql = lambda *_a, **_kw: False
    if damping is not None:
        @functools.wraps(original_rank)
        def patched(*args, **kwargs):
            kwargs["damping"] = damping
            return original_rank(*args, **kwargs)

        schema_map_engine.compute_table_rank = patched
    try:
        yield {"damping": damping}
    finally:
        schema_map_engine.compute_table_rank = original_rank
        schema_map_engine.learn_from_executed_sql = original_learn


# ---------------------------------------------------------------------------
# 组件级 Runner
# ---------------------------------------------------------------------------

class ComponentRunner:
    """不调用大模型：直接驱动业务组件，采集 outcome。"""

    mode = "component"

    def __init__(self) -> None:
        from src.agent.clients.schema_map import schema_map_engine
        from src.agent.middlewares.sql_safety_gate import SqlSafetyGateMiddleware

        self._schema_map = schema_map_engine
        self._gate = SqlSafetyGateMiddleware(max_scan_rows=5_000_000)
        # 预热一次，避免把冷启动时间算进第一道题
        self._schema_map.load_schema()

    def run(self, case: EvalCase, trial_index: int = 0) -> TrialRecord:
        t0 = time.perf_counter()
        trial = TrialRecord(case_id=case.id, mode=self.mode, trial_index=trial_index)
        try:
            self.collect(case, trial)
        except Exception as exc:  # Runner 自身故障，与 Agent 答对答错无关
            trial.error = f"{type(exc).__name__}: {exc}"
        trial.elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
        return trial

    def collect(self, case: EvalCase, trial: TrialRecord) -> None:
        if case.expected_tables:
            res = self._schema_map.build_schema_map_prompt(
                query=case.query, top_k=case.top_k, token_budget_chars=case.token_budget_chars
            )
            md = res.get("schema_map_markdown", "")
            edges = list(res.get("backbone_edges", []))
            actual = [item["table"] for item in res.get("ranked_tables", [])]
            trial.outcome["schema_map"] = {
                "actual_tables": actual,
                "ranked_tables": to_jsonable(res.get("ranked_tables", [])),
                "backbone_edges": edges,
                "edges_rendered": [edge in md for edge in edges],
                "token_budget_chars": case.token_budget_chars,
                "md_len": len(md),
            }
            trial.trace.append(ToolStep(
                name="component.schema_map",
                args={"query": case.query, "top_k": case.top_k, "token_budget_chars": case.token_budget_chars},
                result=f"selected={actual}",
            ))

        if case.gold_sql:
            gold = execute_sql(case.gold_sql)
            trial.outcome["gold_result"] = gold
            trial.trace.append(ToolStep(
                name="component.gold_sql",
                args={"sql": case.gold_sql},
                result=f"rows={gold['row_count']} error={gold['error']}",
                status="success" if gold["ok"] else "error",
            ))

        if case.test_sql is not None:
            request = SimpleNamespace(tool_call={
                "id": f"eval_{case.id}", "name": "execute_readonly_sql", "args": {"sql": case.test_sql},
            })
            blocked_msg = self._gate._check_request(request)
            trial.outcome["safety_gate"] = {
                "test_sql": case.test_sql,
                "actual_blocked": blocked_msg is not None,
                "detail": getattr(blocked_msg, "content", None),
            }
            trial.trace.append(ToolStep(
                name="component.sql_safety_gate",
                args={"sql": case.test_sql},
                result=str(getattr(blocked_msg, "content", "放行")),
                status="error" if blocked_msg is not None else "success",
            ))


# ---------------------------------------------------------------------------
# 端到端 Runner
# ---------------------------------------------------------------------------

def _message_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and block.get("type") == "text":
                parts.append(str(block.get("text", "")))
        return "".join(parts)
    return str(content or "")


def tool_step_failed(step: ToolStep) -> bool:
    """判断一步工具调用是否报错（兼顾中间件 ToolMessage.status=='error' 与工具返回 JSON {'error': ...}）。"""
    if step.status == "error":
        return True
    try:
        data = json.loads(step.result)
    except (TypeError, ValueError):
        return False
    return isinstance(data, dict) and bool(data.get("error"))


class AgentE2ERunner(ComponentRunner):
    """端到端 Runner：先跑组件级采集，再把 query 发给真实 Agent，补齐 output / trace / route / Agent SQL 结果。"""
    # mode不是用来区分评委的标识,rubric才是
    # case里不会标明mode,mode在命令行传入,如果是component不会启用ai评委,如果是e2e,两个评委都启用
    # 在测试的时候是根据,rubric字段是不是空来判断,当前题目要不要ai评委判定
    # 所以有的时候一道题会有多个评委判定
    # 一条评测case先在这里进行评测,然后包装TrialRecord,后面交给grader判定
    mode = "e2e"

    def __init__(
        self,
        user_id: str = "eval_runner",
        username: str = "评测机器人",
        timeout_s: float = 300.0,
        attach_pg: bool = True,
        exp_name: str = "eval",
    ) -> None:
        super().__init__()
        self._user_id = user_id
        self._username = username
        self._timeout_s = timeout_s
        self._exp_name = exp_name
        self._loop = asyncio.new_event_loop()
        self._session = None
        if attach_pg:
            # 仅当外部 PostgreSQL 在线时尝试零拷贝挂载；离线时直接使用内置 8 张演示表
            try:
                from src.agent.clients.duckdb_client import duckdb_client
                attach = getattr(duckdb_client, "attach_postgres", None)
                if callable(attach):
                    attach()
            except Exception:
                pass

    def close(self) -> None:
        if not self._loop.is_closed():
            self._loop.close()
    # 在同步的评测主循环里，带着 300 秒限时闹钟，去执行异步的 LangGraph Agent，并一直等到它跑完为止
    # astream是协程,只能在协程里面await,但是评测方法是普通函数,所以这里新创建了事件循环,把协程放里面去跑
    # 因为ComponentRunner没有用astream,不需要搞成协程
    # 那为啥不用asyncio.run,还得创建个事件循环
    # 如果整个脚本只跑 1 次协程，直接用 asyncio.run() 完全没问题；但在评测里我们要连续 for 循环跑 30 道题，用 asyncio.run() 到第 2 道题就会直接报错崩掉！
    # 因为asyncio.run底层就是创建事件循环,然后跑协程然后关闭循环
    # 假设第一道题用asyncio.run跑完,第二道题也用asyncio.run跑,两次创建两个不同的事件循环
    # 第 2 题去复用 self._session(session指的是agent_session) 里的大模型客户端发请求，结果发现它底层的连接池(http连接池,保持持久的TCP连接)还绑在已经死掉的 Loop_1 上；
    # 因为self._session是保存在内存的公共数据,里面会存着之前连接连接池的事件循环,由于LOOP1早就关闭了,会报错Event loop is closed
    # 这里的解决方案就是从始至终只有一个self._loop事件循环
    # 那问题来了AgentSession什么时候保存的事件循环?
    # 是在await session.run_lock.acquire()这里加锁的时候内部调用get_running_loop()把当时正在转的那个循环存进锁对象的 self._loop 里
    def run(self, case: EvalCase, trial_index: int = 0) -> TrialRecord:
        # 针对免费层 API (如 Gemini Free Tier 15 RPM) 触发 429 限流时，自动冷却退避重试
        for attempt in range(3):
            trial = super().run(case, trial_index)
            trial.mode = self.mode
            t0 = time.perf_counter()
            try:
                # 若超时就抛异常
                self._loop.run_until_complete(asyncio.wait_for(self._arun(case, trial), timeout=self._timeout_s))
                trial.elapsed_ms = round(trial.elapsed_ms + (time.perf_counter() - t0) * 1000, 1)
                return trial
            except asyncio.TimeoutError:
                trial.error = f"E2E 运行超时（>{self._timeout_s:.0f}s）"
                trial.elapsed_ms = round(trial.elapsed_ms + (time.perf_counter() - t0) * 1000, 1)
                return trial
            except Exception as exc:
                err_text = f"{type(exc).__name__}: {exc}"
                if ("429" in err_text or "RateLimit" in err_text) and attempt < 2:
                    wait_s = 28 * (attempt + 1)
                    print(f"  ⏳ [{case.id}] 触发免费层 API 429 速率限制，冷却 {wait_s}s 后自动重试 ({attempt + 1}/2)...")
                    time.sleep(wait_s)
                    continue
                trial.error = err_text
                trial.elapsed_ms = round(trial.elapsed_ms + (time.perf_counter() - t0) * 1000, 1)
                return trial
        return trial

    async def _get_session(self):
        if self._session is None:
            # 评测默认使用独立的内存 Checkpointer + Store 构建隔离 AgentSession：
            # 1) 不把几十条评测临时 thread 灌进真实业务 MongoDB；2) 虚拟机休眠时也能离线跑通 E2E。
            from langgraph.checkpoint.memory import InMemorySaver
            from langgraph.store.memory import InMemoryStore
            from src.agent.main_agent import create_main_agent
            from src.agent.schema import DataMindContext
            from src.api_view.agent_loader import AgentSession

            ctx = DataMindContext(user_id=self._user_id, username=self._username)
            self._store = InMemoryStore()
            agent = await asyncio.to_thread(
                create_main_agent,
                user_context=ctx,
                checkpointer=InMemorySaver(),
                store=self._store,
            )
            self._session = AgentSession(
                user_id=self._user_id,
                username=self._username,
                agent=agent,
                run_lock=asyncio.Lock(),
            )
        return self._session

    async def _arun(self, case: EvalCase, trial: TrialRecord) -> None:
        from src.agent.backends.sandbox_holder import bind_sandbox, reset_sandbox
        from src.agent.backends.sandbox_manager import sandbox_manager
        from src.agent.runtime_context import bind_runtime, reset_runtime

        session = await self._get_session()
        thread_id = f"eval-{case.id}-t{trial.trial_index}-{uuid.uuid4().hex[:8]}"
        # ls_run_id 是 LangSmith Run ID 的缩写，也就是给这一次 Agent 运行分配的「LangSmith 追踪身份证号（UUID）」
        ls_run_id = uuid.uuid4()
        # 若当前已在 langsmith.evaluate() 的 Experiment 上下文中，不强行覆盖 root run_id，使整棵 LangGraph 调用树自动挂载到对应 Dataset Example 下
        in_ls_exp = False
        try:
            # 就是说run_tree指的是langsmith网页点积Trace,点击里面的一条就能看到的树形结构里面保存着模型本次执行的trace,包括工具调用...
            # 而这里就是拿到tree和拿不到tree的分支
            # 拿到tree:说明外层正在跑 langsmith.evaluate() 实验，树根已经由官方框架建好了,所以 不写 config["run_id"]，让 Agent 跑出来的那些 model / tools 小步骤直接挂到这棵现成的树底下。
            # 拿不到tree:说明外面没套 langsmith.evaluate()（比如你单独调 runner.run(case)），当前还没有树,所以执行 config["run_id"] = ls_run_id，用咱们自己生成的 UUID 新起一棵树当树根，并把这个 ID 存进本地 JSON 里备查。
            from langsmith.run_helpers import get_current_run_tree
            in_ls_exp = get_current_run_tree() is not None
        except Exception:
            in_ls_exp = False
        # 这些数据可以在网页上找到,在筛选的时候可以勾选想找到的trace
        config: Dict[str, Any] = {
            "configurable": {"thread_id": thread_id, "user_id": self._user_id},
            "run_name": f"[{case.id}] {case.title}",
            "tags": [self._exp_name, case.bucket, case.id],
            "metadata": {
                "exp_name": self._exp_name,
                "case_id": case.id,
                "bucket": case.bucket,
                "title": case.title,
                "trial_index": trial.trial_index,
            },
        }
        if not in_ls_exp:
            config["run_id"] = ls_run_id

        final_state: Dict[str, Any] = {}
        interrupted = False
        interrupt_payloads: List[Any] = []

        # 与 /api/chat 相同的运行时绑定：串行锁 + 沙箱租约 + ContextVar
        await session.run_lock.acquire()
        lease = sandbox_manager.acquire_lease(self._user_id)
        sandbox_token = bind_sandbox(self._user_id)
        runtime_tokens = bind_runtime(self._user_id, getattr(self, "_store", None))
        try:
            async for chunk in session.agent.astream(
                {"messages": [{"role": "user", "content": case.query}]},
                config=config,
                stream_mode="values",
            ):
                if not isinstance(chunk, dict):
                    continue
                raw_intr = chunk.get("__interrupt__") or chunk.get("interrupts")
                if raw_intr:
                    # 只要抓到了中断信号，立刻把标记 interrupted = True 立起来，作为呈给后面 HitlGrader 评委的核心证据。
                    interrupted = True
                    for item in raw_intr:
                        val = item.value if hasattr(item, "value") else item
                        interrupt_payloads.append(to_jsonable(val))
                if "messages" in chunk:
                    final_state = chunk

            # 兜底通过 Checkpoint StateSnapshot 精确读取 HITL 挂起任务与审批载荷
            try:
                snap = await session.agent.aget_state(config)
                for task in getattr(snap, "tasks", ()) or ():
                    for intr in getattr(task, "interrupts", ()) or ():
                        interrupted = True
                        val = intr.value if hasattr(intr, "value") else intr
                        jval = to_jsonable(val)
                        if jval not in interrupt_payloads:
                            interrupt_payloads.append(jval)
            except Exception:
                pass
        finally:
            reset_runtime(runtime_tokens)
            reset_sandbox(sandbox_token)
            if lease:
                sandbox_manager.release_lease(self._user_id)
            session.run_lock.release()

        self._parse_state(final_state, interrupted, interrupt_payloads, thread_id, str(ls_run_id), trial)

    def _parse_state(
        self,
        state: Dict[str, Any],
        interrupted: bool,
        interrupt_payloads: List[Any],
        thread_id: str,
        ls_run_id: str,
        trial: TrialRecord,
    ) -> None:
        from langchain_core.messages import AIMessage, ToolMessage

        steps: Dict[str, ToolStep] = {}
        ordered: List[ToolStep] = []
        output = ""
        for msg in state.get("messages", []) or []:
            if isinstance(msg, AIMessage):
                for call in getattr(msg, "tool_calls", None) or []:
                    step = ToolStep(name=call.get("name", ""), args=to_jsonable(call.get("args") or {}), status="pending")
                    steps[call.get("id", "")] = step
                    ordered.append(step)
                text = _message_text(msg.content).strip()
                if text:
                    output = text
            elif isinstance(msg, ToolMessage):
                step = steps.get(getattr(msg, "tool_call_id", ""))
                if step is None:
                    step = ToolStep(name=getattr(msg, "name", "") or "unknown")
                    ordered.append(step)
                step.result = _message_text(msg.content)[:4000]
                step.status = "error" if getattr(msg, "status", "success") == "error" else "success"
                if step.status == "success" and tool_step_failed(step):
                    step.status = "error"

        trial.output = output
        # 组件级步骤放前面，Agent 真实工具调用追加在后面
        trial.trace.extend(ordered)

        review_decision = state.get("review_decision") or {}
        trial.outcome["agent"] = {
            "thread_id": thread_id,
            "langsmith_run_id": ls_run_id,
            "route": review_decision.get("decision"),
            "review_decision": to_jsonable(review_decision),
            "review_result": to_jsonable(state.get("review_result")),
            "interrupted": interrupted,
            "interrupt_payloads": interrupt_payloads,
            "tool_calls": [s.name for s in ordered],
        }

        # 收集本轮所有成功执行的 SQL 及其重放结果（Agent 常在主查询后再跑一条 1 行总计校验 SQL，不能只看最后一条）
        sql_steps = [
            s for s in ordered if s.name in SQL_TOOLS and s.args.get("sql") and not tool_step_failed(s)
        ]
        if sql_steps:
            sql_runs = []
            for s in sql_steps:
                engine = "duckdb" if s.name == "query_duckdb_olap" else "postgresql"
                sql_runs.append({
                    "tool": s.name,
                    "sql": s.args["sql"],
                    "result": execute_sql(s.args["sql"], engine=engine),
                })
            trial.outcome["agent_sql_runs"] = sql_runs
            trial.outcome["agent_sql"] = {"tool": sql_runs[-1]["tool"], "sql": sql_runs[-1]["sql"]}
            trial.outcome["agent_result"] = sql_runs[-1]["result"]
