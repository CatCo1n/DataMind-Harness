"use client";

import { useCallback, useEffect, useState } from "react";
import {
  Brain,
  BookOpen,
  History,
  Plus,
  Pencil,
  Trash2,
  X,
  RefreshCw,
  Check,
  Sparkles,
  Info,
} from "lucide-react";
import {
  createMemory,
  deleteMemory,
  getCurrentUser,
  getMemories,
  updateMemory,
} from "@/lib/api";
import { MemoryItemRecord, MemoryListResponse, MemoryType } from "@/lib/types";

interface Props {
  open: boolean;
  onClose: () => void;
}

const TAB_META: Record<
  MemoryType,
  {
    title: string;
    shortTitle: string;
    badge: string;
    badgeClass: string;
    description: string;
    placeholder: string;
    editable: boolean;
  }
> = {
  semantic: {
    title: "偏好与口径（语义记忆）",
    shortTitle: "偏好与口径",
    badge: "WARM 常驻 · 每轮自动生效",
    badgeClass: "bg-sky-50 text-sky-700 border-sky-200",
    description:
      "记录「是什么 / 我的习惯」，例如默认图表、币种或业务指标定义。新增时会自动做语义冲突消解，固定偏好自动与正则管线去重。",
    placeholder: "例如：净利率计算必须扣除退货金额和运费 / 以后默认用折线图",
    editable: true,
  },
  procedural: {
    title: "分析经验与 SOP（程序记忆）",
    shortTitle: "经验与 SOP",
    badge: "COLD 按需 · 同类任务检索",
    badgeClass: "bg-indigo-50 text-indigo-700 border-indigo-200",
    description:
      "记录「怎么做 / 避坑步骤」，不会常驻占用提示词，仅在 Agent 调用 read_memory 遇到同类任务时按需召回。",
    placeholder: "例如：核算上海仓库存前，必须先查未审批订单并扣减在途数量",
    editable: true,
  },
  episodic: {
    title: "历史任务归档（情节记忆）",
    shortTitle: "任务归档",
    badge: "自动归档 · 7 天内常驻",
    badgeClass: "bg-amber-50 text-amber-700 border-amber-200",
    description:
      "记录「做过什么」，由系统在每轮对话结束时按会话自动摘要归档（只读，不可手动添加，可随时软失效移除）。",
    placeholder: "",
    editable: false,
  },
};

const STABLE_LABELS: Record<string, string> = {
  preferred_chart_type: "图表类型偏好",
  preferred_output: "输出格式偏好",
  preferred_currency: "计价货币偏好",
  preferred_language: "回复语言偏好",
};

function formatDate(iso: string): string {
  if (!iso) return "";
  return iso.slice(0, 16).replace("T", " ");
}

function getCardTitle(item: MemoryItemRecord): string {
  if (item.type === "semantic") {
    if (STABLE_LABELS[item.key]) return STABLE_LABELS[item.key];
    return "业务口径 / 自定义";
  }
  if (item.type === "procedural") {
    const scene = item.summary || item.key;
    if (scene && scene !== item.content) return `适用场景：${scene}`;
    return "经验 / SOP";
  }
  const stamp = formatDate(item.updated_at || item.created_at);
  return stamp ? `任务归档 · ${stamp.slice(5)}` : "任务归档";
}

export default function MemoryDrawer({ open, onClose }: Props) {
  const [data, setData] = useState<MemoryListResponse | null>(null);
  const [tab, setTab] = useState<MemoryType>("semantic");
  const [loading, setLoading] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  // 新增表单
  const [newTrigger, setNewTrigger] = useState("");
  const [newContent, setNewContent] = useState("");
  // 编辑态
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editingTrigger, setEditingTrigger] = useState("");
  const [editingContent, setEditingContent] = useState("");

  const load = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const res = await getMemories();
      setData(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : "加载记忆列表失败");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (open) {
      setNotice("");
      setEditingId(null);
      void load();
    }
  }, [open, load]);

  const handleAdd = async () => {
    if (tab === "episodic") return;
    const text = newContent.trim();
    const trigger = newTrigger.trim();
    if (!text) return;
    if (tab === "procedural" && !trigger) {
      setError("请填写适用场景/触发关键词，便于遇到同类问题时精准召回");
      return;
    }
    setSubmitting(true);
    setError("");
    setNotice("");
    try {
      const res = await createMemory(tab, text, tab === "procedural" ? trigger : undefined);
      setNewTrigger("");
      setNewContent("");
      if (res.action === "NOOP") {
        setNotice("已有相同或等价记忆，未重复写入");
      } else if (res.action === "UPDATE") {
        setNotice("检测到同类旧记忆，已自动软失效旧版并更新为最新内容");
      } else {
        setNotice("已写入记忆并生效");
      }
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "添加失败");
    } finally {
      setSubmitting(false);
    }
  };

  const handleSaveEdit = async (item: MemoryItemRecord) => {
    if (item.type === "episodic") return;
    const text = editingContent.trim();
    const trigger = editingTrigger.trim();
    if (!text) return;
    if (item.type === "procedural" && !trigger) {
      setError("请填写适用场景/触发关键词");
      return;
    }
    setSubmitting(true);
    setError("");
    setNotice("");
    try {
      await updateMemory(
        item.type,
        item.id,
        text,
        item.type === "procedural" ? trigger : undefined
      );
      setEditingId(null);
      setEditingTrigger("");
      setEditingContent("");
      setNotice("已更新记忆（语义记忆旧版已保留审计轨迹）");
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "更新失败");
    } finally {
      setSubmitting(false);
    }
  };

  const handleDelete = async (item: MemoryItemRecord) => {
    setSubmitting(true);
    setError("");
    setNotice("");
    try {
      await deleteMemory(item.type, item.id);
      if (editingId === item.id) {
        setEditingId(null);
        setEditingContent("");
      }
      setNotice("已软失效该条记忆，不再影响后续对话");
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "删除失败");
    } finally {
      setSubmitting(false);
    }
  };

  if (!open) return null;

  const user = getCurrentUser();
  const meta = TAB_META[tab];
  const items: MemoryItemRecord[] = data ? data[tab] : [];

  return (
    <div className="fixed inset-0 z-50 flex justify-end bg-black/25 backdrop-blur-[1px]">
      <div className="w-full max-w-xl h-full bg-white shadow-2xl flex flex-col border-l border-gray-200">
        {/* 顶栏 */}
        <div className="flex items-center justify-between px-5 py-4 border-b border-gray-100">
          <div className="flex items-center gap-2.5">
            <div className="w-8 h-8 rounded-lg bg-sky-50 flex items-center justify-center">
              <Brain size={16} className="text-sky-600" />
            </div>
            <div>
              <h2 className="text-sm font-semibold text-gray-900">
                三层记忆白盒管理
              </h2>
              <p className="text-[11px] text-gray-400">
                当前租户：{user.username} ({user.userId}) · 软失效可审计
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

        {/* 三类记忆 Tab 切换 */}
        <div className="px-5 pt-3 pb-2.5 border-b border-gray-100 bg-gray-50/50 space-y-2.5">
          <div className="grid grid-cols-3 gap-2">
            {(["semantic", "procedural", "episodic"] as MemoryType[]).map((t) => {
              const active = tab === t;
              const count = data ? data[t].length : 0;
              const Icon =
                t === "semantic" ? Sparkles : t === "procedural" ? BookOpen : History;
              return (
                <button
                  key={t}
                  onClick={() => {
                    setTab(t);
                    setEditingId(null);
                    setError("");
                    setNotice("");
                  }}
                  className={`flex items-center justify-center gap-1.5 px-2.5 py-2 rounded-lg text-xs font-medium transition-colors border ${
                    active
                      ? "bg-sky-600 text-white border-sky-600 shadow-sm"
                      : "bg-white text-gray-600 border-gray-200 hover:bg-gray-50"
                  }`}
                >
                  <Icon size={13} />
                  <span>{TAB_META[t].shortTitle}</span>
                  <span
                    className={`px-1.5 py-0.2 rounded-full text-[10px] ${
                      active
                        ? "bg-white/20 text-white"
                        : "bg-gray-100 text-gray-500"
                    }`}
                  >
                    {count}
                  </span>
                </button>
              );
            })}
          </div>

          {/* 当前分类的明确定义与作用域说明，避免混淆语义记忆与程序记忆 */}
          <div className="rounded-lg bg-white border border-gray-200/80 px-3 py-2 space-y-1">
            <div className="flex items-center justify-between gap-2">
              <span className="text-xs font-medium text-gray-800 flex items-center gap-1.5">
                <Info size={12} className="text-sky-600 shrink-0" />
                {meta.title}
              </span>
              <span
                className={`text-[10px] px-2 py-0.5 rounded-full border font-medium shrink-0 ${meta.badgeClass}`}
              >
                {meta.badge}
              </span>
            </div>
            <p className="text-[11px] text-gray-500 leading-relaxed">
              {meta.description}
            </p>
          </div>
        </div>

        {/* 新增表单（语义记忆 1 框；程序记忆 2 框：适用场景 + 操作步骤；情节记忆只读） */}
        {meta.editable && (
          <div className="px-5 py-3 border-b border-gray-100 bg-white space-y-2">
            {tab === "procedural" && (
              <input
                value={newTrigger}
                onChange={(e) => setNewTrigger(e.target.value)}
                placeholder="适用场景 / 触发关键词（例如：供应商退货风险排查）"
                disabled={submitting}
                className="w-full px-3 py-1.5 text-xs border border-indigo-200 bg-indigo-50/30 rounded-lg outline-none focus:border-indigo-400"
              />
            )}
            <div className="flex gap-2">
              <input
                value={newContent}
                onChange={(e) => setNewContent(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter" && !e.shiftKey) {
                    e.preventDefault();
                    void handleAdd();
                  }
                }}
                placeholder={meta.placeholder}
                disabled={submitting}
                className="flex-1 min-w-0 px-3 py-1.5 text-xs border border-gray-200 rounded-lg outline-none focus:border-sky-400"
              />
              <button
                onClick={handleAdd}
                disabled={
                  submitting ||
                  !newContent.trim() ||
                  (tab === "procedural" && !newTrigger.trim())
                }
                className="flex items-center gap-1 px-3 py-1.5 rounded-lg bg-sky-600 hover:bg-sky-700 disabled:bg-gray-300 text-white text-xs font-medium transition-colors shrink-0"
              >
                <Plus size={13} />
                <span>添加</span>
              </button>
            </div>
          </div>
        )}

        {/* 状态反馈 */}
        {(error || notice) && (
          <div className="px-5 pt-2.5">
            {error && (
              <div className="text-xs text-red-600 bg-red-50 border border-red-200 rounded-lg px-3 py-2">
                {error}
              </div>
            )}
            {notice && !error && (
              <div className="text-xs text-emerald-700 bg-emerald-50 border border-emerald-200 rounded-lg px-3 py-2">
                {notice}
              </div>
            )}
          </div>
        )}

        {/* 记忆清单 */}
        <div className="flex-1 overflow-y-auto px-5 py-3 space-y-2.5">
          {loading && !data ? (
            <div className="py-12 text-center text-xs text-gray-400">
              正在加载记忆...
            </div>
          ) : items.length === 0 ? (
            <div className="py-12 text-center text-xs text-gray-400">
              当前分类下暂无有效记忆
            </div>
          ) : (
            items.map((item) => {
              const isEditing = editingId === item.id;
              const keyLabel = getCardTitle(item);
              return (
                <div
                  key={item.id}
                  className="p-3 rounded-xl border border-gray-200/80 bg-white hover:border-sky-200 transition-colors space-y-2"
                >
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-1.5 min-w-0">
                      <span
                        className={`text-[10px] px-1.5 py-0.5 rounded font-medium shrink-0 ${
                          item.tier === "warm"
                            ? "bg-orange-50 text-orange-700"
                            : "bg-slate-100 text-slate-600"
                        }`}
                      >
                        {item.tier.toUpperCase()}
                      </span>
                      {item.is_stable_preference && (
                        <span className="text-[10px] px-1.5 py-0.5 rounded bg-sky-50 text-sky-700 font-medium shrink-0">
                          标准偏好
                        </span>
                      )}
                      <span className="text-[11px] font-medium text-gray-500 truncate">
                        {keyLabel}
                      </span>
                    </div>

                    <div className="flex items-center gap-1 shrink-0">
                      {meta.editable && !isEditing && (
                        <button
                          onClick={() => {
                            setEditingId(item.id);
                            setEditingTrigger(item.summary || item.key || "");
                            setEditingContent(item.content);
                          }}
                          disabled={submitting}
                          className="p-1 rounded hover:bg-gray-100 text-gray-400 hover:text-sky-600 transition-colors"
                          title="编辑"
                        >
                          <Pencil size={13} />
                        </button>
                      )}
                      <button
                        onClick={() => handleDelete(item)}
                        disabled={submitting}
                        className="p-1 rounded hover:bg-red-50 text-gray-400 hover:text-red-600 transition-colors"
                        title="软失效删除"
                      >
                        <Trash2 size={13} />
                      </button>
                    </div>
                  </div>

                  {isEditing ? (
                    <div className="space-y-2">
                      {item.type === "procedural" && (
                        <input
                          value={editingTrigger}
                          onChange={(e) => setEditingTrigger(e.target.value)}
                          placeholder="适用场景 / 触发关键词"
                          className="w-full px-2.5 py-1.5 text-xs border border-indigo-300 bg-indigo-50/30 rounded-lg outline-none focus:border-indigo-500"
                        />
                      )}
                      <textarea
                        rows={2}
                        value={editingContent}
                        onChange={(e) => setEditingContent(e.target.value)}
                        className="w-full px-2.5 py-1.5 text-xs border border-sky-300 rounded-lg outline-none focus:border-sky-500 resize-none"
                      />
                      <div className="flex justify-end gap-1.5">
                        <button
                          onClick={() => {
                            setEditingId(null);
                            setEditingTrigger("");
                            setEditingContent("");
                          }}
                          className="px-2.5 py-1 rounded-md text-xs text-gray-600 hover:bg-gray-100"
                        >
                          取消
                        </button>
                        <button
                          onClick={() => handleSaveEdit(item)}
                          disabled={
                            submitting ||
                            !editingContent.trim() ||
                            (item.type === "procedural" && !editingTrigger.trim())
                          }
                          className="flex items-center gap-1 px-2.5 py-1 rounded-md bg-sky-600 hover:bg-sky-700 disabled:bg-gray-300 text-white text-xs font-medium"
                        >
                          <Check size={12} />
                          <span>保存</span>
                        </button>
                      </div>
                    </div>
                  ) : (
                    <p className="text-xs text-gray-800 leading-relaxed whitespace-pre-wrap break-words">
                      {item.content}
                    </p>
                  )}

                  <div className="flex items-center justify-between text-[10px] text-gray-400 pt-0.5">
                    <span>更新：{formatDate(item.updated_at || item.created_at)}</span>
                    <span>
                      命中 {item.access_count} 次 · 置信度{" "}
                      {Math.round(item.confidence * 100)}%
                    </span>
                  </div>
                </div>
              );
            })
          )}
        </div>
      </div>
    </div>
  );
}
