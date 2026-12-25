// ============================================================================
// Shared RBAC & Trace Sanitization Helpers (Fail-Closed across LIVE and Mock)
// ============================================================================
import type { AgentTrace, TraceStep, UserProfile } from "@/types/contracts";

const DEV_TRACE_ROLES = new Set([
  "admin",
  "developer",
  "engineer",
  "security_auditor",
  "auditor",
  "superadmin",
  "owner",
]);

/**
 * Only privileged engineering/admin/audit roles may view Langfuse dev traces,
 * prompts/messages, raw outputs, SQL diffs, raw DB SQL, or unredacted errors.
 * Ordinary business, viewer, analyst, and regional_manager roles return false
 * in BOTH LIVE and Mock modes.
 */
export function canAccessDevTrace(user: UserProfile | null): boolean {
  if (!user || !Array.isArray(user.roles)) return false;
  return user.roles.some((r) => DEV_TRACE_ROLES.has(r.toLowerCase()));
}

const SENSITIVE_KV_KEY_RE =
  /(sql|token|model|prompt|stack|error|raw|payload|table|conn|credential|password|secret|rls|owner|uid|sandbox|schema|dataset|表|属主|实体|物理|裁剪|权限锚点)/i;

const SENSITIVE_TEXT_RE =
  /(\b(SELECT|FROM|WHERE|INSERT|UPDATE|DELETE|DROP|ALTER|LIMIT|GROUP\s+BY|ORDER\s+BY|Traceback|Conversion Error|Binder Error|Exception|owner_uid|entity_id|region_code|mobile_phone|id_card_no)\b|<MASK_\d+|sandbox_u\d+|dw_[a-z0-9_]+\.[a-z0-9_]+|crm_[a-z0-9_]+\.[a-z0-9_]+|olap_[a-z0-9_]+\.[a-z0-9_]+|hr_[a-z0-9_]+|ods_[a-z0-9_]+|fin_[a-z0-9_]+|u\d{3,})/i;

export function sanitizeBusinessText(raw?: string | null): string {
  if (!raw) return "";
  if (SENSITIVE_TEXT_RE.test(raw)) {
    return "敏感物理对象、查询语句或内部详情已按权限脱敏。";
  }
  return raw;
}

/**
 * Safe error formatter: non-privileged users never see raw server error text,
 * internal stack traces, SQL snippets, or table identifiers.
 */
export function formatSafeErrorForUser(
  err: unknown,
  includeDevFields: boolean,
  fallback = "请求处理失败，请稍后重试。"
): string {
  if (err && typeof err === "object" && "status" in err) {
    const status = Number((err as { status?: unknown }).status);
    const devDetail =
      "rawDetail" in err && typeof (err as { rawDetail?: unknown }).rawDetail === "string"
        ? (err as { rawDetail: string }).rawDetail
        : err instanceof Error
        ? err.message
        : "";
    if (includeDevFields && devDetail) {
      return `API ${status}: ${devDetail}`;
    }
    if (status === 401) return "会话已过期或未授权，请重新登录。";
    if (status === 403) return "当前账号无权执行该操作或访问目标资源。";
    if (status === 404 || status === 405 || status === 501) {
      return "服务端对应接口暂未就绪。";
    }
    if (status >= 500) return "服务端暂时异常，请稍后重试。";
    return fallback;
  }
  if (includeDevFields && err instanceof Error && err.message) {
    return err.message;
  }
  return fallback;
}

export function sanitizeBusinessStep(step: TraceStep): TraceStep {
  const safeKv: [string, string][] = step.kv
    .filter(([k, v]) => !SENSITIVE_KV_KEY_RE.test(k) && !SENSITIVE_TEXT_RE.test(v))
    .map(([k, v]) => [k, sanitizeBusinessText(v)]);

  if (safeKv.length === 0) {
    safeKv.push([
      "执行状态",
      step.status === "ok"
        ? "已完成"
        : step.status === "blocked"
        ? "已拦截"
        : "已处理",
    ]);
    safeKv.push(["步骤耗时", `${step.dur} ms`]);
  }

  return {
    id: step.id,
    num: step.num,
    name: sanitizeBusinessText(step.name) || step.name,
    category: step.category,
    start: step.start,
    dur: step.dur,
    status: step.status,
    color: step.color,
    isLlm: step.isLlm,
    bizSummary: sanitizeBusinessText(step.bizSummary),
    kv: safeKv,
    // Strictly omit devPayload, sqlDiff, and parent_step_id for non-privileged roles
  };
}

/**
 * Strips all sensitive/debug payloads so non-privileged roles never retain
 * `messages`, `output`, `sqlDiff`, raw DB `sql`, `errorStack`, `devPayload`,
 * `rawAttrs`, `repairHistory`, or `egressAuditsSummary` in client state.
 */
export function sanitizeTraceForBusinessView(trace: AgentTrace): AgentTrace {
  return {
    id: trace.id,
    time: trace.time,
    user: trace.user,
    query: trace.query,
    track: trace.track,
    status: trace.status,
    statusLabel: trace.statusLabel,
    isRecompute: trace.isRecompute,
    totalMs: trace.totalMs,
    llmCount: trace.isRecompute ? 0 : trace.llmCount,
    tokensIn: 0,
    tokensOut: 0,
    dlpCount: trace.llmCount === 0 ? "无外网调用（0 出网）" : "已受控脱敏",
    rlsSummary: "已按角色权限过滤",
    rowsReturned: trace.rowsReturned,
    steps: trace.steps.map(sanitizeBusinessStep),
    // Explicitly omit: spans, repairHistory, egressAuditsSummary, estCost, defaultFocusSpan
  };
}

export function sanitizeTraceMapForUser(
  traces: Record<string, AgentTrace>,
  user: UserProfile | null
): Record<string, AgentTrace> {
  if (canAccessDevTrace(user)) return traces;
  const out: Record<string, AgentTrace> = {};
  for (const [id, tr] of Object.entries(traces)) {
    out[id] = sanitizeTraceForBusinessView(tr);
  }
  return out;
}
