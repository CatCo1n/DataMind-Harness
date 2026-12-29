"use client";

import { CapabilityCard } from "@/lib/types";
import CapabilityCardComponent from "@/components/common/CapabilityCard";

const CARDS: CapabilityCard[] = [
  {
    icon: "🕸️",
    title: "血缘寻路与多表取数",
    description: "基于 PageRank 血缘图谱自动定位核心表与最短 JOIN 路径，精准生成只读 SQL",
    prompt: "查一下哪个供应商带来的毛利最高，列出前 5 名及对应销售额与毛利率",
  },
  {
    icon: "📉",
    title: "净利率异动归因",
    description: "按区域、品类、供应商三正交维度自动下钻，定位退货率与净利率波动根因",
    prompt: "帮我分析近期各区域净利率与退货率的异动原因，找出退货金额最高的供应商与缺陷类型",
  },
  {
    icon: "📊",
    title: "交互式图表生成",
    description: "通过 DuckDB OLAP 聚合与 Generative UI 输出可缩放、可点击下钻的 ECharts 图表",
    prompt: "统计各商品品类的销售额与毛利对比，生成交互式柱状图并给出结构优化建议",
  },
  {
    icon: "🛡️",
    title: "高危写回与审批",
    description: "对业务库写回与敏感导出自动触发 SQL 安全门禁与 HITL 人工审批拦截",
    prompt: "找出退货率最高的问题供应商，并准备一条写回 SQL 将其标记为重点复核状态（需经我审批）",
  },
];

interface Props {
  onPromptClick: (prompt: string) => void;
}

export default function WelcomeScreen({ onPromptClick }: Props) {
  return (
    <div className="flex-1 flex flex-col items-center justify-center px-8">
      <div className="max-w-2xl w-full text-center">
        <h1 className="text-2xl font-bold text-gray-900 mb-2">
          DataMind-Harness 智能 BI 决策工作台
        </h1>
        <p className="text-sm text-gray-500 mb-8">
          集成 Schema-Map 血缘寻路、NL2SQL 安全门禁、DuckDB OLAP 与交互式可视化的自愈型数据科学 Agent
        </p>

        <div className="grid grid-cols-2 gap-4">
          {CARDS.map((card) => (
            <CapabilityCardComponent
              key={card.title}
              card={card}
              onClick={onPromptClick}
            />
          ))}
        </div>
      </div>
    </div>
  );
}
