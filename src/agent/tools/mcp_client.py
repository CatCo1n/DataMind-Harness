"""
MCP 工具加载模块
使用 langchain-mcp-adapters 连接 DataMind MCP Server（SSE模式），获取所有外部数据源工具

生产级实现：
- 连接重试（指数退避）
- 连接健康检查
- 优雅降级（MCP不可用时返回空工具列表，Agent仍可使用内置数仓与OLAP工具）
"""
import asyncio
import time
from typing import List
from langchain_core.tools import BaseTool
from langchain_mcp_adapters.client import MultiServerMCPClient

from ..config import MCP_SERVER_URL, MCP_SSE_URL
from ..log_utils import mcp_logger
# MCP 三大原语
# Tools（工具 — 模型控制 / Model-controlled）
#   本质：可执行函数，用来干活或产生副作用（类比 HTTP POST）。
#   完整流程：
#   连接建立后，Client 调 tools/list 拿到所有工具的 name、description、inputSchema（JSON Schema），交给大模型；
#   对话中由大模型自主决定调哪个工具、传什么参数；
#   Client 收到模型的 tool_call 后，发 tools/call 给 MCP Server 执行，把返回值塞回 ToolMessage。
# 2. Resources（资源 — 应用控制 / App-controlled）
#   本质：用 URI 标识的只读数据源，专门给模型喂背景上下文，不执行写操作（类比 HTTP GET）。
#   完整流程：
#   Client 调 resources/list 拿静态资源清单（如 db://warehouse/schema），或调 resources/templates/list 拿动态 URI 模板（如 logs://app/{date}）；
#   由宿主应用决定把哪些资源塞进上下文（比如用户在聊天框里 @ 引用了某个文件或某张表）；
#   Client 调 resources/read(uri) 读出文本/JSON/二进制内容拼进消息里。
#   还支持 resources/subscribe：资源内容更新时，Server 可以主动通知 Client 刷新。
# 3. Prompts（提示词模板 — 用户控制 / User-controlled）
#   本质：由 MCP Server 统一托管的标准话术/任务模板，让团队共享同一套最佳实践，不用每个前端各自硬编码 Prompt。
#   完整流程：
#   Client 调 prompts/list 拿到模板名、说明和参数列表（如 name: "metric_attribution", arguments: [region, month]）；
#   由用户主动选择触发（最常见的是聊天框里的斜杠命令 /metric_attribution）；
#   Client 调 prompts/get(name, arguments)，Server 在服务端渲染好参数（甚至顺手把相关 Resource 嵌进去），直接返回标准的 messages 列表，Client 拿来直接发给大模型。


# 在大模型眼里，本地工具和 MCP 工具一模一样（都是收一份 JSON Schema 清单，然后吐出 tool_calls）。 唯一区别就在你的 Agent 拿到 tool_calls 之后怎么执行：
#   本地工具：直接在本进程跑函数 tool.run(args) → 拿结果塞回 ToolMessage；
#   MCP 工具：通过 MCP 协议发 tools/call 给外部 MCP Server 跑 → 拿结果塞回 ToolMessage。
# 把项目部署成mcp server的意思就是 项目对外暴露出 list和call 供大模型选择

# MCP 支持两种主要的传输方式，分别适用于不同场景。
# 本地场景(就是本地项目部署成mcp server)用 stdio，远程场景用SSE, 不管哪种传输方式，底层消息格式统一用 JSON-RPC 2.0
# 远程场景现在推荐用 Streamable HTTP，Server 作为独立的 HTTP 服务部署，多个 Client 可以共享同一个 Server，适合团队统一管理工具服务。
# Streamable HTTP 是 MCP 新版规范用来取代老版 HTTP+SSE 的升级传输方式，它把 SSE 变成了“按需升级的可选项”：
#   快请求（如 tools/list）：服务端直接回普通 application/json，秒完释放；
#   慢请求 / 需实时推进度：服务端在同一次响应里把 Content-Type 升级成 text/event-stream（SSE） 流式推送，推完即断。
# 请求:
# {
#   "jsonrpc": "2.0",
#   "method": "add",
#   "params": {"a": 5, "b": 3},
#   "id": 1
# }
# 响应:
# {
#   "jsonrpc": "2.0",
#   "result": 8,
#   "id": 1
# }
# Agent 要接入一项工具能力,除了用MCP,还能用CLI
# 这个就是SKILL脚本,或者agent自己在命令行敲命令的意思

# 与A2A作出区分
# A2A 是 Google 发布的开放协议，专门解决多个 AI Agent 之间怎么互相通信协作的问题。
# A2A 的 3 个核心机制
# Agent Card（名片：/.well-known/agent.json）：每个 Agent 公开一张 JSON 名片，声明“我是谁、能干什么技能、认证方式”，方便别的 Agent 自动发现它。
# Task（有状态长任务）：别的 Agent 干活可能耗时很久，所以 A2A 围绕 Task 状态机流转（submitted → working → input-required → completed / failed），支持 SSE 流式进度 和 异步 Webhook 回调。
# Messages & Artifacts（多模态交互与产物）：协作双方可以互发文本/文件/结构化数据，最后交付结构化成品 Artifact。
# 发现的时候直接发普通 GET https://对方域名/.well-known/agent.json，拿到对方的 Agent Card
# 派活:
# 同步短任务：method: "tasks/send"（带 taskId + 用户消息），对方干完直接返回结果和成品 artifacts；
# 流式长任务：method: "tasks/sendSubscribe"，建立 SSE 长连接，对方边干边推送状态变化（working → input-required → completed）和中间产物。

# 重试配置
MAX_RETRIES = 3
RETRY_BASE_DELAY = 1.0  # 秒
RETRY_BACKOFF_FACTOR = 2.0

# 缓存（避免重复连接）
_cached_tools: List[BaseTool] | None = None
_cache_time: float = 0
CACHE_TTL = 300  # 5分钟缓存


async def load_mcp_tools(force_refresh: bool = False) -> List[BaseTool]:
    """
    异步加载 MCP 工具列表（带重试和缓存）.

    Args:
        force_refresh: 强制刷新缓存

    Returns:
        MCP 工具列表，连接失败时返回空列表
    """
    # 基于全局变量的模块级缓存
    global _cached_tools, _cache_time

    # 检查缓存
    if not force_refresh and _cached_tools is not None:
        if time.time() - _cache_time < CACHE_TTL:
            return _cached_tools

    mcp_logger.info(f"Connecting to MCP Server: {MCP_SSE_URL}")

    last_error = None
    for attempt in range(MAX_RETRIES):
        try:
            client = MultiServerMCPClient(
                {
                    "datamind": {
                        "url": MCP_SSE_URL,
                        "transport": "sse",
                    }
                }
            )

            tools = await client.get_tools()

            if tools:
                _cached_tools = tools
                _cache_time = time.time()
                mcp_logger.info(
                    f"Loaded {len(tools)} MCP tools: {[t.name for t in tools]}"
                )
                return tools
            else:
                mcp_logger.warning("MCP Server returned 0 tools")
                return []

        except Exception as e:
            last_error = e
            delay = RETRY_BASE_DELAY * (RETRY_BACKOFF_FACTOR ** attempt)
            mcp_logger.warning(
                f"MCP connection attempt {attempt + 1}/{MAX_RETRIES} failed: {e}. "
                f"Retrying in {delay:.1f}s..."
            )
            if attempt < MAX_RETRIES - 1:
                await asyncio.sleep(delay)

    mcp_logger.error(
        f"All {MAX_RETRIES} MCP connection attempts failed. Last error: {last_error}. "
        f"Agent will operate with built-in PostgreSQL / DuckDB OLAP tools."
    )
    return []

# 首先函数改成协程一定就是有利无弊吗?
# 我写成协程,里面同步的部分让他阻塞不就好了,能优化一点是一点?
# create_main_agent是用来组装工具,沙箱,中间件,模型,提示词的车间,里面调用create_deep_agent
# 首先create_main_agent里面有非常多的外部第三方工具,这些工具百分之八十都是同步操作
# 如果create_main_agent改成协程,那么FastAPI理所应当会什么都不管直接用await调用
# 但是他不知道里面有非常多的同步阻塞,这些同步工具会阻塞事件循环,假设卡死了1秒钟
# 这个期间内所有的http请求都在排队,有其他用户的 SSE 打字机流式输出瞬间全部卡顿停滞
# 所以我们应该显示告诉FastAPI把create_main_agent写成函数,让他用await asyncio.to_thread(create_main_agent)
# 把一个普通的同步阻塞函数，扔到后台的另一个线程里去执行，从而避免卡死当前的事件循环
# 事件循环里跑的协程，其内部每一步要么是 await 真正的异步 I/O，要么是极短的 CPU 计算。一旦出现长同步阻塞（哪怕 100ms 级、在高并发下），就得挪到线程/进程。
# 所以create_main_agent是同步函数,这就导致里面用不了await,所以需要一个同步包装
def load_mcp_tools_sync(force_refresh: bool = False) -> List[BaseTool]:
    """
    同步包装：加载 MCP 工具列表(不是数据同步的意思)

    处理各种事件循环状态：
    - 无事件循环 → asyncio.run()
    - 有运行中的事件循环 → ThreadPoolExecutor + asyncio.run()
    """
    # 根据当前代码运行在“无事件循环”还是“已有事件循环（FastAPI 运行中）”，做到了把协程转成同步阻塞返回
    # 当前load_mcp_tools_sync被调用在两个不同的上下文里
    # 1. 同步测试环境(函数内调用) 2. 异步测试环境(协程内调用)
    # 这个函数写成这样，在工业界叫做 “自适应双模包装器（Polymorphic Runner / Universal Wrapper）”：
    # 作者希望 load_mcp_tools_sync() 是一个万能工具函数

    # 先检查缓存
    global _cached_tools, _cache_time
    if not force_refresh and _cached_tools is not None:
        if time.time() - _cache_time < CACHE_TTL:
            return _cached_tools

    try:
        # 1. 检测当前线程有没有正在跑的事件循环
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None

    if loop and loop.is_running():
        # 场景 A：当前已经在异步环境（如 FastAPI 主线程中）
        # 如果是在 FastAPI 运行中，主线程里已经有一个现成的事件循环在跑了,
        # 此时如果你直接调 asyncio.run()，Python 会直接报致命错误:
        # 禁止在同一线程嵌套启动事件循环
        import concurrent.futures
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            # 1. 派单给一个全新的子线程
            future = pool.submit(asyncio.run, load_mcp_tools(force_refresh))
            # 2. 主线程在这里同步死等结果
            # future.result() 会阻塞调用它的线程
            return future.result(timeout=30)
    else:
        # 场景 B：当前在普通同步脚本/测试环境（没有事件循环）
        # asyncio.run() 是 Python 官方提供的标准桥梁。
        # 它在当前线程临时创建一个全新的事件循环，把你的协程 load_mcp_tools() 扔进去跑，当前线程一直阻塞等待，
        # 直到协程跑完并 return 结果，然后它自动把这个临时事件循环关闭销毁。
        return asyncio.run(load_mcp_tools(force_refresh))


def invalidate_cache():
    """清除工具缓存（MCP Server 重启后调用）"""
    global _cached_tools, _cache_time
    _cached_tools = None
    _cache_time = 0
    mcp_logger.info("MCP tools cache invalidated")
