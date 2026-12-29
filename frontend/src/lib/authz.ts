// ============================================================================
// Shared RBAC & Strict Allowlist Trace/Error Sanitization (Fail-Closed)
// ============================================================================
import type {
  AgentTrace,
  QueryTrack,
  TraceStep,
  TraceStepCategory,
  UserProfile,
} from "@/types/contracts";

const DEV_TRACE_ROLES = new Set([
  "super_admin",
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
  if (user.capabilities) return user.capabilities.includes("trace:view_dev") && user.capabilities.includes("trace:read");
  return user.roles.some((r) => DEV_TRACE_ROLES.has(r.toLowerCase()));
}

export function isSuperAdminUser(user: UserProfile | null): boolean {
  if (!user) return false;
  if (user.is_super_admin) return true;
  if (!Array.isArray(user.roles)) return false;
  return user.roles.some((r) => r.toLowerCase() === "super_admin");
}

export function isTenantAdminUser(user: UserProfile | null): boolean {
  if (!user || !Array.isArray(user.roles)) return false;
  return user.roles.some((r) => r.toLowerCase() === "admin");
}

export function isAdminUser(user: UserProfile | null): boolean {
  return isSuperAdminUser(user) || isTenantAdminUser(user);
}

export function isViewerOnlyUser(user: UserProfile | null): boolean {
  if (!user || !Array.isArray(user.roles) || user.roles.length === 0) {
    return true;
  }
  const lower = user.roles.map((r) => r.toLowerCase());
  return lower.includes("viewer") && !lower.some((r) =>
    ["super_admin", "admin", "analyst", "data_steward", "developer"].includes(r)
  );
}

const ROLE_LABEL_MAP: Record<string, string> = {
  super_admin: "平台超管",
  admin: "租户管理员",
  analyst: "分析师",
  viewer: "查看员",
  data_steward: "数据管家",
  developer: "研发",
  regional_manager: "大区经理",
};

export function roleDisplayLabel(role: string): string {
  return ROLE_LABEL_MAP[role.toLowerCase()] ?? role;
}

export function formatActiveRlsBadge(user: UserProfile | null): string {
  if (!user) return "未登录";
  const count = user.allowed_domain_ids?.length ?? 0;
  const primary=user.organizations?.[0];
  return [primary,count ? count+" 个授权主题域" : "暂无授权主题域"].filter(Boolean).join(" · ");
}

// Strict ALLOWLIST of pure business KV labels permitted for non-privileged roles.
// Any key NOT present in this set is dropped unconditionally (fail-closed).
const BUSINESS_KV_ALLOWLIST = new Set<string>([
  "主题域",
  "主题域名称",
  "口径名称",
  "指标口径",
  "时间范围",
  "返回行数",
  "行数",
  "耗时",
  "步骤耗时",
  "执行状态",
  "执行模式",
  "摘要模式",
  "数据来源",
  "访问权限校验",
  "权限状态",
  "权限范围",
  "审计等级",
  "反馈状态",
  "脱敏状态",
  "安全策略",
  "外部 AI 调用",
  "外部模型调用",
  "LLM 调用次数",
]);

// Fixed user-safe descriptions by step category & status (never passes raw server text).
const SAFE_STEP_SUMMARY: Record<TraceStepCategory, string> = {
  prep: "已完成问题意图理解与上下文准备。",
  retrieval: "已完成授权语义口径检索与范围裁剪。",
  llm: "已完成语义查询规划（未发送明细行数据）。",
  ast: "已完成只读安全校验与权限范围应用。",
  db: "已在只读数据源完成查询并返回结果。",
  summary: "已基于本地规则生成业务摘要。",
  repair: "查询已自动完成受控修复并重新校验。",
  blocked: "请求未通过安全或权限校验，已被拦截。",
};

const SAFE_STEP_TITLES: Record<TraceStepCategory, string> = {
  prep: "意图理解",
  retrieval: "口径检索",
  llm: "语义规划",
  ast: "安全校验",
  db: "只读查询",
  summary: "业务摘要",
  repair: "受控修复",
  blocked: "安全拦截",
};

const SAFE_SSE_ERROR_MESSAGES = new Map<string, string>([
  ["UNMODELED_QUERY_FORBIDDEN", "当前角色不可查询未认证库表。"],
  ["UNMODELED_QUERY_DISABLED", "管理员已关闭该数据源的无语义层问数。"],
  ["UNMODELED_EGRESS_BLOCKED", "防出网策略不允许直接生成裸库 SQL。"],
  ["DATASOURCE_REQUIRED", "请从数据源管理页选择一个数据源开始问数。"],
  ["UNMODELED_TABLE_NOT_FOUND", "未找到可查询的未建模表，请核对所选数据源。"],
  ["AST_VALIDATION_TIMEOUT", "查询安全校验超时，请稍后重试。"],
  ["SQL_GUARD_BLOCKED", "当前请求未通过只读安全或权限校验，已被系统拦截。"],
  ["SSE_PARSE_ERROR", "流式响应解析异常，请重试查询。"],
  ["SSE_INVALID_DONE", "流式响应状态异常，已中止展示。"],
  ["SSE_INCOMPLETE_STREAM", "连接在结果返回前中断，请重试查询。"],
  ["UNAUTHORIZED", "会话已过期或未授权，请重新登录。"],
  ["FORBIDDEN", "当前账号无权执行该查询或访问目标数据。"],
  ["TENANT_SUSPENDED", "当前租户已被停用，请联系平台管理员。"],
  ["CROSS_TENANT_FORBIDDEN", "禁止跨租户访问非归属组织的数据。"],
  ["TENANT_QUOTA_EXCEEDED", "当前租户资源配额已达上限，请联系平台管理员扩容。"],
  ["SUPER_ADMIN_REQUIRED", "该操作仅限平台超级管理员执行。"],
  ["PLATFORM_ROLE_FORBIDDEN", "租户管理员不可分配或修改平台级角色。"],
  ["RATE_LIMITED", "请求过于频繁，请稍后再试。"],
]);

/**
 * Unified user-facing SSE error message mapper. Never forwards raw server detail.
 */
export function safeBusinessSseError(code?: string | null): string {
  if (code) {
    const mapped = SAFE_SSE_ERROR_MESSAGES.get(code.toUpperCase());
    if (mapped) return mapped;
  }
  return "查询未能完成，请稍后重试或联系管理员。";
}

export function safeBusinessInterpretation(track: QueryTrack): string {
  if (track === "track1_spec") {
    return "已按认证语义口径编译并应用角色权限范围。";
  }
  if (track === "file_sandbox") {
    return "已按上传文件沙箱口径处理（明细不出网）。";
  }
  return "已按授权探索口径处理并应用安全保护。";
}

/**
 * Unified safe error formatter. Non-privileged users NEVER see raw server text,
 * SQL snippets, stack traces, or internal identifiers.
 */
export function formatSafeErrorForUser(
  err: unknown,
  includeDevFields: boolean,
  fallback = "请求处理失败，请稍后重试。"
): string {
  if (err && typeof err === "object" && "status" in err) {
    const status = Number((err as { status?: unknown }).status);
    const devDetail =
      "rawDetail" in err &&
      typeof (err as { rawDetail?: unknown }).rawDetail === "string"
        ? (err as { rawDetail: string }).rawDetail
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

/**
 * Strictly allows only pure plain business labels/numbers in allowlisted kv values
 * (rejects values containing code punctuation, angle masks, SQL tokens, or ASCII IDs).
 */
function isSafeBusinessKvValue(val: string): boolean {
  const trimmed = val.trim();
  if (!trimmed || trimmed.length > 48) return false;
  // Disallow angle brackets, quotes, SQL/code operators, underscores in identifiers, or slashes
  if (/[<>'"`;={}()[\]\\|]/.test(trimmed)) return false;
  if (/[a-zA-Z0-9]+_[a-zA-Z0-9_]+/.test(trimmed)) return false;
  return true;
}

/**
 * Allowlist projection for a single TraceStep in business/analyst/viewer mode.
 * Drops all non-allowlisted keys, dev payloads, SQL diffs, and raw text.
 */
export function sanitizeBusinessStep(step: TraceStep): TraceStep {
  const safeKv: [string, string][] = [];
  for (const [k, v] of step.kv) {
    const key = k.trim();
    if (!BUSINESS_KV_ALLOWLIST.has(key)) continue;
    if (!isSafeBusinessKvValue(v)) continue;
    safeKv.push([key, v.trim()]);
  }

  // Always guarantee minimal structured business metadata from typed fields
  if (safeKv.length === 0) {
    safeKv.push([
      "执行状态",
      step.status === "ok"
        ? "已完成"
        : step.status === "blocked"
        ? "已安全拦截"
        : "已处理",
    ]);
    safeKv.push(["步骤耗时", `${Math.max(0, Math.round(step.dur))} ms`]);
  }

  const safeSummary =
    step.status === "blocked"
      ? SAFE_STEP_SUMMARY.blocked
      : step.status === "error"
      ? "当前步骤执行异常，已按权限脱敏。"
      : SAFE_STEP_SUMMARY[step.category] ?? "已完成当前步骤处理。";

  return {
    id: step.id,
    num: step.num,
    name: SAFE_STEP_TITLES[step.category] ?? "执行步骤",
    category: step.category,
    start: step.start,
    dur: step.dur,
    status: step.status,
    color: step.color,
    isLlm: step.isLlm,
    bizSummary: safeSummary,
    kv: safeKv,
    // Strictly omit: devPayload, sqlDiff, parent_step_id, span_kind internals
  };
}

/**
 * Strict allowlist projection for AgentTrace in business/analyst/viewer mode.
 * Never retains `messages`, `output`, `sqlDiff`, raw DB `sql`, `errorStack`,
 * `devPayload`, `rawAttrs`, `repairHistory`, `egressAuditsSummary`, or raw query errors.
 */
export function sanitizeTraceForBusinessView(trace: AgentTrace): AgentTrace {
  return {
    id: trace.id,
    time: trace.time,
    user: trace.user,
    query: trace.query,
    track: trace.isRecompute
      ? "免 LLM 快速重算"
      : trace.track.includes("Track 2")
      ? "探索性分析"
      : trace.status === "blocked"
      ? "安全拦截"
      : "认证口径分析",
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
