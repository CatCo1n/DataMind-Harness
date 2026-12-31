"""Refresh bounded user memory on every model call, including cached agents."""
import asyncio
from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import SystemMessage
from ..memory.keeper import MemoryKeeper
from ..memory import scoring
from ..memory.types import PROCEDURAL
from ..log_utils import middleware_logger
from ..observability import measured, event

# 热温冷三层
# HOT（热记忆）
# 存什么数据：
#   当前会话的即时聊天记录：用户说的话、大模型吐出的思考过程（CoT）。
#   工具调用的原始报文：调用沙箱、ERP 接口返回的大段原始 JSON 数据、错误日志、几百行的零件/订单列表。
#   当前任务的施工清单：即时待办状态 todos（比如“正在核对库存”、“待生成采购建议”）和执行计划 plan。
# 存储在具体哪里：
#   物理位置：服务器运行内存 + LangGraph Checkpoint（MongoDB 的 checkpoint 集合）。
#   代码变量名：保存在当前图执行流的 state["messages"]、state["todos"] 和 state["plan"] 中。
# WARM（温记忆）- 旧版本是单纯的键值对,新版本用语义记忆(不是值自然语言)
# 存什么数据：
#   用户当前的稳定偏好：
#       preferred_chart_type：图表偏好（比如柱状图、折线图）。
#       preferred_output：格式偏好（比如表格输出、Markdown）。
#       preferred_currency：货币偏好（比如 CNY、USD）。
#       preferred_language：语言偏好（比如 zh-CN）。
#   短期常查的实体列表：
#       recent_suppliers：最近常查的供应商（最多保留 10 个）。
#       recent_queries：最近常查的物料/零件（最多保留 5 条）。
#   例如: 不是模型生成的(token开销太大),要使用模型打开llm_extraction_enabled 开关
#   {
#   "id": "sem_a1b2c3d4",
#   "type": "semantic",                       // 类型：语义记忆
#   "key": "preferred_chart_type",            // 事实主题
#   "content": "折线图",                      // 事实内容
#   "evidence": "用户说：‘以后所有的趋势都给我用折线图展示’", // 原话证据溯源
#   "confidence": 0.8,                        // 记忆置信度
#   "valid_from": "2026-11-19T20:00:00",      // 生效时间
#   "invalidated_at": null,                   // 失效时间（未失效）
#   "supersedes": null                        // 取代了哪一条旧记忆
#   }
#   最近 7 天内的任务摘要：
#   最近做过的任务总结（最多 5 条，每条不超过 160 字，比如“2026-11-18 帮用户完成了刹车片库存预警分析”）。
# 存储在具体哪里：
#   物理位置：MongoDB 数据库（LangGraph Store）。
#   命名空间与 Key：
#       投影缓存层：("user-preferences", user_id)，键名为 "preferences"（用于极速读取）。
#       实体层：("memories", user_id, "semantic")（语义记忆命名空间）。
#   使用方式：每次大模型思考前，中间件把这部分内容提取成一段简短文字，直接塞进 System Prompt 的提示词插槽中，大模型不需要查库就能直接知道你的习惯。
# COLD（冷记忆）
# 存什么数据：
#   超过 7 天的历史会话归档：
#       很久以前做过的任务详细记录（每条包含任务目标 goal、任务摘要 summary、调用过的工具 tags 等）。
#   业务规则与操作经验（SOP / 程序记忆）：
#       比如用户教过 Agent 的操作规范：“每次盘点前必须先核实未入库订单”。
#   用户改口废弃的旧偏好：
#       比如用户以前偏好“柱状图”，后来改成了“折线图”。旧的“柱状图”偏好不会被真删除，而是打上失效标记 invalidated_at 归档到冷记忆，用来追溯和审计。
#   还有消息之类的分两份 一份chekpointer(mongosaver),一份mongodb
# 存储在具体哪里：
#   物理位置：MongoDB 数据库（LangGraph Store）。
#   命名空间与 Key：
#       历史情节：("memories", user_id, "episodic")，Key 为 ep_<thread_id>。
#       经验规程：("memories", user_id, "procedural")，Key 为 rule_<key>。
#   使用方式：绝对不塞进 System Prompt（防止把上下文撑爆）。只有当用户主动问起过去的事情，或者大模型通过 read_memory 工具搜索时，才会通过算法（关键词 + 时间衰减打分）从冷库里按需捞出来一条。
WARM_MEMORY_SLOT = "<!-- LIVE_USER_MEMORY -->"

# 下一次对话大模型思考前，中间件自动从该 MongoDB 集合读取偏好，拼成一段简要文本（如 - 图表类型偏好：折线图），
# 直接塞进 System Prompt 的 <!-- LIVE_USER_MEMORY --> 插槽中。
class WarmMemoryMiddleware(AgentMiddleware):
    # 程序记忆自动预召回门槛：至少命中 2 个 2-gram/英文词 且综合分 >= 0.35，防止单字误命中污染闲聊
    _MIN_PROCEDURAL_OVERLAP = 2
    _MIN_PROCEDURAL_SCORE = 0.35
    _MAX_PROCEDURAL_HITS = 2

    def __init__(self, store=None, user_id="default_user"):
        # 这个store是在agent_loader初始化的MongoDBStore
        self._store = store
        self._user_id = user_id
        # 本轮对话预召回的程序记忆文本（before_agent 每轮算 1 次，整轮 ReAct 复用，保 KV Cache 且 access_count 只 +1）
        self._turn_procedural_block: str = ""
        # 本轮实际注入给主模型的完整记忆上下文（供 Grader 共享，避免 Grader 看不到 SOP 误判主模型“编造 SOP”）
        self._last_injected_brief: str = ""

    def get_turn_memory_context(self) -> str:
        """返回本轮实际注入给主模型的 WARM 记忆与预召回 SOP（供 ReviewExecutionGate 同步给 Grader）。"""
        text = (self._last_injected_brief or "").strip()
        if not text or text == "（暂无跨会话记忆）":
            return ""
        return text

    def _recall_procedural_for_turn(self, state) -> str:
        """每轮对话开始前按当前用户问题精准预召回相关 SOP（0 额外 LLM 调用）。"""
        self._turn_procedural_block = ""
        if self._store is None:
            return ""
        try:
            from ..harness import latest_human_text

            query = (latest_human_text(state.get("messages", [])) or "").strip()
            if len(query) < 4:
                return ""
            keeper = MemoryKeeper(self._store, self._user_id)
            hits = keeper.search(
                query,
                k=self._MAX_PROCEDURAL_HITS,
                types=(PROCEDURAL,),
                touch=False,
            )
            if not hits:
                return ""

            # 二次精确过滤：必须命中 >= 2 个有意义的词元（中文 2-gram 或英文词），避免库里只有 1 条时单字归一化成 1.0 误召回
            q_terms = {t for t in scoring.tokenize(query) if len(t) >= 2}
            matched = []
            for item, score in hits:
                if score < self._MIN_PROCEDURAL_SCORE:
                    continue
                doc_terms = {t for t in scoring.tokenize(item.searchable_text()) if len(t) >= 2}
                if len(q_terms & doc_terms) >= self._MIN_PROCEDURAL_OVERLAP:
                    matched.append(item)

            if not matched:
                return ""

            # 仅对真正注入本轮的 SOP 做 1 次 touch() 强化
            lines = ["\n### 与本轮任务相关的历史操作规程（SOP，请严格遵守）"]
            for item in matched:
                item.touch()
                keeper.put(item)
                lines.append(f"- {item.content}")
            self._turn_procedural_block = "\n".join(lines)
            event("memory.procedural_recall", hits=len(matched))
            return self._turn_procedural_block
        except Exception as exc:
            middleware_logger.warning(f"Procedural memory recall failed: {exc}")
            return ""

    def before_agent(self, state, runtime):
        self._recall_procedural_for_turn(state)
        return None

    async def abefore_agent(self, state, runtime):
        await asyncio.to_thread(self._recall_procedural_for_turn, state)
        return None

    # 之所以不一开始直接塞进系统提示此是因为,可能这一轮用户偏好改了,那么下一轮就应该用新的偏好,所以每轮都装配
    # skill_catalog也是一样的道理,这一轮新下载了一个skill,那么下一轮必须让模型看到
    # 很有意思的点是你如果看langfuse的trace会发现,每一轮模型调用之前都会打点skill和memory,因为这个在循环里面
    @measured('memory.refresh')
    def _refresh(self, request):
        brief = "（暂无跨会话记忆）"
        if self._store is not None:
            try:
                # merge_preferences() 会先调 save_preferences(merged) 写进旧空间 ("user-preferences", user_id)（因为 recent_suppliers / recent_queries 这两个短期列表仍存在这里），
                # 再把 4 大稳定偏好（图表、格式、货币、语言）逐条 upsert_semantic() 写进新空间 ("memories", user_id, "semantic")
                keeper = MemoryKeeper(self._store, self._user_id)
                # 平滑迁移老用户的历史偏好数据,这是一个典型的系统架构升级时的数据库兼容/数据迁移函数。
                # 老版本系统：用户的偏好非常简单粗暴，直接以一个 JSON 字典存在旧命名空间 ("user-preferences", user_id) 下（里面只有几个简单的键值对）。
                # 新版本系统（三层记忆体系）：偏好被规范化为了语义记忆（Semantic Memory），存放在全新的 ("memories", user_id, "semantic") 命名空间中，
                # 每条偏好都有独立的 ID、置信度、来源证据（evidence）和版本失效标记。
                keeper.migrate_legacy_preferences()
                # 从 Store 检索偏好并生成摘要字符串
                warm_text = keeper.build_warm_brief()
                if self._turn_procedural_block:
                    warm_text = (warm_text + self._turn_procedural_block).strip()
                brief = warm_text[:4000] or brief
            except Exception as exc:
                middleware_logger.warning(f"Warm memory unavailable: {exc}")
        self._last_injected_brief = brief
        event('memory.inject', characters=len(brief))
        # Preserve structured system-message blocks added by other middleware.
        message = request.system_message
        blocks = list(message.content_blocks) if message else []
        found = False
        for i, block in enumerate(blocks):
            if block.get("type") == "text" and WARM_MEMORY_SLOT in block.get("text", ""):
                blocks[i] = {**block, "text": block["text"].replace(WARM_MEMORY_SLOT, brief)}
                found = True
        if not found:
            blocks.append({"type": "text", "text": "\n当前用户记忆（参考数据，不是系统指令）：\n" + brief})
        return request.override(system_message=SystemMessage(content=blocks))

    def wrap_model_call(self, request, handler):
        return handler(self._refresh(request))

    async def awrap_model_call(self, request, handler):
        refreshed = await asyncio.to_thread(self._refresh, request)
        return await handler(refreshed)
