"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import Sidebar from "@/components/sidebar/Sidebar";
import ChatArea from "@/components/chat/ChatArea";
import SchemaDrawer from "@/components/schema/SchemaDrawer";
import MemoryDrawer from "@/components/memory/MemoryDrawer";
import { useChat } from "@/hooks/useChat";
import { useHistory } from "@/hooks/useHistory";
import { getMessages } from "@/lib/api";
import { ChatMessage } from "@/lib/types";

export default function Home() {
  const chat = useChat();
  const history = useHistory();
  const wasStreaming = useRef(false);
  const [schemaOpen, setSchemaOpen] = useState(false);
  const [memoryOpen, setMemoryOpen] = useState(false);

  // 聊天结束后自动刷新历史列表
  const refreshHistory = history.refresh;
  useEffect(() => {
    if (wasStreaming.current && !chat.streaming) {
      wasStreaming.current = false;
      const timer = setTimeout(() => refreshHistory(), 500);
      return () => clearTimeout(timer);
    }
    wasStreaming.current = chat.streaming;
  }, [chat.streaming, refreshHistory]);

  const handleSelectThread = useCallback(
    async (threadId: string) => {
      try {
        const data = await getMessages(threadId);
        const msgs: ChatMessage[] = (data.messages || data || []).map(
          (m: Record<string, unknown>, idx: number) => ({
            id: (m.id as string) || `msg-${idx}`,
            role: (m.role as "user" | "assistant") || "assistant",
            content: (m.content as string) || "",
            source: m.source as string | undefined,
            toolCalls: m.toolCalls as ChatMessage["toolCalls"],
            charts: m.charts as ChatMessage["charts"],
            reviewResult: m.reviewResult as ChatMessage["reviewResult"],
            timestamp: (m.timestamp as number) || Date.now(),
          })
        );
        chat.loadThread(threadId, msgs);
      } catch {
        // 加载失败静默处理
      }
    },
    [chat]
  );

  const handleDeleteThread = useCallback(
    (threadId: string) => {
      history.remove(threadId);
      if (threadId === chat.threadId) {
        chat.newChat();
      }
    },
    [history, chat]
  );

  const handleSupplement = useCallback(
    (text: string) => {
      chat.resumeWith({ supplement: text });
    },
    [chat]
  );

  const handleResume = useCallback(
    (resume: Record<string, unknown>) => {
      chat.resumeWith(resume);
    },
    [chat]
  );

  const handleUserSwitch = useCallback(() => {
    chat.newChat();
    refreshHistory();
  }, [chat, refreshHistory]);

  return (
    <div className="flex h-screen overflow-hidden">
      <Sidebar
        conversations={history.conversations}
        activeThreadId={chat.threadId}
        searchQuery={history.searchQuery}
        onSearchChange={history.setSearchQuery}
        onNewChat={chat.newChat}
        onOpenSchema={() => setSchemaOpen(true)}
        onOpenMemory={() => setMemoryOpen(true)}
        onSelectThread={handleSelectThread}
        onDeleteThread={handleDeleteThread}
        onUserSwitch={handleUserSwitch}
      />
      <ChatArea
        messages={chat.messages}
        streaming={chat.streaming}
        thinking={chat.thinking}
        interrupted={chat.interrupted}
        interruptData={chat.interruptData}
        todoItems={chat.todoItems}
        todoVisible={chat.todoVisible}
        pendingQueue={chat.pendingQueue}
        phase={chat.phase}
        phaseLabel={chat.phaseLabel}
        error={chat.error}
        onSend={chat.sendMessage}
        onSupplement={handleSupplement}
        onResume={handleResume}
      />
      <SchemaDrawer
        open={schemaOpen}
        onClose={() => setSchemaOpen(false)}
        onAskTable={chat.sendMessage}
      />
      <MemoryDrawer
        open={memoryOpen}
        onClose={() => setMemoryOpen(false)}
      />
    </div>
  );
}
