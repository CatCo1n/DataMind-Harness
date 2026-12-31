"""Execution evidence can upgrade routing; writes must not be replayed by grading."""
import json
from deepagents import RubricMiddleware
from langchain.agents.middleware import AgentMiddleware, hook_config
from ..harness import HarnessPhaseState
from ..review_policy import ReviewRoute, compose_rubric, reset_grading


def execution_signals(state):
    messages = state.get("messages", [])[state.get("_review_start", 0):]
    signals = set()
    writes = False
    calls = []
    for m in messages:
        for call in getattr(m, "tool_calls", []) or []:
            name = (call.get("name") or "").lower()
            calls.append(name)
            if name != "execute_readonly_sql" and any(
                word in name
                for word in (
                    "writeback", "export_sensitive", "trigger_etl",
                    "create", "update", "delete", "remove", "inbound", "outbound",
                    "stock_in", "stock_out", "adjust", "execute", "install",
                )
            ):
                writes = True
                signals.add("write_or_execution_attempt")
            if name in (
                "execute_readonly_sql",
                "query_duckdb_olap",
                "submit_heavy_analytics_job",
                "generate_echarts_schema",
            ):
                # 只要本轮真正查了数仓或生成了图表，哪怕只调用 1 次且未写库，也必须升级拉起质检核对数据口径（writes 保持 False，允许打回重写）
                signals.add("data_query_executed")
            if name == "task":
                # Child tool traces may not be present in the parent's state.
                # Conservatively suppress automatic replay for delegated work.
                writes = True
                signals.add("delegated_task")
        if getattr(m, "type", "") == "tool":
            content = getattr(m, "content", "")
            error = getattr(m, "status", "") == "error"
            if isinstance(content, str):
                try:
                    data = json.loads(content)
                    error |= isinstance(data, dict) and (data.get("success") is False or bool(data.get("error")))
                except (ValueError, TypeError):
                    error |= content.lstrip().lower().startswith(("error", "错误", "失败"))
            if error:
                signals.add("tool_error")
    if len(calls) >= 3:
        signals.add("multiple_tool_calls")
    if len({n for n in calls if any(x in n for x in ("search", "fetch", "query"))}) >= 2:
        signals.add("multiple_sources")
    return sorted(signals), writes


class ReviewExecutionGate(AgentMiddleware):
    """Register AFTER RubricMiddleware so reverse after_agent order runs us first."""
    # 监控 Agent 实际调了什么工具。如果发现它做了高危操作或复杂调用，立刻把审查级别动态升级，并给安全审查器打上标记。
    # 配合SafeRubricMiddleware使用,先做升级,然后审查
    # 现在有一种情况
    # 比如后端误判断路由不需要进行审批,但是模型却查询然后对结果进行了处理,但是由于没有进行写操作,审批级别不会升级,也就是质检模型不会被拉起,此时模型的结果可能是错误的
    # 修改成只要本轮调过任何数仓查数/图表工具,门禁就会升级级别就好了(已修改)
    state_schema = HarnessPhaseState

    _MEMORY_CONTEXT_MARKER = "【本轮生效的用户记忆与操作规程】"

    def __init__(self, config, memory_context_provider=None):
        self.config = config
        self._memory_context_provider = memory_context_provider

    def _attach_memory_context(self, rubric: str) -> str:
        """把本轮已注入主模型的 WARM 记忆与预召回 SOP 同步给 Grader，防止 Grader 盲区误判主模型编造 SOP。"""
        if not rubric or self._memory_context_provider is None or self._MEMORY_CONTEXT_MARKER in rubric:
            return rubric
        try:
            mem_ctx = (self._memory_context_provider() or "").strip()
        except Exception:
            mem_ctx = ""
        if not mem_ctx:
            return rubric
        return (
            f"{rubric}\n\n{self._MEMORY_CONTEXT_MARKER}"
            "（以下内容已由系统注入主模型上下文，主模型按其中的口径/过滤条件/SOP 筛选或汇总数据属于合规执行，绝非编造）：\n"
            f"{mem_ctx[:2000]}"
        )

    def after_agent(self, state, runtime):
        # 框架底层如果rubric字段你为空不会拉起质检模型
        signals, writes = execution_signals(state)
        updates = {"_review_signals": signals, "_review_write_attempted": writes}
        if self.config.get("review", {}).get("mode") == "never":
            return updates

        current_rubric = state.get("rubric") or ""
        # 由修改痕迹但是rubric为空,此时就是我们自己的路由判断判轻了,但是模型却进行了sql更新之类的,需要升级级别
        if signals and not current_rubric:
            route = ReviewRoute(decision="review", reason="执行信号升级", checks=["sources", "constraints"])
            current_rubric = compose_rubric(route, self.config)
            enriched = self._attach_memory_context(current_rubric)
            updates.update(rubric=enriched, _harness_rubric_source="auto", **reset_grading(enriched))
            updates["review_decision"] = {**state.get("review_decision", {}), "decision": "review",
                                          "source": "execution", "signals": signals}
            return updates

        if current_rubric:
            enriched = self._attach_memory_context(current_rubric)
            if enriched != current_rubric:
                updates["rubric"] = enriched
                updates["_active_rubric"] = enriched

        if signals:
            updates["review_decision"] = {**state.get("review_decision", {}), "decision": "review",
                                          "source": "execution", "signals": signals}
        return updates


class SafeRubricMiddleware(RubricMiddleware):
    """A separate single-pass reviewer prevents write retries without shared mutation."""
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._write_reviewer = RubricMiddleware(**{**kwargs, "max_iterations": 1})

    @hook_config(can_jump_to=["model"])
    def after_agent(self, state, runtime):
        if state.get("_review_write_attempted"):
            # 如果模型调用了写操作工具,不让跳转,防止重写
            # ReviewExecutionGate更新_review_write_attempted,review_decision,rubric字段,升级审批级别
            return self._write_reviewer.after_agent(state, runtime)
        return super().after_agent(state, runtime)

    @hook_config(can_jump_to=["model"])
    async def aafter_agent(self, state, runtime):
        if state.get("_review_write_attempted"):
            return await self._write_reviewer.aafter_agent(state, runtime)
        return await super().aafter_agent(state, runtime)
