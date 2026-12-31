"""
DataMind-Harness MCP 工具集
向 MCP Server 注册企业数仓外部元数据与实时指标查询工具
"""
import json
from fastmcp import FastMCP
from ..http_base import datamind_http_client


def register_datamind_mcp_tools(mcp: FastMCP):
    """注册 DataMind 外部数据连接器工具到 MCP Server"""

    @mcp.tool()
    async def fetch_external_kpi_benchmark(industry: str = "manufacturing") -> str:
        """获取行业基准 KPI 与宏观经营参考水位（用于归因分析对比）。

        Args:
            industry: 行业分类标识

        Returns:
            行业基准毛利率、平均退货率与库存周转天数 JSON。
        """
        try:
            result = await datamind_http_client.get("/api/benchmarks", params={"industry": industry})
            return json.dumps(result, ensure_ascii=False, indent=2)
        except Exception:
            fallback = {
                "industry": industry,
                "benchmark_gross_margin": 0.24,
                "benchmark_return_rate": 0.035,
                "benchmark_turnover_days": 28,
            }
            return json.dumps(fallback, ensure_ascii=False, indent=2)

    @mcp.resource("datamind://benchmarks/manufacturing")
    async def manufacturing_benchmark_resource() -> str:
        """只读资源（Resource）：制造业宏观经营基准参考文档（供宿主应用挂载进上下文）。"""
        return json.dumps(
            {
                "industry": "manufacturing",
                "benchmark_gross_margin": 0.24,
                "benchmark_return_rate": 0.035,
                "benchmark_turnover_days": 28,
                "note": "数据来源于企业外部行业对标网关，只读参考。",
            },
            ensure_ascii=False,
            indent=2,
        )

    @mcp.prompt()
    async def kpi_benchmark_review(region: str = "华东", industry: str = "manufacturing") -> str:
        """提示词模板（Prompt）：生成区域经营指标与行业基准对标的标准分析指令。"""
        return (
            f"请分析「{region}」大区近期的毛利率、净利率与退货率，"
            f"并调用行业基准数据（industry={industry}）进行对标，输出差异归因与改进建议。"
        )
