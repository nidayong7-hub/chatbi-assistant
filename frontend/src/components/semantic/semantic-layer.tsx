"use client";

import { DomainOptions } from "./domain-options";
import * as React from "react";
import { useRouter, useSearchParams } from "next/navigation";
import {
  ArrowUpDown,
  BookOpen,
  Compass,
  Database,
  Plus,
  RefreshCw,
  Scale,
  Search,
  Shield,
  Sparkles,
  Star,
} from "lucide-react";
import { useApp } from "@/components/providers/app-provider";
import { Button } from "@/components/ui/button";
import { TrustBadge } from "@/components/shared/trust-badge";
import { Switch } from "@/components/ui/switch";
import { SqlCodeBlock } from "@/components/shared/sql-viewer";
import { MetricStatusBadge } from "@/components/shared/metric-quick-popover";
import {
  DimensionDetail,
  DimensionDialog,
  mode,
  ModeBadge,
  summary,
  Conflicts,
  mockConflicts,
} from "./dimensions";
import type { ValueConflict } from "@/types/contracts";
import { MetricDialog } from "@/components/semantic/metric-dialog";
import { YamlModal } from "@/components/semantic/yaml-modal";
import {
  SemanticCreateModal,
} from "@/components/semantic/create-modals";
import { EmbeddingsIndexPanel } from "@/components/semantic/embeddings-panel";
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
  EmbeddingEntryItem,
  SemanticDimension,
  SemanticDomainItem,
  SemanticMetric,
} from "@/types/contracts";

type SemanticTab =
  | "metrics"
  | "dimensions"
  | "business_rules"
  | "golden_sqls"
  | "embeddings";

export function SemanticLayer() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const {
    user,
    canViewDevTrace,
    metrics,
    setMetrics,
    dimensions,
    setDimensions,
    rules,
    setRules,
    goldenSqls,
    setGoldenSqls,
    openMetricDrawer,
    toast,
  } = useApp();
  const canManageEmbeddings =
    !USE_MOCK &&
    Array.isArray(user?.capabilities) &&
    user.capabilities.includes("governance:manage");

  const [tab, setTab] = React.useState<SemanticTab>("metrics");
  const [yamlOpen, setYamlOpen] = React.useState(false);
  const [editing, setEditing] = React.useState<SemanticMetric | null>(null);
  const [createMode, setCreateMode] = React.useState<SemanticTab | null>(null);
  const [detailDim, setDetailDim] = React.useState<SemanticDimension | null>(
    null
  );
  const [domains, setDomains] = React.useState<SemanticDomainItem[]>([]);
  const [embeddingMap, setEmbeddingMap] = React.useState<Record<string, EmbeddingEntryItem>>({});
  const [staleEntityKeys, setStaleEntityKeys] = React.useState<Set<string>>(() => new Set());
  const [syncingEntityKey, setSyncingEntityKey] = React.useState<string | null>(null);
  const syncInFlightRef = React.useRef(false);
  const [lastSyncOutcome, setLastSyncOutcome] = React.useState<{
    domainCode: string;
    outcome: SyncOutcomeSummary;
  } | null>(null);
  const [focusIncrementalSignal, setFocusIncrementalSignal] = React.useState(0);
  const embeddingLoadSeqRef = React.useRef(0);
  const embeddingAbortRef = React.useRef<AbortController | null>(null);
  const [activeDomainCode, setActiveDomainCode] = React.useState<string>("");
  const activeDomainCodeRef = React.useRef<string>("");
  const activeDomain = React.useMemo(
    () => domains.find((d) => d.code === activeDomainCode) ?? null,
    [activeDomainCode, domains]
  );
  const [loadingWorkspace, setLoadingWorkspace] = React.useState<boolean>(!USE_MOCK);
  const [workspaceError, setWorkspaceError] = React.useState<string | null>(null);
  const [editingDim, setEditingDim] = React.useState<SemanticDimension | null>(null);
  const [conflicts, setConflicts] = React.useState<ValueConflict[]>([]);
  const warnings = USE_MOCK ? mockConflicts(dimensions) : conflicts;
  const openEdit = (d: SemanticDimension) => {
    setDetailDim(null);
    setEditingDim(d);
    setCreateMode("dimensions");
  };
  const [pendingRuleIds, setPendingRuleIds] = React.useState<Set<string>>(
    () => new Set()
  );
  const loadSeqRef = React.useRef(0);
  const [readySeq, setReadySeq] = React.useState<number | null>(null);
  const workspaceReady = USE_MOCK || (readySeq !== null && !loadingWorkspace && !workspaceError);
  const workspaceAbortRef = React.useRef<AbortController | null>(null);

  const loadSemanticWorkspace = React.useCallback(
    async (domainCode?: string) => {
      workspaceAbortRef.current?.abort();
      const controller = new AbortController();
      workspaceAbortRef.current = controller;
      const seq = ++loadSeqRef.current;
      const reqEpoch = getSessionEpoch();
      setLoadingWorkspace(true);
      setWorkspaceError(null);
      setReadySeq(null);
      setPendingRuleIds(new Set());
      // Refreshing the same workspace must preserve open editors and drafts.
      // Also handle a domain that disappears from the authorized list mid-refresh.
      const selectDomain = (code: string) => {
        if (code && code === activeDomainCodeRef.current) return;
        activeDomainCodeRef.current = code;
        setActiveDomainCode(code);
        if (USE_MOCK) return;
        setMetrics([]);
        setDimensions([]);
        setRules([]);
        setGoldenSqls([]);
        setConflicts([]);
        setEditing(null);
        setEditingDim(null);
        setDetailDim(null);
        setCreateMode(null);
        setYamlOpen(false);
        setEmbeddingMap({});
        setStaleEntityKeys(new Set());
        setLastSyncOutcome(null);
      };
      if (domainCode) selectDomain(domainCode);
      try {
        const domainList = await api.getSemanticDomains(controller.signal);
        if (
          seq !== loadSeqRef.current ||
          reqEpoch !== getSessionEpoch() ||
          controller.signal.aborted
        ) {
          return;
        }
        setDomains(domainList);
        const targetCode =
          domainCode && domainList.some((d) => d.code === domainCode)
            ? domainCode
            : domainList.some((d) => d.code === activeDomainCode)
            ? activeDomainCode
            : domainList[0]?.code;
        selectDomain(targetCode ?? "");
        if (!targetCode || USE_MOCK) return;
        const ws = await api.getSemanticWorkspace(targetCode, controller.signal);
        if (
          seq !== loadSeqRef.current ||
          reqEpoch !== getSessionEpoch() ||
          controller.signal.aborted
        ) {
          return;
        }
        setMetrics(ws.metrics);
        setDimensions(ws.dimensions);
        setConflicts(ws.value_conflicts ?? []);
        setRules(ws.rules);
        setGoldenSqls(ws.goldenSqls);
        setReadySeq(seq);
      } catch (err) {
        if (
          seq !== loadSeqRef.current ||
          reqEpoch !== getSessionEpoch() ||
          controller.signal.aborted ||
          isAbortError(err)
        ) {
          return;
        }
        setWorkspaceError(
          formatSafeErrorForUser(err, canViewDevTrace, "加载语义层工作台失败")
        );
      } finally {
        if (
          seq === loadSeqRef.current &&
          reqEpoch === getSessionEpoch() &&
          !controller.signal.aborted
        ) {
          setLoadingWorkspace(false);
        }
      }
    },
    [
      activeDomainCode,
      canViewDevTrace,
      setDimensions,
      setGoldenSqls,
      setMetrics,
      setRules,
    ]
  );

  const loadEmbeddingMap = React.useCallback(
    async (explicitDomainId?: string): Promise<Record<string, EmbeddingEntryItem> | null> => {
      if (USE_MOCK || !canManageEmbeddings) {
        setEmbeddingMap({});
        return null;
      }
      const targetDomainId = explicitDomainId ?? activeDomain?.id;
      if (!targetDomainId) {
        setEmbeddingMap({});
        return null;
      }
      embeddingAbortRef.current?.abort();
      const controller = new AbortController();
      embeddingAbortRef.current = controller;
      const seq = ++embeddingLoadSeqRef.current;
      const reqEpoch = getSessionEpoch();
      try {
        const resp = await api.getEmbeddingEntries(
          {
            domain_id: targetDomainId,
            profile_scope: "active",
            include_unindexed: false,
            limit: 500,
          },
          controller.signal
        );
        if (
          seq !== embeddingLoadSeqRef.current ||
          reqEpoch !== getSessionEpoch() ||
          controller.signal.aborted
        ) {
          return null;
        }
        const map: Record<string, EmbeddingEntryItem> = {};
        for (const item of resp.items ?? []) {
          map[`${item.entity_type}:${item.entity_id}`] = item;
        }
        setEmbeddingMap(map);
        setStaleEntityKeys((prev) => {
          const next = new Set<string>();
          for (const k of prev) {
            const cur = map[k];
            if (cur && cur.status === "stale") next.add(k);
          }
          return next;
        });
        return map;
      } catch (err) {
        if (isAbortError(err)) return null;
        return null;
      }
    },
    [activeDomain?.id, canManageEmbeddings]
  );

  React.useEffect(() => {
    void loadSemanticWorkspace();
    return () => {
      loadSeqRef.current += 1;
      workspaceAbortRef.current?.abort();
      embeddingLoadSeqRef.current += 1;
      embeddingAbortRef.current?.abort();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  React.useEffect(() => {
    if (USE_MOCK || !canManageEmbeddings || !activeDomain?.id) {
      setEmbeddingMap({});
      return;
    }
    void loadEmbeddingMap(activeDomain.id);
  }, [activeDomain?.id, canManageEmbeddings, loadEmbeddingMap]);

  const refreshCurrentDomain = () => {
    if (!USE_MOCK && activeDomainCodeRef.current === activeDomainCode) {
      void loadSemanticWorkspace(activeDomainCode);
      if (canManageEmbeddings && activeDomain?.id) {
        void loadEmbeddingMap(activeDomain.id);
      }
    }
  };

  const openEmbeddingsForCurrentDomain = () => {
    if (!canManageEmbeddings) {
      toast("需管理员权限（governance:manage）才能访问向量索引增量同步。");
      return;
    }
    if (!activeDomain) {
      toast("请先等待当前业务域加载完成。");
      return;
    }
    setTab("embeddings");
    setFocusIncrementalSignal((v) => v + 1);
  };

  const handleQuickSync = async (
    entityType: "metric" | "dimension" | "business_rule" | "golden_sql",
    entityId: string,
    entryDomainId?: string | null
  ) => {
    if (!canManageEmbeddings) {
      toast("需管理员权限（governance:manage）才能执行向量同步。");
      return;
    }
    if (syncInFlightRef.current || syncingEntityKey !== null) return;
    const targetDomainId = activeDomain?.id ?? null;
    if (!targetDomainId) {
      toast("尚未确认当前业务域，已取消同步以避免误触发跨域同步。");
      return;
    }
    if (entryDomainId && entryDomainId !== targetDomainId) {
      toast("条目所属业务域与当前业务域不一致，已取消同步。");
      return;
    }
    const key = `${entityType}:${entityId}`;
    const targetDomainCode = activeDomainCode;
    syncInFlightRef.current = true;
    setSyncingEntityKey(key);
    try {
      const rep = await api.syncEmbeddings({
        mode: "incremental",
        domain_id: targetDomainId,
      });
      if (activeDomainCodeRef.current !== targetDomainCode) {
        return;
      }
      const refreshedMap = await loadEmbeddingMap(targetDomainId);
      if (activeDomainCodeRef.current !== targetDomainCode) {
        return;
      }
      const refreshedEntry = refreshedMap ? refreshedMap[key] ?? null : null;
      const baseOutcome = summarizeSyncOutcome(rep, refreshedEntry);
      const outcome: SyncOutcomeSummary =
        refreshedMap === null
          ? {
              ...baseOutcome,
              targetHint: "状态刷新失败，请稍后手动刷新以确认最新状态。",
            }
          : baseOutcome;
      setLastSyncOutcome({ domainCode: targetDomainCode, outcome });
      toast(
        outcome.targetHint ? `${outcome.message} ${outcome.targetHint}` : outcome.message
      );
    } catch (err) {
      const safeErr = formatSafeErrorForUser(err, canViewDevTrace, "向量同步失败");
      if (activeDomainCodeRef.current === targetDomainCode) {
        setLastSyncOutcome({
          domainCode: targetDomainCode,
          outcome: {
            kind: "failed",
            mode: "incremental",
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
            title: "增量同步失败",
            message: safeErr,
            detailHint: null,
            targetHint: null,
          },
        });
      }
      toast(safeErr);
    } finally {
      syncInFlightRef.current = false;
      setSyncingEntityKey(null);
    }
  };

  const renderVectorBadge = (
    entityType: "metric" | "dimension" | "business_rule" | "golden_sql",
    entityId?: string,
    opts?: { allowSync?: boolean }
  ) => {
    if (USE_MOCK || !canManageEmbeddings || !entityId) return null;
    const key = `${entityType}:${entityId}`;
    const isStaleLocal = staleEntityKeys.has(key);
    const entry = embeddingMap[key];
    const status = isStaleLocal ? "stale" : entry?.status ?? "unindexed";
    const reason = describeEmbeddingReason(entry?.error_code, status);
    const meta =
      status === "ready"
        ? { label: "已索引", variant: "emerald" as const }
        : status === "stale"
        ? { label: "未同步·已变更", variant: "amber" as const }
        : status === "blocked_no_egress"
        ? { label: "禁出网", variant: "indigo" as const }
        : status === "failed" || status === "deleted_orphan"
        ? {
            label: reason.category === "failure" ? "同步失败" : "索引异常",
            variant: "rose" as const,
          }
        : status === "invalidated"
        ? {
            label:
              reason.shortLabel && reason.shortLabel !== "已失效"
                ? `已失效 · ${reason.shortLabel}`
                : "已失效",
            variant:
              reason.category === "restricted" || reason.category === "policy"
                ? ("amber" as const)
                : ("slate" as const),
          }
        : { label: "未索引", variant: "amber" as const };
    const titleParts = [`向量状态: ${status}`];
    if (reason.message) titleParts.push(reason.message);
    if (entry?.content_hash) titleParts.push(`#${entry.content_hash}`);
    const isThisBusy = syncingEntityKey === key;
    const anySyncBusy = syncingEntityKey !== null;
    const allowSync = opts?.allowSync !== false;
    return (
      <span className="inline-flex flex-wrap items-center gap-1">
        <TrustBadge variant={meta.variant} title={titleParts.join(" · ")}>
          {meta.label}
        </TrustBadge>
        {allowSync &&
          (status === "stale" ||
            status === "unindexed" ||
            status === "failed" ||
            status === "invalidated") && (
            <button
              type="button"
              disabled={anySyncBusy || !activeDomain?.id}
              onClick={(e) => {
                e.stopPropagation();
                void handleQuickSync(entityType, entityId, entry?.domain_id);
              }}
              className="rounded border border-cb-border bg-cb-surface px-1.5 py-[1px] text-[10.5px] font-medium text-cb-primary hover:bg-cb-primary-soft disabled:opacity-50"
            >
              {isThisBusy ? "同步中" : "同步"}
            </button>
          )}
      </span>
    );
  };

  const currentSyncBanner =
    lastSyncOutcome && lastSyncOutcome.domainCode === activeDomainCode ? (
      <SyncOutcomeBanner
        outcome={lastSyncOutcome.outcome}
        onDismiss={() => setLastSyncOutcome(null)}
      />
    ) : null;

  // LIVE workspaces contain one domain. Load its data before filtering by name.
  const filterDomain = (name: string, setFilter: (name: string) => void) => {
    setFilter(name);
    const target = domains.find((d) => d.name === name);
    if (!USE_MOCK && target && target.code !== activeDomainCode) {
      void loadSemanticWorkspace(target.code);
    }
  };

  // Filters
  const [mKw, setMKw] = React.useState("");
  const [mDom, setMDom] = React.useState("all");
  const [mStatus, setMStatus] = React.useState("all");
  const [mNoEgress, setMNoEgress] = React.useState(false);

  const [dKw, setDKw] = React.useState("");
  const [dDom, setDDom] = React.useState("all");
  const [dType, setDType] = React.useState("all");
  const [dTrgmOnly, setDTrgmOnly] = React.useState(false);

  const [rKw, setRKw] = React.useState("");
  const [rDom, setRDom] = React.useState("all");
  const [rType, setRType] = React.useState("all");
  const [rEnabledOnly, setREnabledOnly] = React.useState(false);

  const [gKw, setGKw] = React.useState("");
  const [gDom, setGDom] = React.useState("all");
  const [gSource, setGSource] = React.useState("all");
  const [gStatus, setGStatus] = React.useState("all");

  React.useEffect(() => {
    if (USE_MOCK) return;
    const name = domains.find((d) => d.code === activeDomainCode)?.name;
    const reset = (value: string) => value === name ? value : "all";
    setMDom(reset);
    setDDom(reset);
    setRDom(reset);
    setGDom(reset);
  }, [activeDomainCode, domains]);

  React.useEffect(() => {
    const t = searchParams.get("tab") as SemanticTab | null;
    const q = searchParams.get("q");
    if (
      t === "metrics" ||
      t === "dimensions" ||
      t === "business_rules" ||
      t === "golden_sqls" ||
      t === "embeddings"
    ) {
      setTab(t);
      if (q && t === "dimensions") setDKw(q);
    }
  }, [searchParams]);

  const filteredMetrics = React.useMemo(() => {
    const kw = mKw.trim().toLowerCase();
    return metrics.filter((m) => {
      if (mDom !== "all" && m.domain !== mDom) return false;
      if (mStatus !== "all" && m.status !== mStatus) return false;
      if (mNoEgress && !m.noEgress) return false;
      if (!kw) return true;
      return (
        m.name.toLowerCase().includes(kw) ||
        m.code.toLowerCase().includes(kw) ||
        m.bizDef.toLowerCase().includes(kw) ||
        m.synonyms.some((s) => s.toLowerCase().includes(kw))
      );
    });
  }, [mDom, mKw, mNoEgress, mStatus, metrics]);

  const filteredDims = React.useMemo(() => {
    const kw = dKw.trim().toLowerCase();
    return dimensions.filter((d) => {
      if (dDom !== "all" && d.domain !== dDom) return false;
      if (dType !== "all" && mode(d) !== dType) return false;
      if (dTrgmOnly && mode(d) !== "open_entity") return false;
      if (!kw) return true;
      return (
        d.name.toLowerCase().includes(kw) ||
        d.code.toLowerCase().includes(kw) ||
        d.column.toLowerCase().includes(kw) ||
        d.synonyms.some((s) => s.toLowerCase().includes(kw))
      );
    });
  }, [dDom, dKw, dTrgmOnly, dType, dimensions]);

  const filteredRules = React.useMemo(() => {
    const kw = rKw.trim().toLowerCase();
    return rules.filter((r) => {
      if (rDom !== "all" && r.domain !== rDom) return false;
      if (rType !== "all" && r.type !== rType) return false;
      if (rEnabledOnly && !r.enabled) return false;
      if (!kw) return true;
      return (
        r.name.toLowerCase().includes(kw) ||
        r.desc.toLowerCase().includes(kw) ||
        r.sqlExpr.toLowerCase().includes(kw) ||
        r.triggers.some((t) => t.toLowerCase().includes(kw))
      );
    });
  }, [rDom, rEnabledOnly, rKw, rType, rules]);

  const filteredGolden = React.useMemo(() => {
    const kw = gKw.trim().toLowerCase();
    return goldenSqls.filter((g) => {
      if (gDom !== "all" && g.domain !== gDom) return false;
      if (gSource !== "all" && g.source !== gSource) return false;
      if (gStatus !== "all" && g.status !== gStatus) return false;
      if (!kw) return true;
      return (
        g.question.toLowerCase().includes(kw) ||
        g.sql.toLowerCase().includes(kw) ||
        g.metricCodes.some((mc) => mc.toLowerCase().includes(kw))
      );
    });
  }, [gDom, gKw, gSource, gStatus, goldenSqls]);

  const primaryBtnLabel: Record<SemanticTab, string> = {
    metrics: "新建指标",
    dimensions: "新建维度",
    business_rules: "新建规则",
    golden_sqls: "新建标准问答",
    embeddings: "新建指标",
  };

  const tabItems: {
    key: SemanticTab;
    label: string;
    count: number | string;
    icon: React.ComponentType<{ className?: string }>;
  }[] = [
    { key: "metrics", label: "指标管理", count: metrics.length, icon: BookOpen },
    { key: "dimensions", label: "维度管理", count: dimensions.length, icon: Compass },
    { key: "business_rules", label: "业务规则", count: rules.length, icon: Scale },
    { key: "golden_sqls", label: "标准问答", count: goldenSqls.length, icon: Star },
    { key: "embeddings", label: "向量索引", count: "pgvector", icon: Database },
  ];

  const ruleTypeLabel = (t: string) =>
    t === "default_filter"
      ? "默认过滤"
      : t === "metric_policy"
      ? "口径定义"
      : "术语解释";

  return (
    <div className="flex-1 overflow-y-auto px-5 py-5 sm:px-6">
      <div className="mx-auto max-w-[1280px]">
        {/* Header */}
        <div className="mb-3 flex flex-wrap items-start justify-between gap-3">
          <div>
            <h1 className="text-[19px] font-bold tracking-tight text-cb-text">
              语义层管理（Semantic Layer）
            </h1>
            <p className="mt-1 text-[13px] text-cb-text-3">
              统一治理指标口径、下钻维度与 pg_trgm 本地实体匹配、域级业务规则及标准问答（Golden SQL），支持 YAML 批量版本化管理。
            </p>
          </div>
          <div className="flex flex-wrap gap-2">
            {!USE_MOCK && domains.length > 0 && (
              <select
                value={activeDomainCode}
                onChange={(e) => {
                  const code = e.target.value;
                  void loadSemanticWorkspace(code);
                }}
                className="rounded-[7px] border border-cb-border-strong bg-cb-surface px-2.5 py-1 text-[12.5px] outline-none"
              >
                <DomainOptions domains={domains} byCode />
              </select>
            )}
            <Button
              variant="outline"
              size="sm"
              disabled={loadingWorkspace}
              onClick={() => {
                if (USE_MOCK) {
                  toast("已刷新语义层向量索引与 pg_trgm 本地词表（0.9s）");
                } else {
                  void loadSemanticWorkspace(activeDomainCode);
                  toast("已同步最新语义层工作台数据");
                }
              }}
            >
              <RefreshCw className={cn("h-3.5 w-3.5", loadingWorkspace && "animate-spin")} />
              刷新语义索引
            </Button>
            <Button
              variant="outline"
              size="sm"
              className="border-cb-indigo-border bg-cb-indigo-bg font-semibold text-cb-indigo hover:bg-indigo-100"
              disabled={!workspaceReady}
              onClick={() => setYamlOpen(true)}
            >
              <ArrowUpDown className="h-3.5 w-3.5" />
              YAML 导入 / 导出
            </Button>
            <Button size="sm" disabled={!domains.length || !workspaceReady} onClick={() => setCreateMode(tab)}>
              <Plus className="h-3.5 w-3.5" />
              {primaryBtnLabel[tab]}
            </Button>
          </div>
        </div>

        {/* 4-Tab Bar */}
        {loadingWorkspace && <p role="status">正在加载语义层工作台…</p>}
        {workspaceError && (
          <div className="mb-3 rounded-[9px] border border-cb-rose-border bg-cb-rose-bg px-3.5 py-2 text-[12.5px] text-rose-900">
            {workspaceError}
          </div>
        )}
        <div
          role="tablist"
          className="mb-4 flex flex-wrap items-center gap-1 border-b-[1.5px] border-cb-border"
        >
          {tabItems.map((item) => {
            const Icon = item.icon;
            const active = tab === item.key;
            return (
              <button
                key={item.key}
                type="button"
                role="tab"
                aria-selected={active}
                onClick={() => setTab(item.key)}
                className={cn(
                  "-mb-[1.5px] inline-flex items-center gap-1.5 border-b-[2.5px] px-3.5 py-2.5 text-[13.5px] transition",
                  active
                    ? "border-cb-primary font-bold text-cb-primary"
                    : "border-transparent font-medium text-cb-text-3 hover:rounded-t-lg hover:bg-cb-bg hover:text-cb-text"
                )}
              >
                <Icon className="h-4 w-4" />
                {item.label}
                <span
                  className={cn(
                    "tabular rounded-full px-1.5 text-[11px] leading-[18px]",
                    active
                      ? "bg-blue-100 font-bold text-cb-primary"
                      : "bg-cb-surface-2 text-cb-text-3"
                  )}
                >
                  {item.count}
                </span>
              </button>
            );
          })}
        </div>

        {/* ============ TAB 1: METRICS ============ */}
        {tab === "metrics" && (
          <div className="flex flex-col gap-3">
            {currentSyncBanner}
            <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-3 lg:grid-cols-5">
              {[
                {
                  label: "总指标资产",
                  val: metrics.length,
                  sub: `覆盖 ${domains.length} 个主题域`,
                  active: mStatus === "all" && !mNoEgress,
                  onClick: () => {
                    setMStatus("all");
                    setMNoEgress(false);
                  },
                },
                {
                  label: "已认证（Track 1）",
                  val: metrics.filter((m) => m.status === "已认证").length,
                  sub: "线上生效中",
                  color: "text-cb-emerald",
                  active: mStatus === "已认证",
                  onClick: () =>
                    setMStatus((s) => (s === "已认证" ? "all" : "已认证")),
                },
                {
                  label: "草稿待审",
                  val: metrics.filter((m) => m.status === "草稿").length,
                  sub: "可抽屉一键转正",
                  color: "text-cb-amber",
                  active: mStatus === "草稿",
                  onClick: () =>
                    setMStatus((s) => (s === "草稿" ? "all" : "草稿")),
                },
                {
                  label: "已废弃归档",
                  val: metrics.filter((m) => m.status === "已废弃").length,
                  sub: "已降权隔离",
                  active: mStatus === "已废弃",
                  onClick: () =>
                    setMStatus((s) => (s === "已废弃" ? "all" : "已废弃")),
                },
                {
                  label: "no_egress 防出网",
                  val: metrics.filter((m) => m.noEgress).length,
                  sub: "禁用外部 AI 摘要",
                  color: "text-cb-rose",
                  active: mNoEgress,
                  rose: true,
                  onClick: () => setMNoEgress((v) => !v),
                },
              ].map((card) => (
                <button
                  key={card.label}
                  type="button"
                  onClick={card.onClick}
                  className={cn(
                    "flex flex-col gap-0.5 rounded-[10px] border-[1.5px] bg-cb-surface p-3 text-left transition hover:border-cb-border-strong",
                    card.active && !card.rose && "border-cb-primary bg-[#F5F9FF]",
                    card.active && card.rose && "border-cb-rose bg-cb-rose-bg"
                  )}
                >
                  <span className="text-[12px] text-cb-text-3">{card.label}</span>
                  <span
                    className={cn(
                      "tabular text-[21px] font-bold text-cb-text",
                      card.color
                    )}
                  >
                    {card.val}
                  </span>
                  <span className="text-[11.5px] text-cb-text-3">{card.sub}</span>
                </button>
              ))}
            </div>

            <div className="flex flex-wrap items-center justify-between gap-2 rounded-[10px] border border-cb-border bg-cb-surface px-3 py-2.5">
              <div className="flex flex-wrap items-center gap-2">
                <div className="relative">
                  <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-cb-text-4" />
                  <input
                    value={mKw}
                    onChange={(e) => setMKw(e.target.value)}
                    placeholder="搜索指标名、编码、同义词..."
                    className="w-[240px] rounded-[7px] border border-cb-border-strong py-1 pl-8 pr-2.5 text-[12.5px] outline-none focus:border-cb-primary"
                  />
                </div>
                <select
                  value={mDom}
                  onChange={(e) => filterDomain(e.target.value, setMDom)}
                  className="rounded-[7px] border border-cb-border-strong bg-cb-surface px-2.5 py-1 text-[12.5px] outline-none"
                >
                  <option value="all">全部主题域</option>
                  <DomainOptions domains={domains} />
                </select>
                <button
                  type="button"
                  onClick={() => setMNoEgress((v) => !v)}
                  className={cn(
                    "inline-flex items-center gap-1 rounded-[7px] border px-2.5 py-1 text-[12px] font-medium transition",
                    mNoEgress
                      ? "border-cb-rose bg-cb-rose-bg font-semibold text-cb-rose"
                      : "border-cb-border-strong bg-cb-surface text-cb-text-2"
                  )}
                >
                  <Shield className="h-3.5 w-3.5" />
                  仅看 no_egress
                </button>
              </div>
              <span className="tabular text-[12px] text-cb-text-3">
                共 {filteredMetrics.length} 条指标
              </span>
            </div>

            <div className="overflow-hidden rounded-[12px] border border-cb-border bg-cb-surface shadow-cb-xs">
              <div className="overflow-x-auto">
                <table className="w-full border-collapse text-[12.5px]">
                  <thead>
                    <tr className="bg-cb-bg text-left text-cb-text-3">
                      <th className="px-3.5 py-2.5 font-semibold">指标名称 / 编码</th>
                      <th className="px-3 py-2.5 font-semibold">主题域</th>
                      <th className="px-3 py-2.5 font-semibold">状态 / 安全</th>
                      <th className="px-3 py-2.5 font-semibold">业务同义词</th>
                      <th className="px-3 py-2.5 font-semibold">物理来源表</th>
                      <th className="px-3 py-2.5 text-right font-semibold">操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {filteredMetrics.map((m) => (
                      <tr
                        key={m.recordId ?? m.code}
                        onClick={() => openMetricDrawer(m.recordId ?? m.code)}
                        className={cn(
                          "cursor-pointer border-t border-slate-100 transition hover:bg-[#F5F9FF]",
                          m.status === "已废弃" && "opacity-70"
                        )}
                      >
                        <td className="px-3.5 py-2.5">
                          <div className="flex items-center gap-1.5">
                            <span className="font-semibold text-cb-text">
                              {m.name}
                            </span>
                            <span className="font-mono text-[11px] text-cb-text-4">
                              {m.version}
                            </span>
                          </div>
                          <div className="font-mono text-[11px] text-cb-indigo">
                            {m.code}
                          </div>
                        </td>
                        <td className="px-3 py-2.5 text-cb-text-2">{m.domain}</td>
                        <td className="px-3 py-2.5">
                          <div className="flex flex-wrap gap-1">
                            <MetricStatusBadge status={m.status} />
                            {renderVectorBadge("metric", m.recordId)}
                            {m.compute_mode === "python" && <TrustBadge variant="indigo">Python</TrustBadge>}
                            {m.noEgress && (
                              <TrustBadge variant="rose">no_egress</TrustBadge>
                            )}
                          </div>
                        </td>
                        <td className="px-3 py-2.5">
                          <div className="flex flex-wrap gap-1">
                            {m.synonyms.slice(0, 3).map((s) => (
                              <span
                                key={s}
                                className="rounded border border-cb-border bg-cb-surface-2 px-1.5 py-[1px] text-[11px] text-cb-text-2"
                              >
                                {s}
                              </span>
                            ))}
                          </div>
                        </td>
                        <td className="px-3 py-2.5">
                          <button
                            type="button"
                            onClick={(e) => {
                              e.stopPropagation();
                              const shortTbl =
                                m.table.split(".")[1] ?? m.table;
                              router.push(`/explorer?table=${shortTbl}`);
                            }}
                            className="font-mono text-[11px] text-cb-indigo underline decoration-dotted hover:text-cb-primary"
                          >
                            {m.table}
                          </button>
                        </td>
                        <td className="whitespace-nowrap px-3 py-2.5 text-right">
                          <Button size="xs" variant="outline" className="mr-1.5"
                            onClick={(e) => { e.stopPropagation(); setEditing(m); setCreateMode("metrics"); }}>
                            编辑
                          </Button>
                          <Button
                            variant="outline"
                            size="xs"
                            onClick={(e) => {
                              e.stopPropagation();
                              router.push(
                                `/?domain=${m.domainKey}&q=${encodeURIComponent(`查询上月华东各城市${m.name}`)}`
                              );
                            }}
                          >
                            <Sparkles className="h-3 w-3" />
                            试问
                          </Button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          </div>
        )}

        {/* ============ TAB 2: DIMENSIONS ============ */}
        {tab === "dimensions" && (
          <div className="flex flex-col gap-3">
            {currentSyncBanner}
            <Conflicts items={warnings}/>
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-[10px] border border-cb-border bg-cb-surface px-3 py-2.5">
              <div className="flex flex-wrap items-center gap-2">
                <div className="relative">
                  <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-cb-text-4" />
                  <input
                    value={dKw}
                    onChange={(e) => setDKw(e.target.value)}
                    placeholder="搜索维度名、编码、字段或同义词..."
                    className="w-[240px] rounded-[7px] border border-cb-border-strong py-1 pl-8 pr-2.5 text-[12.5px] outline-none focus:border-cb-primary"
                  />
                </div>
                <select
                  value={dDom}
                  onChange={(e) => filterDomain(e.target.value, setDDom)}
                  className="rounded-[7px] border border-cb-border-strong bg-cb-surface px-2.5 py-1 text-[12.5px] outline-none"
                >
                  <option value="all">全部主题域</option>
                  <DomainOptions domains={domains} />
                </select>
                <div className="inline-flex rounded-lg border border-cb-border bg-cb-surface-2 p-[2px]">
                  {[
                    ["all", "全部类型"],
                    ["time", "时间维度"],
                    ["enum", "封闭枚举"],
                    ["open_entity", "高基数开放实体"],
                  ].map(([k, l]) => (
                    <button
                      key={k}
                      type="button"
                      onClick={() => setDType(k)}
                      className={cn(
                        "rounded-md px-2.5 py-1 text-[12px] font-medium",
                        dType === k
                          ? "bg-cb-surface font-semibold text-cb-primary shadow-sm"
                          : "text-cb-text-3"
                      )}
                    >
                      {l}
                    </button>
                  ))}
                </div>
                <button
                  type="button"
                  onClick={() => setDTrgmOnly((v) => !v)}
                  className={cn(
                    "inline-flex items-center gap-1 rounded-[7px] border px-2.5 py-1 text-[12px] font-medium",
                    dTrgmOnly
                      ? "border-cb-emerald-border bg-cb-emerald-bg font-semibold text-cb-emerald"
                      : "border-cb-border-strong bg-cb-surface text-cb-text-2"
                  )}
                >
                  仅看 pg_trgm 本地匹配
                </button>
              </div>
              <span className="tabular text-[12px] text-cb-text-3">
                共 {filteredDims.length} 个维度
              </span>
            </div>

            <div className="overflow-hidden rounded-[12px] border border-cb-border bg-cb-surface shadow-cb-xs">
              <div className="overflow-x-auto">
                <table className="w-full border-collapse text-[12.5px]">
                  <thead>
                    <tr className="bg-cb-bg text-left text-cb-text-3">
                      <th className="px-3.5 py-2.5 font-semibold">维度名 / 编码</th>
                      <th className="px-3 py-2.5 font-semibold">类型 / 域</th>
                      <th className="px-3 py-2.5 font-semibold">物理字段映射</th>
                      <th className="px-3 py-2.5 font-semibold">维度配置</th>
                      <th className="px-3 py-2.5 font-semibold">冲突策略</th>
                      <th>操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {filteredDims.map((d) => (
                      <tr
                        key={d.recordId ?? d.code}
                        onClick={() => setDetailDim(d)}
                        className="cursor-pointer border-t border-slate-100 hover:bg-blue-50"
                      >
                        <td className="px-3 py-3">
                          <strong>{d.name}</strong>
                          <p className="font-mono text-xs text-cb-indigo">{d.code}</p>
                        </td>
                        <td className="px-3">
                          <ModeBadge d={d} />
                          <div className="mt-1">
                            {renderVectorBadge("dimension", d.recordId ?? undefined)}
                          </div>
                          <p className="mt-1 text-xs text-cb-text-3">{d.domain}</p>
                        </td>
                        <td className="px-3 font-mono text-xs">
                          {d.table}
                          <p className="text-cb-text-3">{d.column}</p>
                        </td>
                        <td className="px-3">
                          {summary(d)}
                          {mode(d) === "open_entity" && (
                            <p className="text-xs text-emerald-700">本机 pg_trgm · 零出网</p>
                          )}
                        </td>
                        <td className="px-3">
                          {d.ambiguity_policy === "default_priority"
                            ? "默认优先 · " + (d.disambiguation_priority ?? 0)
                            : "强制澄清"}
                        </td>
                        <td className="px-3">
                          <Button
                            size="sm"
                            variant="outline"
                            onClick={(e) => {
                              e.stopPropagation();
                              openEdit(d);
                            }}
                          >
                            编辑
                          </Button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          </div>
        )}

        {/* ============ TAB 3: BUSINESS RULES ============ */}
        {tab === "business_rules" && (
          <div className="flex flex-col gap-3">
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-[10px] border border-cb-border bg-cb-surface px-3 py-2.5">
              <div className="flex flex-wrap items-center gap-2">
                <div className="relative">
                  <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-cb-text-4" />
                  <input
                    value={rKw}
                    onChange={(e) => setRKw(e.target.value)}
                    placeholder="搜索规则名称、黑话或 SQL..."
                    className="w-[240px] rounded-[7px] border border-cb-border-strong py-1 pl-8 pr-2.5 text-[12.5px] outline-none focus:border-cb-primary"
                  />
                </div>
                <select
                  value={rDom}
                  onChange={(e) => filterDomain(e.target.value, setRDom)}
                  className="rounded-[7px] border border-cb-border-strong bg-cb-surface px-2.5 py-1 text-[12.5px] outline-none"
                >
                  <option value="all">全部作用域</option>
                  <option value="全局生效">全局生效</option>
                  <DomainOptions domains={domains} />
                </select>
                <div className="inline-flex rounded-lg border border-cb-border bg-cb-surface-2 p-[2px]">
                  {[
                    ["all", "全部"],
                    ["default_filter", "默认过滤"],
                    ["metric_policy", "口径定义"],
                    ["terminology", "术语解释"],
                  ].map(([k, l]) => (
                    <button
                      key={k}
                      type="button"
                      onClick={() => setRType(k)}
                      className={cn(
                        "rounded-md px-2.5 py-1 text-[12px] font-medium",
                        rType === k
                          ? "bg-cb-surface font-semibold text-cb-primary shadow-sm"
                          : "text-cb-text-3"
                      )}
                    >
                      {l}
                    </button>
                  ))}
                </div>
                <button
                  type="button"
                  onClick={() => setREnabledOnly((v) => !v)}
                  className={cn(
                    "rounded-[7px] border px-2.5 py-1 text-[12px] font-medium",
                    rEnabledOnly
                      ? "border-cb-emerald-border bg-cb-emerald-bg font-semibold text-cb-emerald"
                      : "border-cb-border-strong bg-cb-surface text-cb-text-2"
                  )}
                >
                  ✓ 仅看已启用
                </button>
              </div>
              <div className="flex items-center gap-2.5">
                {!USE_MOCK && (
                  canManageEmbeddings ? (
                    <Button
                      variant="outline"
                      size="xs"
                      disabled={!activeDomain || !workspaceReady}
                      onClick={openEmbeddingsForCurrentDomain}
                      title="定位到当前业务域的向量索引增量同步入口（不会自动执行同步）"
                      className="border-cb-primary-border bg-cb-primary-soft font-medium text-cb-primary hover:bg-blue-100"
                    >
                      <Database className="h-3.5 w-3.5" />
                      去向量索引增量同步
                    </Button>
                  ) : (
                    <span className="text-[11.5px] text-cb-text-3">
                      向量索引同步需管理员权限（governance:manage）
                    </span>
                  )
                )}
                <span className="tabular text-[12px] text-cb-text-3">
                  共 {filteredRules.length} 条规则
                </span>
              </div>
            </div>

            <div className="flex flex-col gap-2.5">
              {filteredRules.map((r) => (
                <div
                  key={r.id}
                  className={cn(
                    "rounded-[11px] border border-cb-border bg-cb-surface p-3.5 transition hover:border-cb-border-strong",
                    !r.enabled && "bg-[#FAFBFD] opacity-65"
                  )}
                >
                  <div className="flex flex-wrap items-start justify-between gap-2">
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className="font-mono text-[11.5px] font-bold text-cb-indigo">
                          {r.id}
                        </span>
                        <span className="text-[14px] font-bold text-cb-text">
                          {r.name}
                        </span>
                        <TrustBadge
                          variant={
                            r.type === "default_filter"
                              ? "indigo"
                              : r.type === "metric_policy"
                              ? "blue"
                              : "amber"
                          }
                        >
                          {ruleTypeLabel(r.type)}
                        </TrustBadge>
                        <TrustBadge
                          variant={
                            r.priority.startsWith("P0") ? "rose" : "slate"
                          }
                        >
                          {r.priority}
                        </TrustBadge>
                        <TrustBadge variant="slate">{r.domain}</TrustBadge>
                        {renderVectorBadge("business_rule", r.recordId ?? undefined, {
                          allowSync: false,
                        })}
                      </div>
                      <p className="mt-1.5 text-[12.5px] leading-relaxed text-cb-text-2">
                        {r.desc}
                      </p>
                      <code className="mt-2 block overflow-x-auto rounded-md bg-slate-900 px-3 py-2 font-mono text-[11.5px] text-indigo-200">
                        {r.sqlExpr}
                      </code>
                    </div>
                    <div className="flex items-center gap-2">
                      <span className="text-[11.5px] text-cb-text-3">
                        {r.enabled ? "生效中" : "已停用"}
                      </span>
                      <Switch
                        tone="indigo"
                        checked={r.enabled}
                        disabled={!workspaceReady || pendingRuleIds.has(r.recordId ?? r.id)}
                        onCheckedChange={async (checked) => {
                          if (USE_MOCK) {
                            setRules((prev) =>
                              prev.map((x) =>
                                x.id === r.id ? { ...x, enabled: checked } : x
                              )
                            );
                            toast(`规则 ${r.id} 已${checked ? "启用" : "停用"}`);
                            return;
                          }
                          if (!workspaceReady || readySeq !== loadSeqRef.current) return;
                          const targetDomain = activeDomainCodeRef.current;
                          const targetId = r.recordId ?? r.id;
                          const targetSeq = loadSeqRef.current;
                          setPendingRuleIds((prev) => new Set(prev).add(targetId));
                          try {
                            await api.updateSemanticRule(targetId, {
                              is_active: checked,
                            });
                            if (
                              activeDomainCodeRef.current !== targetDomain ||
                              loadSeqRef.current !== targetSeq
                            ) {
                              return;
                            }
                            setRules((prev) =>
                              prev.map((x) =>
                                (x.recordId ?? x.id) === targetId
                                  ? { ...x, enabled: checked }
                                  : x
                              )
                            );
                            setStaleEntityKeys((prev) => {
                              const next = new Set(prev);
                              next.add(`business_rule:${targetId}`);
                              return next;
                            });
                            toast(`规则 ${r.id} 已${checked ? "启用" : "停用"}（向量待同步）`);
                          } catch (err) {
                            if (
                              activeDomainCodeRef.current !== targetDomain ||
                              loadSeqRef.current !== targetSeq
                            ) {
                              return;
                            }
                            toast(
                              formatSafeErrorForUser(
                                err,
                                canViewDevTrace,
                                "更新业务规则状态失败"
                              )
                            );
                          } finally {
                            if (targetSeq === loadSeqRef.current) setPendingRuleIds((prev) => {
                              const next = new Set(prev);
                              next.delete(targetId);
                              return next;
                            });
                          }
                        }}
                      />
                    </div>
                  </div>
                </div>
              ))}
            </div>
          </div>
        )}

        {/* ============ TAB 4: GOLDEN SQLS ============ */}
        {tab === "golden_sqls" && (
          <div className="flex flex-col gap-3">
            {currentSyncBanner}
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-[10px] border border-cb-border bg-cb-surface px-3 py-2.5">
              <div className="flex flex-wrap items-center gap-2">
                <div className="relative">
                  <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-cb-text-4" />
                  <input
                    value={gKw}
                    onChange={(e) => setGKw(e.target.value)}
                    placeholder="搜索权威问法或标准 SQL..."
                    className="w-[240px] rounded-[7px] border border-cb-border-strong py-1 pl-8 pr-2.5 text-[12.5px] outline-none focus:border-cb-primary"
                  />
                </div>
                <select
                  value={gDom}
                  onChange={(e) => filterDomain(e.target.value, setGDom)}
                  className="rounded-[7px] border border-cb-border-strong bg-cb-surface px-2.5 py-1 text-[12.5px] outline-none"
                >
                  <option value="all">全部主题域</option>
                  <DomainOptions domains={domains} />
                </select>
                <div className="inline-flex rounded-lg border border-cb-border bg-cb-surface-2 p-[2px]">
                  {[
                    ["all", "全部来源"],
                    ["人工录入", "人工录入"],
                    ["反馈池晋升", "反馈池晋升"],
                  ].map(([k, l]) => (
                    <button
                      key={k}
                      type="button"
                      onClick={() => setGSource(k)}
                      className={cn(
                        "rounded-md px-2.5 py-1 text-[12px] font-medium",
                        gSource === k
                          ? "bg-cb-surface font-semibold text-cb-primary shadow-sm"
                          : "text-cb-text-3"
                      )}
                    >
                      {l}
                    </button>
                  ))}
                </div>
                <div className="inline-flex rounded-lg border border-cb-border bg-cb-surface-2 p-[2px]">
                  {[
                    ["all", "全部状态"],
                    ["已验证", "已验证"],
                    ["待复核", "待复核"],
                  ].map(([k, l]) => (
                    <button
                      key={k}
                      type="button"
                      onClick={() => setGStatus(k)}
                      className={cn(
                        "rounded-md px-2.5 py-1 text-[12px] font-medium",
                        gStatus === k
                          ? "bg-cb-surface font-semibold text-cb-primary shadow-sm"
                          : "text-cb-text-3"
                      )}
                    >
                      {l}
                    </button>
                  ))}
                </div>
              </div>
              <span className="tabular text-[12px] text-cb-text-3">
                共 {filteredGolden.length} 条标准问答
              </span>
            </div>

            <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
              {filteredGolden.map((g) => (
                <div
                  key={g.id}
                  className="flex flex-col gap-2.5 rounded-[12px] border border-cb-border bg-cb-surface p-4 shadow-cb-xs"
                >
                  <div className="flex flex-wrap items-start justify-between gap-2">
                    <div>
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className="font-mono text-[11.5px] font-bold text-cb-indigo">
                          {g.id}
                        </span>
                        <TrustBadge
                          variant={g.status === "已验证" ? "emerald" : "amber"}
                        >
                          {g.status === "已验证" ? "✓ 已验证" : "⏳ 待复核"}
                        </TrustBadge>
                        {renderVectorBadge("golden_sql", g.id)}
                        <TrustBadge
                          variant={
                            g.source === "反馈池晋升" ? "purple" : "slate"
                          }
                        >
                          {g.source}
                        </TrustBadge>
                        <TrustBadge variant="blue">{g.domain}</TrustBadge>
                      </div>
                      <h3 className="mt-1.5 text-[14px] font-bold text-cb-text">
                        {g.question}
                      </h3>
                    </div>
                    <Button
                      size="xs"
                      onClick={() =>
                        router.push(
                          `/?domain=${g.domainKey}&q=${encodeURIComponent(g.question)}`
                        )
                      }
                    >
                      <Sparkles className="h-3 w-3" />
                      在问数台试问
                    </Button>
                  </div>

                  <SqlCodeBlock sql={g.sql} className="text-[11px]" />

                  <div className="flex flex-wrap items-center justify-between gap-2 text-[11.5px] text-cb-text-3">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span>关联指标：</span>
                      {g.metricCodes.map((mc) => (
                        <button
                          key={mc}
                          type="button"
                          onClick={() => openMetricDrawer(mc)}
                          className="rounded-full border border-cb-primary-border bg-cb-primary-soft px-2 py-[1px] font-mono text-[11px] font-semibold text-cb-primary hover:bg-blue-100"
                        >
                          {mc}
                        </button>
                      ))}
                    </div>
                    <span className="tabular">
                      命中 {g.hits} 次 · {g.author}
                    </span>
                  </div>
                </div>
              ))}
            </div>
          </div>
        )}

        {/* ============ TAB 5: EMBEDDINGS ============ */}
        {tab === "embeddings" && (
          <EmbeddingsIndexPanel
            domains={domains}
            activeDomainCode={activeDomainCode}
            canViewDevTrace={canViewDevTrace}
            canManage={canManageEmbeddings}
            focusIncrementalSignal={focusIncrementalSignal}
            toast={toast}
            onChanged={() => {
              if (canManageEmbeddings && activeDomain?.id) {
                return loadEmbeddingMap(activeDomain.id).then(() => undefined);
              }
              return undefined;
            }}
          />
        )}
      </div>

      <YamlModal
        key={activeDomainCode}
        open={yamlOpen}
        onOpenChange={setYamlOpen}
        domainCode={activeDomainCode}
        domains={domains}
        onImported={refreshCurrentDomain}
      />
      {detailDim && (
        <DimensionDetail
          d={detailDim}
          close={() => setDetailDim(null)}
          edit={() => openEdit(detailDim)}
          conflicts={warnings.filter((c) =>
            c.dimensions.some((d) => (d.id ? d.id === detailDim.recordId : d.code === detailDim.code))
          )}
        />
      )}
      {createMode === "dimensions" ? (
        <DimensionDialog
          initial={editingDim}
          domain={domains.find((d) => d.code === activeDomainCode)}
          close={() => {
            setEditingDim(null);
            setCreateMode(null);
          }}
          reload={refreshCurrentDomain}
        />
      ) : createMode === "metrics" ? (
        <MetricDialog
          metric={editing}
          domain={domains.find((d) => d.code === activeDomainCode)}
          onClose={() => {
            setEditing(null);
            setCreateMode(null);
          }}
          onSaved={() => {
            if (editing?.recordId) {
              setStaleEntityKeys((prev) => {
                const next = new Set(prev);
                next.add(`metric:${editing.recordId}`);
                return next;
              });
            }
            refreshCurrentDomain();
          }}
        />
      ) : (
        <SemanticCreateModal
          domains={domains}
          domainCode={activeDomainCode}
          mode={createMode === "embeddings" ? null : createMode}
          onClose={() => setCreateMode(null)}
        />
      )}
    </div>
  );
}
