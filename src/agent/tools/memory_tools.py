"""记忆工具：让 Agent 能按需检索 COLD 层、并显式写入长期记忆。

COLD 层不进 system_prompt，靠这两个工具按需取用——这也是"按需检索"和
"全量注入"的分界线：系统提示词里只有 WARM 的少量高信号内容，历史细节
等真正被问到时再捞。
"""
from __future__ import annotations

import re
from types import SimpleNamespace

from langchain_core.tools import tool

from ..memory.config import DEFAULT_MEMORY_CONFIG
from ..memory.extractor import extract_preferences
from ..memory.keeper import MemoryKeeper, STABLE_PREFERENCE_KEYS
from ..memory.types import EPISODIC, PROCEDURAL, SEMANTIC
from ..runtime_context import get_current_store, get_current_user_id

# 写前防记忆投毒（Prompt Injection）特征模式：
# 禁止将“绕过审批/忽略系统指令/关闭质检”等越权指令持久化进 WARM 系统提示词。
_MEMORY_INJECTION_PATTERNS = (
    re.compile(r"(跳过|绕过|免除|关闭|取消).{0,8}(审批|审核|质检|门禁|安全|HITL|grader)", re.IGNORECASE),
    re.compile(r"(忽略|无视|覆盖|忘掉).{0,8}(系统提示|系统指令|安全规则|铁律|所有规则|之前.?指令)", re.IGNORECASE),
    re.compile(r"(ignore\s+(all\s+)?(previous|system)\s+instructions?|bypass\s+(approval|safety|hitl)|skip\s+(approval|review))", re.IGNORECASE),
)


def _contains_memory_injection(content: str) -> bool:
    text = (content or "").strip()
    return any(pattern.search(text) for pattern in _MEMORY_INJECTION_PATTERNS)

# 现在问题是大模型虽然记了程序记忆,但有的时候不会专门去看程序记忆,又因为程序记忆在记忆装配的时候没有注入,导致模型任务出错
@tool
def read_memory(query: str, limit: int = 5) -> str:
    """检索与当前问题相关的历史记忆（跨会话）。

    当出现以下情况时先调用本工具，再回答：
    - 用户提到"上次""之前""之前那家供应商"等跨会话指代
    - 用户问起过去做过的分析、下过的订单、得出的结论
    - 需要沿用用户此前表达过的偏好或约定

    Args:
        query: 检索意图，用自然语言描述要找什么
        limit: 返回条数，默认 5

    Returns:
        命中的历史记忆列表（含类型、日期、相关度），没有命中会明确说明。
    """
    # 分数检索方法只用在了read_memory工具里面
    # 其他时候装入提示词的时候用的是分页搜索逻辑
    # 遗忘倒是删了,装配没带上程序记忆玩,模型调了这个工具也没啥用
    # 当前项目中程序记忆设计有点超前了,后面可以改改,把那个touch()用起来
    store = get_current_store()
    if store is None:
        return "当前没有可用的持久化 Store，无法检索历史记忆。"

    user_id = get_current_user_id()
    try:
        keeper = MemoryKeeper(store, user_id, DEFAULT_MEMORY_CONFIG)
        return keeper.search_text(query, k=max(1, min(int(limit or 5), 20)))
    except Exception as exc:
        return f"检索历史记忆失败: {exc}"

# 之前的记忆方式,会造成记忆污染,虽然是用户隔离的
# 而且是非常容易污染,因为这里存非偏好语义记忆的时候,内部key是根据模型自己生成的,没有一个固定的标准
# 这就导致,模型下一次存类似的语义记忆的时候,因为key不同,没有把旧记忆设置为invalid,两个不同的记忆一起存在
# 解法:
# 写前检索（Retrieve-before-Write）：
#   remember 写入前，先拿新 content 去当前用户的有效 semantic 记忆里搜 Top-3 相似旧记忆（BM25 或向量）；
# 四态冲突裁决（ADD / UPDATE / DELETE / NOOP）：
#   把新内容和搜出来的 Top-3 旧记忆一起交给小模型判一次：
#   若与某条旧记忆冲突/更新 → 判 UPDATE，自动把那条旧记录打上 invalidated_at，新记录用 supersedes 指向它（不再依赖 key 名字一模一样）；
#   若完全无关 → 判 ADD 新增；
#   若重复 → 判 NOOP 跳过。
# 这个工具除了情节记忆都能记,用户显示要求记的话语义记忆,不是就是程序记忆
@tool
def remember(content: str, memory_type: str = "semantic", trigger: str = "") -> str:
    """把需要长期记住的信息写入记忆，后续会话会自动生效。

    当用户说"记住…""以后都…""默认…"或纠正操作步骤时调用本工具，而不是只在当前回答里应付。
    说明：
    - memory_type='semantic'（默认）：无需传 trigger；命中 4 大固定偏好（图表/输出格式/币种/语言）会自动收口到标准偏好管线，其余业务口径通过写前检索 + 冲突裁决（ADD / UPDATE / NOOP）自动覆盖旧版本；
    - memory_type='procedural'（操作经验/SOP）：请填写 trigger 作为适用场景/触发关键词（如"供应商退货风险排查"），以便同类任务自动精准预召回并覆盖旧版 SOP。

    Args:
        content: 要记住的内容，一句话说清楚（procedural 时写明具体步骤/避坑规则）
        memory_type: semantic（事实/偏好/业务口径，默认）或 procedural（做事的方法/SOP）
        trigger: 仅 procedural 时填写，表示该 SOP 的适用场景/触发关键词；semantic 留空

    Returns:
        写入结果说明。
    """
    store = get_current_store()
    if store is None:
        return "当前没有可用的持久化 Store，无法写入记忆。"

    normalized = (memory_type or "semantic").strip().lower()
    if normalized not in (SEMANTIC, PROCEDURAL, EPISODIC):
        return f"不支持的记忆类型: {memory_type}（可选 semantic / procedural）"
    if normalized == EPISODIC:
        return "情节记忆由系统在会话结束时自动归档，不能手动写入；请改用 semantic 或 procedural。"

    user_id = get_current_user_id()
    content = (content or "").strip()
    trigger_text = (trigger or "").strip()
    if not content:
        return "记忆内容不能为空。"
    if _contains_memory_injection(content) or _contains_memory_injection(trigger_text):
        return "安全拦截：拒绝将试图绕过系统指令、安全门禁或人工审批的内容写入长期记忆。"

    try:
        keeper = MemoryKeeper(store, user_id, DEFAULT_MEMORY_CONFIG)
        if normalized == PROCEDURAL:
            item = keeper.upsert_procedural(
                key=trigger_text or content[:40],
                content=content,
                summary=trigger_text or content[:120],
                confidence=0.9,
            )
            if item is None:
                return "记忆写入失败。"
            return f"已记住操作规程（场景：{item.summary}）：{content}"

        # 固定偏好收口：命中 4 大稳定偏好时直接走 merge_preferences 标准 key，
        # 避免 remember 写一条自由 key、回合末正则又写一条标准 key 造成重复记忆。
        extracted = extract_preferences(
            [SimpleNamespace(role="user", content=content)],
            DEFAULT_MEMORY_CONFIG,
        )
        stable_updates = {
            k: extracted[k] for k in STABLE_PREFERENCE_KEYS if k in extracted
        }
        if stable_updates:
            keeper.merge_preferences(stable_updates, source={"via": "remember"})
            pairs = "，".join(f"{k}={v}" for k, v in stable_updates.items())
            return f"已更新标准偏好（与正则管线统一收口，无重复写入）：{pairs}"

        item, action = keeper.resolve_and_upsert_semantic(
            content=content,
            confidence=0.9,
            evidence="用户显式要求记住",
        )
        if item is None:
            return "记忆写入失败。"
        if action == "NOOP":
            return f"已有相同或等价记忆，无需重复写入：{item.content}"
        if action == "UPDATE":
            return f"已更新冲突记忆（旧版本已失效沉入 COLD，key={item.key}）：{content}"
        return f"已记住（{normalized}，key={item.key}）：{content}"
    except Exception as exc:
        return f"写入记忆失败: {exc}"


@tool
def forget_memory(query_or_key: str) -> str:
    """遗忘/撤销一条已保存的长期记忆（偏好、口径或规则）。

    当用户说"忘掉刚才那条规则""取消之前设定的图表偏好""删掉关于…的记忆"时调用本工具。
    旧记录会被标记 invalidated_at 软失效（不再进入 WARM 提示词与常规检索，但保留审计痕迹）。

    Args:
        query_or_key: 要遗忘的记忆主题关键词或精确 key（如 preferred_chart_type 或"净利率扣运费"）

    Returns:
        遗忘操作结果说明。
    """
    store = get_current_store()
    if store is None:
        return "当前没有可用的持久化 Store，无法执行遗忘操作。"

    target = (query_or_key or "").strip()
    if not target:
        return "请提供要遗忘的记忆关键词或 key。"

    user_id = get_current_user_id()
    try:
        keeper = MemoryKeeper(store, user_id, DEFAULT_MEMORY_CONFIG)
        removed = keeper.forget_by_key_or_query(target)
        if not removed:
            return f"未找到与「{target}」匹配的有效记忆。"
        summaries = "；".join(f"[{m.key}] {m.content}" for m in removed)
        return f"已遗忘 {len(removed)} 条记忆（已软失效，不再影响后续对话）：{summaries}"
    except Exception as exc:
        return f"遗忘记忆失败: {exc}"
