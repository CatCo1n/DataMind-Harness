"use client";

import { useEffect, useMemo, useState } from "react";
import { Database, GitBranch, Search, X, RefreshCw, Sparkles } from "lucide-react";
import { getSchemaOverview } from "@/lib/api";
import { SchemaOverview } from "@/lib/types";

interface Props {
  open: boolean;
  onClose: () => void;
  onAskTable?: (prompt: string) => void;
}

export default function SchemaDrawer({ open, onClose, onAskTable }: Props) {
  const [data, setData] = useState<SchemaOverview | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [query, setQuery] = useState("");
  const [tab, setTab] = useState<"tables" | "edges">("tables");

  const load = async () => {
    setLoading(true);
    setError("");
    try {
      const overview = await getSchemaOverview();
      setData(overview);
    } catch (err) {
      setError(err instanceof Error ? err.message : "加载数仓血缘失败");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (open && !data && !loading) {
      void load();
    }
  }, [open, data, loading]);

  const filteredTables = useMemo(() => {
    if (!data) return [];
    const q = query.trim().toLowerCase();
    if (!q) return data.tables;
    return data.tables.filter(
      (t) =>
        t.name.toLowerCase().includes(q) ||
        t.description.toLowerCase().includes(q) ||
        t.synonyms.some((s) => s.toLowerCase().includes(q)) ||
        t.columns.some((c) => c.toLowerCase().includes(q))
    );
  }, [data, query]);

  const filteredEdges = useMemo(() => {
    if (!data) return [];
    const q = query.trim().toLowerCase();
    if (!q) return data.edges;
    return data.edges.filter(
      (e) =>
        e.left_table.toLowerCase().includes(q) ||
        e.right_table.toLowerCase().includes(q) ||
        e.left_col.toLowerCase().includes(q) ||
        e.right_col.toLowerCase().includes(q)
    );
  }, [data, query]);

  if (!open) return null;

  return (
    <div className="fixed inset-0 z-50 flex justify-end bg-black/25 backdrop-blur-[1px]">
      <div className="w-full max-w-xl h-full bg-white shadow-2xl flex flex-col border-l border-gray-200">
        {/* 顶栏 */}
        <div className="flex items-center justify-between px-5 py-4 border-b border-gray-100">
          <div className="flex items-center gap-2.5">
            <div className="w-8 h-8 rounded-lg bg-blue-50 flex items-center justify-center">
              <Database size={16} className="text-blue-600" />
            </div>
            <div>
              <h2 className="text-sm font-semibold text-gray-900">数仓血缘图谱（Schema-Map）</h2>
              <p className="text-[11px] text-gray-400">
                {data
                  ? `${data.table_count} 张业务表 · ${data.edge_count} 条血缘关联边`
                  : "PostgreSQL 16 + Qdrant 混合召回"}
              </p>
            </div>
          </div>
          <div className="flex items-center gap-1.5">
            <button
              onClick={load}
              disabled={loading}
              className="p-1.5 rounded-lg hover:bg-gray-100 text-gray-500 transition-colors"
              title="刷新"
            >
              <RefreshCw size={15} className={loading ? "animate-spin" : ""} />
            </button>
            <button
              onClick={onClose}
              className="p-1.5 rounded-lg hover:bg-gray-100 text-gray-500 transition-colors"
              title="关闭"
            >
              <X size={16} />
            </button>
          </div>
        </div>

        {/* 搜索与 Tab */}
        <div className="px-5 py-3 border-b border-gray-100 space-y-2.5 bg-gray-50/50">
          <div className="relative">
            <Search size={14} className="absolute left-3 top-1/2 -translate-y-1/2 text-gray-400" />
            <input
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="搜索表名、字段名、业务同义词..."
              className="w-full pl-8 pr-3 py-1.5 text-xs bg-white border border-gray-200 rounded-lg outline-none focus:border-blue-400"
            />
          </div>
          <div className="flex gap-2">
            <button
              onClick={() => setTab("tables")}
              className={`px-3 py-1 rounded-md text-xs font-medium transition-colors ${
                tab === "tables"
                  ? "bg-blue-600 text-white"
                  : "bg-white border border-gray-200 text-gray-600 hover:bg-gray-50"
              }`}
            >
              数仓表 ({filteredTables.length})
            </button>
            <button
              onClick={() => setTab("edges")}
              className={`px-3 py-1 rounded-md text-xs font-medium transition-colors ${
                tab === "edges"
                  ? "bg-blue-600 text-white"
                  : "bg-white border border-gray-200 text-gray-600 hover:bg-gray-50"
              }`}
            >
              血缘边 ({filteredEdges.length})
            </button>
          </div>
        </div>

        {/* 主体列表 */}
        <div className="flex-1 overflow-y-auto px-5 py-3 space-y-2.5">
          {error && (
            <div className="p-3 rounded-lg bg-red-50 border border-red-200 text-xs text-red-700">
              {error}
            </div>
          )}

          {loading && !data && (
            <div className="py-12 text-center text-xs text-gray-400">正在加载数仓血缘图谱…</div>
          )}

          {!loading && tab === "tables" && filteredTables.map((t) => (
            <div
              key={t.name}
              className="p-3 rounded-xl border border-gray-200 bg-white hover:border-blue-200 transition-colors"
            >
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-2 min-w-0">
                  <code className="text-xs font-semibold text-blue-700 bg-blue-50 px-1.5 py-0.5 rounded">
                    {t.name}
                  </code>
                  <span className="text-[10px] text-gray-400">{t.column_count} 列</span>
                </div>
                {onAskTable && (
                  <button
                    onClick={() => {
                      onAskTable(`请帮我分析 ${t.name} 的核心业务指标与分布情况`);
                      onClose();
                    }}
                    className="flex items-center gap-1 text-[11px] text-blue-600 hover:text-blue-700 shrink-0"
                  >
                    <Sparkles size={11} />
                    <span>分析此表</span>
                  </button>
                )}
              </div>
              {t.description && (
                <p className="mt-1.5 text-xs text-gray-600">{t.description}</p>
              )}
              {t.columns.length > 0 && (
                <div className="mt-2 flex flex-wrap gap-1">
                  {t.columns.map((c) => (
                    <span
                      key={c}
                      className="px-1.5 py-0.5 rounded bg-gray-100 text-gray-600 text-[10px] font-mono"
                    >
                      {c}
                    </span>
                  ))}
                </div>
              )}
            </div>
          ))}

          {!loading && tab === "edges" && filteredEdges.map((e, idx) => (
            <div
              key={`${e.left_table}-${e.left_col}-${e.right_table}-${idx}`}
              className="p-3 rounded-xl border border-gray-200 bg-white text-xs flex items-center justify-between gap-2"
            >
              <div className="flex items-center gap-1.5 min-w-0 flex-wrap font-mono text-[11px]">
                <GitBranch size={13} className="text-blue-500 shrink-0" />
                <span className="text-gray-800">{e.left_table}.{e.left_col}</span>
                <span className="text-gray-400">=</span>
                <span className="text-gray-800">{e.right_table}.{e.right_col}</span>
              </div>
              <span className="shrink-0 px-1.5 py-0.5 rounded bg-blue-50 text-blue-700 text-[10px]">
                {e.source} · ×{e.verified_count}
              </span>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}
