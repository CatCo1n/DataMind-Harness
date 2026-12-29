"use client";

import { BarChart3 } from "lucide-react";

export default function Logo() {
  return (
    <div className="flex items-center gap-3 px-4 py-5">
      <div className="w-9 h-9 rounded-lg bg-[#2563EB] flex items-center justify-center shadow-sm shadow-blue-200">
        <BarChart3 size={18} className="text-white" />
      </div>
      <div className="flex flex-col">
        <span className="text-sm font-semibold text-gray-900">DataMind-Harness</span>
        <span className="text-[11px] text-gray-400">智能 BI 与数据科学 Agent</span>
      </div>
    </div>
  );
}
