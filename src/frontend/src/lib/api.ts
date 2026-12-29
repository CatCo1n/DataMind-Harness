import {
  Conversation,
  ChatRequest,
  ResumeRequest,
  SchemaOverview,
} from "./types";

const BASE_URL = "/api";

// 本地开发直连后端 SSE 端口，绕过 Next.js rewrites 对流式分块的缓冲，确保阶段进度条和打字机实时刷新
function getStreamBaseUrl(): string {
  if (process.env.NEXT_PUBLIC_STREAM_API_ORIGIN) {
    return `${process.env.NEXT_PUBLIC_STREAM_API_ORIGIN}/api`;
  }
  if (
    typeof window !== "undefined" &&
    (window.location.hostname === "localhost" || window.location.hostname === "127.0.0.1") &&
    window.location.port === "3000"
  ) {
    return `http://${window.location.hostname}:8000/api`;
  }
  return BASE_URL;
}

export interface ActiveUser {
  userId: string;
  username: string;
}

export function getCurrentUser(): ActiveUser {
  if (typeof window === "undefined") {
    return { userId: "default_user", username: "数据分析师" };
  }
  return {
    userId: localStorage.getItem("datamind.user_id") || "default_user",
    username: localStorage.getItem("datamind.username") || "数据分析师",
  };
}

export function setCurrentUser(userId: string, username: string): ActiveUser {
  const cleanId = userId.trim() || "default_user";
  const cleanName = username.trim() || cleanId;
  if (typeof window !== "undefined") {
    localStorage.setItem("datamind.user_id", cleanId);
    localStorage.setItem("datamind.username", cleanName);
  }
  return { userId: cleanId, username: cleanName };
}

// ===== 对话流式 API =====
export async function streamChat(
  request: ChatRequest,
  onChunk: (chunk: string) => void,
  signal?: AbortSignal
): Promise<void> {
  const response = await fetch(`${getStreamBaseUrl()}/chat/stream`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(request),
    signal,
  });

  if (!response.ok) {
    throw new Error(`流式对话请求失败 (${response.status})`);
  }

  const reader = response.body?.getReader();
  if (!reader) throw new Error("响应流为空");

  const decoder = new TextDecoder();
  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    onChunk(decoder.decode(value, { stream: true }));
  }
}

export async function resumeChat(
  request: ResumeRequest,
  onChunk: (chunk: string) => void,
  signal?: AbortSignal
): Promise<void> {
  const response = await fetch(
    `${getStreamBaseUrl()}/chat/${request.thread_id}/resume`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ resume: request.resume_data }),
      signal,
    }
  );

  if (!response.ok) {
    throw new Error(`审批恢复请求失败 (${response.status})`);
  }

  const reader = response.body?.getReader();
  if (!reader) throw new Error("响应流为空");

  const decoder = new TextDecoder();
  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    onChunk(decoder.decode(value, { stream: true }));
  }
}

export async function getChatState(threadId: string) {
  const res = await fetch(`${BASE_URL}/chat/${threadId}/state`);
  if (!res.ok) throw new Error(`获取会话状态失败 (${res.status})`);
  return res.json();
}

// ===== 历史会话 API =====
export async function getConversations(): Promise<Conversation[]> {
  const { userId } = getCurrentUser();
  const res = await fetch(
    `${BASE_URL}/history?user_id=${encodeURIComponent(userId)}`
  );
  if (!res.ok) throw new Error(`获取历史会话失败 (${res.status})`);
  const data = await res.json();
  return data.conversations ?? [];
}

export async function getMessages(threadId: string) {
  const res = await fetch(`${BASE_URL}/history/${threadId}/messages`);
  if (!res.ok) throw new Error(`获取消息记录失败 (${res.status})`);
  const data = await res.json();
  return data.messages ?? [];
}

export async function deleteConversation(threadId: string): Promise<void> {
  const res = await fetch(`${BASE_URL}/history/${threadId}`, {
    method: "DELETE",
  });
  if (!res.ok) throw new Error(`删除会话失败 (${res.status})`);
}

// ===== 数仓血缘概览 API =====
export async function getSchemaOverview(): Promise<SchemaOverview> {
  const res = await fetch(`${BASE_URL}/schema/overview`);
  if (!res.ok) throw new Error(`获取数仓血缘概览失败 (${res.status})`);
  return res.json();
}
