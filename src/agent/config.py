"""
DataMind-Harness 全局配置模块
LLM、MongoDB (Store/Checkpointer)、PostgreSQL (业务数仓)、Redis (缓存与异步队列)、DuckDB (OLAP) 与 Docker 沙箱参数
"""
import os
import urllib.parse
import urllib.request
from langchain_deepseek import ChatDeepSeek
from .env_utils import get_env, get_env_int


def _sync_windows_proxy_and_lan_bypass() -> None:
    """Windows 下自动桥接系统代理供 httpx/OpenAI 访问海外模型（如 Gemini），同时将内网数仓/向量库加入 NO_PROXY 直连。"""
    win_proxies = urllib.request.getproxies()
    if not os.environ.get("HTTPS_PROXY") and win_proxies.get("https"):
        os.environ["HTTPS_PROXY"] = win_proxies["https"]
    if not os.environ.get("HTTP_PROXY") and win_proxies.get("http"):
        os.environ["HTTP_PROXY"] = win_proxies["http"]

    no_proxy = [x.strip() for x in os.environ.get("NO_PROXY", "").split(",") if x.strip()]
    for host in ("localhost", "127.0.0.1"):
        if host not in no_proxy:
            no_proxy.append(host)
    for env_key in ("POSTGRES_URI", "QDRANT_URL", "REDIS_URL", "MONGODB_URI", "MCP_SERVER_URL"):
        raw_url = os.environ.get(env_key, "").strip()
        if raw_url:
            parsed_host = urllib.parse.urlparse(raw_url).hostname
            if parsed_host and parsed_host not in no_proxy:
                no_proxy.append(parsed_host)
    os.environ["NO_PROXY"] = ",".join(no_proxy)
    os.environ["no_proxy"] = os.environ["NO_PROXY"]


_sync_windows_proxy_and_lan_bypass()

# ============ LLM 配置 ============
# LLM_PROVIDER: "deepseek"（默认纯文本思考模型）或 "openai"（任意 OpenAI 兼容多模态模型，如 gpt-4o / qwen-vl-max / gemini-2.5-pro）
LLM_PROVIDER = get_env("LLM_PROVIDER", "deepseek").lower()
LLM_MODEL = get_env("LLM_MODEL", "deepseek-chat")
LLM_BASE_URL = get_env("LLM_BASE_URL", "https://api.deepseek.com")
LLM_API_KEY = get_env("LLM_API_KEY") or get_env("DEEPSEEK_API_KEY") or ""
LLM_TEMPERATURE = 0.1
LLM_MAX_TOKENS = 4096
LLM_REASONING_EFFORT = get_env("LLM_REASONING_EFFORT", "high")

# 缓存 Gemini 3+ 多轮工具调用必需的 thought_signature (tool_call_id -> extra_content)
_GEMINI_TOOL_EXTRA_CACHE: dict[str, dict] = {}


def _build_gemini_openai_chat_model(common_kwargs: dict):
    """构造兼容 Gemini 3+ OpenAI 接口的 ChatOpenAI 子类（自动保留多轮 tool_calls 的 thought_signature）。"""
    from langchain_openai import ChatOpenAI

    class GeminiCompatibleChatOpenAI(ChatOpenAI):
        def _create_chat_result(self, response, generation_info=None):
            raw = response.model_dump() if hasattr(response, "model_dump") else (response if isinstance(response, dict) else {})
            extra_map: dict[str, dict] = {}
            for choice in raw.get("choices") or []:
                msg = choice.get("message") or {}
                for tc in msg.get("tool_calls") or []:
                    tc_id = tc.get("id")
                    extra = tc.get("extra_content")
                    if tc_id and extra:
                        _GEMINI_TOOL_EXTRA_CACHE[tc_id] = extra
                        extra_map[tc_id] = extra
            res = super()._create_chat_result(response, generation_info)
            if extra_map:
                for gen in res.generations:
                    gen.message.additional_kwargs["gemini_tool_extra"] = extra_map
            return res

        def _convert_chunk_to_generation_chunk(self, chunk, default_chunk_class, base_generation_info):
            extra_map: dict[str, dict] = {}
            if isinstance(chunk, dict):
                for choice in chunk.get("choices") or []:
                    delta = choice.get("delta") or {}
                    tcs = delta.get("tool_calls")
                    if isinstance(tcs, list):
                        for idx, tc in enumerate(tcs):
                            if isinstance(tc, dict):
                                if tc.get("index") is None:
                                    tc["index"] = idx
                                tc_id = tc.get("id")
                                extra = tc.get("extra_content")
                                if tc_id and extra:
                                    _GEMINI_TOOL_EXTRA_CACHE[tc_id] = extra
                                    extra_map[tc_id] = extra
            gen_chunk = super()._convert_chunk_to_generation_chunk(chunk, default_chunk_class, base_generation_info)
            if gen_chunk is not None and extra_map:
                gen_chunk.message.additional_kwargs["gemini_tool_extra"] = extra_map
            return gen_chunk

        def _get_request_payload(self, input_, *, stop=None, **kwargs):
            # 先从传入的 LangChain AIMessage.additional_kwargs 回收持久化的签名（兼容跨进程 Checkpoint 恢复）
            try:
                msgs = self._convert_input(input_).to_messages()
                for m in msgs:
                    saved = getattr(m, "additional_kwargs", {}).get("gemini_tool_extra")
                    if isinstance(saved, dict):
                        _GEMINI_TOOL_EXTRA_CACHE.update(saved)
            except Exception:
                pass

            payload = super()._get_request_payload(input_, stop=stop, **kwargs)
            for msg in payload.get("messages") or []:
                if msg.get("role") == "assistant" and msg.get("tool_calls"):
                    for tc in msg["tool_calls"]:
                        tc_id = tc.get("id")
                        if "extra_content" not in tc:
                            if tc_id and tc_id in _GEMINI_TOOL_EXTRA_CACHE:
                                tc["extra_content"] = _GEMINI_TOOL_EXTRA_CACHE[tc_id]
                            else:
                                tc["extra_content"] = {
                                    "google": {"thought_signature": "skip_thought_signature_validator"}
                                }
            return payload

    return GeminiCompatibleChatOpenAI(
        **common_kwargs,
        temperature=LLM_TEMPERATURE,
    )


def get_llm(*, thinking: bool = True, timeout: float | None = None,
            max_retries: int = 4, max_tokens: int = LLM_MAX_TOKENS):
    """获取主/辅助 LLM 实例。

    - LLM_PROVIDER=deepseek（默认）：使用 ChatDeepSeek，主 Agent 启用思考模式，Grader/Router 关闭思考模式。
    - LLM_PROVIDER=openai：使用 ChatOpenAI，支持多模态图片识别（gpt-4o / qwen-vl-max / gemini 等 OpenAI 兼容接口）。
    """
    common_kwargs = {
        "model": LLM_MODEL,
        "base_url": LLM_BASE_URL,
        "api_key": LLM_API_KEY,
        "max_tokens": max_tokens,
        "max_retries": max_retries,
    }
    if timeout is not None:
        common_kwargs["timeout"] = timeout

    if LLM_PROVIDER in ("openai", "openai_compatible", "multimodal", "gemini", "google"):
        from langchain_openai import ChatOpenAI

        if "generativelanguage.googleapis.com" in (LLM_BASE_URL or ""):
            return _build_gemini_openai_chat_model(common_kwargs)
        return ChatOpenAI(
            **common_kwargs,
            temperature=LLM_TEMPERATURE,
        )

    if thinking:
        return ChatDeepSeek(
            **common_kwargs,
            reasoning_effort=LLM_REASONING_EFFORT,
            extra_body={"thinking": {"type": "enabled"}},
        )
    return ChatDeepSeek(
        **common_kwargs,
        temperature=LLM_TEMPERATURE,
        extra_body={"thinking": {"type": "disabled"}},
    )


# ============ MongoDB 配置 (Agent 控制面：Checkpoint & 三层记忆 Store) ============
MONGODB_URI = get_env("MONGODB_URI", "mongodb://localhost:27017")
MONGODB_DB_NAME = get_env("MONGODB_DB_NAME", "datamind_harness")

# ============ PostgreSQL 配置 (企业业务数仓：OLTP/源库 & Schema-Map 血缘图谱) ============
POSTGRES_URI = get_env(
    "POSTGRES_URI",
    "postgresql://postgres:postgres@localhost:5432/datamind_warehouse",
)
POSTGRES_MAX_SCAN_ROWS = get_env_int("POSTGRES_MAX_SCAN_ROWS", 5_000_000)

# ============ Redis 配置 (SQL 语义结果缓存、Schema-Map 拓扑缓存、重任务异步队列) ============
REDIS_URL = get_env("REDIS_URL", "redis://localhost:6379/0")
SQL_CACHE_TTL_SECONDS = get_env_int("SQL_CACHE_TTL_SECONDS", 600)
SCHEMA_MAP_CACHE_TTL_SECONDS = get_env_int("SCHEMA_MAP_CACHE_TTL_SECONDS", 1800)

# ============ DuckDB 配置 (沙箱/本地内嵌向量化 OLAP 分析引擎) ============
DUCKDB_DATABASE_PATH = get_env("DUCKDB_DATABASE_PATH", ":memory:")
DUCKDB_MEMORY_LIMIT = get_env("DUCKDB_MEMORY_LIMIT", "256MB")

# ============ Qdrant 向量数据库与 Embedding 配置 (Schema-Map 表名片与 Golden SQL 语义召回) ============
# QDRANT_URL 为空时默认启用 Qdrant 本地内存模式 (:memory:)；未安装 qdrant-client 时自动降级内置余弦向量引擎
QDRANT_URL = get_env("QDRANT_URL", "")
QDRANT_API_KEY = get_env("QDRANT_API_KEY", "")
QDRANT_LOCAL_PATH = get_env("QDRANT_LOCAL_PATH", ":memory:")
QDRANT_TABLE_COLLECTION = get_env("QDRANT_TABLE_COLLECTION", "datamind_table_cards")
QDRANT_SQL_COLLECTION = get_env("QDRANT_SQL_COLLECTION", "datamind_golden_sqls")
EMBEDDING_MODEL = get_env("EMBEDDING_MODEL", "text-embedding-3-small")
EMBEDDING_BASE_URL = get_env("EMBEDDING_BASE_URL", "")
EMBEDDING_API_KEY = get_env("EMBEDDING_API_KEY", "")
EMBEDDING_DIM = get_env_int("EMBEDDING_DIM", 256)

# ============ MCP Server 配置 ============
MCP_SERVER_URL = get_env("MCP_SERVER_URL", "http://localhost:9000")
MCP_SSE_URL = f"{MCP_SERVER_URL}/sse"

# ============ 沙箱配置 ============
SANDBOX_IMAGE = get_env("SANDBOX_IMAGE", "python:3.11-slim")
SANDBOX_WORK_DIR = "/workspace"
SANDBOX_SKILLS_DIR = "/skills"
SANDBOX_MEMORIES_DIR = "/memories"
SANDBOX_WARM_POOL_SIZE = get_env_int("SANDBOX_WARM_POOL_SIZE", 2)
SANDBOX_IDLE_TIMEOUT_MINUTES = get_env_int("SANDBOX_IDLE_TIMEOUT_MINUTES", 30)
SANDBOX_MAINTENANCE_INTERVAL_SECONDS = get_env_int(
    "SANDBOX_MAINTENANCE_INTERVAL_SECONDS", 60
)
SANDBOX_HEALTH_CHECK_INTERVAL_SECONDS = get_env_int(
    "SANDBOX_HEALTH_CHECK_INTERVAL_SECONDS", 30
)

# ============ Store 命名空间 ============
SKILLS_STORE_NAMESPACE = ("persisted-skills",)
PREFERENCES_STORE_NAMESPACE = ("user-preferences",)


def skills_store_namespace(user_id: str) -> tuple[str, str]:
    """Return the isolated Store namespace for one user's custom Skills."""
    return (*SKILLS_STORE_NAMESPACE, user_id)


# ============ Agent 调用上限与上下文配置 ============
MAX_MODEL_CALLS = get_env_int("MAX_MODEL_CALLS", 50)
MAX_TOOL_CALLS = get_env_int("MAX_TOOL_CALLS", 30)
SUMMARIZATION_THRESHOLD = 0.85  # 85% 上下文窗口时触发摘要

# ============ HITL 人工介入中断配置 ============
# 仅对高危写操作、未脱敏敏感宽表导出、重型 ETL 回写任务触发人工审批中断
INTERRUPT_ON_TOOLS = {
    "execute_writeback_sql": {"allowed_decisions": ["approve", "reject"]},
    "export_sensitive_data": {"allowed_decisions": ["approve", "reject"]},
    "trigger_etl_pipeline": {"allowed_decisions": ["approve", "reject"]},
}
