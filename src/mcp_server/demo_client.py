"""
MCP Client 演示脚本：直观演示如何向外部 MCP Server 请求 Tools / Resources / Prompts 三大原语。

运行方式：
1. 先启动 MCP Server：
   .\.venv\Scripts\python.exe src\mcp_server\server_main.py
2. 再运行本客户端演示：
   .\.venv\Scripts\python.exe src\mcp_server\demo_client.py
"""
import asyncio
from mcp import ClientSession
from mcp.client.sse import sse_client

MCP_SSE_URL = "http://localhost:9000/sse"


async def main():
    async with sse_client(MCP_SSE_URL) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            # 0. MCP 握手初始化
            await session.initialize()
            print("✅ MCP 握手成功！\n")

            # 1. Tools：tools/list -> tools/call
            tools_res = await session.list_tools()
            print("【1. Tools 列表】:", [t.name for t in tools_res.tools])
            call_res = await session.call_tool(
                "fetch_external_kpi_benchmark",
                arguments={"industry": "manufacturing"},
            )
            print("【1. tools/call 返回】:\n", call_res.content[0].text, "\n")

            # 2. Resources：resources/list -> resources/read
            res_list = await session.list_resources()
            print("【2. Resources 列表】:", [str(r.uri) for r in res_list.resources])
            read_res = await session.read_resource("datamind://benchmarks/manufacturing")
            print("【2. resources/read 返回】:\n", read_res.contents[0].text, "\n")

            # 3. Prompts：prompts/list -> prompts/get
            prompts_res = await session.list_prompts()
            print("【3. Prompts 列表】:", [p.name for p in prompts_res.prompts])
            prompt_res = await session.get_prompt(
                "kpi_benchmark_review",
                arguments={"region": "华东", "industry": "manufacturing"},
            )
            print("【3. prompts/get 返回】:\n", prompt_res.messages[0].content.text)


if __name__ == "__main__":
    asyncio.run(main())
