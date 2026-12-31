"use client";

import { useState } from "react";
import {
  ChevronDown,
  ChevronRight,
  Wrench,
  Database,
  BarChart3,
  ShieldAlert,
  Brain,
  CheckCircle,
  Loader2,
} from "lucide-react";
import { ToolCallInfo } from "@/lib/types";

const BI_TOOL_LABELS: Record<string, { label: string; category: "data" | "chart" | "write" | "memory" }> = {
  inspect_schema_map: { label: "血缘图谱寻路 (Schema-Map)", category: "data" },
  execute_readonly_sql: { label: "执行只读 SQL (PostgreSQL)", category: "data" },
  query_duckdb_olap: { label: "向量化 OLAP 聚合 (DuckDB)", category: "data" },
  generate_echarts_schema: { label: "生成交互式 ECharts 图表", category: "chart" },
  submit_heavy_analytics_job: { label: "提交沙箱统计/预测任务", category: "chart" },
  execute_writeback_sql: { label: "业务库写回 SQL (HITL)", category: "write" },
  export_sensitive_data: { label: "导出敏感宽表 (HITL)", category: "write" },
  trigger_etl_pipeline: { label: "触发 ETL 回写任务 (HITL)", category: "write" },
  read_memory: { label: "检索长期记忆 (COLD)", category: "memory" },
  remember: { label: "写入业务口径/偏好记忆", category: "memory" },
  forget_memory: { label: "遗忘/撤销历史记忆", category: "memory" },
  read_skill: { label: "按需读取分析 SOP 技能", category: "memory" },
  write_todos: { label: "更新任务规划清单", category: "memory" },
  task: { label: "委派专家子 Agent", category: "memory" },
  GraderResponse: { label: "Harness 独立质检打分 (Grader)", category: "memory" },
};

interface Props {
  toolCall: ToolCallInfo;
}

export default function ToolCallDisplay({ toolCall }: Props) {
  const [expanded, setExpanded] = useState(false);
  const meta = BI_TOOL_LABELS[toolCall.name];
  const isHighlight = Boolean(meta);

  const statusIcon =
    toolCall.status === "running" ? (
      <Loader2 size={13} className="text-blue-500 animate-spin" />
    ) : (
      <CheckCircle size={13} className="text-green-500" />
    );

  const renderIcon = () => {
    if (!meta) return <Wrench size={13} className="text-gray-500" />;
    if (meta.category === "data") return <Database size={13} className="text-blue-600" />;
    if (meta.category === "chart") return <BarChart3 size={13} className="text-indigo-600" />;
    if (meta.category === "write") return <ShieldAlert size={13} className="text-amber-600" />;
    return <Brain size={13} className="text-sky-600" />;
  };

  return (
    <div
      className={`my-1.5 border rounded-lg overflow-hidden text-xs ${
        isHighlight ? "border-blue-200/80 bg-blue-50/20" : "border-gray-200"
      }`}
    >
      <button
        onClick={() => setExpanded(!expanded)}
        className={`w-full flex items-center gap-2 px-3 py-2 transition-colors ${
          isHighlight ? "bg-blue-50/60 hover:bg-blue-100/60" : "bg-gray-50 hover:bg-gray-100"
        }`}
      >
        {expanded ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
        {renderIcon()}
        <span className={`font-medium ${isHighlight ? "text-blue-900" : "text-gray-700"}`}>
          {meta ? meta.label : toolCall.name}
        </span>
        <span className="ml-auto">{statusIcon}</span>
      </button>

      {expanded && (
        <div className="px-3 py-2 space-y-2 border-t border-gray-100 bg-white">
          {toolCall.args && (
            <div>
              <span className="text-gray-400 font-medium">参数:</span>
              <pre className="mt-1 p-2 bg-gray-900 text-gray-100 rounded text-[11px] overflow-x-auto whitespace-pre-wrap">
                {formatJSON(toolCall.args)}
              </pre>
            </div>
          )}
          {toolCall.result && (
            <div>
              <span className="text-gray-400 font-medium">结果:</span>
              <pre className="mt-1 p-2 bg-gray-900 text-gray-100 rounded text-[11px] overflow-x-auto whitespace-pre-wrap max-h-48 overflow-y-auto">
                {formatJSON(toolCall.result)}
              </pre>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

function formatJSON(str: string): string {
  try {
    return JSON.stringify(JSON.parse(str), null, 2);
  } catch {
    return str;
  }
}
