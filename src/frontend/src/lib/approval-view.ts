import { InterruptData } from "./types";

export interface ApprovalField {
  label: string;
  value: string;
  isCode?: boolean;
}

export interface ApprovalAction {
  toolName: string;
  toolLabel: string;
  approvalId: string;
  riskLevel: string;
  riskLabel: string;
  fields: ApprovalField[];
  allowedDecisions: string[];
  args: Record<string, unknown>;
}

export interface BusinessView {
  hint: string;
  actions: ApprovalAction[];
}

const TOOL_LABELS: Record<string, string> = {
  execute_writeback_sql: "业务库写回 SQL (Writeback)",
  export_sensitive_data: "敏感明细宽表导出 (PII Export)",
  trigger_etl_pipeline: "触发下游 ETL 回写任务",
};

const RISK_LABELS: Record<string, string> = {
  high: "高风险",
  medium: "中风险",
  low: "低风险",
};

function text(...values: unknown[]): string {
  for (const value of values) {
    if (value === null || value === undefined || value === "") continue;
    return typeof value === "object" ? JSON.stringify(value, null, 2) : String(value);
  }
  return "";
}

function actionFrom(
  name: string,
  args: Record<string, unknown>,
  allowed?: string[]
): ApprovalAction {
  const fields: ApprovalField[] = [];

  if (name === "execute_writeback_sql") {
    fields.push(
      { label: "目标表", value: text(args.table_name) },
      { label: "主键条件 (WHERE)", value: text(args.record_key), isCode: true },
      { label: "更新字段 (SET)", value: text(args.update_payload_json), isCode: true },
      { label: "执行 SQL", value: text(args.sql), isCode: true },
      { label: "审批依据", value: text(args.reason, args.description) }
    );
  } else if (name === "export_sensitive_data") {
    fields.push(
      { label: "查询 SQL", value: text(args.sql), isCode: true },
      { label: "导出文件名", value: text(args.filename, args.output_name) },
      { label: "导出原因", value: text(args.reason, args.purpose) }
    );
  } else if (name === "trigger_etl_pipeline") {
    fields.push(
      { label: "任务名称", value: text(args.pipeline_name, args.job_name) },
      { label: "参数", value: text(args.params), isCode: true }
    );
  } else {
    for (const [k, v] of Object.entries(args)) {
      if (k === "approval_id" || k === "risk_level") continue;
      fields.push({
        label: k,
        value: text(v),
        isCode: k.toLowerCase().includes("sql") || typeof v === "object",
      });
    }
  }

  const riskLevel =
    text(args.risk_level) ||
    (name in TOOL_LABELS ? "high" : "medium");

  return {
    toolName: name,
    toolLabel: TOOL_LABELS[name] || name || "高危数据操作",
    approvalId: text(args.approval_id),
    riskLevel,
    riskLabel: RISK_LABELS[riskLevel] || riskLevel,
    fields: fields.filter((f) => f.value),
    allowedDecisions: allowed && allowed.length ? allowed : ["approve", "reject"],
    args,
  };
}

export function parseApproval(data: InterruptData): BusinessView {
  const requests = Array.isArray(data.tool_args)
    ? data.tool_args
    : Array.isArray(data.order_data)
      ? data.order_data
      : null;

  if (requests) {
    const actions = requests
      .filter((item): item is Record<string, unknown> => !!item && typeof item === "object")
      .map((item) =>
        actionFrom(
          text(item.name, item.tool_name),
          (item.args as Record<string, unknown>) || {}
        )
      );
    return {
      hint: "该操作涉及业务数仓写回或敏感数据导出，须经人工审批确认后方可执行。",
      actions,
    };
  }

  const args = (
    data.tool_args && !Array.isArray(data.tool_args)
      ? data.tool_args
      : data.order_data
  ) as Record<string, unknown> | undefined;
  const name = data.tool_name || "";

  return {
    hint: "该操作涉及业务数仓写回或敏感数据导出，须经人工审批确认后方可执行。",
    actions: name || args ? [actionFrom(name, args || {})] : [],
  };
}

export function buildResume(
  view: BusinessView,
  decision: "approve" | "reject"
): Record<string, unknown> {
  if (!view.actions.length) {
    return { decisions: [{ type: decision }] };
  }
  const decisions = view.actions.map(() => ({ type: decision }));
  return { decisions };
}
