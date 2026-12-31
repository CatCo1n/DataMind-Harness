"use client";

import { useState } from "react";
import { CheckCircle2, AlertTriangle, ChevronDown, ChevronRight, ShieldCheck } from "lucide-react";
import { ReviewResultData } from "@/lib/types";

interface Props {
  review: ReviewResultData;
}

const VERDICT_META: Record<string, { label: string; badgeClass: string; borderClass: string }> = {
  satisfied: {
    label: "质检通过",
    badgeClass: "bg-green-100 text-green-700",
    borderClass: "border-green-200 bg-green-50/40",
  },
  needs_revision: {
    label: "打回修订",
    badgeClass: "bg-amber-100 text-amber-800",
    borderClass: "border-amber-200 bg-amber-50/40",
  },
  failed: {
    label: "质检未通过",
    badgeClass: "bg-red-100 text-red-700",
    borderClass: "border-red-200 bg-red-50/40",
  },
  max_iterations_reached: {
    label: "达到重试上限",
    badgeClass: "bg-amber-100 text-amber-800",
    borderClass: "border-amber-200 bg-amber-50/40",
  },
};

export default function ReviewResultCard({ review }: Props) {
  const [expanded, setExpanded] = useState(false);
  const meta = VERDICT_META[review.verdict] || {
    label: review.verdict || "已评审",
    badgeClass: "bg-slate-100 text-slate-700",
    borderClass: "border-gray-200 bg-gray-50/60",
  };
  const criteria = review.criteria || [];

  return (
    <div className={`mt-2.5 rounded-lg border text-xs overflow-hidden ${meta.borderClass}`}>
      <button
        onClick={() => setExpanded(!expanded)}
        className="w-full flex items-center gap-2 px-3 py-2 text-left hover:bg-white/50 transition-colors"
      >
        {expanded ? <ChevronDown size={13} className="text-gray-500" /> : <ChevronRight size={13} className="text-gray-500" />}
        <ShieldCheck size={13} className="text-blue-600" />
        <span className="font-medium text-gray-700">Harness 独立质检</span>
        <span className={`px-1.5 py-0.5 rounded text-[10px] font-medium ${meta.badgeClass}`}>
          {meta.label}
        </span>
        {typeof review.iteration === "number" && review.iteration > 0 && (
          <span className="text-[10px] text-gray-400">第 {review.iteration} 轮</span>
        )}
      </button>

      {expanded && (
        <div className="px-3 pb-2.5 pt-1 border-t border-gray-100 bg-white/70 space-y-1.5">
          {review.explanation && (
            <p className="text-gray-600 leading-relaxed">{review.explanation}</p>
          )}
          {criteria.length > 0 && (
            <ul className="space-y-1 pt-1">
              {criteria.map((c, idx) => (
                <li key={idx} className="flex items-start gap-1.5">
                  {c.passed ? (
                    <CheckCircle2 size={13} className="text-green-600 mt-0.5 shrink-0" />
                  ) : (
                    <AlertTriangle size={13} className="text-amber-600 mt-0.5 shrink-0" />
                  )}
                  <div className="text-gray-700">
                    <span className="font-medium">{c.name || `检查项 ${idx + 1}`}</span>
                    {(c.gap || c.reason) && (
                      <span className="text-gray-500"> — {c.gap || c.reason}</span>
                    )}
                  </div>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </div>
  );
}
