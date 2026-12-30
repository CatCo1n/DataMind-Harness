"use client";

import { useMemo } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { Bot, User } from "lucide-react";
import { ChatMessage, ChartComponentData } from "@/lib/types";
import ToolCallDisplay from "./ToolCallDisplay";
import StreamingText from "./StreamingText";
import InteractiveChartCard from "./InteractiveChartCard";
import ReviewResultCard from "./ReviewResultCard";

const SUBAGENT_LABELS: Record<string, string> = {
  "schema-engineer": "数仓取数与血缘专家 (schema-engineer)",
  "python-scientist": "沙箱数据科学专家 (python-scientist)",
  "report-narrator": "商业洞察报告专家 (report-narrator)",
};

const ECHARTS_BLOCK_RE = /```(?:json)?\s*\n([\s\S]*?"component"\s*:\s*"InteractiveECharts"[\s\S]*?)\n```/g;

function extractChartsAndCleanContent(message: ChatMessage): {
  charts: ChartComponentData[];
  cleanContent: string;
} {
  const charts: ChartComponentData[] = [...(message.charts || [])];
  const seenTitles = new Set(charts.map((c) => `${c.title}::${c.chart_type}`));

  const tryAdd = (raw: unknown) => {
    if (!raw || typeof raw !== "object") return;
    const obj = raw as Record<string, unknown>;
    if (obj.component !== "InteractiveECharts" || !obj.echarts_option) return;
    const key = `${String(obj.title || "")}::${String(obj.chart_type || "")}`;
    if (seenTitles.has(key)) return;
    seenTitles.add(key);
    charts.push(obj as unknown as ChartComponentData);
  };

  // 1. 兼容旧历史记录：从 toolCalls 结果中恢复 generate_echarts_schema 图表
  if (charts.length === 0 && message.toolCalls?.length) {
    for (const tc of message.toolCalls) {
      if (tc.name === "generate_echarts_schema" && tc.result) {
        try {
          tryAdd(JSON.parse(tc.result));
        } catch {
          // ignore truncated tool result
        }
      }
    }
  }

  // 2. 从正文 ```json ... ``` 块中提取 InteractiveECharts 并剔除原始 JSON 噪音
  let cleanContent = message.content || "";
  cleanContent = cleanContent.replace(ECHARTS_BLOCK_RE, (fullMatch, jsonBody: string) => {
    try {
      const parsed = JSON.parse(jsonBody.trim());
      if (parsed && parsed.component === "InteractiveECharts") {
        tryAdd(parsed);
        return "";
      }
    } catch {
      // keep raw text if invalid JSON
    }
    return fullMatch;
  });

  return { charts, cleanContent: cleanContent.trim() };
}

interface Props {
  message: ChatMessage;
  isStreaming?: boolean;
  showToolCalls?: boolean;
  onDrilldown?: (prompt: string) => void;
}

export default function MessageBubble({
  message,
  isStreaming,
  showToolCalls = true,
  onDrilldown,
}: Props) {
  const isUser = message.role === "user";
  const { charts, cleanContent } = useMemo(
    () => (isUser ? { charts: [], cleanContent: message.content } : extractChartsAndCleanContent(message)),
    [isUser, message]
  );

  return (
    <div
      className={`flex gap-3 animate-fade-in ${isUser ? "justify-end" : "justify-start"}`}
    >
      {!isUser && (
        <div className="w-8 h-8 rounded-full bg-blue-100 flex items-center justify-center shrink-0 mt-1">
          <Bot size={16} className="text-blue-600" />
        </div>
      )}

      <div
        className={`max-w-[78%] rounded-2xl px-4 py-3 ${
          isUser
            ? "bg-[#2563EB] text-white rounded-br-md"
            : "bg-white border border-gray-200 text-gray-800 rounded-bl-md shadow-sm"
        }`}
      >
        {/* 工具调用展示 */}
        {!isUser && showToolCalls && message.toolCalls && message.toolCalls.length > 0 && (
          <div className="mb-2">
            {message.toolCalls.map((tc) => (
              <ToolCallDisplay key={tc.id} toolCall={tc} />
            ))}
          </div>
        )}

        {/* Generative UI 交互式 ECharts 图表 */}
        {!isUser && charts.length > 0 && (
          <div className="mb-2">
            {charts.map((chart, idx) => (
              <InteractiveChartCard
                key={`${chart.title}-${idx}`}
                chart={chart}
                onDrilldown={onDrilldown}
              />
            ))}
          </div>
        )}

        {/* 消息内容 */}
        {isUser ? (
          <p className="text-sm whitespace-pre-wrap">{message.content}</p>
        ) : isStreaming && !cleanContent ? (
          <StreamingText text="" />
        ) : isStreaming ? (
          <div className="text-sm markdown-body">
            <StreamingText text={cleanContent} />
          </div>
        ) : (
          <div className="text-sm markdown-body">
            <ReactMarkdown
              remarkPlugins={[remarkGfm]}
              components={{
                table: ({ children }) => (
                  <div className="my-2.5 overflow-x-auto rounded-lg border border-gray-200">
                    <table className="min-w-full border-collapse text-xs">{children}</table>
                  </div>
                ),
                thead: ({ children }) => (
                  <thead className="bg-slate-50 text-gray-700">{children}</thead>
                ),
                th: ({ children }) => (
                  <th className="border-b border-gray-200 px-3 py-2 text-left font-semibold whitespace-nowrap">
                    {children}
                  </th>
                ),
                td: ({ children }) => (
                  <td className="border-b border-gray-100 px-3 py-1.5 text-gray-700 whitespace-nowrap">
                    {children}
                  </td>
                ),
              }}
            >
              {cleanContent}
            </ReactMarkdown>
          </div>
        )}

        {/* Harness 独立质检报告卡 */}
        {!isUser && message.reviewResult && (
          <ReviewResultCard review={message.reviewResult} />
        )}

        {/* 子 Agent 来源标识 */}
        {!isUser && message.source && message.source !== "main" && (
          <div className="mt-2 pt-1.5 border-t border-gray-100">
            <span className="text-[10px] text-gray-400">
              来自: {SUBAGENT_LABELS[message.source] || message.source}
            </span>
          </div>
        )}
      </div>

      {isUser && (
        <div className="w-8 h-8 rounded-full bg-gray-200 flex items-center justify-center shrink-0 mt-1">
          <User size={16} className="text-gray-600" />
        </div>
      )}
    </div>
  );
}
