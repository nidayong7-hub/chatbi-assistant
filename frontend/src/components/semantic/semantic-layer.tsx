"use client";

import * as React from "react";
import { useRouter, useSearchParams } from "next/navigation";
import {
  ArrowRight,
  ArrowUpDown,
  BookOpen,
  Compass,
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
import { MetricDialog } from "@/components/semantic/metric-dialog";
import { YamlModal } from "@/components/semantic/yaml-modal";
import {
  DimensionDetailSheet,
  SemanticCreateModal,
} from "@/components/semantic/create-modals";
import { api, getSessionEpoch, isAbortError, USE_MOCK } from "@/lib/api";
import { formatSafeErrorForUser } from "@/lib/authz";
import { cn } from "@/lib/utils";
import type { SemanticMetric, SemanticDimension, SemanticDomainItem } from "@/types/contracts";

type SemanticTab = "metrics" | "dimensions" | "business_rules" | "golden_sqls";

export function SemanticLayer() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const {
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

  const [tab, setTab] = React.useState<SemanticTab>("metrics");
  const [yamlOpen, setYamlOpen] = React.useState(false);
  const [editing, setEditing] = React.useState<SemanticMetric | null>(null);
  const [createMode, setCreateMode] = React.useState<SemanticTab | null>(null);
  const [detailDim, setDetailDim] = React.useState<SemanticDimension | null>(
    null
  );
  const [domains, setDomains] = React.useState<SemanticDomainItem[]>([]);
  const [activeDomainCode, setActiveDomainCode] = React.useState<string>("sales");
  const activeDomainCodeRef = React.useRef<string>("sales");
  activeDomainCodeRef.current = activeDomainCode;
  const [loadingWorkspace, setLoadingWorkspace] = React.useState<boolean>(false);
  const [workspaceError, setWorkspaceError] = React.useState<string | null>(null);
  const [pendingDimCodes, setPendingDimCodes] = React.useState<Set<string>>(
    () => new Set()
  );
  const [pendingRuleIds, setPendingRuleIds] = React.useState<Set<string>>(
    () => new Set()
  );
  const loadSeqRef = React.useRef(0);
  const workspaceAbortRef = React.useRef<AbortController | null>(null);

  const loadSemanticWorkspace = React.useCallback(
    async (domainCode?: string) => {
      if (USE_MOCK) return;
      workspaceAbortRef.current?.abort();
      const controller = new AbortController();
      workspaceAbortRef.current = controller;
      const seq = ++loadSeqRef.current;
      const reqEpoch = getSessionEpoch();
      setLoadingWorkspace(true);
      setWorkspaceError(null);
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
        if (!targetCode) {
          setMetrics([]);
          setDimensions([]);
          setRules([]);
          setGoldenSqls([]);
          return;
        }
        setActiveDomainCode(targetCode);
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
        setRules(ws.rules);
        setGoldenSqls(ws.goldenSqls);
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

  React.useEffect(() => {
    if (USE_MOCK) return;
    void loadSemanticWorkspace();
    return () => {
      loadSeqRef.current += 1;
      workspaceAbortRef.current?.abort();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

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
    const t = searchParams.get("tab") as SemanticTab | null;
    const q = searchParams.get("q");
    if (
      t === "metrics" ||
      t === "dimensions" ||
      t === "business_rules" ||
      t === "golden_sqls"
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
      if (dType !== "all" && d.type !== dType) return false;
      if (dTrgmOnly && !d.pgTrgmLocal) return false;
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
  };

  const tabItems: {
    key: SemanticTab;
    label: string;
    count: number;
    icon: React.ComponentType<{ className?: string }>;
  }[] = [
    { key: "metrics", label: "指标管理", count: metrics.length, icon: BookOpen },
    { key: "dimensions", label: "维度管理", count: dimensions.length, icon: Compass },
    { key: "business_rules", label: "业务规则", count: rules.length, icon: Scale },
    { key: "golden_sqls", label: "标准问答", count: goldenSqls.length, icon: Star },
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
                  setActiveDomainCode(code);
                  void loadSemanticWorkspace(code);
                }}
                className="rounded-[7px] border border-cb-border-strong bg-cb-surface px-2.5 py-1 text-[12.5px] outline-none"
              >
                {domains.map((d) => (
                  <option key={d.id} value={d.code}>
                    {d.name} ({d.code})
                  </option>
                ))}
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
              onClick={() => setYamlOpen(true)}
            >
              <ArrowUpDown className="h-3.5 w-3.5" />
              YAML 导入 / 导出
            </Button>
            <Button size="sm" onClick={() => setCreateMode(tab)}>
              <Plus className="h-3.5 w-3.5" />
              {primaryBtnLabel[tab]}
            </Button>
          </div>
        </div>

        {/* 4-Tab Bar */}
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
            <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-3 lg:grid-cols-5">
              {[
                {
                  label: "总指标资产",
                  val: metrics.length,
                  sub: "覆盖 3 大主题域",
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
                  onChange={(e) => setMDom(e.target.value)}
                  className="rounded-[7px] border border-cb-border-strong bg-cb-surface px-2.5 py-1 text-[12.5px] outline-none"
                >
                  <option value="all">全部主题域</option>
                  <option value="销售分析域">销售分析域</option>
                  <option value="客户增长域">客户增长域</option>
                  <option value="财务域">财务域</option>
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
                  onChange={(e) => setDDom(e.target.value)}
                  className="rounded-[7px] border border-cb-border-strong bg-cb-surface px-2.5 py-1 text-[12.5px] outline-none"
                >
                  <option value="all">全部主题域</option>
                  <option value="销售分析域">销售分析域</option>
                  <option value="客户增长域">客户增长域</option>
                  <option value="财务域">财务域</option>
                </select>
                <div className="inline-flex rounded-lg border border-cb-border bg-cb-surface-2 p-[2px]">
                  {[
                    ["all", "全部类型"],
                    ["time", "时间"],
                    ["hierarchy", "层级下钻"],
                    ["enum", "枚举字典"],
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
                      <th className="px-3 py-2.5 font-semibold">时间粒度 / 下钻层级</th>
                      <th className="px-3 py-2.5 font-semibold">
                        pg_trgm 本地模糊匹配
                      </th>
                    </tr>
                  </thead>
                  <tbody>
                    {filteredDims.map((d) => (
                      <tr
                        key={d.code}
                        onClick={() => setDetailDim(d)}
                        className="cursor-pointer border-t border-slate-100 transition hover:bg-[#F5F9FF]"
                      >
                        <td className="px-3.5 py-2.5">
                          <div className="font-semibold text-cb-text">
                            {d.name}
                          </div>
                          <div className="font-mono text-[11px] text-cb-indigo">
                            {d.code}
                          </div>
                        </td>
                        <td className="px-3 py-2.5">
                          <div className="flex flex-wrap gap-1">
                            <TrustBadge
                              variant={
                                d.type === "time"
                                  ? "blue"
                                  : d.type === "hierarchy"
                                  ? "indigo"
                                  : "slate"
                              }
                            >
                              {d.type === "time"
                                ? "时间"
                                : d.type === "hierarchy"
                                ? "层级"
                                : "枚举"}
                            </TrustBadge>
                            {d.noEgressEntity && (
                              <TrustBadge variant="rose">实体零出网</TrustBadge>
                            )}
                          </div>
                          <div className="mt-0.5 text-[11px] text-cb-text-3">
                            {d.domain}
                          </div>
                        </td>
                        <td className="px-3 py-2.5 font-mono text-[11.5px] text-cb-text-2">
                          <div>{d.table}</div>
                          <div className="text-cb-indigo">{d.column}</div>
                        </td>
                        <td className="px-3 py-2.5">
                          {d.hierarchy.length > 0 ? (
                            <div className="flex flex-wrap items-center gap-1">
                              {d.hierarchy.map((node, i) => (
                                <React.Fragment key={node}>
                                  <span className="rounded border border-cb-indigo-border bg-cb-indigo-bg px-1.5 py-[1px] text-[11px] font-medium text-cb-indigo">
                                    {node.split(" ")[0]}
                                  </span>
                                  {i < d.hierarchy.length - 1 && (
                                    <ArrowRight className="h-3 w-3 text-cb-text-4" />
                                  )}
                                </React.Fragment>
                              ))}
                            </div>
                          ) : (
                            <div className="flex flex-wrap gap-1">
                              {d.synonyms.slice(0, 3).map((s) => (
                                <span
                                  key={s}
                                  className="rounded border border-cb-border bg-cb-surface-2 px-1.5 py-[1px] text-[11px] text-cb-text-2"
                                >
                                  {s}
                                </span>
                              ))}
                            </div>
                          )}
                        </td>
                        <td
                          className="px-3 py-2.5"
                          onClick={(e) => e.stopPropagation()}
                        >
                          <div className="flex items-center gap-2">
                            <Switch
                              checked={d.pgTrgmLocal}
                              disabled={pendingDimCodes.has(d.recordId ?? d.code)}
                              onCheckedChange={async (checked) => {
                                if (USE_MOCK) {
                                  setDimensions((prev) =>
                                    prev.map((x) =>
                                      x.code === d.code
                                        ? { ...x, pgTrgmLocal: checked }
                                        : x
                                    )
                                  );
                                  toast(
                                    `${d.name}：已${checked ? "开启" : "关闭"} pg_trgm 本地匹配`
                                  );
                                  return;
                                }
                                if (!d.recordId) {
                                  toast("缺少维度记录 ID，无法持久化更新");
                                  return;
                                }
                                const targetDomain = activeDomainCodeRef.current;
                                const targetRecordId = d.recordId;
                                const targetSeq = loadSeqRef.current;
                                setPendingDimCodes((prev) =>
                                  new Set(prev).add(targetRecordId)
                                );
                                try {
                                  const nextMeta = {
                                    ...(d.metadata ?? {}),
                                    pg_trgm_local: checked,
                                  };
                                  await api.updateSemanticDimension(targetRecordId, {
                                    metadata_json: nextMeta,
                                  });
                                  if (
                                    activeDomainCodeRef.current !== targetDomain ||
                                    loadSeqRef.current !== targetSeq
                                  ) {
                                    return;
                                  }
                                  setDimensions((prev) =>
                                    prev.map((x) =>
                                      x.recordId === targetRecordId
                                        ? {
                                            ...x,
                                            pgTrgmLocal: checked,
                                            metadata: nextMeta,
                                          }
                                        : x
                                    )
                                  );
                                  toast(
                                    `${d.name}：已${checked ? "开启" : "关闭"} pg_trgm 本地匹配`
                                  );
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
                                      "更新维度匹配配置失败"
                                    )
                                  );
                                } finally {
                                  setPendingDimCodes((prev) => {
                                    const next = new Set(prev);
                                    next.delete(targetRecordId);
                                    return next;
                                  });
                                }
                              }}
                            />
                            <span className="tabular text-[11.5px] text-cb-text-3">
                              {d.pgTrgmLocal
                                ? `阈值 ${d.trgmThreshold.toFixed(2)}`
                                : "已关闭"}
                            </span>
                          </div>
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
                  onChange={(e) => setRDom(e.target.value)}
                  className="rounded-[7px] border border-cb-border-strong bg-cb-surface px-2.5 py-1 text-[12.5px] outline-none"
                >
                  <option value="all">全部作用域</option>
                  <option value="全局生效">全局生效</option>
                  <option value="销售分析域">销售分析域</option>
                  <option value="客户增长域">客户增长域</option>
                  <option value="财务域">财务域</option>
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
              <span className="tabular text-[12px] text-cb-text-3">
                共 {filteredRules.length} 条规则
              </span>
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
                        disabled={pendingRuleIds.has(r.recordId ?? r.id)}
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
                            toast(`规则 ${r.id} 已${checked ? "启用" : "停用"}`);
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
                            setPendingRuleIds((prev) => {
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
                  onChange={(e) => setGDom(e.target.value)}
                  className="rounded-[7px] border border-cb-border-strong bg-cb-surface px-2.5 py-1 text-[12.5px] outline-none"
                >
                  <option value="all">全部主题域</option>
                  <option value="销售分析域">销售分析域</option>
                  <option value="客户增长域">客户增长域</option>
                  <option value="财务域">财务域</option>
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
      </div>

      <YamlModal
        open={yamlOpen}
        onOpenChange={setYamlOpen}
        domainCode={activeDomainCode}
        domains={domains}
        onImported={() => {
          if (!USE_MOCK) void loadSemanticWorkspace(activeDomainCode);
        }}
      />
      <DimensionDetailSheet
        dimension={detailDim}
        onClose={() => setDetailDim(null)}
      />
      {createMode === "metrics" ? (
        <MetricDialog
          metric={editing}
          domain={domains.find((d) => d.code === activeDomainCode)}
          onClose={() => { setEditing(null); setCreateMode(null); }}
          onSaved={() => void loadSemanticWorkspace(activeDomainCode)}
        />
      ) : (
        <SemanticCreateModal mode={createMode} onClose={() => setCreateMode(null)} />
      )}
    </div>
  );
}
