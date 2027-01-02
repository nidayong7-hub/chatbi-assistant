// ============================================================================
// Unified API Client with clean Mock/Adapter switch (NEXT_PUBLIC_USE_MOCK)
// Default API_BASE_URL is same-origin "/api/v1" for Nginx/Compose deployment.
// ============================================================================
import { clearDelegation } from "@/lib/delegation";
import {
  safeBusinessInterpretation,
  safeBusinessSseError,
  sanitizeBusinessStep,
  sanitizeTraceForBusinessView,
} from "@/lib/authz";
import {
  DEMO_DEV_USER,
  DEMO_USER,
  EXCLUDE_META,
  EXPLORER_TABLES,
  INITIAL_DATASOURCES,
  INITIAL_EVAL_FEEDBACKS,
  INITIAL_TRACES,
  RANGE_META,
  TRACK1_BASE,
} from "@/lib/mock-data";
import {
  INITIAL_DIMENSIONS,
  INITIAL_GOLDEN_SQLS,
  INITIAL_METRICS,
  INITIAL_RULES,
} from "@/lib/mock-semantic-data";
import type {
  AgentTrace,
  BackendAuditTraceDetail,
  BackendAuditTraceStep,
  BusinessRule,
  ChangePasswordRequest,
  ChatAskRequest,
  ChatFeedbackPayload,
  ChatFeedbackResponse,
  ChatMessageItem,
  ChatSessionItem,
  ChatSSEEvent,
  CLSPolicyCreatePayload,
  CLSPolicyItem,
  CLSPolicyUpdatePayload,
  CreateDatasourcePayload,
  CreateTenantPayload,
  CreateTenantResponse,
  DatasourceItem,
  DatasourceTestResult,
  DomainKey,
  DomainPermissionItem,
  DomainPermissionUpsertPayload,
  EffectiveAccessPreviewResponse,
  EvalFeedbackItem,
  ExplorerPreviewResponse,
  ExplorerTable,
  ExplorerTableSchemaResponse,
  ExplorerTreeResponse,
  FileUploadResponse,
  GoldenSqlItem,
  GovernanceOptionsResponse,
  GovernanceResetPasswordResponse,
  GovernanceRoleItem,
  GovernanceUserCreatePayload,
  GovernanceUserItem,
  GovernanceUserListResponse,
  GovernanceUserUpdatePayload,
  LoginRequest,
  MyPermissionsResponse,
  RecomputeRequest,
  RecomputeResponse,
  RLSPolicyCreatePayload,
  RLSPolicyItem,
  RLSPolicyUpdatePayload,
  MetricDataset,
  MetricTrialResult,
  PythonMetricConfig,
  SemanticDimension,
  DimensionBinding,
  SemanticDomainItem,
  SemanticFilter,
  SemanticMetric,
  SemanticQuerySpec,
  SemanticWorkspaceResponse,
  SpanKind,
  TenantItem,
  TenantListResponse,
  TenantStatusActionResponse,
  TokenResponse,
  TraceSpan,
  TraceSpanCandidateScore,
  TraceSpanContextDecision,
  TraceSpanContextMeta,
  TraceSpanFusionSummary,
  TraceSpanLLMAssistMeta,
  TraceSpanRetrievalChannel,
  TraceSpanRetrieverMatch,
  TraceSpanRetrieverMeta,
  TraceSpanSelectionMeta,
  TraceSpanTwoStageCandidate,
  TraceSpanTwoStageSummary,
  TraceStatus,
  TraceStep,
  TraceStepCategory,
  TraceStepStatus,
  Track1DimKey,
  Track1ExcludeKey,
  Track1MetricKey,
  Track1RangeKey,
  UpdateTenantPayload,
  UploadedFileItem,
  UserProfile,
  YamlExportJsonResponse,
  YamlImportSummary,
} from "@/types/contracts";

export const API_BASE_URL =
  process.env.NEXT_PUBLIC_API_BASE_URL?.replace(/\/$/, "") ?? "/api/v1";

export const USE_MOCK =
  (process.env.NEXT_PUBLIC_USE_MOCK ?? "true").toLowerCase() !== "false";

let accessTokenMemory: string | null = null;
let activeTenantIdMemory: string | null = null;
let sessionEpoch = 0;
let sessionAbortController = new AbortController();

export function setActiveTenantId(tenantId: string | null): void {
  activeTenantIdMemory = tenantId && tenantId.trim() ? tenantId.trim() : null;
}

export function getActiveTenantId(): string | null {
  return activeTenantIdMemory;
}

export function getSessionEpoch(): number {
  return sessionEpoch;
}

export function getSessionSignal(): AbortSignal {
  return sessionAbortController.signal;
}

/**
 * Increments global session epoch and aborts any in-flight session-scoped
 * requests so stale responses from a previous account/auth attempt are dropped.
 */
export function advanceSessionEpoch(): number {
  sessionEpoch += 1;
  sessionAbortController.abort();
  sessionAbortController = new AbortController();
  return sessionEpoch;
}

export function setAccessToken(
  token: string | null,
  expectedEpoch?: number
): boolean {
  if (expectedEpoch !== undefined && expectedEpoch !== sessionEpoch) {
    return false;
  }
  if (token === null) {
    setActiveTenantId(null);
    clearDelegation();
  }
  accessTokenMemory = token;
  return true;
}

export function getAccessToken(): string | null {
  return accessTokenMemory;
}

export function isAbortError(err: unknown): boolean {
  return (
    err instanceof DOMException && err.name === "AbortError"
  ) || (err instanceof Error && err.name === "AbortError");
}

export class ApiError extends Error {
  status: number;
  code?: string;
  requestId?: string;
  rawDetail?: string;
  constructor(
    status: number,
    safeMessage: string,
    code?: string,
    rawDetail?: string
  ) {
    super(safeMessage);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.rawDetail = rawDetail;
  }
}

function safeStatusMessage(status: number): string {
  if (status === 401) return "会话已过期或未授权，请重新登录。";
  if (status === 403) return "当前账号无权访问该资源。";
  if (status === 404 || status === 405 || status === 501) {
    return "服务端对应接口暂未就绪。";
  }
  if (status >= 500) return "服务端暂时异常，请稍后重试。";
  return `请求失败 (${status})`;
}

export function isEndpointUnavailable(err: unknown): boolean {
  return err instanceof ApiError && (err.status === 404 || err.status === 501 || err.status === 405);
}

export const DELEGATION_REVOKED = "chatbi:delegation-revoked";
export const SESSION_EXPIRED = "chatbi:session-expired";

async function sessionFetch(url: string, options: RequestInit) {
  const epoch = sessionEpoch;
  const response = await fetch(url, options);
  if (response.status === 401 && epoch === sessionEpoch && !options.signal?.aborted) {
    setAccessToken(null, epoch);
    if (typeof window !== "undefined") window.dispatchEvent(new Event(SESSION_EXPIRED));
  }
  return response;
}

export async function apiFetch<T>(
  path: string,
  options: RequestInit = {},
  tenantId = activeTenantIdMemory
): Promise<T> {
  const epoch = sessionEpoch;
  const headers = new Headers(options.headers);
  const isFormData =
    typeof FormData !== "undefined" && options.body instanceof FormData;
  if (!isFormData && !headers.has("Content-Type") && options.body) {
    headers.set("Content-Type", "application/json");
  }
  if (accessTokenMemory) {
    headers.set("Authorization", `Bearer ${accessTokenMemory}`);
  }
  if (
    tenantId &&
    !headers.has("X-Tenant-Id") &&
    !path.startsWith("/platform/")
  ) {
    headers.set("X-Tenant-Id", tenantId);
  }
  const res = await sessionFetch(`${API_BASE_URL}${path}`, {
    ...options,
    headers,
    credentials: "include",
  });
  if (!res.ok) {
    const errText = await res.text().catch(() => res.statusText);
    let rawDetail = errText || res.statusText;
    let code: string | undefined;
    try {
      const parsed = JSON.parse(errText) as {
        detail?: string;
        message?: string;
        code?: string;
      };
      if (parsed.detail) rawDetail = parsed.detail;
      else if (parsed.message) rawDetail = parsed.message;
      if (parsed.code) code = parsed.code;
    } catch {
      // Keep raw text strictly in rawDetail for privileged views only
    }
    // A business endpoint can legitimately deny delegated admins. Only an
    // identity failure or an explicit tenant error invalidates delegation.
    const revoked = res.status === 403 && code === "CROSS_TENANT_FORBIDDEN";
    const invalidTenant = headers.get("X-Tenant-Id") === activeTenantIdMemory && (
      (res.status === 403 && (path === "/auth/me" || code === "TENANT_SUSPENDED")) ||
      (res.status === 404 && code === "TENANT_NOT_FOUND")
    );
    if (epoch === sessionEpoch && !options.signal?.aborted && activeTenantIdMemory &&
        (revoked || invalidTenant)) {
      setActiveTenantId(null);
      clearDelegation();
      if (typeof window !== "undefined") window.dispatchEvent(new Event(DELEGATION_REVOKED));
    }
    const error = new ApiError(res.status, safeStatusMessage(res.status), code, rawDetail);
    error.requestId = res.headers.get("X-Request-ID") ?? undefined;
    throw error;
  }
  if (res.headers.get("content-type")?.startsWith("text/csv")) return (await res.blob()) as T;
  return (await res.json()) as T;
}

function delay(ms: number) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

// ============================================================================
// Track 1 SemanticQuerySpec Builder (strictly aligns with nl2sql/contracts.py)
// ============================================================================
function formatYmd(d: Date): string {
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, "0");
  const day = String(d.getDate()).padStart(2, "0");
  return `${y}-${m}-${day}`;
}

export function buildTrack1SemanticSpec(params: {
  metric: Track1MetricKey;
  range: Track1RangeKey;
  exclude: Track1ExcludeKey;
  dim: Track1DimKey;
  now?: Date;
}): SemanticQuerySpec {
  const metricCode = params.metric === "net_rev" ? "net_sales_rev" : "gmv_gross";
  const dimCol = params.dim === "city" ? "city_name" : "product_line";

  const filters: SemanticFilter[] = [
    { field: "order_status", op: "not_in", value: ["test", "canceled", "risk_blocked"] },
  ];
  if (params.exclude === "no_clearance") {
    filters.push({ field: "category_code", op: "neq", value: "CLEARANCE" });
  } else if (params.exclude === "no_sample") {
    filters.push({ field: "order_type", op: "neq", value: "INTERNAL_SAMPLE" });
  }

  const ref = params.now ?? new Date();
  const prevMonthEnd = new Date(ref.getFullYear(), ref.getMonth(), 0);
  const prevMonthStart = new Date(
    prevMonthEnd.getFullYear(),
    prevMonthEnd.getMonth(),
    1
  );
  const threeMonthsAgoStart = new Date(
    prevMonthEnd.getFullYear(),
    prevMonthEnd.getMonth() - 2,
    1
  );
  const q4Year = ref.getMonth() >= 9 ? ref.getFullYear() : ref.getFullYear() - 1;
  const q4Start = new Date(q4Year, 9, 1);

  const timeRange =
    params.range === "last_month"
      ? {
          column: "order_date",
          start: formatYmd(prevMonthStart),
          end: formatYmd(prevMonthEnd),
          granularity: "month" as const,
        }
      : params.range === "last_3m"
      ? {
          column: "order_date",
          start: formatYmd(threeMonthsAgoStart),
          end: formatYmd(prevMonthEnd),
          granularity: "month" as const,
        }
      : {
          column: "order_date",
          start: formatYmd(q4Start),
          end: formatYmd(ref),
          granularity: "week" as const,
        };

  return {
    dataset: "dw_sales.dws_sales_order_day",
    metrics: [metricCode],
    dimensions: [dimCol],
    filters,
    time_range: timeRange,
    order_by: [{ field: metricCode, direction: "desc" }],
    limit: 1000,
  };
}

// Compute Track 1 deterministic result (mirrors backend SemanticQuerySpec compiler)
export function computeTrack1Result(req: RecomputeRequest): RecomputeResponse {
  const rm = RANGE_META[req.range];
  const em = EXCLUDE_META[req.exclude];
  const baseRows = TRACK1_BASE[req.dim];
  const metricLabel = req.metric === "net_rev" ? "净销售额" : "含税 GMV";
  const metricCode = req.metric === "net_rev" ? "net_sales_rev" : "gmv_gross";
  const metricVersion = req.metric === "net_rev" ? "v1.5" : "v1.4";
  const dimLabel = req.dim === "city" ? "城市" : "产品线";

  const rows = baseRows.map((r) => {
    const rawVal = r[req.metric] * rm.mult * em.mult;
    const rawTarget =
      r.target * rm.mult * em.mult * (req.metric === "gmv" ? 1.15 : 1.0);
    const val = Number(rawVal.toFixed(1));
    const target = Number(rawTarget.toFixed(1));
    return {
      name: r.name,
      val,
      target,
      achievePct: Number(((val / Math.max(target, 0.1)) * 100).toFixed(1)),
      yoy: r.yoy,
      mom: r.mom,
    };
  });

  const totalVal = Number(rows.reduce((s, r) => s + r.val, 0).toFixed(1));
  const totalTarget = Number(rows.reduce((s, r) => s + r.target, 0).toFixed(1));
  const totalAchievePct = Number(
    ((totalVal / Math.max(totalTarget, 0.1)) * 100).toFixed(1)
  );
  const avgYoy = Number(
    (rows.reduce((s, r) => s + (r.yoy ?? 0), 0) / rows.length).toFixed(1)
  );

  const trendWeights = [0.16, 0.19, 0.22, 0.25, 0.18];
  const trendValues = trendWeights.map((w) => Number((totalVal * w).toFixed(1)));

  const top = [...rows].sort((a, b) => b.val - a.val)[0];
  const weakest = [...rows].sort((a, b) => a.achievePct - b.achievePct)[0];
  const dimCol = req.dim === "city" ? "city_name" : "product_line";
  const aggExpr =
    req.metric === "net_rev"
      ? "SUM(paid_amt - refund_amt - tax_amt)"
      : "SUM(paid_amt)";

  const sql = `SELECT ${dimCol},
  ROUND(${aggExpr} / 10000.0, 1) AS ${req.metric}_wan,
  ROUND(SUM(target_amt) / 10000.0, 1) AS target_wan
FROM dw_sales.dws_sales_order_day
WHERE ${rm.sqlRange}${em.sqlClause}
  AND order_status NOT IN ('test', 'canceled', 'risk_blocked') /* [BR-001] */
  AND region_code = 'EAST_CN' /* [AST RLS Injected] */
GROUP BY ${dimCol}
ORDER BY ${req.metric}_wan DESC
LIMIT 1000;`;

  const summaryText = `**${rm.label}** 华东大区${metricLabel}（${em.label}）合计 **${totalVal.toLocaleString("zh-CN", { minimumFractionDigits: 1 })} 万元**，目标达成率 **${totalAchievePct}%**，同比 **+${avgYoy}%**。其中 **${top.name}** 贡献最高（${top.val.toLocaleString("zh-CN", { minimumFractionDigits: 1 })} 万元，达成 ${top.achievePct}%）；**${weakest.name}** 达成率相对偏低（${weakest.achievePct}%），建议重点跟进。`;

  return {
    metric: req.metric,
    metricLabel,
    metricCode,
    metricVersion,
    rangeLabel: rm.label,
    excludeLabel: em.label,
    dimLabel,
    rows,
    totalVal,
    totalTarget,
    totalAchievePct,
    avgYoy,
    trendLabels: rm.trendLabels,
    trendValues,
    summaryText,
    sql,
    durationMs: 36 + Math.floor(Math.random() * 24),
    traceId: "tr_20251225_recomp",
  };
}

// ============================================================================
// Backend Audit Trace Detail -> Frontend AgentTrace / Langfuse Span Normalizer
// ============================================================================
function normalizeSpanKind(raw?: string | null): SpanKind {
  const upper = (raw ?? "").toUpperCase();
  if (upper === "PYTHON_COMPUTE") return "PYTHON_COMPUTE";
  if (upper === "LLM" || upper.includes("GEN") || upper.includes("MODEL")) {
    return "LLM";
  }
  if (upper === "RETRIEVER" || upper.includes("RETRIEV") || upper.includes("SEARCH")) {
    return "RETRIEVER";
  }
  if (
    upper === "GUARDRAIL" ||
    upper.includes("AST") ||
    upper.includes("GUARD") ||
    upper.includes("RLS")
  ) {
    return "GUARDRAIL";
  }
  if (upper === "DB" || upper.includes("SQL_EXEC") || upper.includes("QUERY_EXEC")) {
    return "DB";
  }
  return "CHAIN";
}

function normalizeStepStatus(raw?: string | null): TraceStepStatus {
  const lower = (raw ?? "").toLowerCase();
  if (lower.includes("block") || lower === "denied" || lower === "forbidden") {
    return "blocked";
  }
  if (lower.includes("repair")) return "repair";
  if (lower.includes("err") || lower === "failed" || lower === "timeout") {
    return "error";
  }
  return "ok";
}

function spanKindColor(kind: SpanKind, status: TraceStepStatus): string {
  if (status === "blocked") return "#E11D48";
  if (status === "error") return "#D97706";
  if (status === "repair") return "#EA580C";
  switch (kind) {
    case "LLM":
      return "#7C3AED";
    case "RETRIEVER":
      return "#0284C7";
    case "GUARDRAIL":
      return "#4338CA";
    case "PYTHON_COMPUTE":
    case "DB":
      return "#059669";
    default:
      return "#64748B";
  }
}

function spanKindCategory(kind: SpanKind, status: TraceStepStatus): TraceStepCategory {
  if (status === "blocked") return "blocked";
  if (status === "repair" || status === "error") return "repair";
  switch (kind) {
    case "LLM":
      return "llm";
    case "RETRIEVER":
      return "retrieval";
    case "GUARDRAIL":
      return "ast";
    case "PYTHON_COMPUTE":
    case "DB":
      return "db";
    default:
      return "prep";
  }
}

function formatTraceStatus(
  rawStatus: string,
  hasRepairs: boolean,
  isRecompute: boolean
): { status: TraceStatus; label: string } {
  const lower = rawStatus.toLowerCase();
  if (isRecompute) return { status: "recompute", label: "免 LLM 重算（0 次 LLM）" };
  if (lower.includes("block") || lower === "denied") {
    return { status: "blocked", label: "安全拦截（已阻断）" };
  }
  if (lower.includes("fail") || lower.includes("err")) {
    return { status: "blocked", label: "执行失败" };
  }
  if (hasRepairs || lower.includes("repair")) {
    return { status: "repaired", label: "成功（含自修复）" };
  }
  return { status: "success", label: "执行成功" };
}

function isRecord(val: unknown): val is Record<string, unknown> {
  return typeof val === "object" && val !== null && !Array.isArray(val);
}

function asNumberRecord(val: unknown): Record<string, number> {
  if (!isRecord(val)) return {};
  const out: Record<string, number> = {};
  for (const [k, v] of Object.entries(val)) {
    const n = Number(v);
    if (Number.isFinite(n)) out[k] = n;
  }
  return out;
}

function asStringArray(val: unknown): string[] {
  return Array.isArray(val) ? val.map((x) => String(x)) : [];
}

const FORBIDDEN_TRACE_KEYS = new Set([
  "embedding",
  "embeddings",
  "query_embedding",
  "vector",
  "raw_vector",
  "vectors",
  "siliconflow_api_key",
  "embedding_api_key",
  "llm_api_key",
  "api_key",
]);

function scrubSensitiveTraceData(val: unknown, depth = 0): unknown {
  if (depth > 8 || val === null || val === undefined) return val;
  if (Array.isArray(val)) return val.map((item) => scrubSensitiveTraceData(item, depth + 1));
  if (isRecord(val)) {
    const out: Record<string, unknown> = {};
    for (const [k, v] of Object.entries(val)) {
      if (FORBIDDEN_TRACE_KEYS.has(k.toLowerCase())) {
        out[k] = "[REDACTED]";
      } else {
        out[k] = scrubSensitiveTraceData(v, depth + 1);
      }
    }
    return out;
  }
  return val;
}

function parseChannelDiagnostics(raw: unknown): TraceSpanRetrievalChannel[] {
  const list = Array.isArray(raw) ? raw : isRecord(raw) && raw.channel ? [raw] : [];
  return list.filter(isRecord).map((c) => ({
    channel: String(c.channel ?? "unknown"),
    engine: String(c.engine ?? "unknown"),
    invoked: Boolean(c.invoked),
    status: String(c.status ?? "skipped"),
    latencyMs: Number.isFinite(Number(c.latency_ms)) ? Number(c.latency_ms) : 0,
    hitCount: Number.isFinite(Number(c.hit_count)) ? Number(c.hit_count) : 0,
    errorCode: c.error_code ? String(c.error_code) : null,
    reason: c.reason ? String(c.reason) : null,
    modelName: c.model_name ? String(c.model_name) : null,
    modelVersion: c.model_version ? String(c.model_version) : null,
    dimension:
      c.dimension !== undefined && c.dimension !== null && Number.isFinite(Number(c.dimension))
        ? Number(c.dimension)
        : null,
    indexCoverage:
      c.index_coverage !== undefined &&
      c.index_coverage !== null &&
      Number.isFinite(Number(c.index_coverage))
        ? Number(c.index_coverage)
        : null,
    indexedCount:
      c.indexed_count !== undefined &&
      c.indexed_count !== null &&
      Number.isFinite(Number(c.indexed_count))
        ? Number(c.indexed_count)
        : null,
    eligibleCount:
      c.eligible_count !== undefined &&
      c.eligible_count !== null &&
      Number.isFinite(Number(c.eligible_count))
        ? Number(c.eligible_count)
        : null,
    matches: parseRetrieverMatches(c.matches),
  }));
}

function parseTwoStageSummary(raw: unknown): TraceSpanTwoStageSummary | null {
  if (!isRecord(raw)) return null;
  const scoreOf = (value: unknown) =>
    typeof value === "number" && Number.isFinite(value) ? value : undefined;
  const parseCandList = (arr: unknown): TraceSpanTwoStageCandidate[] =>
    (Array.isArray(arr) ? arr : []).filter(isRecord).map((it) => ({
      datasetId: typeof it.dataset_id === "string" ? it.dataset_id : undefined,
      tableRef: String(it.table_ref ?? it.table_name ?? ""),
      displayName: String(it.display_name ?? it.table_name ?? ""),
      isModeled: Boolean(it.is_modeled),
      score: Number.isFinite(Number(it.score)) ? Number(it.score) : 0,
      keywordScore: scoreOf(it.keyword_score),
      fuzzyScore: scoreOf(it.fuzzy_score),
      vectorScore: scoreOf(it.vector_score),
      fusedScore: scoreOf(it.fused_score),
      tableRole: typeof it.table_role === "string" ? it.table_role : undefined,
      matchReason: typeof it.match_reason === "string" ? it.match_reason : undefined,
      coverageRatio: Number.isFinite(Number(it.coverage_ratio)) ? Number(it.coverage_ratio) : 0,
      coveredTerms: asStringArray(it.covered_terms),
      missingTerms: asStringArray(it.missing_terms),
      gatedOut: Boolean(it.gated_out),
      gateReason: typeof it.gate_reason === "string" ? it.gate_reason : null,
    }));
  return {
    catalogAvailable: Boolean(raw.catalog_available),
    arbitrationLevel: scoreOf(raw.arbitration_level),
    arbitrationRule: typeof raw.arbitration_rule === "string" ? raw.arbitration_rule : undefined,
    arbitrationReason: typeof raw.arbitration_reason === "string" ? raw.arbitration_reason : undefined,
    modeledFallbackStatus:
      raw.modeled_fallback_status === "planned" || raw.modeled_fallback_status === "blocked" ||
      raw.modeled_fallback_status === "submitted" || raw.modeled_fallback_status === "failed" ||
      raw.modeled_fallback_status === "executed" ? raw.modeled_fallback_status : undefined,
    modeledFallback: typeof raw.modeled_fallback === "boolean" ? raw.modeled_fallback : undefined,
    strongBypass: Array.isArray(raw.strong_bypass)
      ? raw.strong_bypass.filter(isRecord).map(h => ({
          type: String(h.type ?? ""),
          datasetId: typeof h.dataset_id === "string" ? h.dataset_id : undefined,
          matchReason: String(h.match_reason ?? ""),
          score: scoreOf(h.score),
        }))
      : undefined,
    coreTerms: asStringArray(raw.core_terms),
    preferredRoute: String(raw.preferred_route ?? "fallback"),
    scopedDatasetIds: Array.isArray(raw.scoped_dataset_ids)
      ? asStringArray(raw.scoped_dataset_ids)
      : null,
    stage1Candidates: parseCandList(raw.stage1_candidates),
    gatedOutModeled: parseCandList(raw.gated_out_modeled),
    unmodeledMatches: parseCandList(raw.unmodeled_matches),
  };
}

function parseFusionSummary(raw: unknown): TraceSpanFusionSummary | null {
  if (!isRecord(raw)) return null;
  return {
    method: String(raw.method ?? "rrf"),
    rrfK: Number.isFinite(Number(raw.rrf_k)) ? Number(raw.rrf_k) : undefined,
    weights: isRecord(raw.weights) ? asNumberRecord(raw.weights) : undefined,
    activeChannels: asStringArray(raw.active_channels),
    preDedup: Number.isFinite(Number(raw.pre_dedup)) ? Number(raw.pre_dedup) : undefined,
    postDedup: Number.isFinite(Number(raw.post_dedup)) ? Number(raw.post_dedup) : undefined,
    rerankedCount: Number.isFinite(Number(raw.reranked_count))
      ? Number(raw.reranked_count)
      : undefined,
    finalHits: Number.isFinite(Number(raw.final_hits)) ? Number(raw.final_hits) : undefined,
    fusionLatencyMs: Number.isFinite(Number(raw.fusion_latency_ms))
      ? Number(raw.fusion_latency_ms)
      : undefined,
    reliableVectorThreshold:
      raw.reliable_vector_threshold !== undefined &&
      raw.reliable_vector_threshold !== null &&
      Number.isFinite(Number(raw.reliable_vector_threshold))
        ? Number(raw.reliable_vector_threshold)
        : undefined,
  };
}

function parseRetrieverMatches(raw: unknown): TraceSpanRetrieverMatch[] {
  const rawMatches = Array.isArray(raw) ? raw : [];
  return rawMatches.filter(isRecord).map((m) => {
    const entityType = m.type ? String(m.type) : m.entity_type ? String(m.entity_type) : undefined;
    const code = m.code ? String(m.code) : undefined;
    const datasetCode = m.dataset_code ? String(m.dataset_code) : null;
    const tableName = m.table_name ? String(m.table_name) : null;
    const matchSource = m.match_source ? String(m.match_source) : undefined;
    const matchReason = m.match_reason ? String(m.match_reason) : undefined;
    const rawScoreVal =
      m.raw_score !== undefined && m.raw_score !== null && Number.isFinite(Number(m.raw_score))
        ? Number(m.raw_score)
        : undefined;
    const displayScore = Number.isFinite(Number(m.score))
      ? Number(m.score)
      : rawScoreVal !== undefined
      ? rawScoreVal
      : 0;
    const parts = [entityType, code, datasetCode ?? tableName, matchSource ?? matchReason].filter(
      Boolean
    );
    return {
      name: String(m.name ?? code ?? "未命名对象"),
      score: displayScore,
      note: parts.length > 0 ? parts.join(" · ") : undefined,
      entityType,
      code,
      datasetCode,
      tableName,
      rawScore: rawScoreVal,
      rank:
        m.rank !== undefined && m.rank !== null && Number.isFinite(Number(m.rank))
          ? Number(m.rank)
          : undefined,
      matchSource,
      matchReason,
      channelScores: isRecord(m.channel_scores) ? asNumberRecord(m.channel_scores) : undefined,
      channelRanks: isRecord(m.channel_ranks) ? asNumberRecord(m.channel_ranks) : undefined,
      rrfScore:
        m.rrf_score !== undefined && m.rrf_score !== null && Number.isFinite(Number(m.rrf_score))
          ? Number(m.rrf_score)
          : undefined,
      rrfNorm:
        m.rrf_norm !== undefined && m.rrf_norm !== null && Number.isFinite(Number(m.rrf_norm))
          ? Number(m.rrf_norm)
          : undefined,
      fusedBase:
        m.fused_base !== undefined && m.fused_base !== null && Number.isFinite(Number(m.fused_base))
          ? Number(m.fused_base)
          : undefined,
      weakVectorOnly:
        typeof m.weak_vector_only === "boolean" ? m.weak_vector_only : undefined,
      rrfContributions: isRecord(m.rrf_contributions)
        ? asNumberRecord(m.rrf_contributions)
        : undefined,
      rerankDelta:
        m.rerank_delta !== undefined &&
        m.rerank_delta !== null &&
        Number.isFinite(Number(m.rerank_delta))
          ? Number(m.rerank_delta)
          : undefined,
      rerankReasons: asStringArray(m.rerank_reasons),
    };
  });
}

function parseRetrieverMeta(
  output: unknown,
  attrs: Record<string, unknown>
): TraceSpanRetrieverMeta | undefined {
  const out = isRecord(output) ? output : {};
  const hasAny =
    Object.keys(out).length > 0 ||
    attrs.backend !== undefined ||
    attrs.engine !== undefined ||
    attrs.per_type_counts !== undefined;
  if (!hasAny) return undefined;

  const engine = String(out.backend ?? out.engine ?? attrs.backend ?? attrs.engine ?? "unknown");
  const visibleTables = asStringArray(out.visible_tables);
  const prunedTables = asStringArray(out.pruned_tables);
  const perTypeCounts = isRecord(out.per_type_counts)
    ? asNumberRecord(out.per_type_counts)
    : isRecord(attrs.per_type_counts)
    ? asNumberRecord(attrs.per_type_counts)
    : undefined;
  const filteredOutSummary = isRecord(out.filtered_out_summary)
    ? asNumberRecord(out.filtered_out_summary)
    : undefined;

  const channels = parseChannelDiagnostics(out.channels ?? (out.channel ? out : []));
  const matches = Array.isArray(out.matches)
    ? parseRetrieverMatches(out.matches)
    : out.channel && channels.length === 1 && Array.isArray(channels[0].matches)
    ? channels[0].matches
    : [];
  const fusionSummary = parseFusionSummary(out.fusion_summary);
  const twoStageSummary = parseTwoStageSummary(out.two_stage_retrieval);
  const vectorStatus =
    typeof out.vector_status === "string"
      ? out.vector_status
      : typeof attrs.vector_status === "string"
      ? attrs.vector_status
      : undefined;
  const degradationReason =
    typeof out.degradation_reason === "string"
      ? out.degradation_reason
      : typeof out.error_code === "string"
      ? out.error_code
      : typeof attrs.degradation_reason === "string"
      ? attrs.degradation_reason
      : null;
  const degradationMessage =
    typeof out.degradation_message === "string"
      ? out.degradation_message
      : typeof out.reason === "string"
      ? out.reason
      : null;
  const vectorProfile = isRecord(out.vector_profile) ? out.vector_profile : null;

  const entities: string[] = [];
  if (perTypeCounts) {
    entities.push(
      `分类型召回: ${Object.entries(perTypeCounts)
        .map(([k, v]) => `${k}=${v}`)
        .join(", ")}`
    );
  }
  if (filteredOutSummary && Object.keys(filteredOutSummary).length > 0) {
    entities.push(
      `前置过滤统计: ${Object.entries(filteredOutSummary)
        .map(([k, v]) => `${k}=${v}`)
        .join(", ")}`
    );
  }

  return {
    engine,
    visibleTables,
    prunedTables,
    matches,
    entities,
    perTypeCounts,
    filteredOutSummary,
    vectorStatus,
    degradationReason,
    degradationMessage,
    vectorProfile,
    channels: channels.length > 0 ? channels : undefined,
    fusionSummary,
    twoStageSummary,
  };
}

function parseLLMAssistMeta(raw: unknown): TraceSpanLLMAssistMeta | null {
  if (!isRecord(raw)) return null;
  return {
    triggered: Boolean(raw.triggered),
    triggerReason: typeof raw.trigger_reason === "string" ? raw.trigger_reason : null,
    skippedReason: typeof raw.skipped_reason === "string" ? raw.skipped_reason : null,
    allowedCandidates: asStringArray(raw.allowed_candidates),
    decision: typeof raw.decision === "string" ? raw.decision : null,
    selectedCode: typeof raw.selected_code === "string" ? raw.selected_code : null,
    confidence:
      raw.confidence !== undefined &&
      raw.confidence !== null &&
      Number.isFinite(Number(raw.confidence))
        ? Number(raw.confidence)
        : null,
    reason: typeof raw.reason === "string" ? raw.reason : null,
    validationPassed:
      typeof raw.validation_passed === "boolean" ? raw.validation_passed : null,
    rejectedReason: typeof raw.rejected_reason === "string" ? raw.rejected_reason : null,
  };
}

function parseSelectionMeta(output: unknown): TraceSpanSelectionMeta | undefined {
  if (!isRecord(output) || typeof output.branch !== "string") return undefined;
  const rawSel = isRecord(output.selected_dataset) ? output.selected_dataset : null;
  const rawCands = Array.isArray(output.candidates) ? output.candidates : [];
  const candidates: TraceSpanCandidateScore[] = rawCands
    .filter(isRecord)
    .map((c) => ({
      datasetId: c.dataset_id ? String(c.dataset_id) : undefined,
      code: String(c.code ?? ""),
      name: String(c.name ?? c.code ?? ""),
      sourceTable: c.source_table ? String(c.source_table) : undefined,
      totalScore: Number.isFinite(Number(c.total_score)) ? Number(c.total_score) : 0,
      scores: asNumberRecord(c.scores),
      evidenceTypes: asStringArray(c.evidence_types),
      reasons: asStringArray(c.reasons),
      eliminationReasons: asStringArray(c.elimination_reasons),
      status: String(c.status ?? "eliminated"),
      granularityCompatible:
        typeof c.granularity_compatible === "boolean"
          ? c.granularity_compatible
          : null,
      hasTimeField: typeof c.has_time_field === "boolean" ? c.has_time_field : undefined,
    }));

  return {
    branch: output.branch,
    twoStageSummary: Array.isArray(output.stage1_candidates) || output.modeled_fallback_status ? parseTwoStageSummary(output) : null,
    selectedDataset: rawSel
      ? {
          id: rawSel.id ? String(rawSel.id) : undefined,
          code: String(rawSel.code ?? ""),
          name: String(rawSel.name ?? rawSel.code ?? ""),
          sourceTable: rawSel.source_table ? String(rawSel.source_table) : undefined,
        }
      : null,
    weights: asNumberRecord(output.weights),
    signals: isRecord(output.signals) ? output.signals : undefined,
    filteredOutSummary: isRecord(output.filtered_out_summary)
      ? asNumberRecord(output.filtered_out_summary)
      : undefined,
    candidateCount: Number.isFinite(Number(output.candidate_count))
      ? Number(output.candidate_count)
      : candidates.length,
    candidates,
    clarificationReason:
      typeof output.clarification_reason === "string"
        ? output.clarification_reason
        : null,
    notes: asStringArray(output.notes),
    llmAssist: parseLLMAssistMeta(output.llm_assist),
    coreTerms: asStringArray(output.core_terms),
    gatedOutCandidates: Array.isArray(output.gated_out_candidates)
      ? output.gated_out_candidates.filter(isRecord).map((g) => ({
          code: String(g.code ?? ""),
          name: String(g.name ?? g.code ?? ""),
          missingTerms: asStringArray(g.missing_terms),
          reason: String(g.reason ?? ""),
        }))
      : undefined,
  };
}

function parseContextGroupMap(
  raw: unknown
): Record<string, TraceSpanContextDecision[]> {
  if (!isRecord(raw)) return {};
  const out: Record<string, TraceSpanContextDecision[]> = {};
  for (const [k, v] of Object.entries(raw)) {
    if (!Array.isArray(v)) continue;
    out[k] = v.filter(isRecord).map((item) => ({
      type: String(item.type ?? k),
      code: String(item.code ?? ""),
      name: String(item.name ?? item.code ?? ""),
      reason: String(item.reason ?? ""),
      score:
        item.score !== undefined && Number.isFinite(Number(item.score))
          ? Number(item.score)
          : undefined,
    }));
  }
  return out;
}

function parseContextMeta(output: unknown): TraceSpanContextMeta | undefined {
  if (!isRecord(output) || !isRecord(output.summary_counts)) return undefined;
  const summaryCounts: Record<
    string,
    { before: number; included: number; excluded: number }
  > = {};
  for (const [k, v] of Object.entries(output.summary_counts)) {
    if (!isRecord(v)) continue;
    summaryCounts[k] = {
      before: Number(v.before ?? 0),
      included: Number(v.included ?? 0),
      excluded: Number(v.excluded ?? 0),
    };
  }
  return {
    mode: String(output.mode ?? "track1"),
    summaryCounts,
    included: parseContextGroupMap(output.included),
    excluded: parseContextGroupMap(output.excluded),
  };
}

function sortSpansTopologically(spans: TraceSpan[]): TraceSpan[] {
  const byId = new Map(spans.map((s) => [s.id, s]));
  const children = new Map<string | null, TraceSpan[]>();
  for (const sp of spans) {
    const pid = sp.parentId && byId.has(sp.parentId) ? sp.parentId : null;
    const list = children.get(pid) ?? [];
    list.push(sp);
    children.set(pid, list);
  }
  const ordered: TraceSpan[] = [];
  const visited = new Set<string>();
  const visit = (node: TraceSpan, depth: number) => {
    if (visited.has(node.id)) return;
    visited.add(node.id);
    ordered.push({ ...node, depth });
    for (const child of children.get(node.id) ?? []) {
      visit(child, depth + 1);
    }
  };
  for (const root of children.get(null) ?? []) {
    visit(root, 0);
  }
  for (const sp of spans) {
    if (!visited.has(sp.id)) visit(sp, sp.depth);
  }
  return ordered;
}

export function normalizeAuditTraceDetail(
  raw: BackendAuditTraceDetail | AgentTrace,
  opts?: { includeDevFields?: boolean }
): AgentTrace {
  const includeDevFields = opts?.includeDevFields === true;

  if (!("trace" in raw)) {
    // Already normalized AgentTrace shape
    const existingSpans = raw.spans ?? [];
    const llmCount =
      raw.llmCount ??
      existingSpans.filter((s) => (s.type ?? s.span_kind) === "LLM").length;
    const normalized: AgentTrace = { ...raw, llmCount };
    return includeDevFields
      ? normalized
      : sanitizeTraceForBusinessView(normalized);
  }

  const tr = raw.trace;
  const rawSteps: BackendAuditTraceStep[] = raw.steps ?? [];
  const repairs = raw.repair_history ?? [];
  const egress = raw.egress_audits_summary ?? [];
  const isRecompute =
    Boolean(tr.is_recompute) ||
    tr.track.toLowerCase().includes("recompute");

  // Compute span hierarchy depths from parent_step_id
  const stepIdMap = new Map<string, BackendAuditTraceStep>();
  rawSteps.forEach((s, idx) => {
    const id = s.id ?? s.step_id ?? `step_${idx + 1}`;
    stepIdMap.set(id, s);
  });

  const depthOf = (id: string, seen = new Set<string>()): number => {
    if (seen.has(id)) return 0;
    seen.add(id);
    const s = stepIdMap.get(id);
    const parentId = s?.parent_step_id;
    if (!parentId || !stepIdMap.has(parentId)) return 0;
    return 1 + depthOf(parentId, seen);
  };

  let runningOffset = 0;
  let llmSeq = 0;
  const spans: TraceSpan[] = rawSteps.map((s, idx) => {
    const id = s.id ?? s.step_id ?? `step_${idx + 1}`;
    const kind = normalizeSpanKind(s.span_kind ?? s.step_type ?? s.stage);
    const status = normalizeStepStatus(s.status);
    const dur = Math.max(0, s.duration_ms ?? 0);
    const start = s.start_offset_ms ?? runningOffset;
    if (s.start_offset_ms === undefined && !s.parent_step_id) {
      runningOffset += dur;
    }
    const tokensIn = s.prompt_tokens ?? s.tokens_in ?? 0;
    const tokensOut = s.completion_tokens ?? s.tokens_out ?? 0;
    const isLlm = kind === "LLM";
    if (isLlm) llmSeq += 1;

    const dlpMasks = includeDevFields ? s.dlp_masks ?? [] : undefined;
    const rawOutputVal = includeDevFields ? scrubSensitiveTraceData(s.output_payload) : undefined;
    const rawInputVal = includeDevFields ? scrubSensitiveTraceData(s.input_payload) : undefined;
    const outputStr =
      !includeDevFields
        ? undefined
        : typeof rawOutputVal === "string"
        ? rawOutputVal
        : rawOutputVal !== undefined && rawOutputVal !== null
        ? JSON.stringify(rawOutputVal, null, 2)
        : undefined;

    const safeAttrs = includeDevFields
      ? ((scrubSensitiveTraceData(s.attributes ?? {}) as Record<string, unknown>) ?? {})
      : {};
    const stageName = s.stage ?? undefined;
    const retrieverMeta =
      includeDevFields && (kind === "RETRIEVER" || stageName === "retrieve_fusion")
        ? parseRetrieverMeta(rawOutputVal, safeAttrs)
        : undefined;
    const selectionMeta =
      includeDevFields && stageName === "table_selection"
        ? parseSelectionMeta(rawOutputVal)
        : undefined;
    const contextMeta =
      includeDevFields && stageName === "context_assembly"
        ? parseContextMeta(rawOutputVal)
        : undefined;

    const sqlDiff =
      includeDevFields && (s.before_sql || s.after_sql)
        ? {
            before: s.before_sql ?? tr.generated_sql ?? "",
            after: s.after_sql ?? tr.guarded_sql ?? "",
          }
        : undefined;

    const dbMeta =
      includeDevFields && kind === "DB"
        ? {
            engine: tr.dialect ?? "Read-Only DB",
            conn: "backend_ro_pool",
            rows:
              tr.row_count !== null && tr.row_count !== undefined
                ? `${tr.row_count.toLocaleString("zh-CN")} 行`
                : "—",
            truncated: "见执行属性",
            clsMasked: "见安全策略",
            errorStack: s.error_message ?? undefined,
            sql: s.after_sql ?? tr.guarded_sql ?? undefined,
          }
        : undefined;

    const safeSummary = includeDevFields
      ? s.summary ?? s.error_message ?? `${kind} 阶段执行完成`
      : `${kind === "LLM" ? "语义规划" : "本地执行"}阶段已完成。`;

    return {
      id,
      parentId: s.parent_step_id ?? null,
      parent_step_id: s.parent_step_id ?? null,
      depth: depthOf(id),
      type: kind,
      span_kind: kind,
      stage: includeDevFields ? stageName : undefined,
      name: s.name ?? s.stage ?? `step_${idx + 1}`,
      start,
      dur,
      status,
      badgeText: isLlm ? undefined : s.error_code ?? undefined,
      summary: safeSummary,
      llmSeq: isLlm ? llmSeq : undefined,
      model: includeDevFields ? s.model_name ?? undefined : undefined,
      temperature: includeDevFields ? s.temperature ?? undefined : undefined,
      maxTokens: includeDevFields ? s.max_tokens ?? undefined : undefined,
      ttft: includeDevFields ? s.ttft_ms ?? undefined : undefined,
      tokensIn: includeDevFields && isLlm ? tokensIn : 0,
      tokensOut: includeDevFields && isLlm ? tokensOut : 0,
      cost:
        includeDevFields && s.cost_usd !== null && s.cost_usd !== undefined
          ? typeof s.cost_usd === "number"
            ? `$${s.cost_usd.toFixed(4)}`
            : String(s.cost_usd)
          : undefined,
      dlpMasks,
      messages: includeDevFields ? s.messages : undefined,
      outputFormat: includeDevFields ? s.output_format : undefined,
      output: outputStr,
      inputPayload: includeDevFields ? rawInputVal : undefined,
      outputPayload: includeDevFields ? rawOutputVal : undefined,
      retrieverMeta,
      selectionMeta,
      contextMeta,
      sqlDiff,
      dbMeta,
      rawAttrs: includeDevFields ? safeAttrs : undefined,
    };
  });

  const orderedSpans = sortSpansTopologically(spans);

  // Fallback synthetic root/guardrail spans ONLY for privileged dev view
  if (
    includeDevFields &&
    orderedSpans.length === 0 &&
    (tr.generated_sql || tr.guarded_sql)
  ) {
    orderedSpans.push({
      id: `${tr.id}_gr`,
      parentId: null,
      depth: 0,
      type: "GUARDRAIL",
      span_kind: "GUARDRAIL",
      name: "sqlglot AST 安全校验与改写",
      start: 0,
      dur: Math.max(1, tr.duration_ms ?? 1),
      status: normalizeStepStatus(tr.guard_status),
      summary: (tr.guard_notes_json ?? []).join(" · ") || "AST 安全校验",
      sqlDiff: {
        before: tr.generated_sql ?? "",
        after: tr.guarded_sql ?? "",
      },
      rawAttrs: { guard_status: tr.guard_status, dialect: tr.dialect },
    });
  }

  const steps: TraceStep[] = orderedSpans.map((sp, idx) => ({
    id: sp.id,
    parent_step_id: includeDevFields ? sp.parent_step_id : undefined,
    span_kind: sp.type,
    num: idx + 1,
    name: sp.name,
    category: spanKindCategory(sp.type, sp.status),
    start: sp.start,
    dur: sp.dur,
    status: sp.status,
    color: spanKindColor(sp.type, sp.status),
    isLlm: sp.type === "LLM",
    bizSummary: sp.summary,
    kv: [
      ["类型", sp.type === "LLM" ? "模型规划" : "本地确定性执行"],
      ["耗时", `${sp.dur} ms`],
    ],
    devPayload: includeDevFields ? sp.output : undefined,
    sqlDiff: includeDevFields ? sp.sqlDiff : undefined,
  }));

  const tokensIn =
    egress.reduce((sum, e) => sum + (e.prompt_tokens ?? 0), 0) ||
    orderedSpans.reduce((sum, s) => sum + (s.tokensIn ?? 0), 0);
  const tokensOut =
    egress.reduce((sum, e) => sum + (e.completion_tokens ?? 0), 0) ||
    orderedSpans.reduce((sum, s) => sum + (s.tokensOut ?? 0), 0);
  const llmCount =
    tr.llm_call_count ??
    (orderedSpans.length > 0
      ? orderedSpans.filter((s) => s.type === "LLM").length
      : egress.length);
  const totalRedactions = egress.reduce(
    (sum, e) => sum + (e.redaction_count ?? 0),
    0
  );
  const blockedEgress = egress.filter((e) => !e.allowed).length;
  const totalMs =
    tr.duration_ms ??
    orderedSpans.reduce((max, s) => Math.max(max, s.start + s.dur), 0);

  const st = formatTraceStatus(tr.execution_status, repairs.length > 0, isRecompute);
  const timeStr = tr.created_at
    ? new Date(tr.created_at).toLocaleTimeString("zh-CN", { hour12: false })
    : "—";

  const fullTrace: AgentTrace = {
    id: tr.id,
    time: timeStr,
    user: tr.user_name ?? tr.user_id ?? "未知用户",
    query: tr.question,
    track: tr.track,
    status: st.status,
    statusLabel: st.label,
    isRecompute,
    totalMs,
    llmCount,
    tokensIn,
    tokensOut,
    dlpCount:
      llmCount === 0
        ? "无外网调用（0 字节出网）"
        : blockedEgress > 0
        ? `${blockedEgress} 次出网阻断 / ${totalRedactions} 处脱敏`
        : `0 行明细 / ${totalRedactions} 处脱敏`,
    rlsSummary: (tr.guard_notes_json ?? [])[0] ?? tr.guard_status ?? "—",
    rowsReturned:
      tr.row_count !== null && tr.row_count !== undefined
        ? `${tr.row_count.toLocaleString("zh-CN")} 行`
        : "—",
    defaultFocusSpan:
      orderedSpans.find((s) => s.type === "LLM")?.id ??
      orderedSpans.find((s) => s.status !== "ok")?.id ??
      orderedSpans[0]?.id,
    spans: orderedSpans,
    steps,
    repairHistory: repairs,
    egressAuditsSummary: egress,
  };

  return includeDevFields
    ? fullTrace
    : sanitizeTraceForBusinessView(fullTrace);
}

// ============================================================================
// Exported API Functions (auto-switches between live FastAPI and Mock Adapter)
// ============================================================================

export const api = {
  // --- Auth (/api/v1/auth/*) ---
  // Login clears the previous identity before sending credentials.
  // Callers (AppProvider) atomically commit token + user identity under the same sessionEpoch.
  async login(
    payload: LoginRequest
  ): Promise<{ response: TokenResponse; epoch: number }> {
    const epoch = advanceSessionEpoch();
    setAccessToken(null, epoch);
    const signal = getSessionSignal();
    if (!USE_MOCK) {
      const data = await apiFetch<TokenResponse>("/auth/login", {
        method: "POST",
        body: JSON.stringify(payload),
        signal,
      });
      if (epoch !== sessionEpoch) {
        throw new DOMException("Session superseded", "AbortError");
      }
      return { response: data, epoch };
    }
    await delay(280);
    if (epoch !== sessionEpoch) {
      throw new DOMException("Session superseded", "AbortError");
    }
    const lower = (payload.username ?? "").toLowerCase();
    const isDevDemo =
      lower === "lin_dev" ||
      lower === "lin@company.internal" ||
      lower === "admin";
    const baseUser = isDevDemo ? DEMO_DEV_USER : DEMO_USER;
    return {
      epoch,
      response: {
        access_token: "mock-jwt-access-token",
        token_type: "bearer",
        expires_in: 900,
        user: { ...baseUser, email: payload.username || baseUser.email },
      },
    };
  },

  async refreshSession(
    expectedEpoch?: number
  ): Promise<{ response: TokenResponse; epoch: number }> {
    const epoch = expectedEpoch ?? sessionEpoch;
    const signal = getSessionSignal();
    if (!USE_MOCK) {
      const data = await apiFetch<TokenResponse>("/auth/refresh", {
        method: "POST",
        signal,
      });
      if (epoch !== sessionEpoch) {
        throw new DOMException("Session superseded", "AbortError");
      }
      return { response: data, epoch };
    }
    return {
      epoch,
      response: {
        access_token: "mock-jwt-access-token",
        token_type: "bearer",
        expires_in: 900,
        user: DEMO_USER,
      },
    };
  },

  async logoutRequest(expectedEpoch: number): Promise<{ ok: boolean }> {
    // Pass expectedEpoch to setAccessToken so an older logout finishing after
    // a newer login can NEVER wipe the new session's access token.
    setAccessToken(null, expectedEpoch);
    try {
      if (!USE_MOCK) {
        return await apiFetch<{ ok: boolean }>("/auth/logout", {
          method: "POST",
        });
      }
      return { ok: true };
    } finally {
      setAccessToken(null, expectedEpoch);
    }
  },

  async logout(): Promise<{ ok: boolean; epoch: number }> {
    const epoch = advanceSessionEpoch();
    const res = await this.logoutRequest(epoch);
    return { ...res, epoch };
  },

  async getMe(
    signal?: AbortSignal,
    bearerTokenOverride?: string,
    tenantIdOverride?: string | null
  ): Promise<UserProfile> {
    if (!USE_MOCK) {
      return apiFetch<UserProfile>("/auth/me", {
        signal,
        headers: {
          ...(bearerTokenOverride ? { Authorization: `Bearer ${bearerTokenOverride}` } : {}),
        },
      }, tenantIdOverride);
    }
    return DEMO_USER;
  },

  async changePassword(
    payload: ChangePasswordRequest
  ): Promise<{ response: TokenResponse; epoch: number }> {
    const epoch = sessionEpoch;
    if (!USE_MOCK) {
      const data = await apiFetch<TokenResponse>("/auth/change-password", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      if (epoch !== sessionEpoch) {
        throw new DOMException("Session superseded", "AbortError");
      }
      setAccessToken(data.access_token, epoch);
      return { response: data, epoch };
    }
    if (payload.new_password === payload.current_password) {
      throw new ApiError(
        400,
        "新密码不能与当前密码相同。",
        "PASSWORD_UNCHANGED",
        "New password must be different from current password"
      );
    }
    return {
      epoch,
      response: {
        access_token: "mock-jwt-access-token-rotated",
        token_type: "bearer",
        expires_in: 900,
        user: DEMO_USER,
      },
    };
  },

  async getMyPermissions(
    signal?: AbortSignal
  ): Promise<MyPermissionsResponse> {
    if (!USE_MOCK) {
      return apiFetch<MyPermissionsResponse>("/auth/me/permissions", {
        signal,
      });
    }
    return {
      user_id: DEMO_USER.id,
      tenant_id: DEMO_USER.tenant_id,
      tenant_code: DEMO_USER.tenant_code,
      tenant_name: DEMO_USER.tenant_name,
      username: DEMO_USER.username,
      display_name: DEMO_USER.display_name,
      email: DEMO_USER.email,
      roles: DEMO_USER.roles,
      is_admin: false,
      is_super_admin: false,
      attributes_json: { region: ["华东"], dept: "sales" },
      capabilities: ["chat:ask", "explorer:read_registered", "semantic:read"],
      domains: [
        {
          id: "d-sales",
          code: "sales",
          name: "销售分析域",
          access: "read",
          datasets: [
            {
              dataset_code: "dws_sales_orders",
              dataset_name: "销售订单宽表",
              row_scope_status: "filtered",
              row_scope_summaries: ["按本人属性「region」限定数据范围（当前值：华东）"],
              has_missing_rls_attr: false,
              masked_columns: [
                {
                  column_name: "customer_phone",
                  action: "mask_partial",
                  label: "部分掩码脱敏",
                },
              ],
            },
          ],
        },
      ],
      summary_warnings: [],
    };
  },

  // --- Chat Sessions (/api/v1/chat/sessions) ---
  async createChatSession(
    params: {
      title?: string;
      domain?: DomainKey | string;
      domain_id?: string;
      dataset_id?: string;
    },
    signal?: AbortSignal
  ): Promise<ChatSessionItem> {
    if (!USE_MOCK) {
      return apiFetch<ChatSessionItem>("/chat/sessions", {
        method: "POST",
        body: JSON.stringify(params),
        signal,
      });
    }
    return {
      id: `sess-demo-${Date.now()}`,
      title: params.title ?? "新建演示会话",
      created_at: new Date().toISOString(),
    };
  },

  async getChatSessions(signal?: AbortSignal): Promise<ChatSessionItem[]> {
    if (!USE_MOCK) {
      return apiFetch<ChatSessionItem[]>("/chat/sessions", { signal });
    }
    return [
      {
        id: "sess-demo-001",
        title: "华东销售分析会话",
        created_at: new Date().toISOString(),
      },
    ];
  },

  async getChatMessages(
    sessionId: string,
    signal?: AbortSignal
  ): Promise<ChatMessageItem[]> {
    if (!USE_MOCK) {
      return apiFetch<ChatMessageItem[]>(
        `/chat/sessions/${encodeURIComponent(sessionId)}/messages`,
        { signal }
      );
    }
    return [];
  },

  async submitChatFeedback(
    messageId: string,
    payload: ChatFeedbackPayload
  ): Promise<ChatFeedbackResponse> {
    if (!USE_MOCK) {
      return apiFetch<ChatFeedbackResponse>(
        `/chat/messages/${encodeURIComponent(messageId)}/feedback`,
        {
          method: "POST",
          body: JSON.stringify(payload),
        }
      );
    }
    return {
      id: `fb-mock-${Date.now()}`,
      user_id: DEMO_USER.id,
      chat_message_id: messageId,
      query_trace_id: payload.query_trace_id ?? null,
      rating: payload.rating,
      reason_code: payload.reason_code ?? null,
      comment: payload.comment ?? null,
      promoted_to_golden: false,
      created_at: new Date().toISOString(),
    };
  },

  async exportChatMessage(
    messageId: string,
    format: "csv" | "json" = "csv"
  ): Promise<string> {
    if (!USE_MOCK) {
      const headers = new Headers();
      if (accessTokenMemory) {
        headers.set("Authorization", `Bearer ${accessTokenMemory}`);
      }
      if (activeTenantIdMemory) {
        headers.set("X-Tenant-Id", activeTenantIdMemory);
      }
      const res = await sessionFetch(
        `${API_BASE_URL}/chat/messages/${encodeURIComponent(messageId)}/export?format=${format}`,
        { headers, credentials: "include" }
      );
      if (!res.ok) {
        throw new ApiError(res.status, safeStatusMessage(res.status));
      }
      return res.text();
    }
    return "";
  },

  // --- Chat Track 1 Recompute (/api/v1/chat/recompute) ---
  async switchDimension(token: string) {
    if (USE_MOCK) {
      await delay(35);
      return {
        llm_call_count: 0,
        columns: ["统计口径", "销售额（万元）"],
        raw_rows: [[token, token === "服务方式" ? 38.6 : 31.2]],
        summaryText: "演示数据已按" + token + "重新聚合。",
        traceId: "",
        sql: "",
        truncated: false,
      };
    }
    return apiFetch<RecomputeResponse>("/chat/recompute", {
      method: "POST",
      body: JSON.stringify({ recompute_token: token }),
      signal: getSessionSignal(),
    });
  },
  recomputeSpec(spec: SemanticQuerySpec) {
    return apiFetch<RecomputeResponse>("/chat/recompute", {
      method: "POST", body: JSON.stringify(spec), signal: getSessionSignal(),
    });
  },

  async recomputeTrack1(req: RecomputeRequest): Promise<RecomputeResponse> {
    if (!USE_MOCK) {
      // Send strictly contract-compliant SemanticQuerySpec (extra="forbid")
      return api.recomputeSpec(req.spec);
    }
    const start = performance.now();
    await delay(38);
    const result = computeTrack1Result(req);
    result.durationMs = Math.max(24, Math.round(performance.now() - start));
    return result;
  },

  // --- Chat SSE Ask (/api/v1/chat/sessions/{id}/ask) ---
  async *streamAsk(params: {
    sessionId: string;
    domain: DomainKey | string;
    question: string;
    datasourceId?: string | null;
    anchoredTable?: string | null;
    datasetRef?: string | null;
    track?: "auto" | "track1_spec" | "track2_sql";
    clarificationSelected?: boolean;
    selectedMetricId?: string;
    bindings?: DimensionBinding[];
    mockDimensions?: SemanticDimension[];
    simulateError?: boolean;
    includeDevFields?: boolean;
    signal?: AbortSignal;
  }): AsyncGenerator<ChatSSEEvent, void, unknown> {
    const includeDevFields = params.includeDevFields === true;

    const projectEvent = (evt: ChatSSEEvent): ChatSSEEvent => {
      if (includeDevFields) return evt;
      if (evt.event === "interpretation") {
        return {
          event: "interpretation",
          track: evt.track,
          caliber_badge: evt.caliber_badge,
          explanation: safeBusinessInterpretation(evt.track),
          match_notes: evt.match_notes,
          disambiguation_alternatives: evt.disambiguation_alternatives,
          // Strictly drop sql_preview and spec for non-privileged roles
        };
      }
      if (evt.event === "step_trace") {
        return {
          event: "step_trace",
          step: sanitizeBusinessStep(evt.step),
        };
      }
      if (evt.event === "error") {
        return {
          event: "error",
          code: evt.code,
          detail: safeBusinessSseError(evt.code),
          request_id: evt.request_id,
        };
      }
      return evt;
    };

    if (!USE_MOCK) {
      const res = await sessionFetch(
        `${API_BASE_URL}/chat/sessions/${encodeURIComponent(params.sessionId)}/ask`,
        {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            ...(accessTokenMemory
              ? { Authorization: `Bearer ${accessTokenMemory}` }
              : {}),
            ...(activeTenantIdMemory
              ? { "X-Tenant-Id": activeTenantIdMemory }
              : {}),
          },
          credentials: "include",
          body: JSON.stringify({
            domain: params.datasourceId ? undefined : params.domain,
            question: params.question,
            datasource_id: params.datasourceId ?? undefined,
            anchored_table: params.anchoredTable ?? undefined,
            dataset_ref: params.datasetRef ?? undefined,
            track: params.track ?? "auto",
            clarification_selected: Boolean(params.clarificationSelected),
            selected_metric_id: params.selectedMetricId,
            bindings: params.bindings,
          } satisfies ChatAskRequest),
          signal: params.signal,
        }
      );
      if (!res.ok || !res.body) {
        const errText = await res.text().catch(() => res.statusText);
        throw new ApiError(
          res.status,
          safeStatusMessage(res.status),
          undefined,
          `SSE (${res.status}): ${errText}`
        );
      }
      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      const VALID_DONE_STATUSES = new Set([
        "completed",
        "clarification_required",
        "async_submitted",
        "failed",
      ]);
      let buffer = "";
      let pendingCR = false;
      let sawValidDone = false;
      let terminalError = false;

      const parseFrame = (chunk: string): ChatSSEEvent | null => {
        if (!chunk.trim()) return null;
        let currentEvent = "message";
        const dataLines: string[] = [];
        for (const rawLine of chunk.split("\n")) {
          if (rawLine.startsWith(":")) continue; // SSE comment / keepalive
          if (rawLine.startsWith("event:")) {
            currentEvent = rawLine.slice(6).trim();
          } else if (rawLine.startsWith("data:")) {
            dataLines.push(rawLine.slice(5).trimStart());
          }
        }
        if (dataLines.length === 0) return null;
        const rawData = dataLines.join("\n");
        let parsed: Record<string, unknown>;
        try {
          parsed = JSON.parse(rawData) as Record<string, unknown>;
        } catch {
          terminalError = true;
          return {
            event: "error",
            code: "SSE_PARSE_ERROR",
            detail: "流式事件 JSON 解析失败，已中止展示不完整结果。",
            request_id: "client_sse_parse",
          };
        }
        if (currentEvent === "done") {
          const rawStatus = parsed.status;
          if (
            typeof rawStatus !== "string" ||
            !VALID_DONE_STATUSES.has(rawStatus)
          ) {
            terminalError = true;
            return {
              event: "error",
              code: "SSE_INVALID_DONE",
              detail: "收到非法的流式结束状态，已中止处理。",
              request_id: "client_sse_done",
            };
          }
          sawValidDone = true;
        }
        return projectEvent({ ...parsed, event: currentEvent } as ChatSSEEvent);
      };

      while (true) {
        const { done, value } = await reader.read();
        if (done) {
          let tail = decoder.decode();
          if (pendingCR) {
            tail = "\r" + tail;
            pendingCR = false;
          }
          buffer += tail.replace(/\r\n/g, "\n").replace(/\r/g, "\n");
          for (const chunk of buffer.split("\n\n")) {
            const evt = parseFrame(chunk);
            if (evt) yield evt;
            if (terminalError || sawValidDone) return;
          }
          break;
        }
        let text = decoder.decode(value, { stream: true });
        if (pendingCR) {
          text = "\r" + text;
          pendingCR = false;
        }
        // Hold a trailing '\r' in case the next chunk starts with '\n'
        if (text.endsWith("\r")) {
          pendingCR = true;
          text = text.slice(0, -1);
        }
        buffer += text.replace(/\r\n/g, "\n").replace(/\r/g, "\n");
        const parts = buffer.split("\n\n");
        buffer = parts.pop() ?? "";
        for (const chunk of parts) {
          const evt = parseFrame(chunk);
          if (evt) yield evt;
          if (terminalError || sawValidDone) {
            void reader.cancel().catch(() => undefined);
            return;
          }
        }
      }

      if (!sawValidDone && !terminalError && !params.signal?.aborted) {
        yield {
          event: "error",
          code: "SSE_INCOMPLETE_STREAM",
          detail: "服务端流式连接在收到 done 事件前中断，请重试查询。",
          request_id: "client_sse_eof",
        };
      }
      return;
    }

    // Mock 6-step SSE stream with realistic timings + step_trace
    const dims = params.mockDimensions ?? INITIAL_DIMENSIONS;
    const delivery = dims
      .filter(
        (d) =>
          ["sales_channel", "service_type"].includes(d.code) &&
          d.enumValues.some((e) => [e.label, ...e.alias.split("/")].includes("外卖"))
      )
      .sort((a, b) => (b.disambiguation_priority ?? 0) - (a.disambiguation_priority ?? 0));
    const notes: string[] = [];
    const switches = [];
    if (params.question.includes("外卖") && delivery.length === 2) {
      const selected =
        params.bindings?.find((b) => b.term === "外卖")?.dimension ??
        (/渠道/.test(params.question)
          ? "sales_channel"
          : /服务方式|自提|堂食/.test(params.question)
            ? "service_type"
            : null);
      if (
        !selected &&
        (!delivery.every((d) => d.ambiguity_policy === "default_priority") ||
          (delivery[0].disambiguation_priority ?? 0) === (delivery[1].disambiguation_priority ?? 0))
      ) {
        yield {
          event: "clarification",
          question: "“外卖”有多种含义，您想按哪个口径筛选？",
          options: delivery.map((d) => ({
            label: d.name + " · " + d.desc,
            value: d.code,
            binding: { term: "外卖", dimension: d.code },
          })),
        };
        yield { event: "done", status: "clarification_required" };
        return;
      }
      const target = delivery.find((d) => d.code === selected) ?? delivery[0];
      notes.push("已按" + target.name + "筛选");
      if (!selected)
        switches.push({
          dimension: delivery[1].code,
          label: delivery[1].name,
          recompute_token: delivery[1].name,
        });
    }
    if (/iphone 16 pro/i.test(params.question)) {
      const selected = params.bindings?.find((b) => b.dimension === "sku")?.canonical_value;
      if (!selected && dims.find((d) => d.code === "sku")?.multi_match_policy === "clarify") {
        yield {
          event: "clarification",
          question: "商品匹配到多个值，请选择具体规格。",
          options: ["iPhone 16 Pro 128GB", "iPhone 16 Pro 256GB"].map((label) => ({
            label,
            value: label,
            binding: { term: "iPhone 16 Pro", dimension: "sku", canonical_value: label },
          })),
        };
        yield { event: "done", status: "clarification_required" };
        return;
      }
      notes.push(selected ? "已按所选规格筛选" : "商品已按包含匹配聚合");
    }
    const stages = [
      { stage: "retrieve", message: "权限裁剪与语义检索", kind: "RETRIEVER" as SpanKind, dur: 150 },
      { stage: "rewrite", message: "意图识别与多轮指代改写", kind: "LLM" as SpanKind, dur: 110 },
      { stage: "plan", message: "智能体规划 / 生成查询", kind: "LLM" as SpanKind, dur: 480 },
      { stage: "guardrail", message: "sqlglot AST 安全校验与 RLS 改写", kind: "GUARDRAIL" as SpanKind, dur: 55 },
      { stage: "execute", message: "只读数据源执行查询", kind: "DB" as SpanKind, dur: 180 },
      { stage: "summary", message: "生成本地规则模板摘要", kind: "CHAIN" as SpanKind, dur: 85 },
    ];

    let offset = 0;
    for (let i = 0; i < stages.length; i++) {
      if (params.signal?.aborted) return;
      const st = stages[i];
      yield { event: "stage", stage: st.stage, message: st.message };
      await delay(220);
      if (params.signal?.aborted) return;
      yield projectEvent({
        event: "step_trace",
        step: {
          id: `live_sp_${i + 1}`,
          span_kind: st.kind,
          num: i + 1,
          name: st.message,
          category: spanKindCategory(st.kind, "ok"),
          start: offset,
          dur: st.dur,
          status: params.simulateError && i === 3 ? "error" : "ok",
          color: spanKindColor(
            st.kind,
            params.simulateError && i === 3 ? "error" : "ok"
          ),
          isLlm: st.kind === "LLM",
          bizSummary: st.message,
          kv: [["执行状态", "已完成"], ["耗时", `${st.dur}ms`]],
        },
      });
      offset += st.dur;

      if (params.simulateError && i === 3) {
        yield {
          event: "error",
          code: "AST_VALIDATION_TIMEOUT",
          detail: "模拟演示：sqlglot AST 校验节点瞬时超时，已保留已完成步骤，请点击重试。",
          request_id: "req_demo_err_01",
        };
        yield { event: "done", status: "failed", query_trace_id: "tr_20251225_51b09" };
        return;
      }
    }

    const isExcel = Boolean(
      params.domain === "excel" ||
        params.anchoredTable?.includes("upload_q4_sales")
    );
    const isFinance = params.domain === "finance";
    const isBlocked = /drop\s+table|delete\s+from|薪资/i.test(params.question);

    if (isBlocked) {
      yield {
        event: "error",
        code: "SQL_GUARD_BLOCKED",
        detail: "AST 网关已阻断：检测到非法 DDL/DML 或跨敏感域无权表访问，已写入安全审计日志（0 行数据暴露）。",
        request_id: "req_guard_block_51b09",
      };
      yield { event: "done", status: "failed", query_trace_id: "tr_20251225_51b09" };
      return;
    }

    yield projectEvent({
      event: "interpretation",
      match_notes:notes,disambiguation_alternatives:switches,
      caliber_badge: isExcel ? null : "certified",
      track: isExcel ? "file_sandbox" : "track1_spec",
      explanation: isFinance
        ? "高敏财务域：强制绑定法人主体 RLS 与 no_egress 防出网策略。"
        : isExcel
        ? "本地 DuckDB 沙箱探索性口径（LIMIT 1000），原始明细 0 出网。"
        : "Track 1 已认证语义口径编译，已强制注入华东大区 RLS。",
      sql_preview: includeDevFields
        ? isExcel
          ? 'SELECT city, COUNT(*) AS store_cnt, ROUND(SUM(gmv_amount), 2) AS total_gmv\nFROM sandbox_u1024."upload_q4_sales"\nGROUP BY city\nORDER BY total_gmv DESC\nLIMIT 1000;'
          : isFinance
          ? "SELECT entity_id, ROUND(SUM(gl_credit_amt - gl_debit_amt)/10000.0, 2) AS fin_rev_wan\nFROM dw_fin.dws_gl_rev\nWHERE posting_date BETWEEN '2025-11-01' AND '2025-11-30'\n  AND entity_id IN ('CN01', 'CN02') /* [AST RLS · no_egress] */\nGROUP BY entity_id;"
          : "SELECT city_name, ROUND(SUM(paid_amt - refund_amt - tax_amt)/10000.0, 1) AS net_rev_wan\nFROM dw_sales.dws_sales_order_day\nWHERE order_date BETWEEN '2025-11-01' AND '2025-11-30'\n  AND region_code = 'EAST_CN' /* [AST RLS Injected] */\nGROUP BY city_name\nORDER BY net_rev_wan DESC\nLIMIT 1000;"
        : undefined,
    });

    yield {
      event: "result",
      caliber_badge: isExcel ? null : "certified",
      columns: isFinance
        ? ["法人主体", "确认收入(万元)", "预算达成率(%)"]
        : isExcel
        ? ["城市", "异常门店数", "涉及促销额(元)"]
        : ["城市", "净销售额(万元)", "同比(%)"],
      column_types: ["string", "number", "number"],
      rows: isFinance
        ? [
            ["CN01 上海主体", 618.0, 103.0],
            ["CN02 浙江主体", 482.5, 104.9],
          ]
        : isExcel
        ? [
            ["上海", 4, 645100],
            ["南京", 3, 512400],
            ["苏州", 2, 428600],
            ["杭州", 3, 389200],
          ]
        : [
            ["上海", 462.5, 18.4],
            ["杭州", 360.2, 21.1],
            ["南京", 238.6, 12.6],
            ["苏州", 194.8, 15.2],
          ],
      row_count: isFinance ? 2 : 4,
      truncated: isExcel,
      duration_ms: isFinance ? 1190 : isExcel ? 1580 : 1420,
      chart_hint: "bar",
    };

    yield {
      event: "summary",
      content: isFinance
        ? "本地规则摘要（已禁用外部 AI）：2025-11 授权法人主体合计确认收入 1,100.5 万元，均达成月度预算目标，明细 0 出网。"
        : isExcel
        ? includeDevFields
          ? `本地规则摘要：基于沙箱表 ${params.anchoredTable || "upload_q4_sales"} 共匹配 4 个城市门店汇总，上海涉及促销额最高（645,100 元）；结果已按 LIMIT 1000 保护。`
          : "本地规则摘要：基于您上传的沙箱数据共匹配 4 个城市门店汇总，上海涉及促销额最高（645,100 元）；结果已受控保护。"
        : includeDevFields
        ? "本地规则摘要：华东核心 4 城净销售额合计 1,256.1 万元，杭州同比增速领先（+21.1%）。已自动注入 region_code = 'EAST_CN'。"
        : "本地规则摘要：华东核心 4 城净销售额合计 1,256.1 万元，杭州同比增速领先（+21.1%），已按权限范围过滤。",
      dlp_level: isFinance ? "L3" : "L1",
    };

    yield {
      event: "done",
      query_trace_id: isFinance
        ? "tr_20251225_39d44"
        : isExcel
        ? "tr_20251225_74c2e"
        : "tr_20251225_98a1f",
      status: "completed",
    };
  },

  // --- Data Explorer (strict real datasourceId, no hardcoded "all"/"default") ---
  async getExplorerTree(datasourceId: string): Promise<ExplorerTable[]> {
    if (!USE_MOCK) {
      const res = await apiFetch<ExplorerTreeResponse | ExplorerTable[]>(
        `/datasources/${encodeURIComponent(datasourceId)}/explorer/tree`
      );
      return Array.isArray(res) ? res : res.tables ?? [];
    }
    const all = Object.values(EXPLORER_TABLES);
    return datasourceId === "all"
      ? all
      : all.filter((t) => t.dsId === datasourceId);
  },

  async getExplorerTableSchema(
    datasourceId: string,
    tableRef: string
  ): Promise<ExplorerTableSchemaResponse> {
    if (!USE_MOCK) {
      return apiFetch<ExplorerTableSchemaResponse>(
        `/datasources/${encodeURIComponent(datasourceId)}/explorer/tables/${encodeURIComponent(tableRef)}/schema`
      );
    }
    const table =
      Object.values(EXPLORER_TABLES).find(
        (t) => `${t.schema}.${t.id}` === tableRef || t.id === tableRef
      ) ?? EXPLORER_TABLES.dws_sales_order_day;
    return {
      datasource_id: table.dsId,
      table: `${table.schema}.${table.id}`,
      columns: table.columns,
      rows_est: table.rowsEst,
      guardrail: table.guardrail,
    };
  },

  async previewExplorerTable(
    datasourceId: string,
    tableRef: string,
    limit = 50
  ): Promise<ExplorerPreviewResponse> {
    if (!USE_MOCK) {
      const data = await apiFetch<ExplorerPreviewResponse>(
        `/datasources/${encodeURIComponent(datasourceId)}/explorer/tables/${encodeURIComponent(tableRef)}/preview`,
        {
          method: "POST",
          body: JSON.stringify({ page: 1, page_size: limit, limit }),
        }
      );
      return {
        ...data,
        datasourceId,
        auditWritten: data.auditWritten ?? true,
      };
    }
    const table =
      Object.values(EXPLORER_TABLES).find(
        (t) => `${t.schema}.${t.id}` === tableRef || t.id === tableRef
      ) ?? EXPLORER_TABLES.dws_sales_order_day;
    return {
      tableId: table.id,
      datasourceId: table.dsId,
      limit,
      hasMore: table.rows.length >= limit,
      rows: table.rows.slice(0, limit),
      durationMs: 42,
      traceId: "tr_20251225_98a1f",
      auditWritten: true,
      executionTrack: "explorer_preview",
      guardrailStatus: "PASS",
    };
  },

  // --- Agent Traces (/api/v1/audit/traces) ---
  async getTraces(opts?: {
    includeDevFields?: boolean;
    signal?: AbortSignal;
  }): Promise<AgentTrace[]> {
    const includeDevFields = opts?.includeDevFields === true;
    if (!USE_MOCK) {
      const data = await apiFetch<
        | BackendAuditTraceDetail[]
        | AgentTrace[]
        | { items: (BackendAuditTraceDetail | AgentTrace)[] }
      >("/audit/traces", { signal: opts?.signal });
      const list = Array.isArray(data) ? data : data.items ?? [];
      return list.map((item) =>
        normalizeAuditTraceDetail(item, { includeDevFields })
      );
    }
    return Object.values(INITIAL_TRACES).map((tr) =>
      includeDevFields ? tr : sanitizeTraceForBusinessView(tr)
    );
  },

  async getTraceById(
    traceId: string,
    opts?: { includeDevFields?: boolean; signal?: AbortSignal }
  ): Promise<AgentTrace | null> {
    const includeDevFields = opts?.includeDevFields === true;
    if (!USE_MOCK) {
      const data = await apiFetch<BackendAuditTraceDetail | AgentTrace>(
        `/audit/traces/${encodeURIComponent(traceId)}`,
        { signal: opts?.signal }
      );
      return normalizeAuditTraceDetail(data, { includeDevFields });
    }
    const found = INITIAL_TRACES[traceId];
    if (!found) return null;
    return includeDevFields ? found : sanitizeTraceForBusinessView(found);
  },

  // --- Datasources (/api/v1/datasources) ---
  async getDatasources(signal?: AbortSignal): Promise<DatasourceItem[]> {
    if (!USE_MOCK) {
      const data = await apiFetch<DatasourceItem[] | { items: DatasourceItem[] }>(
        "/datasources",
        { signal }
      );
      return Array.isArray(data) ? data : data.items ?? [];
    }
    return INITIAL_DATASOURCES;
  },

  async testDatasourceConnection(
    payload: CreateDatasourcePayload,
    signal?: AbortSignal
  ): Promise<DatasourceTestResult> {
    if (!USE_MOCK) {
      return apiFetch<DatasourceTestResult>("/datasources/test", {
        method: "POST",
        body: JSON.stringify(payload),
        signal,
      });
    }
    await delay(420);
    return {
      ok: true,
      latency_ms: 19,
      server_version: `${payload.engine} (演示)`,
      is_read_only_verified: true,
    };
  },

  async testExistingDatasource(
    id: string,
    signal?: AbortSignal
  ): Promise<DatasourceTestResult> {
    if (!USE_MOCK) {
      return apiFetch<DatasourceTestResult>(
        `/datasources/${encodeURIComponent(id)}/test`,
        { method: "POST", signal }
      );
    }
    await delay(280);
    return {
      ok: true,
      latency_ms: 18,
      is_read_only_verified: true,
    };
  },

  async setUnmodeledQuery(
    datasource: DatasourceItem,
    allowed: boolean,
    signal?: AbortSignal
  ): Promise<DatasourceItem> {
    const patch = { allow_unmodeled_query: allowed };
    if (USE_MOCK) return { ...datasource, ...patch };
    return apiFetch<DatasourceItem>(`/datasources/${encodeURIComponent(datasource.id)}`, {
      method: "PATCH",
      body: JSON.stringify(patch),
      signal,
    });
  },

  async createDatasource(
    payload: CreateDatasourcePayload,
    signal?: AbortSignal
  ): Promise<DatasourceItem> {
    if (!USE_MOCK) {
      return apiFetch<DatasourceItem>("/datasources", {
        method: "POST",
        body: JSON.stringify(payload),
        signal,
      });
    }
    await delay(300);
    const abbr =
      payload.engine === "PostgreSQL"
        ? "PG"
        : payload.engine === "MySQL"
        ? "MY"
        : payload.engine === "ClickHouse"
        ? "CH"
        : "SR";
    return {
      id: `ds-${Date.now()}`,
      allow_unmodeled_query: payload.allow_unmodeled_query ?? true,
      name: payload.name,
      engine: payload.engine,
      cat:
        payload.engine === "PostgreSQL" || payload.engine === "MySQL"
          ? "oltp"
          : "olap",
      phase: "一期",
      status: "在线",
      latency: "19ms",
      host: `${payload.host}:${payload.port}`,
      color: "#1D4ED8",
      bg: "#EFF6FF",
      abbr,
      note: `只读账号 ${payload.username} · AES-256-GCM 加密托管`,
    };
  },

  // --- File Uploads (/api/v1/files) ---
  async listUploadedFiles(signal?: AbortSignal): Promise<UploadedFileItem[]> {
    if (!USE_MOCK) {
      const data = await apiFetch<
        UploadedFileItem[] | { items: UploadedFileItem[] }
      >("/files", { signal });
      return Array.isArray(data) ? data : data.items ?? [];
    }
    return [
      {
        id: "mock-file-q4",
        original_filename: "upload_q4_sales.csv",
        file_ext: ".csv",
        schema_name: "sandbox_u1024",
        table_name: "upload_q4_sales",
        datasource_id: "ds5",
        size_bytes: 184320,
        row_count: 2348,
        ttl_hours: 24,
        expires_at: null,
        status: "ready",
        created_at: "2025-12-25T10:00:00+08:00",
      },
    ];
  },

  async deleteUploadedFile(
    fileId: string,
    signal?: AbortSignal
  ): Promise<{ ok: boolean; id: string }> {
    if (!USE_MOCK) {
      return apiFetch<{ ok: boolean; id: string }>(
        `/files/${encodeURIComponent(fileId)}`,
        { method: "DELETE", signal }
      );
    }
    await delay(200);
    return { ok: true, id: fileId };
  },

  async uploadDataFile(
    file: File,
    ttlScope: "session" | "team"
  ): Promise<FileUploadResponse> {
    if (!USE_MOCK) {
      const form = new FormData();
      form.append("file", file);
      form.append("ttl_hours", ttlScope === "session" ? "24" : "168");
      return apiFetch<FileUploadResponse>("/files/upload", {
        method: "POST",
        body: form,
      });
    }
    await delay(400);
    const base = file.name.replace(/\.(csv|xlsx|txt)$/i, "");
    return {
      file_id: `file-mock-${Date.now()}`,
      table_name: base,
      schema_name: "sandbox_u1024",
      row_count: 2348,
      ttl_hours: ttlScope === "session" ? 24 : 168,
    };
  },

  // --- Semantic Layer (/api/v1/semantic/*) ---
  getMetricDatasets(domainId: string, signal: AbortSignal) {
    return apiFetch<MetricDataset[]>(
      `/semantic/datasets?active_only=true&domain_id=${encodeURIComponent(domainId)}`,
      { signal }
    );
  },

  trialMetric(body: {
    dataset_id: string;
    code: string;
    python_config: PythonMetricConfig;
    mode: "mock" | "real";
    group_cols: string[];
    rows: unknown[];
  }) {
    return apiFetch<MetricTrialResult>("/semantic/metrics/trial", {
      method: "POST", body: JSON.stringify(body), signal: getSessionSignal(),
    });
  },

  saveMetric(id: string | undefined, body: Record<string, unknown>) {
    return apiFetch<{ status: string }>(id ? `/semantic/metrics/${id}` : "/semantic/metrics", {
      method: id ? "PATCH" : "POST", body: JSON.stringify(body), signal: getSessionSignal(),
    });
  },

  setMetricStatus(id: string, status: "certified" | "deprecated") {
    return apiFetch(`/semantic/metrics/${id}/status`, {
      method: "POST", body: JSON.stringify({ status }), signal: getSessionSignal(),
    });
  },

  async getSemanticDomains(
    signal?: AbortSignal
  ): Promise<SemanticDomainItem[]> {
    if (!USE_MOCK) {
      return apiFetch<SemanticDomainItem[]>("/semantic/domains", { signal });
    }
    return [
      {
        id: "dom-sales",
        code: "sales",
        name: "销售分析域",
        description: "区域销售与经营分析",
        egress_dlp_level: "L1",
        no_egress: false,
        is_active: true,
      },
      {
        id: "dom-growth",
        code: "growth",
        name: "客户增长域",
        description: "客户增长分析",
        egress_dlp_level: "L1",
        no_egress: false,
        is_active: true,
      },
      {
        id: "dom-finance",
        code: "finance",
        name: "财务域",
        description: "高敏财务域",
        egress_dlp_level: "L3",
        no_egress: true,
        is_active: true,
      },
    ];
  },

  async getSemanticWorkspace(
    domainCode: string,
    signal?: AbortSignal
  ): Promise<SemanticWorkspaceResponse> {
    if (!USE_MOCK) {
      return apiFetch<SemanticWorkspaceResponse>(
        `/semantic/workspace/${encodeURIComponent(domainCode)}`,
        { signal }
      );
    }
    return {
      domain: {
        id: `dom-${domainCode}`,
        code: domainCode,
        name: domainCode === "finance" ? "财务域" : "销售分析域",
        description: "",
        egress_dlp_level: domainCode === "finance" ? "L3" : "L1",
        no_egress: domainCode === "finance",
        is_active: true,
      },
      metrics: INITIAL_METRICS,
      dimensions: INITIAL_DIMENSIONS,
      rules: INITIAL_RULES,
      goldenSqls: INITIAL_GOLDEN_SQLS,
    };
  },

  async getSemanticBundle(domainCode = "sales"): Promise<{
    metrics: SemanticMetric[];
    dimensions: SemanticDimension[];
    rules: BusinessRule[];
    goldenSqls: GoldenSqlItem[];
  }> {
    if (!USE_MOCK) {
      const ws = await api.getSemanticWorkspace(domainCode);
      return {
        metrics: ws.metrics,
        dimensions: ws.dimensions,
        rules: ws.rules,
        goldenSqls: ws.goldenSqls,
      };
    }
    return {
      metrics: INITIAL_METRICS,
      dimensions: INITIAL_DIMENSIONS,
      rules: INITIAL_RULES,
      goldenSqls: INITIAL_GOLDEN_SQLS,
    };
  },

  async exportSemanticYaml(
    domainCode: string,
    format: "json" | "yaml" = "json",
    signal?: AbortSignal
  ): Promise<YamlExportJsonResponse> {
    if (!USE_MOCK) {
      return apiFetch<YamlExportJsonResponse>(
        `/semantic/yaml/export?domain_code=${encodeURIComponent(domainCode)}&format=${format}`,
        { signal }
      );
    }
    return { domain_code: domainCode, yaml_content: "", counts: {} };
  },

  async importSemanticYaml(payload: {
    yaml_content: string;
    default_datasource_id?: string;
    dry_run?: boolean;
  }): Promise<YamlImportSummary> {
    return apiFetch<YamlImportSummary>("/semantic/yaml/import", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  saveDimension(id: string | undefined, payload: Record<string, unknown>) {
    return apiFetch<{ id: string }>(
      id ? `/semantic/dimensions/${encodeURIComponent(id)}` : "/semantic/dimensions",
      {
        method: id ? "PATCH" : "POST",
        body: JSON.stringify(payload),
        signal: getSessionSignal(),
      }
    );
  },
  syncDimension(id: string) {
    return apiFetch<{
      sample: string[];
      sync_status: string;
      synced_value_count: number;
      last_synced_at: string;
      truncated: boolean;
    }>(`/semantic/dimensions/${encodeURIComponent(id)}/sync-values`, {
      method: "POST",
      signal: getSessionSignal(),
    });
  },
  async updateSemanticRule(
    ruleId: string,
    payload: {
      is_active?: boolean;
      title?: string;
      rule_text?: string;
      metadata_json?: Record<string, unknown>;
    }
  ): Promise<Record<string, unknown>> {
    return apiFetch<Record<string, unknown>>(
      `/semantic/rules/${encodeURIComponent(ruleId)}`,
      {
        method: "PATCH",
        body: JSON.stringify(payload),
      }
    );
  },

  async verifyGoldenSql(
    goldenSqlId: string,
    isVerified = true
  ): Promise<Record<string, unknown>> {
    return apiFetch<Record<string, unknown>>(
      `/semantic/golden-sqls/${encodeURIComponent(goldenSqlId)}/verify`,
      {
        method: "POST",
        body: JSON.stringify({ is_verified: isVerified }),
      }
    );
  },

  async getEmbeddingStatus(
    domainId?: string,
    signal?: AbortSignal
  ): Promise<Record<string, unknown>> {
    const qs = domainId ? `?domain_id=${encodeURIComponent(domainId)}` : "";
    return apiFetch<Record<string, unknown>>(`/semantic/embeddings/status${qs}`, {
      signal,
    });
  },

  async getEmbeddingEntries(
    params?: {
      domain_id?: string;
      entity_type?: string;
      status?: string;
      profile_scope?: "active" | "all";
      include_unindexed?: boolean;
      search?: string;
      limit?: number;
      offset?: number;
    },
    signal?: AbortSignal
  ): Promise<{
    total: number;
    status_summary: Record<string, number>;
    items: Array<{
      id: string;
      entity_type: string;
      entity_id: string;
      entity_name: string;
      entity_code: string;
      domain_id: string | null;
      domain_name: string | null;
      dataset_id: string | null;
      provider: string;
      model_name: string;
      model_version: string;
      dimension: number;
      is_current_profile: boolean;
      content_hash: string;
      status: string;
      has_vector: boolean;
      vector_dim: number;
      no_egress: boolean;
      is_sensitive: boolean;
      error_code: string | null;
      error_message: string | null;
      indexed_at: string | null;
      updated_at: string | null;
    }>;
  }> {
    const qs = new URLSearchParams();
    if (params?.domain_id) qs.set("domain_id", params.domain_id);
    if (params?.entity_type) qs.set("entity_type", params.entity_type);
    if (params?.status) qs.set("status", params.status);
    if (params?.profile_scope) qs.set("profile_scope", params.profile_scope);
    if (params?.include_unindexed !== undefined) {
      qs.set("include_unindexed", String(params.include_unindexed));
    }
    if (params?.search) qs.set("search", params.search);
    if (params?.limit !== undefined) qs.set("limit", String(params.limit));
    if (params?.offset !== undefined) qs.set("offset", String(params.offset));
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return apiFetch(`/semantic/embeddings/entries${suffix}`, { signal });
  },

  async syncEmbeddings(payload: {
    mode?: "incremental" | "build" | "rebuild";
    domain_id?: string | null;
    dry_run?: boolean;
    deactivate_other_profiles?: boolean;
  }): Promise<Record<string, unknown>> {
    return apiFetch<Record<string, unknown>>("/semantic/embeddings/sync", {
      method: "POST",
      body: JSON.stringify({
        mode: payload.mode ?? "incremental",
        domain_id: payload.domain_id ?? null,
        dry_run: Boolean(payload.dry_run),
        deactivate_other_profiles: Boolean(payload.deactivate_other_profiles),
      }),
    });
  },

  async invalidateEmbeddings(payload: {
    entity_type:
      | "dataset"
      | "metric"
      | "dimension"
      | "business_rule"
      | "golden_sql"
      | "table_catalog";
    entity_id: string;
    delete_rows?: boolean;
  }): Promise<{ ok: boolean; affected: number }> {
    return apiFetch<{ ok: boolean; affected: number }>("/semantic/embeddings/invalidate", {
      method: "POST",
      body: JSON.stringify({
        entity_type: payload.entity_type,
        entity_id: payload.entity_id,
        delete_rows: Boolean(payload.delete_rows),
      }),
    });
  },

  // --- Feedback & Eval (/api/v1/eval/*) ---
  async getEvalFeedbacks(): Promise<EvalFeedbackItem[]> {
    if (!USE_MOCK) {
      return apiFetch<EvalFeedbackItem[]>("/eval/feedbacks");
    }
    return INITIAL_EVAL_FEEDBACKS;
  },

  // --- Governance RBAC / ABAC (/api/v1/governance/*) ---
  async getGovernanceUsers(params?: {
    keyword?: string;
    role?: string;
    is_active?: boolean;
    page?: number;
    page_size?: number;
    signal?: AbortSignal;
  }): Promise<GovernanceUserListResponse> {
    if (USE_MOCK) {
      const now = new Date().toISOString();
      const items: GovernanceUserItem[] = [
        {
          id: DEMO_DEV_USER.id,
          username: DEMO_DEV_USER.username,
          email: DEMO_DEV_USER.email,
          display_name: DEMO_DEV_USER.display_name,
          is_active: true,
          roles: ["admin"],
          role_ids: ["r-admin"],
          attributes_json: DEMO_DEV_USER.attributes_json ?? {},
          active_session_count: 1,
          last_login_at: DEMO_DEV_USER.last_login_at,
          created_at: now,
          updated_at: now,
        },
        {
          id: DEMO_USER.id,
          username: DEMO_USER.username,
          email: DEMO_USER.email,
          display_name: DEMO_USER.display_name,
          is_active: true,
          roles: ["analyst"],
          role_ids: ["r-analyst"],
          attributes_json: { region: ["华东"], dept: "sales" },
          active_session_count: 1,
          last_login_at: DEMO_USER.last_login_at,
          created_at: now,
          updated_at: now,
        },
      ];
      return { items, total: items.length, page: 1, page_size: 20 };
    }
    const qs = new URLSearchParams();
    if (params?.keyword) qs.set("keyword", params.keyword);
    if (params?.role) qs.set("role", params.role);
    if (params?.is_active !== undefined) {
      qs.set("is_active", String(params.is_active));
    }
    if (params?.page) qs.set("page", String(params.page));
    if (params?.page_size) qs.set("page_size", String(params.page_size));
    const q = qs.toString();
    return apiFetch<GovernanceUserListResponse>(
      `/governance/users${q ? `?${q}` : ""}`,
      { signal: params?.signal }
    );
  },

  async createGovernanceUser(
    payload: GovernanceUserCreatePayload
  ): Promise<GovernanceUserItem> {
    return apiFetch<GovernanceUserItem>("/governance/users", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  async updateGovernanceUser(
    userId: string,
    payload: GovernanceUserUpdatePayload
  ): Promise<GovernanceUserItem> {
    return apiFetch<GovernanceUserItem>(
      `/governance/users/${encodeURIComponent(userId)}`,
      {
        method: "PATCH",
        body: JSON.stringify(payload),
      }
    );
  },

  async resetGovernanceUserPassword(
    userId: string,
    newPassword: string
  ): Promise<GovernanceResetPasswordResponse> {
    return apiFetch<GovernanceResetPasswordResponse>(
      `/governance/users/${encodeURIComponent(userId)}/reset-password`,
      {
        method: "POST",
        body: JSON.stringify({ new_password: newPassword }),
      }
    );
  },

  async getGovernanceRoles(signal?: AbortSignal): Promise<GovernanceRoleItem[]> {
    if (USE_MOCK) {
      return [
        {
          id: "r-admin",
          name: "admin",
          description: "系统管理员（全权限）",
          is_system: true,
          member_count: 1,
          capabilities: ["governance:manage", "datasources:manage", "semantic:manage", "trace:view_dev"],
        },
        {
          id: "r-analyst",
          name: "analyst",
          description: "数据分析师（授权域查询与受控探索）",
          is_system: true,
          member_count: 2,
          capabilities: ["chat:ask", "chat:unmodeled_query", "semantic:read"],
        },
        {
          id: "r-viewer",
          name: "viewer",
          description: "业务查看员（仅授权域只读指标）",
          is_system: true,
          member_count: 1,
          capabilities: ["chat:ask", "semantic:read"],
        },
      ];
    }
    const resp = await apiFetch<{ items: GovernanceRoleItem[] }>(
      "/governance/roles",
      { signal }
    );
    return resp.items;
  },

  async getGovernanceOptions(
    signal?: AbortSignal
  ): Promise<GovernanceOptionsResponse> {
    if (USE_MOCK) {
      return {
        domains: [
          { id: "d-sales", code: "sales", name: "销售分析域", is_active: true, egress_dlp_level: "L1" },
          { id: "d-omni", code: "omni_retail", name: "全渠道零售域", is_active: true, egress_dlp_level: "L1" },
        ],
        datasets: [
          {
            id: "ds-sales-orders",
            code: "dws_sales_orders",
            name: "销售订单宽表",
            domain_id: "d-sales",
            domain_code: "sales",
            domain_name: "销售分析域",
            datasource_id: "pg-1",
            datasource_name: "销售业务库（PG16 只读）",
            source_schema: "public",
            source_table: "dws_sales_orders",
            columns: ["order_id", "pay_date", "region", "city", "category", "gmv_amount", "customer_phone"],
            is_active: true,
          },
        ],
      };
    }
    return apiFetch<GovernanceOptionsResponse>("/governance/options", { signal });
  },

  async getDomainPermissions(
    signal?: AbortSignal
  ): Promise<DomainPermissionItem[]> {
    if (USE_MOCK) return [];
    const resp = await apiFetch<{ items: DomainPermissionItem[] }>(
      "/governance/domain-permissions",
      { signal }
    );
    return resp.items;
  },

  async upsertDomainPermission(
    payload: DomainPermissionUpsertPayload
  ): Promise<DomainPermissionItem> {
    return apiFetch<DomainPermissionItem>("/governance/domain-permissions", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  async batchPutDomainPermissions(
    items: DomainPermissionUpsertPayload[]
  ): Promise<DomainPermissionItem[]> {
    const resp = await apiFetch<{ items: DomainPermissionItem[] }>(
      "/governance/domain-permissions",
      {
        method: "PUT",
        body: JSON.stringify({ items }),
      }
    );
    return resp.items;
  },

  async deleteDomainPermission(permissionId: string): Promise<void> {
    await apiFetch(
      `/governance/domain-permissions/${encodeURIComponent(permissionId)}`,
      { method: "DELETE" }
    );
  },

  async getRLSPolicies(signal?: AbortSignal): Promise<RLSPolicyItem[]> {
    if (USE_MOCK) return [];
    const resp = await apiFetch<{ items: RLSPolicyItem[] }>(
      "/governance/rls-policies",
      { signal }
    );
    return resp.items;
  },

  async createRLSPolicy(
    payload: RLSPolicyCreatePayload
  ): Promise<RLSPolicyItem> {
    return apiFetch<RLSPolicyItem>("/governance/rls-policies", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  async updateRLSPolicy(
    policyId: string,
    payload: RLSPolicyUpdatePayload
  ): Promise<RLSPolicyItem> {
    return apiFetch<RLSPolicyItem>(
      `/governance/rls-policies/${encodeURIComponent(policyId)}`,
      {
        method: "PATCH",
        body: JSON.stringify(payload),
      }
    );
  },

  async deleteRLSPolicy(policyId: string): Promise<void> {
    await apiFetch(
      `/governance/rls-policies/${encodeURIComponent(policyId)}`,
      { method: "DELETE" }
    );
  },

  async getCLSPolicies(signal?: AbortSignal): Promise<CLSPolicyItem[]> {
    if (USE_MOCK) return [];
    const resp = await apiFetch<{ items: CLSPolicyItem[] }>(
      "/governance/cls-policies",
      { signal }
    );
    return resp.items;
  },

  async createCLSPolicy(
    payload: CLSPolicyCreatePayload
  ): Promise<CLSPolicyItem> {
    return apiFetch<CLSPolicyItem>("/governance/cls-policies", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  async updateCLSPolicy(
    policyId: string,
    payload: CLSPolicyUpdatePayload
  ): Promise<CLSPolicyItem> {
    return apiFetch<CLSPolicyItem>(
      `/governance/cls-policies/${encodeURIComponent(policyId)}`,
      {
        method: "PATCH",
        body: JSON.stringify(payload),
      }
    );
  },

  async deleteCLSPolicy(policyId: string): Promise<void> {
    await apiFetch(
      `/governance/cls-policies/${encodeURIComponent(policyId)}`,
      { method: "DELETE" }
    );
  },

  async previewEffectiveAccess(payload: {
    user_id: string;
    dataset_id?: string;
    domain_id?: string;
    table_ref?: string;
  }): Promise<EffectiveAccessPreviewResponse> {
    if (USE_MOCK) {
      return {
        user_id: payload.user_id,
        username: "demo",
        display_name: "演示用户",
        is_active: true,
        roles: ["analyst"],
        attributes_json: { region: ["华东"] },
        accessible_domains: [{ id: "d-sales", code: "sales", name: "销售分析域", access: "read" }],
        target_domain_accessible: true,
        dataset_id: payload.dataset_id ?? null,
        dataset_code: "dws_sales_orders",
        dataset_name: "销售订单宽表",
        table_ref: "public.dws_sales_orders",
        dialect: "postgres",
        sample_sql: "SELECT order_id, region, customer_phone FROM public.dws_sales_orders LIMIT 50",
        guarded_sql:
          "SELECT order_id, region, CASE WHEN ... END AS customer_phone FROM public.dws_sales_orders WHERE region IN ('华东') LIMIT 50",
        fail_closed_triggered: false,
        applied_rls_policies: ["销售大区行级隔离"],
        applied_cls_columns: ["customer_phone"],
        matched_rls_policies: [],
        column_policies: [],
        warnings: [],
        guardrail_error_code: null,
        guardrail_error_detail: null,
      };
    }
    return apiFetch<EffectiveAccessPreviewResponse>(
      "/governance/preview-effective-access",
      {
        method: "POST",
        body: JSON.stringify(payload),
      }
    );
  },

  // --- Platform Tenants (/api/v1/platform/tenants, super_admin only) ---
  async getPlatformTenants(params?: {
    keyword?: string;
    status?: string;
    page?: number;
    page_size?: number;
    signal?: AbortSignal;
  }): Promise<TenantListResponse> {
    if (USE_MOCK) {
      const now = new Date().toISOString();
      return {
        items: [
          {
            id: "00000000-0000-0000-0000-000000000001",
            code: "default",
            name: "默认租户",
            status: "active",
            plan: "enterprise",
            is_default: true,
            quota_json: { max_users: 500, max_datasources: 50 },
            settings_json: {},
            user_count: 4,
            datasource_count: 2,
            domain_count: 2,
            created_at: now,
            updated_at: now,
          },
          {
            id: "00000000-0000-0000-0000-000000000002",
            code: "acme",
            name: "Acme 商业分析",
            status: "active",
            plan: "standard",
            is_default: false,
            quota_json: { max_users: 50, max_datasources: 10 },
            settings_json: {},
            user_count: 2,
            datasource_count: 1,
            domain_count: 1,
            created_at: now,
            updated_at: now,
          },
        ],
        total: 2,
        page: params?.page ?? 1,
        page_size: params?.page_size ?? 20,
      };
    }
    const qs = new URLSearchParams();
    if (params?.keyword) qs.set("keyword", params.keyword);
    if (params?.status) qs.set("status", params.status);
    if (params?.page) qs.set("page", String(params.page));
    if (params?.page_size) qs.set("page_size", String(params.page_size));
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return apiFetch<TenantListResponse>(`/platform/tenants${suffix}`, {
      signal: params?.signal,
    });
  },

  async createPlatformTenant(
    payload: CreateTenantPayload
  ): Promise<CreateTenantResponse> {
    return apiFetch<CreateTenantResponse>("/platform/tenants", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  async updatePlatformTenant(
    tenantId: string,
    payload: UpdateTenantPayload
  ): Promise<TenantItem> {
    return apiFetch<TenantItem>(
      `/platform/tenants/${encodeURIComponent(tenantId)}`,
      {
        method: "PATCH",
        body: JSON.stringify(payload),
      }
    );
  },

  async suspendPlatformTenant(
    tenantId: string,
    reason?: string
  ): Promise<TenantStatusActionResponse> {
    return apiFetch<TenantStatusActionResponse>(
      `/platform/tenants/${encodeURIComponent(tenantId)}/suspend`,
      {
        method: "POST",
        body: JSON.stringify(reason ? { reason } : {}),
      }
    );
  },

  async activatePlatformTenant(
    tenantId: string
  ): Promise<TenantStatusActionResponse> {
    return apiFetch<TenantStatusActionResponse>(
      `/platform/tenants/${encodeURIComponent(tenantId)}/activate`,
      {
        method: "POST",
      }
    );
  },
};
