"use client";

import { useMemo } from "react";
import { AlertTriangle, Check, ShieldCheck, X } from "lucide-react";
import { InterruptData } from "@/lib/types";
import { buildResume, parseApproval } from "@/lib/approval-view";

interface Props {
  data: InterruptData;
  onResume: (resume: Record<string, unknown>) => void;
}

const RISK_CLASS: Record<string, string> = {
  high: "bg-red-100 text-red-700",
  medium: "bg-amber-100 text-amber-800",
  low: "bg-slate-100 text-slate-600",
};

export default function ApprovalCard({ data, onResume }: Props) {
  const view = useMemo(() => parseApproval(data), [data]);

  return (
    <div className="mx-6 mb-3 animate-fade-in">
      <div className="max-w-3xl mx-auto border border-blue-200 bg-blue-50 rounded-xl p-4">
        <div className="flex items-center gap-2 mb-3">
          <ShieldCheck size={16} className="text-blue-600" />
          <span className="text-sm font-medium text-blue-800">高危操作人工审批（HITL）</span>
        </div>

        <div className="mb-3 flex items-start gap-2 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-900">
          <AlertTriangle size={14} className="mt-0.5 shrink-0" />
          <span>{view.hint}</span>
        </div>

        {view.actions.map((action, actionIndex) => (
          <div
            key={`${action.toolName}-${actionIndex}`}
            className="mb-4 rounded-lg border border-blue-100 bg-white/90 p-3"
          >
            <div className="mb-2 flex flex-wrap items-center gap-2 text-xs">
              <span className="font-medium text-gray-800">{action.toolLabel}</span>
              <code className="px-1.5 py-0.5 rounded bg-gray-100 text-gray-600 text-[10px]">
                {action.toolName}
              </code>
              {action.riskLabel && (
                <span className={`rounded px-1.5 py-0.5 text-[10px] font-medium ${RISK_CLASS[action.riskLevel] || RISK_CLASS.high}`}>
                  {action.riskLabel}
                </span>
              )}
            </div>

            {action.fields.length > 0 && (
              <div className="space-y-2 text-xs">
                {action.fields.map((field) => (
                  <div key={field.label}>
                    <div className="text-gray-400 mb-0.5">{field.label}</div>
                    {field.isCode ? (
                      <pre className="p-2.5 rounded-lg bg-gray-900 text-gray-100 text-[11px] font-mono overflow-x-auto whitespace-pre-wrap">
                        {field.value}
                      </pre>
                    ) : (
                      <div className="text-gray-800">{field.value}</div>
                    )}
                  </div>
                ))}
              </div>
            )}
          </div>
        ))}

        <div className="flex gap-3">
          <button
            onClick={() => onResume(buildResume(view, "approve"))}
            className="flex items-center gap-1.5 px-4 py-2 bg-green-600 hover:bg-green-700 text-white text-sm font-medium rounded-lg transition-colors"
          >
            <Check size={14} />
            批准执行
          </button>
          <button
            onClick={() => onResume(buildResume(view, "reject"))}
            className="flex items-center gap-1.5 px-4 py-2 bg-red-500 hover:bg-red-600 text-white text-sm font-medium rounded-lg transition-colors"
          >
            <X size={14} />
            拒绝
          </button>
        </div>
      </div>
    </div>
  );
}
