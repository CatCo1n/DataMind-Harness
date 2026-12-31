"use client";

import { useEffect, useState } from "react";
import { Database, Brain, UserRound, ArrowLeftRight, Check } from "lucide-react";
import { Conversation } from "@/lib/types";
import { ActiveUser, getCurrentUser, setCurrentUser } from "@/lib/api";
import Logo from "./Logo";
import NewChatButton from "./NewChatButton";
import SearchBox from "./SearchBox";
import HistoryList from "./HistoryList";

const PRESET_USERS: ActiveUser[] = [
  { userId: "default_user", username: "数据分析师" },
  { userId: "cfo_alice", username: "财务总监 Alice" },
  { userId: "ops_bob", username: "供应链经理 Bob" },
];

interface Props {
  conversations: Conversation[];
  activeThreadId: string;
  searchQuery: string;
  onSearchChange: (v: string) => void;
  onNewChat: () => void;
  onOpenSchema: () => void;
  onOpenMemory: () => void;
  onSelectThread: (id: string) => void;
  onDeleteThread: (id: string) => void;
  onUserSwitch: () => void;
}

export default function Sidebar({
  conversations,
  activeThreadId,
  searchQuery,
  onSearchChange,
  onNewChat,
  onOpenSchema,
  onOpenMemory,
  onSelectThread,
  onDeleteThread,
  onUserSwitch,
}: Props) {
  const [user, setUser] = useState<ActiveUser>({
    userId: "default_user",
    username: "数据分析师",
  });
  const [switcherOpen, setSwitcherOpen] = useState(false);
  const [customId, setCustomId] = useState("");
  const [customName, setCustomName] = useState("");

  useEffect(() => {
    setUser(getCurrentUser());
  }, []);

  const applyUser = (nextId: string, nextName: string) => {
    const saved = setCurrentUser(nextId, nextName);
    setUser(saved);
    setSwitcherOpen(false);
    setCustomId("");
    setCustomName("");
    onUserSwitch();
  };

  return (
    <aside className="w-[280px] h-screen flex flex-col bg-[#F9FAFB] border-r border-gray-200 shrink-0 relative">
      <Logo />
      <NewChatButton onClick={onNewChat} />
      <div className="px-3 pb-2 space-y-1.5">
        <button
          onClick={onOpenSchema}
          className="w-full flex items-center gap-2 px-3 py-2 text-xs font-medium text-blue-700 bg-blue-50/80 hover:bg-blue-100/80 border border-blue-200/70 rounded-lg transition-colors"
        >
          <Database size={14} />
          <span>数仓血缘图谱（Schema-Map）</span>
        </button>
        <button
          onClick={onOpenMemory}
          className="w-full flex items-center gap-2 px-3 py-2 text-xs font-medium text-sky-700 bg-sky-50/80 hover:bg-sky-100/80 border border-sky-200/70 rounded-lg transition-colors"
        >
          <Brain size={14} />
          <span>三层记忆管理（Memory）</span>
        </button>
      </div>
      <SearchBox value={searchQuery} onChange={onSearchChange} />
      <HistoryList
        conversations={conversations}
        activeThreadId={activeThreadId}
        onSelect={onSelectThread}
        onDelete={onDeleteThread}
      />

      {/* 底部多用户切换器 */}
      <div className="px-3 py-2.5 border-t border-gray-200 relative">
        {switcherOpen && (
          <div className="absolute bottom-full left-3 right-3 mb-2 p-3 rounded-xl bg-white border border-gray-200 shadow-lg z-30 space-y-2.5">
            <div className="text-[11px] font-medium text-gray-500">
              切换多租户隔离身份（独立会话与记忆）
            </div>
            <div className="space-y-1">
              {PRESET_USERS.map((preset) => {
                const active = preset.userId === user.userId;
                return (
                  <button
                    key={preset.userId}
                    onClick={() => applyUser(preset.userId, preset.username)}
                    className={`w-full flex items-center justify-between px-2.5 py-1.5 rounded-lg text-xs transition-colors ${
                      active
                        ? "bg-blue-50 text-blue-700 font-medium"
                        : "hover:bg-gray-50 text-gray-700"
                    }`}
                  >
                    <span className="truncate">
                      {preset.username}
                      <span className="ml-1.5 text-[10px] text-gray-400">
                        ({preset.userId})
                      </span>
                    </span>
                    {active && <Check size={13} className="text-blue-600 shrink-0" />}
                  </button>
                );
              })}
            </div>
            <div className="pt-2 border-t border-gray-100 space-y-1.5">
              <input
                value={customId}
                onChange={(e) => setCustomId(e.target.value)}
                placeholder="自定义 user_id（如 analyst_02）"
                className="w-full px-2.5 py-1 text-xs border border-gray-200 rounded-md outline-none focus:border-blue-400"
              />
              <div className="flex gap-1.5">
                <input
                  value={customName}
                  onChange={(e) => setCustomName(e.target.value)}
                  placeholder="显示昵称（可选）"
                  className="flex-1 min-w-0 px-2.5 py-1 text-xs border border-gray-200 rounded-md outline-none focus:border-blue-400"
                />
                <button
                  disabled={!customId.trim()}
                  onClick={() => applyUser(customId, customName || customId)}
                  className="px-2.5 py-1 rounded-md bg-blue-600 hover:bg-blue-700 disabled:bg-gray-300 text-white text-xs font-medium transition-colors shrink-0"
                >
                  切换
                </button>
              </div>
            </div>
          </div>
        )}

        <button
          onClick={() => setSwitcherOpen(!switcherOpen)}
          className="w-full flex items-center gap-2.5 px-2.5 py-1.5 rounded-lg hover:bg-gray-100 transition-colors text-left"
          title="点击切换用户（多用户隔离）"
        >
          <div className="w-7 h-7 rounded-full bg-blue-100 flex items-center justify-center shrink-0">
            <UserRound size={14} className="text-blue-600" />
          </div>
          <div className="min-w-0 flex-1">
            <div className="text-xs font-medium text-gray-800 truncate">
              {user.username}
            </div>
            <div className="text-[10px] text-gray-400 truncate">
              {user.userId} · DataMind v1.0
            </div>
          </div>
          <ArrowLeftRight size={13} className="text-gray-400 shrink-0" />
        </button>
      </div>
    </aside>
  );
}
