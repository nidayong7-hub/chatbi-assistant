// ============================================================================
// TypeScript contracts strictly aligned with backend OpenAPI + v1.1 delta
// ============================================================================

// --- Auth (implemented in backend/app/modules/auth) ---
export interface LoginRequest {
  username: string;
  password: string;
}

export interface UserProfile {
  id: string;
  tenant_id?: string;
  tenant_code?: string;
  tenant_name?: string;
  tenant_status?: string;
  acting_tenant_id?: string | null;
  acting_tenant_code?: string | null;
  acting_tenant_name?: string | null;
  tenant_count?: number;
  multi_tenant_enabled?: boolean;
  is_super_admin?: boolean;
  email: string;
  username: string;
  display_name: string;
  is_active: boolean;
  roles: string[];
  tier?: "viewer" | "analyst" | "admin" | null;
  can_export?: boolean;
  attributes_json?: Record<string, unknown>;
  allowed_domain_ids?: string[];
  allowed_domain_codes?: string[];
  capabilities?: string[];
  access_revision?: number;
  properties?: Record<string, string[] | string>;
  last_login_at: string | null;
}

export type TenantStatus = "active" | "suspended" | "archived";
export type TenantPlan = "standard" | "enterprise" | "custom";

export interface TenantQuota {
  max_users?: number;
  max_datasources?: number;
  max_files?: number;
}

export interface TenantItem {
  id: string;
  code: string;
  name: string;
  status: TenantStatus | string;
  plan: TenantPlan | string;
  is_default: boolean;
  quota_json: TenantQuota & Record<string, unknown>;
  settings_json: Record<string, unknown>;
  user_count: number;
  datasource_count: number;
  domain_count: number;
  created_at: string;
  updated_at: string;
}

export interface TenantListResponse {
  items: TenantItem[];
  total: number;
  page: number;
  page_size: number;
}

export interface InitialAdminPayload {
  username: string;
  email: string;
  display_name: string;
  password: string;
}

export interface CreateTenantPayload {
  code: string;
  name: string;
  plan: TenantPlan;
  quota_json?: TenantQuota;
  settings_json?: Record<string, unknown>;
  initial_admin: InitialAdminPayload;
}

export interface CreateTenantResponse {
  tenant: TenantItem;
  initial_admin_id: string;
  initial_admin_username: string;
}

export interface UpdateTenantPayload {
  name?: string;
  plan?: TenantPlan;
  quota_json?: TenantQuota;
  settings_json?: Record<string, unknown>;
}

export interface TenantStatusActionResponse {
  tenant: TenantItem;
  revoked_sessions: number;
}

export interface EmbeddingProfileSummary {
  id: string;
  provider: string;
  model_name: string;
  model_version: string;
  dimension: number;
  is_active: boolean;
  status: string;
  total_assets: number;
  indexed_assets: number;
  skipped_no_egress: number;
  failed_assets: number;
  last_indexed_at: string | null;
  last_error_code: string | null;
  last_error_message: string | null;
}

export interface EmbeddingIndexStatusResponse {
  configured: boolean;
  provider: string;
  error_code: string | null;
  error_reason: string | null;
  active_profile: Record<string, unknown> | null;
  active_profile_ready_vectors: number;
  active_profile_counts: Record<string, Record<string, number>>;
  profiles: EmbeddingProfileSummary[];
}

export interface EmbeddingEntryItem {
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
}

export interface EmbeddingEntriesResponse {
  total: number;
  status_summary: Record<string, number>;
  items: EmbeddingEntryItem[];
}

export interface EmbeddingSyncReportResponse {
  mode: "incremental" | "build" | "rebuild";
  dry_run: boolean;
  profile: Record<string, unknown> | null;
  status: string;
  total_candidates: number;
  eligible_count: number;
  embedded_count: number;
  skipped_unchanged: number;
  skipped_no_egress: number;
  skipped_ineligible: number;
  invalidated_count: number;
  failed_count: number;
  error_code: string | null;
  error_reason: string | null;
  per_type: Record<string, Record<string, number>>;
  skip_reason_counts?: Record<string, number>;
}

export interface ActiveTenantContext {
  id: string;
  code: string;
  name: string;
  isDelegated: boolean;
}

export interface TokenResponse {
  access_token: string;
  token_type: string;
  expires_in: number;
  user: UserProfile;
}

export interface LogoutResponse {
  ok: boolean;
}

// --- Track 1 SemanticQuerySpec & SSE (backend/app/modules/nl2sql/contracts.py) ---
export type FilterOp =
  | "eq"
  | "neq"
  | "gt"
  | "gte"
  | "lt"
  | "lte"
  | "in"
  | "not_in"
  | "between"
  | "like"
  | "contains"
  | "is_null"
  | "is_not_null";

export type TimeGranularity =
  | "hour"
  | "day"
  | "week"
  | "month"
  | "quarter"
  | "year";

export type SortDirection = "asc" | "desc";
export type CaliberBadge = "certified" | "metric_backed_exploratory" | "unmodeled_sql";
export type QueryTrack = "track1_spec" | "track2_sql" | "file_sandbox";
export type DlpLevel = "L1" | "L2" | "L3";

export interface SemanticFilter {
  field: string;
  op: FilterOp;
  value?: unknown;
}

export interface TimeRangeSpec {
  column: string;
  start?: string | null;
  end?: string | null;
  relative?: string | null;
  granularity?: TimeGranularity | null;
}

export interface OrderBySpec {
  field: string;
  direction: SortDirection;
}

export interface SemanticQuerySpec {
  dataset: string;
  metrics: string[];
  dimensions: string[];
  filters: SemanticFilter[];
  time_range?: TimeRangeSpec | null;
  order_by: OrderBySpec[];
  top_n?: number | null;
  comparisons?: ("yoy" | "mom")[];
  share?: boolean;
  limit: number;
}

export interface DimensionBinding {term:string; dimension:string; canonical_value?:string|null}
export interface Alternative {dimension:string;label:string;recompute_token:string}
export interface ClarificationOption {
  metric_id?: string | null;
  binding?: DimensionBinding|null;
  datasource_id?: string | null;
  anchored_table?: string | null;
  label: string;
  value: string;
}

export interface ChartSpec {
  chart_type: "kpi" | "bar" | "line" | "pie" | "table";
  x_field?: string | null;
  y_fields?: string[];
  reason?: string;
}

export interface ChatAskRequest {
  question: string;
  domain?: string;
  datasource_id?: string;
  anchored_table?: string;
  dataset_ref?: string;
  track?: "auto" | "track1_spec" | "track2_sql";
  clarification_selected?: boolean;
  selected_metric_id?: string;
  bindings?: DimensionBinding[];
}

export type ChatSSEEvent =
  | { event: "stage"; stage: string; message: string }
  | { event: "step_trace"; step: TraceStep }
  | { event: "clarification"; question: string; options: ClarificationOption[] }
  | {
      event: "interpretation";
      match_notes?: string[];
      disambiguation_alternatives?: Alternative[];
      caliber_badge?: CaliberBadge | null;
      track: QueryTrack;
      explanation: string;
      sql_preview?: string | null;
      spec?: SemanticQuerySpec | null;
    }
  | {
      event: "result";
      caliber_badge?: CaliberBadge | null;
      columns: string[];
      column_types: string[];
      rows: unknown[][];
      row_count: number;
      truncated: boolean;
      duration_ms: number;
      chart_hint?: string | null;
      chart_spec?: ChartSpec | null;
    }
  | {
      event: "async_job";
      job_id: string;
      status:
        | "queued"
        | "running"
        | "succeeded"
        | "failed"
        | "cancelled"
        | "timed_out";
      message?: string | null;
      poll_after_ms: number;
    }
  | { event: "summary"; content: string; dlp_level: DlpLevel }
  | { event: "error"; code: string; detail: string; request_id: string }
  | {
      event: "done";
      query_trace_id?: string | null;
      status:
        | "completed"
        | "clarification_required"
        | "async_submitted"
        | "failed";
    };

// --- Workbench Domain Models ---
export type DomainKey = "sales" | "finance" | "excel";

export interface DomainConfig {
  key: DomainKey;
  name: string;
  shortStatus: string;
  shortStatusVariant: "emerald" | "rose" | "blue";
  meta: string;
  coverageBadge: string;
  coverageVariant: "emerald" | "rose" | "blue";
  rlsBadge: string;
  rlsVariant: "indigo" | "amber";
  summaryPolicyBadge: string;
  summaryPolicyVariant: "slate" | "rose";
  prompts: string[];
}

export type Track1MetricKey = "net_rev" | "gmv";
export type Track1RangeKey = "last_month" | "last_3m" | "q4_ytd";
export type Track1ExcludeKey = "all" | "no_clearance" | "no_sample";
export type Track1DimKey = "city" | "category";
export type ChartViewMode = "kpi" | "bar" | "line" | "pie" | "table";

export interface RecomputeRequest {
  domain: DomainKey;
  metric: Track1MetricKey;
  range: Track1RangeKey;
  exclude: Track1ExcludeKey;
  dim: Track1DimKey;
  spec: SemanticQuerySpec;
}

export interface Track1Row {
  name: string;
  val: number;
  target: number;
  achievePct: number;
  yoy: number | null;
  mom: number | null;
  share?: number | null;
}

export interface RecomputeResponse {
  metric: Track1MetricKey | string;
  metricLabel: string;
  metricCode: string;
  metricVersion: string;
  rangeLabel: string;
  excludeLabel: string;
  dimLabel: string;
  rows: Track1Row[];
  totalVal: number;
  totalTarget: number;
  totalAchievePct: number;
  avgYoy: number;
  trendLabels: string[];
  trendValues: number[];
  summaryText: string;
  sql: string;
  durationMs: number;
  traceId: string;
  query_trace_id?: string;
  llm_call_count?: number;
  is_recompute?: boolean;
  columns?: string[];
  column_types?: string[];
  raw_rows?: unknown[][];
  row_count?: number;
  truncated?: boolean;
  spec?: SemanticQuerySpec;
  chart_spec?: ChartSpec | null;
}

export interface Track2Row {
  store: string;
  city: string;
  date: string;
  gmv: number;
  discount: number;
  ret: number;
}

// --- Data Explorer (v1.1 delta) ---
export type ClsStatus = "normal" | "masked" | "denied";

export interface ExplorerColumn {
  name: string;
  cn: string;
  type: string;
  key: string;
  cls: ClsStatus;
  semantic: string;
  semantic_mappings?: string[];
}

export interface ExplorerMetricRef {
  code: string;
  name: string;
  expr: string;
}

export interface ExplorerGoldenSqlRef {
  q: string;
  sql: string;
}

export interface ExplorerTable {
  id: string;
  dsId: string;
  dsName: string;
  schema: string;
  type: "TABLE" | "VIEW" | "TEMP TABLE";
  cnName: string;
  rowsEst: string;
  domain: string;
  domainKey: DomainKey;
  domainCode?: string | null;
  certified: boolean;
  guardrail: string;
  columns: ExplorerColumn[];
  rows: Record<string, string | number>[];
  metrics: ExplorerMetricRef[];
  goldenSqls: ExplorerGoldenSqlRef[];
}

export interface ExplorerPreviewResponse {
  tableId: string;
  datasourceId?: string;
  columns?: string[];
  limit: number;
  hasMore: boolean;
  rows: Record<string, string | number>[];
  durationMs: number;
  traceId: string;
  auditWritten?: boolean;
  executionTrack?: string;
  guardrailStatus?: string;
}

// --- Agent Execution Trace (v1.4 Langfuse Hierarchical Spans + Backend Audit) ---
export type TraceStatus =
  | "success"
  | "repaired"
  | "blocked"
  | "disliked"
  | "recompute";
export type TraceStepStatus = "ok" | "repair" | "blocked" | "error";
export type SpanKind = "LLM" | "RETRIEVER" | "GUARDRAIL" | "DB" | "PYTHON_COMPUTE" | "CHAIN";
export type TraceStepCategory =
  | "prep"
  | "retrieval"
  | "llm"
  | "ast"
  | "db"
  | "summary"
  | "repair"
  | "blocked";

export interface TraceSqlDiff {
  before: string;
  after: string;
}

export interface TraceSpanMessage {
  role: "SYSTEM" | "USER" | "ASSISTANT";
  content: string;
}

export interface TraceSpanGuardrailCheck {
  label: string;
  pass: boolean;
}

export interface TraceSpanRetrieverMatch {
  name: string;
  score: number;
  note?: string;
  entityType?: string;
  code?: string;
  datasetCode?: string | null;
  tableName?: string | null;
  rawScore?: number;
  rank?: number;
  matchSource?: string;
  matchReason?: string;
  channelScores?: Record<string, number>;
  channelRanks?: Record<string, number>;
  rrfScore?: number;
  rrfNorm?: number;
  fusedBase?: number;
  weakVectorOnly?: boolean;
  rrfContributions?: Record<string, number>;
  rerankDelta?: number;
  rerankReasons?: string[];
}

export interface TraceSpanRetrievalChannel {
  channel: string;
  engine: string;
  invoked: boolean;
  status: string;
  latencyMs: number;
  hitCount: number;
  errorCode?: string | null;
  reason?: string | null;
  modelName?: string | null;
  modelVersion?: string | null;
  dimension?: number | null;
  indexCoverage?: number | null;
  indexedCount?: number | null;
  eligibleCount?: number | null;
  matches?: TraceSpanRetrieverMatch[];
}

export interface TraceSpanTwoStageCandidate {
  datasetId?: string;
  tableRef: string;
  displayName: string;
  isModeled: boolean;
  score: number;
  keywordScore?: number;
  fuzzyScore?: number;
  vectorScore?: number;
  fusedScore?: number;
  tableRole?: string;
  matchReason?: string;
  coverageRatio: number;
  coveredTerms: string[];
  missingTerms: string[];
  gatedOut?: boolean;
  gateReason?: string | null;
}

export interface TraceSpanTwoStageSummary {
  arbitrationLevel?: number;
  arbitrationRule?: string;
  arbitrationReason?: string;
  modeledFallback?: boolean;
  modeledFallbackStatus?: "planned" | "blocked" | "submitted" | "failed" | "executed";
  strongBypass?: {
    type: string;
    matchReason: string;
    datasetId?: string;
    score?: number;
  }[];
  catalogAvailable: boolean;
  coreTerms: string[];
  preferredRoute: string;
  scopedDatasetIds?: string[] | null;
  stage1Candidates: TraceSpanTwoStageCandidate[];
  gatedOutModeled: TraceSpanTwoStageCandidate[];
  unmodeledMatches: TraceSpanTwoStageCandidate[];
}

export interface TraceSpanFusionSummary {
  method: string;
  rrfK?: number;
  weights?: Record<string, number>;
  activeChannels?: string[];
  preDedup?: number;
  postDedup?: number;
  rerankedCount?: number;
  finalHits?: number;
  fusionLatencyMs?: number;
  reliableVectorThreshold?: number;
}

export interface TraceSpanRetrieverMeta {
  engine: string;
  visibleTables: string[];
  prunedTables: string[];
  matches: TraceSpanRetrieverMatch[];
  entities: string[];
  perTypeCounts?: Record<string, number>;
  filteredOutSummary?: Record<string, number>;
  vectorStatus?: string;
  degradationReason?: string | null;
  degradationMessage?: string | null;
  vectorProfile?: Record<string, unknown> | null;
  channels?: TraceSpanRetrievalChannel[];
  fusionSummary?: TraceSpanFusionSummary | null;
  twoStageSummary?: TraceSpanTwoStageSummary | null;
}

export interface TraceSpanLLMAssistMeta {
  triggered: boolean;
  triggerReason?: string | null;
  skippedReason?: string | null;
  allowedCandidates: string[];
  decision?: string | null;
  selectedCode?: string | null;
  confidence?: number | null;
  reason?: string | null;
  validationPassed?: boolean | null;
  rejectedReason?: string | null;
}

export interface TraceSpanCandidateScore {
  datasetId?: string;
  code: string;
  name: string;
  sourceTable?: string;
  totalScore: number;
  scores: Record<string, number>;
  evidenceTypes: string[];
  reasons: string[];
  eliminationReasons: string[];
  status: string;
  granularityCompatible?: boolean | null;
  hasTimeField?: boolean;
}

export interface TraceSpanSelectionMeta {
  twoStageSummary?: TraceSpanTwoStageSummary | null;
  branch: string;
  selectedDataset?: {
    id?: string;
    code: string;
    name: string;
    sourceTable?: string;
  } | null;
  weights: Record<string, number>;
  signals?: Record<string, unknown>;
  filteredOutSummary?: Record<string, number>;
  candidateCount: number;
  candidates: TraceSpanCandidateScore[];
  clarificationReason?: string | null;
  notes?: string[];
  llmAssist?: TraceSpanLLMAssistMeta | null;
  coreTerms?: string[];
  gatedOutCandidates?: Array<{
    code: string;
    name: string;
    missingTerms: string[];
    reason: string;
  }>;
}

export interface TraceSpanContextDecision {
  type: string;
  code: string;
  name: string;
  reason: string;
  score?: number;
}

export interface TraceSpanContextMeta {
  mode: string;
  summaryCounts: Record<string, { before: number; included: number; excluded: number }>;
  included: Record<string, TraceSpanContextDecision[]>;
  excluded: Record<string, TraceSpanContextDecision[]>;
}

export interface TraceSpanDbMeta {
  engine: string;
  conn: string;
  rows: string;
  truncated: string;
  clsMasked: string;
  errorStack?: string;
  sql?: string;
}

export interface TraceSpan {
  id: string;
  parentId: string | null;
  parent_step_id?: string | null;
  depth: number;
  type: SpanKind;
  span_kind?: SpanKind;
  stage?: string;
  name: string;
  start: number;
  dur: number;
  status: TraceStepStatus;
  badgeText?: string;
  summary: string;
  // LLM-only metadata
  llmSeq?: number;
  model?: string;
  temperature?: number;
  maxTokens?: number;
  ttft?: number;
  tokensIn?: number;
  tokensOut?: number;
  cost?: string;
  dlpMasks?: string[];
  messages?: TraceSpanMessage[];
  outputFormat?: string;
  output?: string;
  // Generic authorized dev payloads (never retained in business view)
  inputPayload?: unknown;
  outputPayload?: unknown;
  // Non-LLM specialized metadata
  guardrailChecks?: TraceSpanGuardrailCheck[];
  sqlDiff?: TraceSqlDiff;
  dbMeta?: TraceSpanDbMeta;
  retrieverMeta?: TraceSpanRetrieverMeta;
  selectionMeta?: TraceSpanSelectionMeta;
  contextMeta?: TraceSpanContextMeta;
  rawAttrs?: Record<string, unknown>;
}

export interface TraceStep {
  id?: string;
  parent_step_id?: string | null;
  span_kind?: SpanKind;
  num: number;
  name: string;
  category: TraceStepCategory;
  start: number;
  dur: number;
  status: TraceStepStatus;
  color: string;
  isLlm?: boolean;
  bizSummary: string;
  kv: [string, string][];
  devPayload?: string;
  sqlDiff?: TraceSqlDiff;
}

export interface EgressAuditSummaryItem {
  id?: string;
  provider: string;
  model_name: string;
  dlp_level: DlpLevel;
  allowed: boolean;
  redaction_count: number;
  matched_rules?: string[];
  prompt_tokens?: number | null;
  completion_tokens?: number | null;
  latency_ms?: number | null;
  block_reason?: string | null;
}

export interface RepairHistoryItem {
  attempt: number;
  error_code?: string;
  error_message?: string;
  before_sql?: string;
  after_sql?: string;
  succeeded: boolean;
}

export interface AgentTrace {
  id: string;
  time: string;
  user: string;
  query: string;
  track: string;
  status: TraceStatus;
  statusLabel: string;
  isRecompute?: boolean;
  totalMs: number;
  llmCount: number;
  tokensIn: number;
  tokensOut: number;
  estCost?: string;
  dlpCount: string;
  rlsSummary: string;
  rowsReturned: string;
  defaultFocusSpan?: string;
  spans?: TraceSpan[];
  steps: TraceStep[];
  repairHistory?: RepairHistoryItem[];
  egressAuditsSummary?: EgressAuditSummaryItem[];
}

// --- Backend Audit Trace Detail API contract (/api/v1/audit/traces/{id}) ---
export interface BackendAuditTraceStep {
  id?: string;
  step_id?: string;
  parent_step_id?: string | null;
  span_kind?: string;
  step_type?: string;
  name?: string;
  stage?: string;
  status?: string;
  started_at?: string | null;
  start_offset_ms?: number;
  duration_ms?: number;
  model_name?: string | null;
  temperature?: number | null;
  max_tokens?: number | null;
  ttft_ms?: number | null;
  prompt_tokens?: number | null;
  completion_tokens?: number | null;
  tokens_in?: number | null;
  tokens_out?: number | null;
  cost_usd?: number | string | null;
  dlp_masks?: string[];
  redaction_count?: number;
  summary?: string;
  messages?: TraceSpanMessage[];
  input_payload?: unknown;
  output_payload?: unknown;
  output_format?: string;
  before_sql?: string | null;
  after_sql?: string | null;
  error_code?: string | null;
  error_message?: string | null;
  attributes?: Record<string, unknown>;
}

export interface BackendAuditTraceDetail {
  trace: {
    id: string;
    request_id?: string;
    user_id?: string;
    user_name?: string;
    question: string;
    track: string;
    caliber_badge?: CaliberBadge | null;
    spec_json?: Record<string, unknown> | null;
    generated_sql?: string | null;
    guarded_sql?: string | null;
    dialect?: string | null;
    guard_status?: string;
    guard_notes_json?: string[];
    execution_status: string;
    row_count?: number | null;
    duration_ms?: number | null;
    error_code?: string | null;
    error_message?: string | null;
    llm_call_count?: number;
    is_recompute?: boolean;
    created_at?: string;
  };
  steps?: BackendAuditTraceStep[];
  repair_history?: RepairHistoryItem[];
  egress_audits_summary?: EgressAuditSummaryItem[];
}

export interface ChatSessionItem {
  id: string;
  title?: string;
  user_id?: string;
  domain_id?: string | null;
  dataset_id?: string | null;
  uploaded_file_id?: string | null;
  status?: string;
  created_at?: string;
  updated_at?: string;
}

export interface ChatMessageItem {
  id: string;
  session_id: string;
  role: "user" | "assistant" | "system";
  content: string;
  metadata_json: Record<string, unknown>;
  query_trace_id?: string | null;
  created_at?: string;
}

export interface ChatFeedbackPayload {
  rating: 1 | -1;
  reason_code?: string;
  comment?: string;
  corrected_sql?: string;
  query_trace_id?: string;
}

export interface ChatFeedbackResponse {
  id: string;
  user_id: string;
  chat_message_id: string;
  query_trace_id?: string | null;
  rating: number;
  reason_code?: string | null;
  comment?: string | null;
  promoted_to_golden: boolean;
  created_at?: string;
}

export interface SemanticDomainItem {
  id: string;
  code: string;
  name: string;
  description: string;
  egress_dlp_level: DlpLevel;
  no_egress: boolean;
  is_active: boolean;
  owner_id?: string | null;
  created_at?: string | null;
  updated_at?: string | null;
}

export interface SemanticWorkspaceResponse {
  value_conflicts?: ValueConflict[];
  domain: SemanticDomainItem;
  metrics: SemanticMetric[];
  dimensions: SemanticDimension[];
  rules: BusinessRule[];
  goldenSqls: GoldenSqlItem[];
}

export interface YamlImportSummary {
  domain_code: string;
  domain_id?: string | null;
  dry_run: boolean;
  created: Record<string, number>;
  updated: Record<string, number>;
  unchanged: Record<string, number>;
}

export interface YamlExportJsonResponse {
  domain_code: string;
  yaml_content: string;
  counts: Record<string, number>;
}

export interface CreateDatasourcePayload {
  allow_unmodeled_query?: boolean;
  name: string;
  engine: string;
  host: string;
  port: number;
  database: string;
  username: string;
  password: string;
}

export interface ExplorerTreeResponse {
  datasource_id: string;
  datasource_name?: string;
  tables: ExplorerTable[];
}

export interface ExplorerTableSchemaResponse {
  datasource_id: string;
  table: string;
  columns: ExplorerColumn[];
  rows_est?: string;
  guardrail?: string;
}

export interface FileUploadResponse {
  file_id: string;
  table_name: string;
  schema_name?: string;
  row_count: number;
  columns?: ExcelSchemaColumn[];
  sample_rows?: string[][];
  ttl_hours?: number;
  expires_at?: string;
  datasource_id?: string | null;
  skipped_rows?: number;
}

export interface UploadedFileItem {
  id: string;
  original_filename: string;
  file_ext: string;
  schema_name?: string | null;
  table_name?: string | null;
  datasource_id?: string | null;
  size_bytes: number;
  row_count?: number | null;
  ttl_hours: number;
  expires_at?: string | null;
  status: string;
  created_at: string;
}

// --- Semantic Layer v1.3 (4 Tabs) ---
export type MetricStatus = "已认证" | "草稿" | "已废弃";

export interface MetricConfusedRef {
  targetCode: string;
  targetName: string;
  diff: string;
}

export interface MetricSamplePoint {
  name: string;
  val: number;
  target: number;
}

export type Aggregate = "sum" | "avg" | "min" | "max" | "count";

export interface PythonMetricConfig {
  python_source_type: "custom" | "template";
  python_template_id?: string | null;
  scope: "group" | "table";
  dependencies: string[];
  pre_aggregate: Record<string, Aggregate>;
  pre_filter?: string | null;
  code: string;
  max_input_rows: number;
}

export interface MetricDataset {
  id: string;
  name: string;
  source_table: string;
  source_schema?: string | null;
  columns_json: { name: string }[];
}

export interface MetricTrialResult {
  status: "passed";
  duration_ms: number;
  input_rows: number;
  columns: string[];
  rows: unknown[][];
}

export interface SemanticMetric {
  recordId?: string;
  datasetId?: string;
  compute_mode?: "sql" | "python";
  python_config?: PythonMetricConfig | null;
  code: string;
  aliases: string[];
  name: string;
  domain: string;
  domainKey: string;
  status: MetricStatus;
  version: string;
  noEgress: boolean;
  unit: string;
  table: string;
  timeField: string;
  timeDesc: string;
  synonyms: string[];
  bizDef: string;
  formula: string;
  expr: string;
  defaultFilter: string;
  dims: string[];
  owner: string;
  team: string;
  updatedAt: string;
  changeNote: string;
  replacedBy?: string;
  confusedWith: MetricConfusedRef[];
  goldenSqls: ExplorerGoldenSqlRef[];
  sampleSeries: MetricSamplePoint[];
}

export type DimensionType = "time" | "hierarchy" | "enum";

export interface DimensionEnumItem {
  code: string;
  label: string;
  alias: string;
  note: string;
}

export type ValueMode="enum"|"time"|"open_entity";
export interface ValueConflict {
  term:string;
  strategy:string;
  default_dimension?:string|null;
  dimensions:{code:string;name:string;id?:string;ambiguity_policy?:string;disambiguation_priority?:number}[];
}
export interface SemanticDimension {
  dataset_id?:string;
  value_mode?:ValueMode;
  is_sensitive?:boolean;
  no_egress?:boolean;
  default_time_granularity?:TimeGranularity|null;
  allowed_granularities_json?:TimeGranularity[];
  multi_match_policy?:"contains"|"clarify";
  ambiguity_policy?:"force_clarify"|"default_priority";
  disambiguation_priority?:number;
  sync_source_table?:string|null;
  sync_source_column?:string|null;
  sync_max_values?:number;
  synced_value_count?:number;
  last_synced_at?:string|null;
  sync_status?:string;
  sync_error?:string|null;
  recordId?: string | null;
  code: string;
  name: string;
  domain: string;
  type: DimensionType;
  table: string;
  column: string;
  synonyms: string[];
  hierarchy: string[];
  allowGroup: boolean;
  allowFilter: boolean;
  pgTrgmLocal: boolean;
  trgmThreshold: number;
  noEgressEntity: boolean;
  desc: string;
  enumValues: DimensionEnumItem[];
  linkedMetrics: string[];
  owner: string;
  updatedAt: string;
  metadata?: Record<string, unknown>;
}

export type BusinessRuleType =
  | "default_filter"
  | "metric_policy"
  | "terminology";

export interface BusinessRule {
  id: string;
  recordId?: string | null;
  name: string;
  type: BusinessRuleType;
  domain: string;
  priority: "P0 强制" | "P1 高" | "P2 中";
  enabled: boolean;
  triggers: string[];
  desc: string;
  sqlExpr: string;
  owner: string;
  updatedAt: string;
}

export type GoldenSqlSource = "人工录入" | "反馈池晋升";
export type GoldenSqlStatus = "已验证" | "待复核";

export interface GoldenSqlItem {
  id: string;
  question: string;
  variants: string[];
  domain: string;
  domainKey: string;
  metricCodes: string[];
  source: GoldenSqlSource;
  status: GoldenSqlStatus;
  hits: number;
  verifiedAt: string;
  author: string;
  sql: string;
}

// --- Datasources ---
export type DatasourceCategory = "oltp" | "olap" | "file" | "phase2";

export interface DatasourceItem {
  allow_unmodeled_query?: boolean;
  id: string;
  name: string;
  engine: string;
  cat: DatasourceCategory;
  phase: "一期" | "二期规划";
  status: "在线" | "运行中" | "异步作业";
  latency: string;
  host: string;
  color: string;
  bg: string;
  abbr: string;
  note: string;
  defaultTable?: string;
}

export interface DatasourceTestResult {
  ok: boolean;
  latency_ms: number;
  server_version?: string;
  is_read_only_verified?: boolean;
  error_message?: string;
}

// --- Excel Upload ---
export interface ExcelSchemaColumn {
  raw: string;
  clean: string;
  type: "VARCHAR" | "DATE" | "DECIMAL(18,2)" | "DOUBLE" | "INTEGER";
  role: "维度" | "指标" | "时间字段";
  sample: string;
}

// --- Feedback & Eval ---
export interface EvalFeedbackItem {
  id: string;
  time: string;
  user: string;
  query: string;
  tags: string[];
  note: string;
  status: "待复核" | "已转权限组" | "已晋升 Golden SQL";
  traceId: string;
}

// --- RBAC / ABAC Governance (/api/v1/governance/*) ---
export type GovernanceSubjectType = "all" | "role" | "user";
export type DomainSubjectType = "role" | "user";
export type DomainPermissionLevel = "read" | "manage";
export type RLSOperator =
  | "eq"
  | "neq"
  | "in"
  | "not_in"
  | "gt"
  | "gte"
  | "lt"
  | "lte";
export type CLSAction = "deny" | "mask_hash" | "mask_partial" | "allow";

export interface GovernanceUserItem {
  id: string;
  tenant_id?: string;
  username: string;
  email: string;
  display_name: string;
  is_active: boolean;
  roles: string[];
  role_ids: string[];
  attributes_json: Record<string, unknown>;
  active_session_count: number;
  last_login_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface GovernanceUserListResponse {
  items: GovernanceUserItem[];
  total: number;
  page: number;
  page_size: number;
}

export interface GovernanceUserCreatePayload {
  username: string;
  email: string;
  display_name: string;
  password: string;
  is_active?: boolean;
  roles: string[];
  attributes_json?: Record<string, unknown>;
}

export interface GovernanceUserUpdatePayload {
  email?: string;
  display_name?: string;
  is_active?: boolean;
  roles?: string[];
  attributes_json?: Record<string, unknown>;
}

export interface GovernanceResetPasswordResponse {
  user_id: string;
  sessions_revoked: number;
  ok: boolean;
}

export interface GovernanceRoleItem {
  id: string;
  name: string;
  description: string;
  scope?: "platform" | "tenant" | string;
  is_system: boolean;
  member_count: number;
  capabilities: string[];
}

export interface GovernanceDomainOption {
  id: string;
  code: string;
  name: string;
  is_active: boolean;
  egress_dlp_level: string;
}

export interface GovernanceDatasetOption {
  id: string;
  code: string;
  name: string;
  domain_id: string;
  domain_code: string;
  domain_name: string;
  datasource_id: string;
  datasource_name: string;
  source_schema: string | null;
  source_table: string;
  columns: string[];
  is_active: boolean;
}

export interface GovernanceOptionsResponse {
  domains: GovernanceDomainOption[];
  datasets: GovernanceDatasetOption[];
}

export interface DomainPermissionItem {
  id: string;
  domain_id: string;
  domain_code: string;
  domain_name: string;
  subject_type: DomainSubjectType;
  subject_id: string;
  subject_name: string;
  permission: DomainPermissionLevel;
  is_active: boolean;
  created_at: string;
  updated_at: string;
}

export interface DomainPermissionUpsertPayload {
  domain_id: string;
  subject_type: DomainSubjectType;
  subject_id: string;
  permission: DomainPermissionLevel;
  is_active: boolean;
}

export interface RLSPredicateSpec {
  column: string;
  op: RLSOperator;
  attr_key?: string | null;
  value?: string | number | boolean | null;
  values?: (string | number | boolean)[] | null;
  allow_wildcard?: boolean;
  bypass_roles?: string[];
  column_quoted?: boolean;
}

export interface RLSPolicyItem {
  id: string;
  dataset_id: string;
  dataset_code: string;
  dataset_name: string;
  domain_id: string;
  domain_code: string;
  name: string;
  description: string;
  subject_type: GovernanceSubjectType;
  subject_id: string | null;
  subject_name: string;
  predicate_json: Record<string, unknown>;
  priority: number;
  is_active: boolean;
  created_at: string;
  updated_at: string;
}

export interface RLSPolicyCreatePayload {
  dataset_id: string;
  name: string;
  description?: string;
  subject_type: GovernanceSubjectType;
  subject_id?: string | null;
  predicate: RLSPredicateSpec;
  priority?: number;
  is_active?: boolean;
}

export interface RLSPolicyUpdatePayload {
  name?: string;
  description?: string;
  subject_type?: GovernanceSubjectType;
  subject_id?: string | null;
  predicate?: RLSPredicateSpec;
  priority?: number;
  is_active?: boolean;
}

export interface CLSMaskConfig {
  prefix: number;
  suffix: number;
  mask: string;
}

export interface CLSPolicyItem {
  id: string;
  dataset_id: string;
  dataset_code: string;
  dataset_name: string;
  domain_id: string;
  domain_code: string;
  column_name: string;
  subject_type: GovernanceSubjectType;
  subject_id: string | null;
  subject_name: string;
  action: CLSAction;
  mask_config_json: Record<string, unknown>;
  is_active: boolean;
  created_at: string;
  updated_at: string;
}

export interface CLSPolicyCreatePayload {
  dataset_id: string;
  column_name: string;
  subject_type: GovernanceSubjectType;
  subject_id?: string | null;
  action: CLSAction;
  mask_config?: CLSMaskConfig;
  is_active?: boolean;
}

export interface CLSPolicyUpdatePayload {
  column_name?: string;
  subject_type?: GovernanceSubjectType;
  subject_id?: string | null;
  action?: CLSAction;
  mask_config?: CLSMaskConfig;
  is_active?: boolean;
}

export interface EffectiveDomainAccessItem {
  id: string;
  code: string;
  name: string;
  access: "admin" | "manage" | "read";
}

export interface EffectiveRLSMatchItem {
  policy_id: string;
  name: string;
  subject_type: GovernanceSubjectType;
  predicate_json: Record<string, unknown>;
  priority: number;
  status: "applied" | "bypassed" | "fail_closed";
  detail: string;
}

export interface EffectiveColumnCLSItem {
  column_name: string;
  action: CLSAction;
  matched_policy_ids: string[];
  mask_config_json: Record<string, unknown>;
  description: string;
}

export interface EffectiveAccessPreviewResponse {
  user_id: string;
  username: string;
  display_name: string;
  is_active: boolean;
  roles: string[];
  attributes_json: Record<string, unknown>;
  accessible_domains: EffectiveDomainAccessItem[];
  target_domain_accessible: boolean;
  dataset_id: string | null;
  dataset_code: string | null;
  dataset_name: string | null;
  table_ref: string | null;
  dialect: string | null;
  sample_sql: string | null;
  guarded_sql: string | null;
  fail_closed_triggered: boolean;
  applied_rls_policies: string[];
  applied_cls_columns: string[];
  matched_rls_policies: EffectiveRLSMatchItem[];
  column_policies: EffectiveColumnCLSItem[];
  warnings: string[];
  guardrail_error_code: string | null;
  guardrail_error_detail: string | null;
}

// --- Self-Service Account & Personal Permissions (/api/v1/auth/*) ---
export interface ChangePasswordRequest {
  current_password: string;
  new_password: string;
}

export interface MyColumnProtectionItem {
  column_name: string;
  action: "mask_partial" | "mask_hash" | "deny";
  label: string;
}

export interface MyDatasetPermissionSummary {
  dataset_code: string;
  dataset_name: string;
  row_scope_status: "unrestricted" | "filtered" | "restricted_missing_attr";
  row_scope_summaries: string[];
  has_missing_rls_attr: boolean;
  masked_columns: MyColumnProtectionItem[];
}

export interface MyDomainAccessItem {
  id: string;
  code: string;
  name: string;
  access: "admin" | "manage" | "read";
  datasets: MyDatasetPermissionSummary[];
}

export interface MyPermissionsResponse {
  user_id: string;
  tenant_id?: string;
  tenant_code?: string;
  tenant_name?: string;
  tenant_count?: number;
  multi_tenant_enabled?: boolean;
  username: string;
  display_name: string;
  email: string;
  roles: string[];
  tier?: "viewer" | "analyst" | "admin" | null;
  can_export?: boolean;
  is_admin: boolean;
  is_super_admin?: boolean;
  attributes_json?: Record<string, unknown>;
  capabilities: string[];
  properties?: Record<string, string[] | string>;
  domains: MyDomainAccessItem[];
  summary_warnings: string[];
}
