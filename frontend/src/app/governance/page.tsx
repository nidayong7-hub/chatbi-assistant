"use client";

import * as React from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import {
  ArrowRight,
  Eye,
  KeyRound,
  Layers,
  Loader2,
  Lock,
  Search,
  Shield,
  ShieldOff,
  Zap,
} from "lucide-react";
import { useApp } from "@/components/providers/app-provider";
import { Button } from "@/components/ui/button";
import { TrustBadge } from "@/components/shared/trust-badge";
import { DomainPermsTab } from "@/components/governance/domain-perms-tab";
import {
  CLSPoliciesTab,
  RLSPoliciesTab,
} from "@/components/governance/policies-tab";
import { AccessPreviewDrawer } from "@/components/governance/access-preview-drawer";
import { api, getSessionEpoch, isAbortError, USE_MOCK } from "@/lib/api";
import { formatSafeErrorForUser, isAdminUser } from "@/lib/authz";
import { cn } from "@/lib/utils";
import type {
  AgentTrace,
  CLSPolicyItem,
  DomainPermissionItem,
  GovernanceDatasetOption,
  GovernanceDomainOption,
  GovernanceRoleItem,
  GovernanceUserItem,
  RLSPolicyItem,
  TraceStatus,
} from "@/types/contracts";

type GovTab = "domains" | "rls" | "cls" | "traces";

const VALID_TABS: readonly GovTab[] = ["domains", "rls", "cls", "traces"];

function traceStatusBadge(status: TraceStatus, label: string) {
  if (status === "recompute")
    return <TrustBadge variant="emerald">⚡ {label}</TrustBadge>;
  if (status === "success")
    return <TrustBadge variant="emerald">✓ {label}</TrustBadge>;
  if (status === "repaired")
    return <TrustBadge variant="amber">⚡ {label}</TrustBadge>;
  return <TrustBadge variant="rose">🛡 {label}</TrustBadge>;
}

function GovernancePageInner() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const tabParam = searchParams.get("tab");

  const { user, canViewDevTrace, traces, upsertTrace, openTraceDrawer } =
    useApp();
  const isAdmin = isAdminUser(user);

  const [activeTab, setActiveTab] = React.useState<GovTab>(() => {
    if (tabParam && VALID_TABS.includes(tabParam as GovTab)) {
      return tabParam as GovTab;
    }
    return "domains";
  });
  const [reloadTick, setReloadTick] = React.useState(0);

  // Legacy compatibility: redirect /governance?tab=users to standalone /users page
  React.useEffect(() => {
    if (tabParam === "users") {
      router.replace("/users");
      return;
    }
    if (tabParam && VALID_TABS.includes(tabParam as GovTab)) {
      setActiveTab(tabParam as GovTab);
    }
  }, [tabParam, router]);

  // Governance data state
  const [govUsers, setGovUsers] = React.useState<GovernanceUserItem[]>([]);
  const [roles, setRoles] = React.useState<GovernanceRoleItem[]>([]);
  const [domains, setDomains] = React.useState<GovernanceDomainOption[]>([]);
  const [datasets, setDatasets] = React.useState<GovernanceDatasetOption[]>([]);
  const [domainPerms, setDomainPerms] = React.useState<DomainPermissionItem[]>(
    []
  );
  const [rlsPolicies, setRlsPolicies] = React.useState<RLSPolicyItem[]>([]);
  const [clsPolicies, setClsPolicies] = React.useState<CLSPolicyItem[]>([]);
  const [govLoading, setGovLoading] = React.useState(true);
  const [govError, setGovError] = React.useState<string | null>(null);

  // Preview drawer
  const [previewOpen, setPreviewOpen] = React.useState(false);
  const [previewUserId, setPreviewUserId] = React.useState<string | undefined>(
    undefined
  );

  // Audit traces state
  const [statusFilter, setStatusFilter] = React.useState<"all" | TraceStatus>(
    "all"
  );
  const [traceKeyword, setTraceKeyword] = React.useState("");
  const [liveTraces, setLiveTraces] = React.useState<AgentTrace[]>([]);
  const [traceLoading, setTraceLoading] = React.useState(!USE_MOCK);
  const [traceError, setTraceError] = React.useState<string | null>(null);

  // Load RBAC/ABAC governance resources (admin only)
  React.useEffect(() => {
    if (!isAdmin || tabParam === "users") {
      setGovLoading(false);
      return;
    }
    let cancelled = false;
    const reqEpoch = getSessionEpoch();
    const controller = new AbortController();
    setGovLoading(true);
    setGovError(null);
    Promise.all([
      api.getGovernanceUsers({
        page_size: 100,
        signal: controller.signal,
      }),
      api.getGovernanceRoles(controller.signal),
      api.getGovernanceOptions(controller.signal),
      api.getDomainPermissions(controller.signal),
      api.getRLSPolicies(controller.signal),
      api.getCLSPolicies(controller.signal),
    ])
      .then(([uResp, rList, opts, dpList, rlsList, clsList]) => {
        if (cancelled || reqEpoch !== getSessionEpoch()) return;
        setGovUsers(uResp.items);
        setRoles(rList);
        setDomains(opts.domains);
        setDatasets(opts.datasets);
        setDomainPerms(dpList);
        setRlsPolicies(rlsList);
        setClsPolicies(clsList);
      })
      .catch((err) => {
        if (cancelled || reqEpoch !== getSessionEpoch() || isAbortError(err)) {
          return;
        }
        setGovError(
          formatSafeErrorForUser(
            err,
            canViewDevTrace,
            "加载权限治理数据失败，请稍后重试。"
          )
        );
      })
      .finally(() => {
        if (!cancelled && reqEpoch === getSessionEpoch()) setGovLoading(false);
      });
    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [canViewDevTrace, isAdmin, reloadTick, tabParam, user?.id]);

  // Load Audit traces (when on traces tab)
  React.useEffect(() => {
    if (USE_MOCK || !isAdmin || activeTab !== "traces" || tabParam === "users") {
      return;
    }
    let cancelled = false;
    const reqEpoch = getSessionEpoch();
    const controller = new AbortController();
    setTraceLoading(true);
    setTraceError(null);
    api
      .getTraces({
        includeDevFields: canViewDevTrace,
        signal: controller.signal,
      })
      .then((list) => {
        if (cancelled || reqEpoch !== getSessionEpoch()) return;
        setLiveTraces(list);
        list.forEach((tr) => upsertTrace(tr));
      })
      .catch((err) => {
        if (cancelled || reqEpoch !== getSessionEpoch() || isAbortError(err)) {
          return;
        }
        setLiveTraces([]);
        setTraceError(
          formatSafeErrorForUser(
            err,
            canViewDevTrace,
            "加载审计链路列表失败，请稍后重试。"
          )
        );
      })
      .finally(() => {
        if (!cancelled && reqEpoch === getSessionEpoch()) setTraceLoading(false);
      });
    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [activeTab, canViewDevTrace, isAdmin, tabParam, upsertTrace, user?.id]);

  const traceList = React.useMemo(() => {
    const source = USE_MOCK ? Object.values(traces) : liveTraces;
    const kw = traceKeyword.trim().toLowerCase();
    return source.filter((t) => {
      if (statusFilter !== "all" && t.status !== statusFilter) return false;
      if (!kw) return true;
      return (
        t.id.toLowerCase().includes(kw) ||
        t.user.toLowerCase().includes(kw) ||
        t.query.toLowerCase().includes(kw)
      );
    });
  }, [liveTraces, statusFilter, traceKeyword, traces]);

  // Brief transition state while redirecting legacy ?tab=users
  if (tabParam === "users") {
    return (
      <div className="flex flex-1 items-center justify-center gap-2 text-[13px] text-cb-text-3">
        <Loader2 className="h-4 w-4 animate-spin text-cb-primary" />
        正在前往用户管理...
      </div>
    );
  }

  // Friendly 403 screen for non-admin direct navigation
  if (!isAdmin) {
    return (
      <div className="flex flex-1 items-center justify-center p-6">
        <div className="max-w-[460px] rounded-2xl border border-cb-border bg-cb-surface p-8 text-center shadow-cb-sm">
          <div className="mx-auto mb-3 grid h-12 w-12 place-items-center rounded-full bg-amber-50 text-amber-600">
            <ShieldOff className="h-6 w-6" />
          </div>
          <h1 className="text-[17px] font-bold text-cb-text">
            无权限访问权限与审计
          </h1>
          <p className="mt-2 text-[13px] leading-relaxed text-cb-text-3">
            当前账号（{user?.display_name ?? "未登录"}，角色：
            {(user?.roles ?? []).join(", ") || "无"}）不是系统管理员（admin）。
            主题域授权、RLS/CLS 策略与审计链路追踪仅限管理员操作。
          </p>
          <div className="mt-5 flex justify-center gap-2">
            <Button asChild size="sm">
              <Link href="/">返回智能问数</Link>
            </Button>
            <Button asChild variant="outline" size="sm">
              <Link href="/login">切换管理员账号</Link>
            </Button>
          </div>
        </div>
      </div>
    );
  }

  const tabs: {
    id: GovTab;
    label: string;
    icon: React.ComponentType<{ className?: string }>;
    count?: number;
  }[] = [
    {
      id: "domains",
      label: "主题域授权",
      icon: Layers,
      count: domainPerms.length,
    },
    { id: "rls", label: "行级权限 (RLS)", icon: Shield, count: rlsPolicies.length },
    { id: "cls", label: "列级权限 (CLS)", icon: Lock, count: clsPolicies.length },
    { id: "traces", label: "审计链路追踪", icon: Zap },
  ];

  const triggerReload = () => setReloadTick((t) => t + 1);
  const openPreviewFor = (uid?: string) => {
    setPreviewUserId(uid);
    setPreviewOpen(true);
  };

  return (
    <div className="flex-1 overflow-y-auto px-5 py-5 sm:px-6">
      <div className="mx-auto max-w-[1280px] space-y-4">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <h1 className="flex items-center gap-2 text-[19px] font-bold tracking-tight text-cb-text">
              <KeyRound className="h-5 w-5 text-cb-indigo" />
              权限与审计（授权 / RLS / CLS / 链路追踪）
            </h1>
            <p className="mt-1 text-[13px] text-cb-text-3">
              统一配置主题域授权、sqlglot AST 行级/列级安全策略、权限仿真预览与查询审计链路追踪。
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <Button asChild variant="outline" size="sm">
              <Link href="/users">
                前往用户管理
                <ArrowRight className="h-3.5 w-3.5" />
              </Link>
            </Button>
            <Button
              variant="trace"
              size="sm"
              onClick={() => openPreviewFor(govUsers[0]?.id)}
            >
              <Eye className="h-3.5 w-3.5" />
              权限仿真预览
            </Button>
          </div>
        </div>

        {/* Navigation Tabs */}
        <div className="inline-flex flex-wrap gap-1 rounded-xl border border-cb-border bg-cb-surface p-1 shadow-cb-xs">
          {tabs.map((tab) => {
            const Icon = tab.icon;
            const active = activeTab === tab.id;
            return (
              <button
                key={tab.id}
                type="button"
                onClick={() => setActiveTab(tab.id)}
                className={cn(
                  "flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-[12.5px] font-medium transition",
                  active
                    ? "bg-cb-primary-soft font-semibold text-cb-primary"
                    : "text-cb-text-2 hover:bg-cb-surface-2 hover:text-cb-text"
                )}
              >
                <Icon className="h-3.5 w-3.5" />
                {tab.label}
                {tab.count !== undefined && (
                  <span
                    className={cn(
                      "rounded-full px-1.5 text-[10.5px] tabular",
                      active
                        ? "bg-blue-100 text-cb-primary"
                        : "bg-cb-surface-2 text-cb-text-3"
                    )}
                  >
                    {tab.count}
                  </span>
                )}
              </button>
            );
          })}
        </div>

        {govError && activeTab !== "traces" && (
          <div className="rounded-lg border border-cb-rose-border bg-cb-rose-bg p-4 text-[12.5px] text-rose-900">
            无法加载治理数据：{govError}
          </div>
        )}

        {govLoading && activeTab !== "traces" ? (
          <div className="flex items-center justify-center gap-2 rounded-xl border border-cb-border bg-cb-surface py-16 text-[13px] text-cb-text-3">
            <Loader2 className="h-4 w-4 animate-spin text-cb-primary" />
            正在加载权限策略配置...
          </div>
        ) : (
          <>
            {activeTab === "domains" && (
              <DomainPermsTab
                domains={domains}
                roles={roles}
                permissions={domainPerms}
                onReload={triggerReload}
              />
            )}

            {activeTab === "rls" && (
              <RLSPoliciesTab
                policies={rlsPolicies}
                datasets={datasets}
                roles={roles}
                users={govUsers}
                onReload={triggerReload}
              />
            )}

            {activeTab === "cls" && (
              <CLSPoliciesTab
                policies={clsPolicies}
                datasets={datasets}
                roles={roles}
                users={govUsers}
                onReload={triggerReload}
              />
            )}

            {activeTab === "traces" && (
              <div className="rounded-[14px] border border-cb-border bg-cb-surface p-4 shadow-cb-xs">
                <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
                  <div className="inline-flex flex-wrap gap-0.5 rounded-lg border border-cb-border bg-cb-surface-2 p-[3px]">
                    {[
                      ["all", "全部链路"],
                      ["success", "✓ 成功"],
                      ["recompute", "⚡ 0-LLM 重算"],
                      ["repaired", "⚡ 含自修复"],
                      ["blocked", "🛡 被拦截"],
                      ["disliked", "👎 已点踩"],
                    ].map(([key, label]) => (
                      <button
                        key={key}
                        type="button"
                        onClick={() => setStatusFilter(key as "all" | TraceStatus)}
                        className={cn(
                          "rounded-md px-2.5 py-1 text-[12px] font-medium",
                          statusFilter === key
                            ? "bg-cb-surface font-semibold text-cb-primary shadow-sm"
                            : "text-cb-text-3 hover:text-cb-text"
                        )}
                      >
                        {label}
                      </button>
                    ))}
                  </div>
                  <div className="relative">
                    <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-cb-text-4" />
                    <input
                      value={traceKeyword}
                      onChange={(e) => setTraceKeyword(e.target.value)}
                      placeholder="按 trace_id / 用户 / 关键词筛选..."
                      className="w-[260px] rounded-[7px] border border-cb-border-strong py-1.5 pl-8 pr-2.5 font-mono text-[12px] outline-none focus:border-cb-primary"
                    />
                  </div>
                </div>

                {traceLoading ? (
                  <div className="flex items-center justify-center gap-2 py-12 text-[13px] text-cb-text-3">
                    <Loader2 className="h-4 w-4 animate-spin text-cb-primary" />
                    正在查询 /api/v1/audit/traces...
                  </div>
                ) : traceError ? (
                  <div className="rounded-lg border border-cb-rose-border bg-cb-rose-bg p-4 text-[12.5px] text-rose-900">
                    无法加载审计链路：{traceError}
                  </div>
                ) : (
                  <div className="overflow-x-auto rounded-lg border border-cb-border">
                    <table className="w-full border-collapse text-[12.5px]">
                      <thead>
                        <tr className="bg-cb-bg text-left text-cb-text-3">
                          <th className="px-3 py-2 font-semibold">时间 / Trace ID</th>
                          <th className="px-3 py-2 font-semibold">用户</th>
                          <th className="px-3 py-2 font-semibold">提问内容</th>
                          <th className="px-3 py-2 font-semibold">轨道 / 权限</th>
                          <th className="px-3 py-2 text-center font-semibold">LLM</th>
                          <th className="px-3 py-2 text-right font-semibold">耗时</th>
                          <th className="px-3 py-2 font-semibold">状态</th>
                          <th className="px-3 py-2 text-right font-semibold">操作</th>
                        </tr>
                      </thead>
                      <tbody>
                        {traceList.length === 0 ? (
                          <tr>
                            <td
                              colSpan={8}
                              className="px-3 py-8 text-center text-[12.5px] text-cb-text-3"
                            >
                              暂无匹配的链路记录
                            </td>
                          </tr>
                        ) : (
                          traceList.map((t) => {
                            const llmCalls = t.isRecompute ? 0 : t.llmCount ?? 0;
                            return (
                              <tr
                                key={t.id}
                                className="border-t border-slate-100 hover:bg-[#F8FAFF]"
                              >
                                <td className="px-3 py-2.5">
                                  <div className="tabular font-mono text-[11.5px] font-semibold text-cb-indigo">
                                    {t.id}
                                  </div>
                                  <div className="tabular text-[11px] text-cb-text-4">
                                    {t.time}
                                  </div>
                                </td>
                                <td className="whitespace-nowrap px-3 py-2.5 text-cb-text-2">
                                  {t.user}
                                </td>
                                <td className="max-w-[280px] truncate px-3 py-2.5 font-medium text-cb-text">
                                  {t.query}
                                </td>
                                <td className="px-3 py-2.5">
                                  <div className="text-[12px] text-cb-text-2">
                                    {t.track}
                                  </div>
                                  <div className="font-mono text-[11px] text-cb-indigo">
                                    {t.rlsSummary}
                                  </div>
                                </td>
                                <td className="px-3 py-2.5 text-center">
                                  {llmCalls === 0 ? (
                                    <span className="tabular inline-flex items-center gap-1 rounded-full border border-emerald-200 bg-emerald-50 px-2 py-[2px] text-[11px] font-semibold text-emerald-700">
                                      ⚡ 0 次
                                    </span>
                                  ) : (
                                    <span className="tabular inline-flex items-center gap-1 rounded-full border border-purple-200 bg-purple-50 px-2 py-[2px] text-[11px] font-semibold text-purple-700">
                                      ✦ {llmCalls} 次
                                    </span>
                                  )}
                                </td>
                                <td className="tabular px-3 py-2.5 text-right font-semibold text-cb-text-2">
                                  {t.totalMs >= 1000
                                    ? `${(t.totalMs / 1000).toFixed(2)}s`
                                    : `${t.totalMs}ms`}
                                </td>
                                <td className="px-3 py-2.5">
                                  {traceStatusBadge(t.status, t.statusLabel)}
                                </td>
                                <td className="px-3 py-2.5 text-right">
                                  <Button
                                    variant="trace"
                                    size="xs"
                                    onClick={() => openTraceDrawer(t.id, "dev")}
                                  >
                                    查看全链路
                                  </Button>
                                </td>
                              </tr>
                            );
                          })
                        )}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>
            )}
          </>
        )}
      </div>

      <AccessPreviewDrawer
        open={previewOpen}
        onOpenChange={setPreviewOpen}
        users={govUsers}
        datasets={datasets}
        initialUserId={previewUserId}
      />
    </div>
  );
}

export default function GovernancePage() {
  return (
    <React.Suspense
      fallback={
        <div className="flex flex-1 items-center justify-center gap-2 text-[13px] text-cb-text-3">
          <Loader2 className="h-4 w-4 animate-spin text-cb-primary" />
          正在加载权限与审计...
        </div>
      }
    >
      <GovernancePageInner />
    </React.Suspense>
  );
}
