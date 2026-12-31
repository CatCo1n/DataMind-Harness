// ===== SSE 事件类型 =====
export interface SSETokenEvent {
  type: "token";
  content: string;
  source?: "main" | "schema-engineer" | "python-scientist" | "report-narrator" | string;
}

export interface SSEToolStartEvent {
  type: "tool_start";
  name: string;
  id: string;
}

export interface SSEToolArgsEvent {
  type: "tool_args";
  args: string;
}

export interface SSEToolResultEvent {
  type: "tool_result";
  name: string;
  content: string;
}

export interface SSEToolEndEvent {
  type: "tool_end";
  id: string;
}

export interface SSEInterruptEvent {
  type: "interrupt";
  interrupt_type: "hitl_approval" | "order_info_supplement" | string;
  data?: InterruptData;
  [key: string]: unknown;
}

export interface SSEDoneEvent {
  type: "done";
  thread_id: string;
  interrupted: boolean;
}

export interface SSEThinkingEvent {
  type: "thinking";
  status: "start" | "end";
}

export interface SSETodoUpdateEvent {
  type: "todo_update";
  phase?: string;
  todos?: { id: string; content: string; status: string }[];
  status_change?: string;
  tool?: string;
  args?: string;
  result?: string;
}

export interface SSEPhaseEvent {
  type: "phase";
  phase: "thinking" | "planning" | "executing" | "reviewing" | "result" | "done";
  label: string;
}

export interface ReviewCriterion {
  name?: string;
  passed?: boolean;
  gap?: string;
  reason?: string;
}

export interface ReviewResultData {
  verdict: "satisfied" | "needs_revision" | "failed" | "max_iterations_reached" | "grader_error" | string;
  explanation?: string;
  criteria?: ReviewCriterion[];
  iteration?: number;
}

export interface SSEReviewResultEvent extends ReviewResultData {
  type: "review_result";
}

export interface ChartComponentData {
  component: "InteractiveECharts";
  chart_type: string;
  title: string;
  dataset?: {
    dimensions?: string[];
    source?: Record<string, unknown>[];
  };
  echarts_option: Record<string, unknown>;
  drilldown?: {
    enabled?: boolean;
    target_intent?: string;
  };
}

export interface SSEChartComponentEvent extends ChartComponentData {
  type: "chart_component";
}

export interface SSEErrorEvent {
  type: "error";
  message?: string;
  detail?: string;
}

export type SSEEvent =
  | SSETokenEvent
  | SSEToolStartEvent
  | SSEToolArgsEvent
  | SSEToolResultEvent
  | SSEToolEndEvent
  | SSEInterruptEvent
  | SSEDoneEvent
  | SSEThinkingEvent
  | SSETodoUpdateEvent
  | SSEPhaseEvent
  | SSEReviewResultEvent
  | SSEChartComponentEvent
  | SSEErrorEvent;

// ===== 中断数据 =====
export interface InterruptData {
  interrupt_type: string;
  // order_info_supplement / 参数补充
  extracted_data?: Record<string, unknown>;
  missing_fields?: string[];
  message?: string;
  // hitl_approval / 高危写回审批
  order_data?: Record<string, unknown> | unknown[];
  tool_name?: string;
  tool_args?: Record<string, unknown> | unknown[];
  approval_id?: string;
  risk_level?: string;
  risk_label?: string;
  allowed_decisions?: string[];
  business_view?: {
    writesErp?: boolean;
    writes_erp?: boolean;
    hint?: string;
    actions: Array<{
      toolName?: string;
      tool_name?: string;
      approvalId?: string;
      approval_id?: string;
      riskLevel?: string;
      risk_level?: string;
      riskLabel?: string;
      risk_label?: string;
      supplier?: string;
      totalAmount?: number | null;
      total_amount?: number | null;
      lines?: Array<Record<string, unknown>>;
      fields?: Array<{ label: string; value: string }>;
      allowedDecisions?: string[];
      allowed_decisions?: string[];
      args?: Record<string, unknown>;
    }>;
  };
  writes_erp?: boolean;
}

// ===== 消息类型 =====
export interface ToolCallInfo {
  id: string;
  name: string;
  args: string;
  result?: string;
  status: "running" | "done" | "error";
}

export interface ChatMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  source?: string;
  toolCalls?: ToolCallInfo[];
  charts?: ChartComponentData[];
  reviewResult?: ReviewResultData | null;
  timestamp: number;
}

// ===== TODO 任务列表 =====
export interface TodoItem {
  id: string;
  content: string;
  status: "pending" | "in_progress" | "complete" | "completed" | "cancelled";
}

export interface TodoState {
  items: TodoItem[];
  visible: boolean;
}

// ===== 会话历史 =====
export interface Conversation {
  thread_id: string;
  title: string;
  created_at: string;
  updated_at: string;
}

// ===== 请求/响应 =====
export interface ChatRequest {
  message: string;
  thread_id: string;
  user_id: string;
  username: string;
}

export interface ResumeRequest {
  thread_id: string;
  resume_data: Record<string, unknown>;
}

// ===== 功能卡片 =====
export interface CapabilityCard {
  icon: string;
  title: string;
  description: string;
  prompt: string;
}

// ===== 数仓血缘概览 =====
export interface SchemaTableSummary {
  name: string;
  description: string;
  column_count: number;
  columns: string[];
  synonyms: string[];
}

export interface SchemaEdgeSummary {
  left_table: string;
  left_col: string;
  right_table: string;
  right_col: string;
  source: string;
  verified_count: number;
}

export interface SchemaOverview {
  table_count: number;
  edge_count: number;
  tables: SchemaTableSummary[];
  edges: SchemaEdgeSummary[];
}

// ===== 三层记忆白盒管理 =====
export type MemoryType = "semantic" | "procedural" | "episodic";

export interface MemoryItemRecord {
  id: string;
  type: MemoryType;
  key: string;
  content: string;
  summary: string;
  tier: "warm" | "cold";
  confidence: number;
  access_count: number;
  created_at: string;
  updated_at: string;
  is_stable_preference: boolean;
}

export interface MemoryListResponse {
  user_id: string;
  semantic: MemoryItemRecord[];
  procedural: MemoryItemRecord[];
  episodic: MemoryItemRecord[];
}
