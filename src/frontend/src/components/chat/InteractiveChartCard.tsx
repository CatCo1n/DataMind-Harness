"use client";

import { useEffect, useRef } from "react";
import * as echarts from "echarts";
import { BarChart3, Sparkles } from "lucide-react";
import { ChartComponentData } from "@/lib/types";

interface Props {
  chart: ChartComponentData;
  onDrilldown?: (prompt: string) => void;
}

export default function InteractiveChartCard({ chart, onDrilldown }: Props) {
  const containerRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;

    const instance = echarts.init(el);
    const baseOption = chart.echarts_option || {};

    // Clean null axes/legend and normalize legacy pie series (flat number array -> {name, value}[])
    const option: Record<string, unknown> = {
      color: ["#2563EB", "#0EA5E9", "#10B981", "#F59E0B", "#8B5CF6", "#EC4899"],
      grid: { left: 48, right: 24, top: 52, bottom: 36, containLabel: true },
      ...baseOption,
    };
    if (option.xAxis === null) delete option.xAxis;
    if (option.yAxis === null) delete option.yAxis;
    if (option.legend === null) delete option.legend;

    if (chart.chart_type === "pie" && Array.isArray(option.series)) {
      const dims = chart.dataset?.dimensions || [];
      const rows = chart.dataset?.source || [];
      const xKey = dims[0] || "label";
      const yKey = dims[1] || "value";
      option.series = option.series.map((s) => {
        if (!s || typeof s !== "object") return s;
        const seriesObj = { ...(s as Record<string, unknown>) };
        const rawData = seriesObj.data;
        if (
          Array.isArray(rawData) &&
          rawData.length > 0 &&
          typeof rawData[0] !== "object" &&
          rows.length === rawData.length
        ) {
          seriesObj.data = rows.map((r, i) => ({
            name: String(r[xKey] ?? `项${i + 1}`),
            value: r[yKey] ?? rawData[i],
          }));
        }
        if (!seriesObj.label) {
          seriesObj.label = { formatter: "{b}: {d}%" };
        }
        if (!seriesObj.radius) {
          seriesObj.radius = ["36%", "64%"];
        }
        return seriesObj;
      });
      if (!option.legend) {
        option.legend = { bottom: 4 };
      }
    }

    instance.setOption(option);

    const handleClick = (params: { name?: string }) => {
      if (onDrilldown && params?.name) {
        onDrilldown(`请下钻分析「${chart.title}」中「${params.name}」的底层明细与异常根因`);
      }
    };
    instance.on("click", handleClick);

    const resizeObserver = new ResizeObserver(() => {
      instance.resize();
    });
    resizeObserver.observe(el);

    return () => {
      instance.off("click", handleClick);
      resizeObserver.disconnect();
      instance.dispose();
    };
  }, [chart, onDrilldown]);

  return (
    <div className="my-3 rounded-xl border border-blue-100 bg-white overflow-hidden shadow-sm">
      <div className="flex items-center justify-between px-3.5 py-2 bg-blue-50/60 border-b border-blue-100">
        <div className="flex items-center gap-2 text-xs font-medium text-blue-800">
          <BarChart3 size={14} className="text-blue-600" />
          <span>{chart.title || "交互式图表"}</span>
          <span className="px-1.5 py-0.5 rounded bg-blue-100/80 text-blue-700 text-[10px] uppercase">
            {chart.chart_type}
          </span>
        </div>
        {onDrilldown && chart.drilldown?.target_intent && (
          <button
            onClick={() => onDrilldown(chart.drilldown!.target_intent!)}
            className="flex items-center gap-1 px-2 py-1 rounded-md bg-white hover:bg-blue-50 border border-blue-200 text-[11px] text-blue-700 transition-colors"
            title="一键下钻分析"
          >
            <Sparkles size={11} />
            <span>一键下钻</span>
          </button>
        )}
      </div>
      <div ref={containerRef} className="w-full h-[300px] p-2" />
    </div>
  );
}
