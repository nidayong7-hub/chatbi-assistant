"use client";

import * as React from "react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import {
  Activity,
  ArrowLeftRight,
  BookOpen,
  Building2,
  Database,
  LayoutDashboard,
  Loader2,
  Lock,
  MessageSquare,
  ShieldOff,
  Table2,
  Users,
  Zap,
} from "lucide-react";
import { useApp } from "@/components/providers/app-provider";
import { UserMenu } from "@/components/layout/user-menu";
import { Button } from "@/components/ui/button";
import { AgentTraceSheet } from "@/components/shared/agent-trace-sheet";
import {
  GlobalMetricDetailSheet,
  MetricQuickPopover,
} from "@/components/shared/metric-quick-popover";
import { getSessionEpoch, USE_MOCK } from "@/lib/api";
import { isSuperAdminUser } from "@/lib/authz";
import {
  canAccessRoute,
  getAccessibleNavItems,
  getVisibleNavGroups,
  type NavIconKey,
  type NavItemConfig,
} from "@/lib/navigation";
import { cn } from "@/lib/utils";

const NAV_ICON_MAP: Record<
  NavIconKey,
  React.ComponentType<{ className?: string }>
> = {
  chat: MessageSquare,
  dashboard: LayoutDashboard,
  explorer: Table2,
  datasource: Database,
  semantic: BookOpen,
  users: Users,
  audit: Lock,
  traces: Zap,
  evaluation: Activity,
  tenants: Building2,
};

export function AppShell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const router = useRouter();
  const {
    user,
    authStatus,
    canViewDevTrace,
    activeTenant,
    managedTenants,
    switchActiveTenant,
    datasources,
    metrics,
    dimensions,
    rules,
    goldenSqls,
    evalFeedbacks,
    openTraceDrawer,
    toast,
  } = useApp();

  // Redirect unauthenticated users in LIVE mode to /login
  React.useEffect(() => {
    if (!USE_MOCK && pathname !== "/login" && authStatus === "unauthenticated") {
      router.replace("/login");
    }
  }, [authStatus, pathname, router]);

  if (pathname === "/login") {
    return <>{children}</>;
  }

  // Block protected UI render while LIVE session is pending/unauthenticated
  if (!USE_MOCK && authStatus !== "authenticated") {
    return (
      <div className="flex h-screen flex-col items-center justify-center gap-3 bg-cb-bg text-cb-text-2">
        <Loader2 className="h-6 w-6 animate-spin text-cb-primary" />
        <div className="text-[13.5px] font-medium">
          {authStatus === "loading"
            ? "正在验证服务端会话..."
            : "会话未授权，正在跳转登录页..."}
        </div>
      </div>
    );
  }

  const isSuperAdmin = isSuperAdminUser(user);
  const showTenantUi = user?.multi_tenant_enabled === true;
  const visibleGroups = getVisibleNavGroups(user);
  const accessibleItems = getAccessibleNavItems(user);
  const routeAllowed = canAccessRoute(user, pathname);

  const semanticTotal =
    metrics.length + dimensions.length + rules.length + goldenSqls.length;
  const pendingEvalCount = evalFeedbacks.filter(
    (f) => f.status === "待复核"
  ).length;

  const getItemCount = (href: string): number | undefined => {
    if (href === "/datasources") return datasources.length || undefined;
    if (href === "/semantic") return semanticTotal || undefined;
    if (href === "/evaluation") return pendingEvalCount || undefined;
    return undefined;
  };

  const renderLink = (item: NavItemConfig) => {
    const active =
      item.href === "/" ? pathname === "/" : pathname.startsWith(item.href);
    const Icon = NAV_ICON_MAP[item.icon];
    const count = getItemCount(item.href);
    return (
      <Link
        key={item.href}
        href={item.href}
        title={item.label}
        className={cn(
          "mb-[2px] flex w-full items-center justify-center gap-2 rounded-lg px-2 py-2.5 text-[13px] font-medium transition md:justify-start md:px-2.5 md:py-2",
          active
            ? "bg-cb-primary-soft font-semibold text-cb-primary"
            : "text-cb-text-2 hover:bg-cb-surface-2 hover:text-cb-text"
        )}
      >
        <Icon className="h-4 w-4 shrink-0" />
        <span className="hidden truncate md:inline">{item.label}</span>
        {count !== undefined && (
          <span
            className={cn(
              "ml-auto hidden rounded-full px-1.5 text-[10.5px] leading-[18px] tabular md:inline",
              active
                ? "bg-blue-100 text-cb-primary"
                : "bg-cb-surface-2 text-cb-text-3"
            )}
          >
            {count}
          </span>
        )}
      </Link>
    );
  };

  return (
    <div className="flex h-screen min-h-[640px] flex-col overflow-hidden bg-cb-bg">
      {/* Top global bar (52px) */}
      <header className="z-20 flex h-[52px] shrink-0 items-center justify-between gap-3 border-b border-cb-border bg-cb-surface px-4">
        <div className="flex min-w-0 items-center gap-2.5">
          <Link
            href="/"
            className="flex items-center gap-2 whitespace-nowrap font-bold text-[15px] text-cb-text"
          >
            <span className="grid h-7 w-7 place-items-center rounded-[7px] bg-gradient-to-br from-blue-900 to-blue-600 text-white shadow-[0_2px_6px_rgba(29,78,216,0.28)]">
              <svg
                width="15"
                height="15"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                strokeWidth="2.3"
              >
                <path d="M3 3v18h18" />
                <path d="M7 15l4-4 3 3 5-6" />
              </svg>
            </span>
            <span>智问 BI</span>
          </Link>
        </div>

        <div className="flex items-center gap-2">
          {/* Tenant Context Pill / Super-Admin Switcher (hidden in single-tenant mode) */}
          {showTenantUi &&
            activeTenant &&
            (isSuperAdmin && managedTenants.length > 0 ? (
              <div
                className={cn(
                  "hidden items-center gap-1.5 rounded-full border px-2.5 py-[3px] text-[12px] font-medium md:inline-flex",
                  activeTenant.isDelegated
                    ? "border-amber-300 bg-amber-50 text-amber-800"
                    : "border-cb-border bg-cb-surface-2 text-cb-text-2"
                )}
              >
                <Building2 className="h-3.5 w-3.5 shrink-0" />
                <select
                  aria-label="切换管理租户"
                  value={activeTenant.id}
                  onChange={async (e) => {
                    const next = managedTenants.find(
                      (t) => t.id === e.target.value
                    );
                    if (next) {
                      if (
                        typeof window !== "undefined" &&
                        window.location.search
                      ) {
                        router.replace(pathname);
                      }
                      const epoch = getSessionEpoch();
                      try {
                        const profile = await switchActiveTenant(next);
                        if (profile) toast(`已切换当前操作租户：${next.name} (${next.code})`);
                      } catch {
                        if (epoch === getSessionEpoch()) {
                          toast(`切换至「${next.name}」失败，请检查租户状态和管理权限后重试。`);
                        }
                      }
                    }
                  }}
                  className="max-w-[160px] cursor-pointer truncate bg-transparent text-[12px] font-semibold outline-none"
                >
                  {managedTenants
                    .filter((t) => t.status !== "archived")
                    .map((t) => (
                    <option
                      key={t.id}
                      value={t.id}
                      disabled={t.status !== "active" && !t.is_default}
                    >
                      {t.name} ({t.code})
                      {t.status !== "active" ? ` · ${t.status}` : ""}
                    </option>
                  ))}
                </select>
              </div>
            ) : (
              <span
                title={`当前所属租户：${activeTenant.name} (${activeTenant.code})`}
                className="hidden items-center gap-1.5 whitespace-nowrap rounded-full border border-cb-border bg-cb-surface-2 px-2.5 py-[3px] text-[12px] font-medium text-cb-text-2 md:inline-flex"
              >
                <Building2 className="h-3.5 w-3.5 shrink-0 text-cb-text-3" />
                <span className="max-w-[140px] truncate">
                  {activeTenant.name}
                </span>
              </span>
            ))}
          {USE_MOCK && (
            <Button
              variant="trace"
              size="sm"
              onClick={() =>
                openTraceDrawer(
                  "tr_20251225_74c2e",
                  canViewDevTrace ? "dev" : "biz"
                )
              }
              title={
                canViewDevTrace
                  ? "打开 Langfuse 风格研发排错观测视图（含 LLM 调用瀑布树与检查器）"
                  : "以当前业务身份查看脱敏执行摘要（研发排错视图需授权 trace:view_dev）"
              }
            >
              <Zap className="h-3.5 w-3.5" />
              <span className="hidden sm:inline">
                {canViewDevTrace ? "Langfuse 链路观测" : "执行链路摘要"}
              </span>
            </Button>
          )}
          <UserMenu />
        </div>
      </header>

      {isSuperAdmin && activeTenant?.isDelegated && (
        <div className="z-10 flex shrink-0 items-center justify-between gap-3 border-b border-amber-200 bg-amber-50 px-4 py-1.5 text-[12px] text-amber-900">
          <div className="flex items-center gap-2">
            <ArrowLeftRight className="h-3.5 w-3.5 shrink-0 text-amber-700" />
            <span>
              正在以平台超管身份代管租户：
              <strong className="mx-1">{activeTenant.name}</strong>
              <span className="font-mono text-[11px] text-amber-700">
                ({activeTenant.code})
              </span>
              · 当前所有查询与治理操作均严格隔离在该租户内
            </span>
          </div>
          <button
            type="button"
            onClick={async () => {
              try {
                await switchActiveTenant(null);
                toast("已返回默认平台租户");
                router.push("/tenants");
              } catch {
                toast("退出代管失败，请稍后重试");
              }
            }}
            className="shrink-0 rounded border border-amber-300 bg-white px-2 py-0.5 text-[11.5px] font-semibold text-amber-900 transition hover:bg-amber-100"
          >
            返回默认租户
          </button>
        </div>
      )}

      {/* Main body: Left Nav Rail (184px -> 64px) + Workspace */}
      <div className="flex min-h-0 flex-1 overflow-hidden">
        <nav
          aria-label="主导航"
          className="flex w-16 shrink-0 flex-col overflow-y-auto border-r border-cb-border bg-cb-surface px-1.5 py-3 md:w-[184px] md:px-2.5"
        >
          {visibleGroups.map((group, idx) => (
            <div key={group.id} className={cn(idx > 0 && "mt-3")}>
              <div className="hidden px-2.5 pb-1 pt-1 text-[11px] font-semibold tracking-wider text-cb-text-4 md:block">
                {group.label}
              </div>
              {idx > 0 && (
                <div className="mx-2 my-2 border-t border-cb-border md:hidden" />
              )}
              {group.items.map(renderLink)}
            </div>
          ))}
        </nav>

        <main
          key={
            pathname === "/tenants"
              ? "platform-tenants"
              : activeTenant?.id ?? user?.tenant_id ?? "home"
          }
          className="flex min-w-0 flex-1 flex-col overflow-hidden"
        >
          {routeAllowed ? (
            <React.Fragment key={user?.access_revision}>{children}</React.Fragment>
          ) : (
            <div className="flex flex-1 items-center justify-center p-6">
              <div className="w-full max-w-[460px] rounded-2xl border border-cb-border bg-cb-surface p-8 text-center shadow-cb-sm">
                <div className="mx-auto mb-3 grid h-12 w-12 place-items-center rounded-full bg-rose-50 text-rose-600">
                  <ShieldOff className="h-6 w-6" />
                </div>
                <div className="mb-1 font-mono text-[12px] font-semibold text-rose-600">
                  403 Forbidden
                </div>
                <h2 className="text-[18px] font-bold text-cb-text">
                  {isSuperAdmin &&
                  (pathname === "/" ||
                    pathname === "/dashboards" ||
                    pathname === "/explorer")
                    ? "平台超管专职租户管理，不访问业务数据"
                    : "无权访问此页面"}
                </h2>
                <p className="mt-2 text-[13px] leading-relaxed text-cb-text-3">
                  {isSuperAdmin &&
                  (pathname === "/" ||
                    pathname === "/dashboards" ||
                    pathname === "/explorer")
                    ? "请通过租户管理入口管理平台租户，或使用企业管理员/分析师账号访问业务数据。"
                    : `当前账号（${user?.display_name ?? "未登录"}，角色：${(user?.roles ?? []).join(", ") || "无"}）没有访问该页面的权限，请在个人菜单查看已授权范围。`}
                </p>
                {accessibleItems.length > 0 && (
                  <div className="mt-5 flex flex-wrap justify-center gap-2">
                    {accessibleItems.map((item) => (
                      <Button key={item.href} asChild variant="outline" size="sm">
                        <Link href={item.href}>{item.label}</Link>
                      </Button>
                    ))}
                  </div>
                )}
              </div>
            </div>
          )}
        </main>
      </div>

      {/* Reusable Global Overlays */}
      <AgentTraceSheet />
      <MetricQuickPopover />
      <GlobalMetricDetailSheet />
    </div>
  );
}
