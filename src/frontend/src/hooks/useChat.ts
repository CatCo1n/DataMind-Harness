"use client";

import { useState, useCallback, useRef } from "react";
import { v4 as uuidv4 } from "uuid";
import {
  ChatMessage,
  ToolCallInfo,
  SSEEvent,
  InterruptData,
  TodoItem,
  ChartComponentData,
  ReviewResultData,
} from "@/lib/types";
import { streamChat, resumeChat, getCurrentUser } from "@/lib/api";
import { useSSE } from "./useSSE";

export type HarnessPhase =
  | "idle"
  | "thinking"
  | "planning"
  | "executing"
  | "reviewing"
  | "done";

function normalizeTodoStatus(status: string): TodoItem["status"] {
  if (status === "completed" || status === "complete") return "complete";
  if (status === "in_progress") return "in_progress";
  if (status === "cancelled") return "cancelled";
  return "pending";
}

export function useChat() {
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [streaming, setStreaming] = useState(false);
  const [thinking, setThinking] = useState(false);
  const [interrupted, setInterrupted] = useState(false);
  const [interruptData, setInterruptData] = useState<InterruptData | null>(null);
  const [threadId, setThreadId] = useState<string>(uuidv4());
  const [error, setError] = useState<string | null>(null);
  const [todoItems, setTodoItems] = useState<TodoItem[]>([]);
  const [todoVisible, setTodoVisible] = useState(false);
  const [phase, setPhase] = useState<HarnessPhase>("idle");
  const [phaseLabel, setPhaseLabel] = useState("");
  const [pendingQueue, setPendingQueue] = useState<string[]>([]);

  const assistantMsgRef = useRef<string>("");
  const assistantSourceRef = useRef<string>("main");
  const toolCallsRef = useRef<ToolCallInfo[]>([]);
  const chartsRef = useRef<ChartComponentData[]>([]);
  const reviewResultRef = useRef<ReviewResultData | null>(null);
  const currentToolIdRef = useRef<string>("");
  const pendingQueueRef = useRef<string[]>([]);
  const doSendRef = useRef<(content: string) => void>(() => {});

  const resetAssistantState = useCallback(() => {
    assistantMsgRef.current = "";
    assistantSourceRef.current = "main";
    toolCallsRef.current = [];
    chartsRef.current = [];
    reviewResultRef.current = null;
    currentToolIdRef.current = "";
  }, []);

  const updateAssistantMessage = useCallback(() => {
    setMessages((prev) => {
      const lastMsg = prev[prev.length - 1];
      const updated: ChatMessage = {
        id: lastMsg?.role === "assistant" ? lastMsg.id : uuidv4(),
        role: "assistant",
        content: assistantMsgRef.current,
        source: assistantSourceRef.current,
        toolCalls: [...toolCallsRef.current],
        charts: [...chartsRef.current],
        reviewResult: reviewResultRef.current,
        timestamp: Date.now(),
      };
      if (lastMsg?.role === "assistant") {
        return [...prev.slice(0, -1), updated];
      }
      return [...prev, updated];
    });
  }, []);

  const handleEvent = useCallback(
    (event: SSEEvent) => {
      switch (event.type) {
        case "token":
          assistantMsgRef.current += event.content;
          if (event.source) {
            assistantSourceRef.current = event.source;
          }
          updateAssistantMessage();
          break;

        case "tool_start": {
          const tc: ToolCallInfo = {
            id: event.id || uuidv4(),
            name: event.name,
            args: "",
            status: "running",
          };
          toolCallsRef.current = [...toolCallsRef.current, tc];
          currentToolIdRef.current = tc.id;
          // 实时驱动顶部阶段进度条，避免工具流式调用期间一直停在“思考”
          if (event.name === "write_todos") {
            setPhase("planning");
            setPhaseLabel("📝 正在拆解任务规划...");
          } else if (event.name === "GraderResponse") {
            setPhase("reviewing");
            setPhaseLabel("🔍 Harness 独立质检核验中...");
          } else {
            setPhase("executing");
            setPhaseLabel(`⚙️ 正在执行工具: ${event.name}`);
          }
          updateAssistantMessage();
          break;
        }

        case "tool_args": {
          toolCallsRef.current = toolCallsRef.current.map((tc) =>
            tc.id === currentToolIdRef.current
              ? { ...tc, args: tc.args + event.args }
              : tc
          );
          updateAssistantMessage();
          break;
        }

        case "tool_result": {
          toolCallsRef.current = toolCallsRef.current.map((tc) =>
            tc.name === event.name && tc.status === "running"
              ? { ...tc, result: event.content, status: "done" as const }
              : tc
          );
          updateAssistantMessage();
          break;
        }

        case "tool_end": {
          toolCallsRef.current = toolCallsRef.current.map((tc) =>
            tc.id === event.id ? { ...tc, status: "done" as const } : tc
          );
          updateAssistantMessage();
          break;
        }

        case "chart_component": {
          const chart: ChartComponentData = {
            component: event.component,
            chart_type: event.chart_type,
            title: event.title,
            dataset: event.dataset,
            echarts_option: event.echarts_option,
            drilldown: event.drilldown,
          };
          chartsRef.current = [...chartsRef.current, chart];
          updateAssistantMessage();
          break;
        }

        case "review_result": {
          reviewResultRef.current = {
            verdict: event.verdict,
            explanation: event.explanation,
            criteria: event.criteria,
            iteration: event.iteration,
          };
          setPhase("reviewing");
          setPhaseLabel(
            event.verdict === "satisfied"
              ? "🔍 质检通过，正在收尾交付..."
              : "🔍 质检发现问题，打回修订中..."
          );
          updateAssistantMessage();
          break;
        }

        case "interrupt": {
          const raw = event as SSEEvent & { data?: InterruptData };
          setInterrupted(true);
          setInterruptData(raw.data ?? (raw as unknown as InterruptData));
          break;
        }

        case "thinking":
          if (event.status === "start") {
            setThinking(true);
            setPhase("thinking");
            setPhaseLabel("💭 深度思考中");
          } else {
            setTimeout(() => setThinking(false), 600);
          }
          break;

        case "phase": {
          const mapped: HarnessPhase =
            event.phase === "result" ? "done" : (event.phase as HarnessPhase);
          setPhase(mapped);
          setPhaseLabel(event.label);
          break;
        }

        case "todo_update": {
          const extractText = (raw: Record<string, unknown>, idx: number) =>
            String(
              raw.content ||
                raw.task ||
                raw.title ||
                raw.description ||
                raw.text ||
                raw.name ||
                `步骤 ${idx + 1}`
            ).trim();

          if (event.todos && Array.isArray(event.todos)) {
            setTodoItems((prev) =>
              event.todos!.map((t, idx) => {
                const raw = t as unknown as Record<string, unknown>;
                const id = t.id || `todo-${idx}`;
                const nextContent = String(
                  raw.content ||
                    raw.task ||
                    raw.title ||
                    raw.description ||
                    raw.text ||
                    raw.name ||
                    ""
                ).trim();
                const fallbackPrev = prev[idx]?.content || `步骤 ${idx + 1}`;
                return {
                  id,
                  content: nextContent || fallbackPrev,
                  status: normalizeTodoStatus(t.status || "pending"),
                };
              })
            );
            setTodoVisible(true);
          } else if (event.status_change === "executing") {
            setTodoItems((prev) =>
              prev.map((item) =>
                item.status === "pending"
                  ? { ...item, status: "in_progress" as const }
                  : item
              )
            );
          } else if (event.args) {
            try {
              const args = JSON.parse(event.args);
              if (args.todos && Array.isArray(args.todos)) {
                setTodoItems((prev) =>
                  args.todos.map((t: Record<string, unknown>, i: number) => ({
                    id: (t.id as string) || `todo-${i}`,
                    content: extractText(t, i) || prev[i]?.content || `步骤 ${i + 1}`,
                    status: normalizeTodoStatus(String(t.status || "pending")),
                  }))
                );
                setTodoVisible(true);
              }
            } catch {
              // ignore malformed partial args
            }
          }
          break;
        }

        case "error": {
          setError(event.message || event.detail || "后端执行异常");
          break;
        }

        case "done": {
          setStreaming(false);
          setThinking(false);
          setPhase("done");
          setPhaseLabel("✅ 已完成");
          setTodoItems((prev) =>
            prev.map((item) =>
              item.status !== "cancelled"
                ? { ...item, status: "complete" as const }
                : item
            )
          );
          if (event.interrupted) {
            setInterrupted(true);
          }
          const q = pendingQueueRef.current;
          if (q.length > 0) {
            const next = q.shift()!;
            setPendingQueue([...q]);
            setTimeout(() => doSendRef.current(next), 50);
          }
          break;
        }
      }
    },
    [updateAssistantMessage]
  );

  const { start, abort } = useSSE({
    onEvent: handleEvent,
    onError: (err) => {
      setError(err.message);
      setStreaming(false);
      setThinking(false);
    },
    onComplete: () => {
      setStreaming(false);
    },
  });

  const doSend = useCallback(
    (content: string) => {
      setError(null);
      setInterrupted(false);
      setInterruptData(null);
      setThinking(true);
      setTodoItems([]);
      setTodoVisible(false);
      setPhase("thinking");
      setPhaseLabel("💭 正在分析需求与规划路径...");
      resetAssistantState();

      const userMsg: ChatMessage = {
        id: uuidv4(),
        role: "user",
        content: content.trim(),
        timestamp: Date.now(),
      };
      setMessages((prev) => [...prev, userMsg]);
      setStreaming(true);

      const { userId, username } = getCurrentUser();
      start((onChunk, signal) =>
        streamChat(
          {
            message: content.trim(),
            thread_id: threadId,
            user_id: userId,
            username,
          },
          onChunk,
          signal
        )
      );
    },
    [threadId, start, resetAssistantState]
  );
  doSendRef.current = doSend;

  const sendMessage = useCallback(
    (content: string) => {
      if (!content.trim()) return;

      if (streaming) {
        const q = [...pendingQueueRef.current, content.trim()];
        pendingQueueRef.current = q;
        setPendingQueue(q);
        return;
      }

      doSend(content.trim());
    },
    [streaming, doSend]
  );

  const resumeWith = useCallback(
    (resumeData: Record<string, unknown>) => {
      setInterrupted(false);
      setInterruptData(null);
      setThinking(true);
      setPhase("executing");
      setPhaseLabel("⚙️ 审批已提交，继续执行中...");
      setStreaming(true);
      resetAssistantState();

      start((onChunk, signal) =>
        resumeChat(
          { thread_id: threadId, resume_data: resumeData },
          onChunk,
          signal
        )
      );
    },
    [threadId, start, resetAssistantState]
  );

  const newChat = useCallback(() => {
    abort();
    setMessages([]);
    setStreaming(false);
    setThinking(false);
    setInterrupted(false);
    setInterruptData(null);
    setTodoItems([]);
    setTodoVisible(false);
    setPhase("idle");
    setPhaseLabel("");
    setError(null);
    setThreadId(uuidv4());
    setPendingQueue([]);
    pendingQueueRef.current = [];
    resetAssistantState();
  }, [abort, resetAssistantState]);

  const loadThread = useCallback(
    (id: string, msgs: ChatMessage[]) => {
      abort();
      setThreadId(id);
      setMessages(msgs);
      setStreaming(false);
      setThinking(false);
      setInterrupted(false);
      setInterruptData(null);
      setTodoItems([]);
      setTodoVisible(false);
      setPhase("idle");
      setPhaseLabel("");
      setError(null);
      resetAssistantState();
    },
    [abort, resetAssistantState]
  );

  return {
    messages,
    streaming,
    thinking,
    interrupted,
    interruptData,
    threadId,
    error,
    todoItems,
    todoVisible,
    pendingQueue,
    phase,
    phaseLabel,
    sendMessage,
    resumeWith,
    newChat,
    loadThread,
    abort,
  };
}
