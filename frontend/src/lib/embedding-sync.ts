import type {
  EmbeddingEntryItem,
  EmbeddingSyncReportResponse,
} from "@/types/contracts";

export type EmbeddingReasonCategory =
  | "restricted"
  | "policy"
  | "ineligible"
  | "invalidated"
  | "failure"
  | "none";

export interface EmbeddingReasonInfo {
  category: EmbeddingReasonCategory;
  shortLabel: string;
  message: string;
}

export type SyncOutcomeKind =
  | "updated"
  | "skipped_only"
  | "partial_failed"
  | "failed";

export interface SyncOutcomeSummary {
  kind: SyncOutcomeKind;
  mode: string;
  totalCandidates: number;
  embeddedCount: number;
  skippedUnchanged: number;
  skippedNoEgress: number;
  skippedIneligible: number;
  skippedTotal: number;
  invalidatedCount: number;
  failedCount: number;
  skipReasonCounts: Record<string, number>;
  hasRestrictedSkip: boolean;
  title: string;
  message: string;
  detailHint: string | null;
  targetHint: string | null;
}

const SKIP_REASON_ALLOWLIST = new Map<string, EmbeddingReasonInfo>([
  [
    "RESTRICTED_METADATA",
    {
      category: "restricted",
      shortLabel: "受限元数据跳过",
      message: "元数据含受限、未分类字段或数据集存在歧义，已按安全策略跳过索引。",
    },
  ],
  [
    "RESTRICTED_DEPENDENCY",
    {
      category: "restricted",
      shortLabel: "受限依赖跳过",
      message: "指标表达式依赖受限或未分类字段，已按安全策略跳过索引。",
    },
  ],
  [
    "NO_EGRESS_POLICY",
    {
      category: "policy",
      shortLabel: "禁出网跳过",
      message: "受防出网策略限制，未发送到外部向量服务。",
    },
  ],
  [
    "NO_EGRESS_OR_SENSITIVE",
    {
      category: "policy",
      shortLabel: "敏感/禁出网跳过",
      message: "维度含敏感标记或受防出网策略限制，未发送到外部向量服务。",
    },
  ],
  [
    "INACTIVE",
    {
      category: "ineligible",
      shortLabel: "资产已停用",
      message: "资产或其所属业务域、数据集已停用，未纳入向量索引。",
    },
  ],
  [
    "UNCERTIFIED_PYTHON_METRIC",
    {
      category: "ineligible",
      shortLabel: "未认证指标",
      message: "Python 指标尚未认证，暂不纳入向量索引。",
    },
  ],
  [
    "UNVERIFIED_OR_INELIGIBLE",
    {
      category: "ineligible",
      shortLabel: "未验证/无资格",
      message: "标准问答尚未验证或状态不符合索引资格，已跳过。",
    },
  ],
]);

const INVALIDATED_REASON_ALLOWLIST = new Map<string, EmbeddingReasonInfo>([
  [
    "ENTITY_INVALIDATED",
    {
      category: "invalidated",
      shortLabel: "已手动失效",
      message: "实体已停用、删除或手动失效，向量已清空。",
    },
  ],
  [
    "DOMAIN_INVALIDATED",
    {
      category: "invalidated",
      shortLabel: "业务域失效",
      message: "业务域已停用、删除或策略变更，向量已失效。",
    },
  ],
  [
    "DATASET_INVALIDATED",
    {
      category: "invalidated",
      shortLabel: "数据集失效",
      message: "数据集已停用、删除或策略变更，向量已失效。",
    },
  ],
  [
    "ENTITY_DELETED",
    {
      category: "invalidated",
      shortLabel: "资产已删除",
      message: "原语义资产已删除，向量索引已失效。",
    },
  ],
  [
    "CONTENT_CHANGED",
    {
      category: "invalidated",
      shortLabel: "内容已变更",
      message: "文档内容或策略已变更，旧向量已清空等待重建。",
    },
  ],
]);

const FAILURE_REASON_ALLOWLIST = new Map<string, EmbeddingReasonInfo>([
  [
    "EMBEDDING_AUTH_ERROR",
    {
      category: "failure",
      shortLabel: "鉴权失败",
      message: "向量服务鉴权失败，请检查密钥配置。",
    },
  ],
  [
    "EMBEDDING_FORBIDDEN",
    {
      category: "failure",
      shortLabel: "拒绝访问",
      message: "向量服务拒绝访问，请检查服务权限。",
    },
  ],
  [
    "EMBEDDING_API_KEY_MISSING",
    {
      category: "failure",
      shortLabel: "缺少密钥",
      message: "未配置向量服务密钥，无法执行同步。",
    },
  ],
  [
    "EMBEDDING_EXTERNAL_DISABLED",
    {
      category: "failure",
      shortLabel: "外部调用已禁用",
      message: "系统已禁止调用外部向量服务。",
    },
  ],
  [
    "EMBEDDING_SSRF_BLOCKED",
    {
      category: "failure",
      shortLabel: "地址被拦截",
      message: "向量服务地址未通过安全校验，已被拦截。",
    },
  ],
  [
    "EMBEDDING_INVALID_URL",
    {
      category: "failure",
      shortLabel: "地址无效",
      message: "向量服务地址格式无效。",
    },
  ],
  [
    "EMBEDDING_DISABLED",
    {
      category: "failure",
      shortLabel: "服务未启用",
      message: "向量索引服务未启用。",
    },
  ],
  [
    "EMBEDDING_ENDPOINT_MISSING",
    {
      category: "failure",
      shortLabel: "缺少地址",
      message: "未配置向量服务地址。",
    },
  ],
  [
    "EMBEDDING_MODEL_MISSING",
    {
      category: "failure",
      shortLabel: "缺少模型",
      message: "未配置向量模型名称。",
    },
  ],
  [
    "EMBEDDING_DIMENSION_MISMATCH",
    {
      category: "failure",
      shortLabel: "维度不匹配",
      message: "返回向量维度与当前索引档案不一致。",
    },
  ],
  [
    "EMBEDDING_COUNT_MISMATCH",
    {
      category: "failure",
      shortLabel: "数量不匹配",
      message: "返回向量数量与请求不一致。",
    },
  ],
  [
    "EMBEDDING_TIMEOUT",
    {
      category: "failure",
      shortLabel: "请求超时",
      message: "向量服务请求超时，请稍后重试。",
    },
  ],
  [
    "EMBEDDING_TRANSPORT_ERROR",
    {
      category: "failure",
      shortLabel: "网络异常",
      message: "向量服务连接失败，请稍后重试。",
    },
  ],
  [
    "EMBEDDING_HTTP_ERROR",
    {
      category: "failure",
      shortLabel: "服务异常",
      message: "向量服务返回异常状态，请稍后重试。",
    },
  ],
  [
    "EMBEDDING_INVALID_RESPONSE",
    {
      category: "failure",
      shortLabel: "响应异常",
      message: "向量服务返回格式不符合预期。",
    },
  ],
  [
    "EMBEDDING_NON_FINITE_VECTOR",
    {
      category: "failure",
      shortLabel: "无效向量",
      message: "向量服务返回了非有限数值向量。",
    },
  ],
  [
    "EMBEDDING_ZERO_VECTOR",
    {
      category: "failure",
      shortLabel: "零向量",
      message: "向量服务返回了零向量，未写入索引。",
    },
  ],
  [
    "EMBEDDING_DLP_BLOCKED",
    {
      category: "failure",
      shortLabel: "脱敏拦截",
      message: "请求内容被防泄露策略拦截，未发送至向量服务。",
    },
  ],
  [
    "EMBEDDING_PROVIDER_ERROR",
    {
      category: "failure",
      shortLabel: "调用失败",
      message: "向量服务调用失败，请稍后重试。",
    },
  ],
]);

const NONE_REASON: EmbeddingReasonInfo = {
  category: "none",
  shortLabel: "",
  message: "",
};

/**
 * Strictly allowlisted explanation for embedding error_code / status.
 * Never exposes raw backend exception text, column names, SQL, or field values.
 */
export function describeEmbeddingReason(
  errorCode?: string | null,
  status?: string | null
): EmbeddingReasonInfo {
  const code = typeof errorCode === "string" ? errorCode.trim().toUpperCase() : "";
  if (code) {
    const skipMatch = SKIP_REASON_ALLOWLIST.get(code);
    if (skipMatch) return skipMatch;
    const invMatch = INVALIDATED_REASON_ALLOWLIST.get(code);
    if (invMatch) return invMatch;
    const failMatch = FAILURE_REASON_ALLOWLIST.get(code);
    if (failMatch) return failMatch;
    if (status === "failed") {
      return {
        category: "failure",
        shortLabel: "同步失败",
        message: "向量同步失败，未写入索引（已隐藏原始异常详情）。",
      };
    }
    return {
      category: "invalidated",
      shortLabel: "已跳过/失效",
      message: "该条目未纳入向量索引（已隐藏原始详情）。",
    };
  }
  if (status === "failed") {
    return {
      category: "failure",
      shortLabel: "同步失败",
      message: "向量同步失败，请稍后重试。",
    };
  }
  if (status === "blocked_no_egress") {
    return SKIP_REASON_ALLOWLIST.get("NO_EGRESS_POLICY") ?? NONE_REASON;
  }
  if (status === "invalidated") {
    return {
      category: "invalidated",
      shortLabel: "已失效",
      message: "向量索引已清空，当前未参与向量检索。",
    };
  }
  if (status === "deleted_orphan") {
    return {
      category: "invalidated",
      shortLabel: "实体已停用或删除",
      message: "对应资产已停用或删除，索引待清理。",
    };
  }
  return NONE_REASON;
}

function toNonNegInt(value: unknown): number {
  const n = typeof value === "number" ? value : Number(value);
  if (!Number.isFinite(n) || n <= 0) return 0;
  return Math.floor(n);
}

function parseSafeSkipReasonCounts(raw: unknown): Record<string, number> {
  const out: Record<string, number> = {};
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return out;
  for (const [k, v] of Object.entries(raw as Record<string, unknown>)) {
    const key = k.trim().toLowerCase();
    const count = toNonNegInt(v);
    if (!count) continue;
    if (SKIP_REASON_ALLOWLIST.has(key.toUpperCase())) {
      out[key] = count;
    } else {
      out.other = (out.other ?? 0) + count;
    }
  }
  return out;
}

function formatSkipReasonBreakdown(counts: Record<string, number>): string | null {
  const parts: string[] = [];
  for (const [key, count] of Object.entries(counts)) {
    if (count <= 0) continue;
    const info = SKIP_REASON_ALLOWLIST.get(key.toUpperCase());
    parts.push(`${info ? info.shortLabel : "其他原因"} ${count} 条`);
  }
  return parts.length > 0 ? parts.join("、") : null;
}

function formatSyncModeLabel(mode: string): string {
  if (mode === "incremental") return "增量同步";
  if (mode === "build") return "全量补建";
  if (mode === "rebuild") return "重建索引";
  return mode || "同步";
}

/**
 * Single source of truth for interpreting /semantic/embeddings/sync responses.
 * Never treats HTTP 200 or status="ready" as proof that entries were updated.
 */
export function summarizeSyncOutcome(
  report: Partial<EmbeddingSyncReportResponse> | Record<string, unknown>,
  targetEntry?: EmbeddingEntryItem | null
): SyncOutcomeSummary {
  const rec = report as Record<string, unknown>;
  const mode = typeof rec.mode === "string" ? rec.mode : "incremental";
  const modeLabel = formatSyncModeLabel(mode);
  const totalCandidates = toNonNegInt(rec.total_candidates);
  const embeddedCount = toNonNegInt(rec.embedded_count);
  const skippedUnchanged = toNonNegInt(rec.skipped_unchanged);
  const skippedNoEgress = toNonNegInt(rec.skipped_no_egress);
  const skippedIneligible = toNonNegInt(rec.skipped_ineligible);
  const skippedTotal = skippedUnchanged + skippedNoEgress + skippedIneligible;
  const invalidatedCount = toNonNegInt(rec.invalidated_count);
  const failedCount = toNonNegInt(rec.failed_count);
  const rawStatus = typeof rec.status === "string" ? rec.status.trim().toLowerCase() : "";
  const errorCode =
    typeof rec.error_code === "string" && rec.error_code.trim()
      ? rec.error_code.trim().toUpperCase()
      : null;

  const skipReasonCounts = parseSafeSkipReasonCounts(rec.skip_reason_counts);
  const hasRestrictedSkip =
    (skipReasonCounts.restricted_metadata ?? 0) > 0 ||
    (skipReasonCounts.restricted_dependency ?? 0) > 0;

  let kind: SyncOutcomeKind;
  if (failedCount > 0 || errorCode !== null || rawStatus === "failed") {
    kind = embeddedCount > 0 ? "partial_failed" : "failed";
  } else if (embeddedCount === 0) {
    kind = "skipped_only";
  } else {
    kind = "updated";
  }

  const skipDetails: string[] = [];
  if (skippedUnchanged > 0) skipDetails.push(`未变 ${skippedUnchanged}`);
  if (skippedNoEgress > 0) skipDetails.push(`禁出网/敏感 ${skippedNoEgress}`);
  if (skippedIneligible > 0) skipDetails.push(`受限或无资格 ${skippedIneligible}`);
  const skipBreakdown = skipDetails.length > 0 ? `（${skipDetails.join("、")}）` : "";

  const countsLine = `更新 ${embeddedCount}，跳过 ${skippedTotal}${skipBreakdown}${
    invalidatedCount > 0 ? `，失效 ${invalidatedCount}` : ""
  }${failedCount > 0 ? `，失败 ${failedCount}` : ""}`;

  let title: string;
  if (kind === "failed") {
    title = `${modeLabel}失败`;
  } else if (kind === "partial_failed") {
    title = `${modeLabel}部分失败`;
  } else if (kind === "skipped_only") {
    title = skippedTotal > 0 ? "未更新条目（全部跳过）" : "未更新条目（无可同步候选）";
  } else {
    title = `${modeLabel}成功`;
  }

  const detailParts: string[] = [];
  if (kind === "failed" || kind === "partial_failed") {
    const errInfo = describeEmbeddingReason(errorCode, "failed");
    if (errInfo.message) detailParts.push(errInfo.message);
  }
  const skipReasonText = formatSkipReasonBreakdown(skipReasonCounts);
  if (skipReasonText) {
    detailParts.push(`跳过原因：${skipReasonText}。`);
  } else if (skippedIneligible > 0) {
    detailParts.push(
      `有 ${skippedIneligible} 条因受限元数据、未分类字段、未认证/未验证或已停用被跳过，未写入向量。`
    );
  }
  if (!skipReasonText && skippedNoEgress > 0) {
    detailParts.push(`有 ${skippedNoEgress} 条受防出网或敏感策略限制，未发送到外部向量服务。`);
  }

  let targetHint: string | null = null;
  if (targetEntry) {
    const reason = describeEmbeddingReason(targetEntry.error_code, targetEntry.status);
    if (targetEntry.status === "invalidated") {
      targetHint = `当前条目仍已失效：${reason.message || "未满足索引资格，请检查资产状态与安全策略。"}`;
    } else if (targetEntry.status === "blocked_no_egress") {
      targetHint = `当前条目未入库：${reason.message || "受防出网或敏感策略限制。"}`;
    } else if (targetEntry.status === "failed") {
      targetHint = `当前条目同步失败：${reason.message || "请稍后重试。"}`;
    } else if (targetEntry.status === "unindexed") {
      targetHint = "当前条目仍未入库：可能未满足索引资格或受安全策略跳过。";
    }
  }

  return {
    kind,
    mode,
    totalCandidates,
    embeddedCount,
    skippedUnchanged,
    skippedNoEgress,
    skippedIneligible,
    skippedTotal,
    invalidatedCount,
    failedCount,
    skipReasonCounts,
    hasRestrictedSkip,
    title,
    message: `${title}：${countsLine}`,
    detailHint: detailParts.length > 0 ? detailParts.join(" ") : null,
    targetHint,
  };
}
