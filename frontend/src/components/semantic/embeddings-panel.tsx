"use client";

import * as React from "react";
import {
  Database,
  Loader2,
  Play,
  RefreshCw,
  Search,
  Trash2,
  Ban,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { TrustBadge } from "@/components/shared/trust-badge";
import { SyncOutcomeBanner } from "@/components/semantic/sync-feedback-banner";
import { api, getSessionEpoch, isAbortError, USE_MOCK } from "@/lib/api";
import { formatSafeErrorForUser } from "@/lib/authz";
import {
  describeEmbeddingReason,
  summarizeSyncOutcome,
  type SyncOutcomeSummary,
} from "@/lib/embedding-sync";
import { cn } from "@/lib/utils";
import type {
  EmbeddingEntriesResponse,
  EmbeddingEntryItem,
  EmbeddingIndexStatusResponse,
  EmbeddingProfileSummary,
  SemanticDomainItem,
} from "@/types/contracts";

const ENTITY_TYPE_LABELS: Record<string, string> = {
  dataset: "数据集",
  metric: "指标",
  dimension: "维度",
  business_rule: "业务规则",
  golden_sql: "Golden SQL",
  table_catalog: "表目录",
};

const VALID_ENTITY_TYPES = new Set<
  "dataset" | "metric" | "dimension" | "business_rule" | "golden_sql" | "table_catalog"
>(["dataset", "metric", "dimension", "business_rule", "golden_sql", "table_catalog"]);

const STATUS_META: Record<
  string,
  { label: string; variant: "emerald" | "amber" | "rose" | "indigo" | "slate" | "blue" }
> = {
  ready: { label: "已向量化", variant: "emerald" },
  unindexed: { label: "未入库 / 待同步", variant: "amber" },
  stale: { label: "已过期（待重建）", variant: "amber" },
  invalidated: { label: "已失效（向量已清空）", variant: "slate" },
  deleted_orphan: { label: "实体已删/停用", variant: "rose" },
  blocked_no_egress: { label: "本地禁出网跳过", variant: "indigo" },
  failed: { label: "同步失败", variant: "rose" },
};

function formatTime(iso?: string | null): string {
  if (!iso) return "—";
  const dt = new Date(iso);
  if (Number.isNaN(dt.getTime())) return iso;
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${dt.getMonth() + 1}-${pad(dt.getDate())} ${pad(dt.getHours())}:${pad(dt.getMinutes())}`;
}

export function EmbeddingsIndexPanel({
  domains,
  activeDomainCode,
  canViewDevTrace,
  canManage = true,
  focusIncrementalSignal = 0,
  toast,
  onChanged,
}: {
  domains: SemanticDomainItem[];
  activeDomainCode: string;
  canViewDevTrace: boolean;
  canManage?: boolean;
  focusIncrementalSignal?: number;
  toast: (msg: string) => void;
  onChanged?: () => void | Promise<void>;
}) {
  const activeDomain = React.useMemo(
    () => domains.find((d) => d.code === activeDomainCode) ?? null,
    [activeDomainCode, domains]
  );

  const [scopeAllDomains, setScopeAllDomains] = React.useState(false);
  const [profileScope, setProfileScope] = React.useState<"active" | "all">("active");
  const [entityType, setEntityType] = React.useState("all");
  const [statusFilter, setStatusFilter] = React.useState("all");
  const [search, setSearch] = React.useState("");
  const [reloadTick, setReloadTick] = React.useState(0);

  const [loading, setLoading] = React.useState(!USE_MOCK && canManage);
  const [error, setError] = React.useState<string | null>(null);
  const [statusData, setStatusData] = React.useState<EmbeddingIndexStatusResponse | null>(null);
  const [entriesData, setEntriesData] = React.useState<EmbeddingEntriesResponse | null>(null);

  const [syncing, setSyncing] = React.useState(false);
  const syncInFlightRef = React.useRef(false);
  const [lastOutcome, setLastOutcome] = React.useState<SyncOutcomeSummary | null>(null);
  const [busyEntryId, setBusyEntryId] = React.useState<string | null>(null);
  const [confirmDeleteId, setConfirmDeleteId] = React.useState<string | null>(null);
  const [highlightIncremental, setHighlightIncremental] = React.useState(false);
  const incrementalBtnRef = React.useRef<HTMLButtonElement | null>(null);
  const prevFocusSignalRef = React.useRef(0);

  const missingDomainScope = !USE_MOCK && !scopeAllDomains && !activeDomain;
  const domainIdFilter =
    !USE_MOCK && !scopeAllDomains && activeDomain ? activeDomain.id : undefined;

  React.useEffect(() => {
    if (
      focusIncrementalSignal > 0 &&
      focusIncrementalSignal !== prevFocusSignalRef.current
    ) {
      prevFocusSignalRef.current = focusIncrementalSignal;
      setScopeAllDomains(false);
      setHighlightIncremental(true);
      const timer = window.setTimeout(() => {
        incrementalBtnRef.current?.scrollIntoView({
          behavior: "smooth",
          block: "center",
        });
        incrementalBtnRef.current?.focus();
      }, 60);
      const clearTimer = window.setTimeout(() => setHighlightIncremental(false), 3200);
      return () => {
        window.clearTimeout(timer);
        window.clearTimeout(clearTimer);
      };
    }
    return undefined;
  }, [focusIncrementalSignal]);

  React.useEffect(() => {
    setLastOutcome(null);
  }, [activeDomainCode, scopeAllDomains]);

  React.useEffect(() => {
    if (USE_MOCK || !canManage || missingDomainScope) {
      setLoading(false);
      return;
    }
    let cancelled = false;
    const reqEpoch = getSessionEpoch();
    const controller = new AbortController();
    setLoading(true);
    setError(null);

    Promise.all([
      api.getEmbeddingStatus(domainIdFilter, controller.signal),
      api.getEmbeddingEntries(
        {
          domain_id: domainIdFilter,
          entity_type: entityType === "all" ? undefined : entityType,
          status: statusFilter === "all" ? undefined : statusFilter,
          profile_scope: profileScope,
          search: search.trim() || undefined,
          limit: 200,
        },
        controller.signal
      ),
    ])
      .then(([st, ent]) => {
        if (cancelled || reqEpoch !== getSessionEpoch()) return;
        setStatusData(st as unknown as EmbeddingIndexStatusResponse);
        setEntriesData(ent as unknown as EmbeddingEntriesResponse);
      })
      .catch((err) => {
        if (cancelled || reqEpoch !== getSessionEpoch() || isAbortError(err)) return;
        setError(
          formatSafeErrorForUser(
            err,
            canViewDevTrace,
            "加载向量索引状态失败（需管理员权限 governance:manage）。"
          )
        );
      })
      .finally(() => {
        if (!cancelled && reqEpoch === getSessionEpoch()) setLoading(false);
      });

    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [
    canManage,
    canViewDevTrace,
    domainIdFilter,
    entityType,
    missingDomainScope,
    profileScope,
    reloadTick,
    search,
    statusFilter,
  ]);

  const handleSync = async (mode: "incremental" | "build" | "rebuild") => {
    if (!canManage || syncInFlightRef.current || syncing) return;
    if (missingDomainScope) {
      toast("请先选择当前业务域后再执行同步，避免误触发跨域同步。");
      return;
    }
    syncInFlightRef.current = true;
    setSyncing(true);
    try {
      const rep = await api.syncEmbeddings({
        mode,
        domain_id: domainIdFilter ?? null,
        deactivate_other_profiles: mode === "rebuild",
      });
      const outcome = summarizeSyncOutcome(rep);
      setLastOutcome(outcome);
      setReloadTick((v) => v + 1);
      await onChanged?.();
      toast(outcome.message);
    } catch (err) {
      const safeErr = formatSafeErrorForUser(err, canViewDevTrace, "向量同步失败。");
      setLastOutcome({
        kind: "failed",
        mode,
        totalCandidates: 0,
        embeddedCount: 0,
        skippedUnchanged: 0,
        skippedNoEgress: 0,
        skippedIneligible: 0,
        skippedTotal: 0,
        invalidatedCount: 0,
        failedCount: 0,
        skipReasonCounts: {},
        hasRestrictedSkip: false,
        title: "向量同步失败",
        message: safeErr,
        detailHint: null,
        targetHint: null,
      });
      toast(safeErr);
    } finally {
      syncInFlightRef.current = false;
      setSyncing(false);
    }
  };

  const handleInvalidate = async (entry: EmbeddingEntryItem, deleteRows: boolean) => {
    if (!VALID_ENTITY_TYPES.has(entry.entity_type as never)) return;
    setBusyEntryId(entry.id);
    try {
      const res = await api.invalidateEmbeddings({
        entity_type: entry.entity_type as
          | "dataset"
          | "metric"
          | "dimension"
          | "business_rule"
          | "golden_sql"
          | "table_catalog",
        entity_id: entry.entity_id,
        delete_rows: deleteRows,
      });
      setConfirmDeleteId(null);
      setReloadTick((v) => v + 1);
      await onChanged?.();
      toast(
        deleteRows
          ? `已硬删 ${res.affected} 条向量记录`
          : `已软失效 ${res.affected} 条向量记录（向量已清空）`
      );
    } catch (err) {
      toast(formatSafeErrorForUser(err, canViewDevTrace, "向量清理失败。"));
    } finally {
      setBusyEntryId(null);
    }
  };

  if (USE_MOCK) {
    return (
      <div className="rounded-[12px] border border-cb-border bg-cb-surface p-6 text-center text-[13px] text-cb-text-3">
        当前为演示 Mock 模式；切换到 LIVE 模式后可查看 PostgreSQL{" "}
        <code className="font-mono">semantic_embeddings</code> 真实入库清单、增量同步与失效清理。
      </div>
    );
  }

  if (!canManage) {
    return (
      <div className="rounded-[12px] border border-amber-200 bg-amber-50 p-6 text-center text-[13px] text-amber-950">
        当前账号无向量索引管理权限（需管理员权限 <code className="font-mono">governance:manage</code>），如需增量同步请联系管理员。
      </div>
    );
  }

  const activeProfile = statusData?.active_profile as
    | {
        provider?: string;
        model_name?: string;
        model_version?: string;
        dimension?: number;
        endpoint_host?: string;
        is_external_endpoint?: boolean;
      }
    | null
    | undefined;
  const profiles: EmbeddingProfileSummary[] = statusData?.profiles ?? [];
  const summary = entriesData?.status_summary ?? {};
  const items = entriesData?.items ?? [];

  return (
    <div className="flex flex-col gap-3">
      {/* Profile & Sync Toolbar */}
      <div className="rounded-[12px] border border-cb-border bg-cb-surface p-4 shadow-cb-xs">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <div className="flex flex-wrap items-center gap-2">
              <Database className="h-4 w-4 text-cb-primary" />
              <span className="text-[14px] font-bold text-cb-text">
                pgvector 语义向量库与生命周期
              </span>
              <TrustBadge variant={statusData?.configured ? "emerald" : "amber"}>
                {statusData?.configured ? "已就绪" : statusData?.error_code || "未配置"}
              </TrustBadge>
              {activeProfile?.is_external_endpoint && (
                <TrustBadge variant="indigo">外部端点（明细不出网）</TrustBadge>
              )}
            </div>
            <p className="mt-1 text-[12px] text-cb-text-3">
              {activeProfile
                ? `当前 Profile：${activeProfile.model_name} (${activeProfile.model_version}) · ${activeProfile.dimension} 维 · ${activeProfile.endpoint_host || activeProfile.provider}`
                : statusData?.error_reason || "未解析到可用 Embedding Profile"}
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-1.5">
            <Button
              ref={incrementalBtnRef}
              size="xs"
              disabled={syncing || !statusData?.configured || missingDomainScope}
              onClick={() => void handleSync("incremental")}
              className={cn(
                highlightIncremental &&
                  "ring-2 ring-cb-primary ring-offset-2 transition-shadow"
              )}
            >
              {syncing ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Play className="h-3.5 w-3.5" />
              )}
              增量同步
            </Button>
            <Button
              size="xs"
              variant="outline"
              disabled={syncing || !statusData?.configured || missingDomainScope}
              onClick={() => void handleSync("build")}
            >
              全量补建
            </Button>
            <Button
              size="xs"
              variant="outline"
              disabled={syncing || !statusData?.configured || missingDomainScope}
              onClick={() => void handleSync("rebuild")}
            >
              重建并停用旧档案
            </Button>
            <Button
              size="xs"
              variant="ghost"
              disabled={loading}
              onClick={() => setReloadTick((v) => v + 1)}
            >
              <RefreshCw className={cn("h-3.5 w-3.5", loading && "animate-spin")} />
              刷新
            </Button>
          </div>
        </div>

        {/* Status summary pills */}
        <div className="mt-3 grid grid-cols-2 gap-2 sm:grid-cols-4 lg:grid-cols-7">
          {(
            [
              ["ready", "已向量化", "text-cb-emerald"],
              ["unindexed", "未入库", "text-cb-amber"],
              ["stale", "已过期", "text-cb-amber"],
              ["invalidated", "已失效", "text-cb-text-2"],
              ["deleted_orphan", "实体已删", "text-cb-rose"],
              ["blocked_no_egress", "禁出网", "text-cb-indigo"],
              ["failed", "失败", "text-cb-rose"],
            ] as const
          ).map(([key, label, cls]) => (
            <button
              key={key}
              type="button"
              onClick={() => setStatusFilter((cur) => (cur === key ? "all" : key))}
              className={cn(
                "flex flex-col rounded-lg border px-2.5 py-2 text-left transition",
                statusFilter === key
                  ? "border-cb-primary bg-[#F5F9FF]"
                  : "border-cb-border bg-cb-bg hover:border-cb-border-strong"
              )}
            >
              <span className="text-[11px] text-cb-text-3">{label}</span>
              <span className={cn("tabular mt-0.5 text-[17px] font-bold", cls)}>
                {summary[key] ?? 0}
              </span>
            </button>
          ))}
        </div>

        {missingDomainScope && (
          <div className="mt-3 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-[12px] text-amber-950">
            尚未选定当前业务域，已禁用同步按钮以避免误触发跨域同步。
          </div>
        )}

        {lastOutcome && (
          <div className="mt-3">
            <SyncOutcomeBanner
              outcome={lastOutcome}
              onDismiss={() => setLastOutcome(null)}
            />
          </div>
        )}

        {profiles.length > 1 && (
          <div className="mt-3 flex flex-wrap items-center gap-1.5 border-t border-cb-border/70 pt-2.5 text-[11.5px] text-cb-text-3">
            <span className="font-semibold">历史/多 Profile 隔离：</span>
            {profiles.map((p) => (
              <TrustBadge key={p.id} variant={p.is_active ? "emerald" : "slate"}>
                {p.model_name}@{p.model_version} ({p.dimension}d) · {p.indexed_assets}/{p.total_assets}
              </TrustBadge>
            ))}
          </div>
        )}
      </div>

      {error && (
        <div className="rounded-[10px] border border-cb-rose-border bg-cb-rose-bg px-3.5 py-2.5 text-[12.5px] text-rose-900">
          {error}
        </div>
      )}

      {/* Filter Bar */}
      <div className="flex flex-wrap items-center justify-between gap-2 rounded-[10px] border border-cb-border bg-cb-surface px-3 py-2.5">
        <div className="flex flex-wrap items-center gap-2">
          <div className="relative">
            <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-cb-text-4" />
            <input
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="搜索名称、编码、hash..."
              className="w-[220px] rounded-[7px] border border-cb-border-strong py-1 pl-8 pr-2.5 text-[12.5px] outline-none focus:border-cb-primary"
            />
          </div>
          <select
            value={entityType}
            onChange={(e) => setEntityType(e.target.value)}
            className="rounded-[7px] border border-cb-border-strong bg-cb-surface px-2.5 py-1 text-[12.5px] outline-none"
          >
            <option value="all">全部实体类型</option>
            {Object.entries(ENTITY_TYPE_LABELS).map(([k, v]) => (
              <option key={k} value={k}>
                {v}
              </option>
            ))}
          </select>
          <select
            value={statusFilter}
            onChange={(e) => setStatusFilter(e.target.value)}
            className="rounded-[7px] border border-cb-border-strong bg-cb-surface px-2.5 py-1 text-[12.5px] outline-none"
          >
            <option value="all">全部向量状态</option>
            {Object.entries(STATUS_META).map(([k, m]) => (
              <option key={k} value={k}>
                {m.label}
              </option>
            ))}
          </select>
          <select
            value={profileScope}
            onChange={(e) => setProfileScope(e.target.value as "active" | "all")}
            className="rounded-[7px] border border-cb-border-strong bg-cb-surface px-2.5 py-1 text-[12.5px] outline-none"
          >
            <option value="active">仅当前 Profile（含未入库）</option>
            <option value="all">全部历史 Profile</option>
          </select>
        </div>
        <div className="flex items-center gap-3 text-[12px] text-cb-text-3">
          {activeDomain && (
            <label className="flex cursor-pointer items-center gap-1.5">
              <input
                type="checkbox"
                checked={scopeAllDomains}
                onChange={(e) => setScopeAllDomains(e.target.checked)}
              />
              跨租户全部域
            </label>
          )}
          <span className="tabular">共 {entriesData?.total ?? items.length} 条</span>
        </div>
      </div>

      {/* Entries Table */}
      <div className="overflow-x-auto rounded-[12px] border border-cb-border bg-cb-surface shadow-cb-xs">
        {loading ? (
          <div className="flex items-center justify-center gap-2 py-14 text-[13px] text-cb-text-3">
            <Loader2 className="h-4 w-4 animate-spin text-cb-primary" />
            正在加载向量库入库清单…
          </div>
        ) : items.length === 0 ? (
          <div className="py-12 text-center text-[13px] text-cb-text-3">
            当前筛选条件下暂无向量索引记录。
          </div>
        ) : (
          <table className="w-full min-w-[820px] border-collapse text-left text-[12.5px]">
            <thead>
              <tr className="border-b border-cb-border bg-cb-bg text-cb-text-3">
                <th className="px-3.5 py-2.5 font-semibold">类型</th>
                <th className="px-3.5 py-2.5 font-semibold">语义资产</th>
                <th className="px-3.5 py-2.5 font-semibold">索引状态</th>
                <th className="px-3.5 py-2.5 font-semibold">Profile / 维度</th>
                <th className="px-3.5 py-2.5 font-semibold">内容指纹 / 时间</th>
                <th className="px-3.5 py-2.5 text-right font-semibold">生命周期操作</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {items.map((item) => {
                const meta = STATUS_META[item.status] ?? {
                  label: item.status,
                  variant: "slate" as const,
                };
                const canMutate = item.status !== "unindexed";
                const confirming = confirmDeleteId === item.id;
                const busy = busyEntryId === item.id;
                return (
                  <tr key={item.id} className="hover:bg-[#F8FAFF]">
                    <td className="whitespace-nowrap px-3.5 py-2.5">
                      <TrustBadge variant="slate">
                        {ENTITY_TYPE_LABELS[item.entity_type] ?? item.entity_type}
                      </TrustBadge>
                    </td>
                    <td className="max-w-[300px] px-3.5 py-2.5">
                      <div className="truncate font-semibold text-cb-text" title={item.entity_name}>
                        {item.entity_name}
                      </div>
                      <div className="truncate font-mono text-[11px] text-cb-text-4">
                        {item.entity_code}
                        {item.domain_name ? ` · ${item.domain_name}` : ""}
                      </div>
                      {(() => {
                        const reason = describeEmbeddingReason(item.error_code, item.status);
                        if (!reason.message) return null;
                        const tone =
                          reason.category === "failure"
                            ? "text-cb-rose"
                            : reason.category === "restricted" ||
                              reason.category === "policy"
                            ? "text-amber-700"
                            : "text-cb-text-3";
                        return (
                          <div className={cn("mt-0.5 text-[11px] leading-snug", tone)}>
                            {reason.shortLabel ? `${reason.shortLabel}：` : ""}
                            {reason.message}
                          </div>
                        );
                      })()}
                    </td>
                    <td className="whitespace-nowrap px-3.5 py-2.5">
                      <TrustBadge variant={meta.variant}>{meta.label}</TrustBadge>
                      {item.no_egress && (
                        <span className="ml-1 rounded bg-amber-50 px-1 py-0.5 text-[10.5px] text-amber-800">
                          no_egress
                        </span>
                      )}
                    </td>
                    <td className="whitespace-nowrap px-3.5 py-2.5 font-mono text-[11.5px] text-cb-text-2">
                      <div>{item.model_name || "—"}</div>
                      <div className="text-[10.5px] text-cb-text-4">
                        {item.dimension ? `${item.dimension}d` : "—"}
                        {item.has_vector ? ` · 已存向量` : " · 无向量"}
                      </div>
                    </td>
                    <td className="whitespace-nowrap px-3.5 py-2.5 text-[11.5px] text-cb-text-3">
                      <div className="font-mono text-[11px]">
                        {item.content_hash ? `#${item.content_hash}` : "—"}
                      </div>
                      <div className="tabular text-[10.5px] text-cb-text-4">
                        {formatTime(item.indexed_at || item.updated_at)}
                      </div>
                    </td>
                    <td className="whitespace-nowrap px-3.5 py-2.5 text-right">
                      {!canMutate ? (
                        <span className="text-[11.5px] text-cb-text-4">待同步入库</span>
                      ) : confirming ? (
                        <div className="inline-flex items-center gap-1">
                          <button
                            type="button"
                            disabled={busy}
                            onClick={() => void handleInvalidate(item, true)}
                            className="rounded bg-cb-rose px-2 py-0.5 text-[11px] font-medium text-white hover:opacity-90 disabled:opacity-50"
                          >
                            {busy ? "…" : "确认硬删"}
                          </button>
                          <button
                            type="button"
                            disabled={busy}
                            onClick={() => setConfirmDeleteId(null)}
                            className="rounded px-1.5 py-0.5 text-[11px] text-cb-text-3 hover:bg-slate-200"
                          >
                            取消
                          </button>
                        </div>
                      ) : (
                        <div className="inline-flex items-center gap-1">
                          {item.status !== "ready" && (
                            <Button
                              variant="outline"
                              size="xs"
                              disabled={
                                busy ||
                                syncing ||
                                !statusData?.configured ||
                                missingDomainScope
                              }
                              onClick={() => void handleSync("incremental")}
                              title="触发当前业务域增量向量同步以重建索引"
                            >
                              <RefreshCw className="h-3 w-3" />
                              同步
                            </Button>
                          )}
                          {item.status !== "invalidated" && (
                            <Button
                              variant="outline"
                              size="xs"
                              disabled={busy}
                              onClick={() => void handleInvalidate(item, false)}
                              title="清空向量并标记为已失效"
                            >
                              <Ban className="h-3 w-3" />
                              失效
                            </Button>
                          )}
                          <Button
                            variant="ghost"
                            size="xs"
                            disabled={busy}
                            onClick={() => setConfirmDeleteId(item.id)}
                            title="硬删向量行"
                          >
                            <Trash2 className="h-3.5 w-3.5 text-cb-text-4 hover:text-cb-rose" />
                          </Button>
                        </div>
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
}
