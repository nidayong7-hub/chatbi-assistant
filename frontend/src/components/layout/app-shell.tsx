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
  FileSpreadsheet,
  LayoutDashboard,
  Loader2,
  Lock,
  LogIn,
  LogOut,
  MessageSquare,
  Shield,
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
import { USE_MOCK } from "@/lib/api";
import { isAdminUser, isSuperAdminUser, isViewerOnlyUser } from "@/lib/authz";
import { cn } from "@/lib/utils";

interface NavItem {
  href: string;
  label: string;
  icon: React.ComponentType<{ className?: string }>;
  badge?: string;
  count?: number;
}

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
    logout,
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

  if (pathname==="/users" || pathname==="/governance") return <>{children}</>;
  const routeOps:Record<string,string>={
    "/":"chat:ask","/dashboards":"dashboard:read","/explorer":"explorer:read_registered",
    "/semantic":"semantic:read","/datasources":"datasources:manage","/uploads":"files:upload",
    "/users":"governance:manage","/governance":"governance:manage","/evaluation":"trace:view_dev",
    "/tenants":"platform:manage_tenants"
  };
  const visible=(path:string)=>USE_MOCK||!!user?.capabilities?.includes(routeOps[path]);
  const semanticTotal =
    metrics.length + dimensions.length + rules.length + goldenSqls.length;
  const pendingEvalCount = evalFeedbacks.filter(
    (f) => f.status === "待复核"
  ).length;

  const primaryNav: NavItem[] = [
    { href: "/", label: "智能问数", icon: MessageSquare },
    { href: "/dashboards", label: "数据看板", icon: LayoutDashboard },
    { href: "/explorer", label: "数据浏览", icon: Table2, badge: "NEW" },
    {
      href: "/uploads",
      label: "Excel 上传",
      icon: FileSpreadsheet,
      count: USE_MOCK ? 2 : undefined,
    },
  ];

  const isSuperAdmin = isSuperAdminUser(user);
  const isAdmin = isAdminUser(user);
  const isViewerOnly = isViewerOnlyUser(user);

  const governanceNav: NavItem[] = [
    ...(!isViewerOnly
      ? [
          {
            href: "/datasources",
            label: "数据源管理",
            icon: Database,
            count: datasources.length || undefined,
          },
        ]
      : []),
    {
      href: "/semantic",
      label: isViewerOnly ? "指标口径" : "语义层管理",
      icon: BookOpen,
      count: semanticTotal || undefined,
      badge: isViewerOnly ? undefined : "v1.3",
    },
    ...(isAdmin
      ? [
          { href: "/users", label: "用户与权限", icon: Users },
          { href: "/governance", label: "变更审计", icon: Lock },
        ]
      : []),
    ...(isSuperAdmin
      ? [{ href: "/tenants", label: "租户管理", icon: Building2, badge: "SAAS" }]
      : []),
    ...(!isViewerOnly
      ? [
          {
            href: "/evaluation",
            label: "评测看板",
            icon: Activity,
            count: pendingEvalCount || undefined,
          },
        ]
      : []),
  ];

  const renderLink = (item: NavItem) => {
    if (!visible(item.href)) return null;
    const active =
      item.href === "/" ? pathname === "/" : pathname.startsWith(item.href);
    const Icon = item.icon;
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
        {item.count !== undefined && (
          <span
            className={cn(
              "ml-auto hidden rounded-full px-1.5 text-[10.5px] leading-[18px] tabular md:inline",
              active
                ? "bg-blue-100 text-cb-primary"
                : "bg-cb-surface-2 text-cb-text-3"
            )}
          >
            {item.count}
          </span>
        )}
        {item.badge && (
          <span
            className={cn(
              "hidden rounded px-1 text-[10px] font-bold leading-4 md:inline",
              item.count === undefined && "ml-auto",
              "bg-blue-100 text-cb-primary"
            )}
          >
            {item.badge}
          </span>
        )}
      </Link>
    );
  };

  const handleLogoutOrSwitch = async () => {
    if (!USE_MOCK) {
      const shouldRedirect = await logout();
      // Skip redirect if a newer login superseded this logout
      if (shouldRedirect) {
        router.replace("/login");
      }
    } else {
      router.push("/login");
    }
  };

  return (
    <div className="flex h-screen min-h-[640px] flex-col overflow-hidden bg-cb-bg">
      {/* Top global security bar (52px) */}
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
            <span className="rounded border border-cb-primary-border bg-cb-primary-soft px-1.5 py-[1px] text-[11px] font-semibold text-cb-primary">
              {USE_MOCK ? "v1.4 演示" : "LIVE API"}
            </span>
          </Link>
          <div className="hidden h-[18px] w-px bg-cb-border sm:block" />
          <span className="hidden items-center gap-1.5 whitespace-nowrap rounded-full border border-cb-indigo-border bg-cb-indigo-bg px-2.5 py-[3px] text-[12px] font-medium text-cb-indigo sm:inline-flex">
            <Shield className="h-3.5 w-3.5" />
            私有化部署 · 明细不出网 · AST 安全网关
          </span>
        </div>

        <div className="flex items-center gap-2">
          {/* Tenant Context Pill / Super-Admin Switcher */}
          {activeTenant &&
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
                  onChange={(e) => {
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
                      switchActiveTenant({
                        id: next.id,
                        code: next.code,
                        name: next.name,
                      });
                      toast(`已切换当前操作租户：${next.name} (${next.code})`);
                    }
                  }}
                  className="max-w-[160px] cursor-pointer truncate bg-transparent text-[12px] font-semibold outline-none"
                >
                  {managedTenants.map((t) => (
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
          {visible("/semantic") && <Button
            asChild
            variant="outline"
            size="sm"
            className="hidden border-cb-primary-border bg-cb-primary-soft text-cb-primary hover:bg-blue-100 lg:inline-flex"
          >
            <Link href="/semantic">
              <BookOpen className="h-3.5 w-3.5" />
              语义层管理
            </Link>
          </Button>}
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
                  : "以当前业务分析师身份查看脱敏执行摘要（研发排错视图仅限 admin/developer/engineer）"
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
            onClick={() => {
              switchActiveTenant(null);
              toast("已返回默认平台租户");
            }}
            className="shrink-0 rounded border border-amber-300 bg-white px-2 py-0.5 text-[11.5px] font-semibold text-amber-900 transition hover:bg-amber-100"
          >
            返回默认租户
          </button>
        </div>
      )}

      {/* Main body: Left Nav Rail (176px -> 64px) + Workspace */}
      <div className="flex min-h-0 flex-1 overflow-hidden">
        <nav
          aria-label="主导航"
          className="flex w-16 shrink-0 flex-col justify-between border-r border-cb-border bg-cb-surface px-1.5 py-3 md:w-[176px] md:px-2.5"
        >
          <div>
            <div className="hidden px-2.5 pb-1 pt-1.5 text-[11px] font-semibold tracking-wider text-cb-text-4 md:block">
              分析工作台
            </div>
            {primaryNav.map(renderLink)}

            <div className="mt-3 hidden px-2.5 pb-1 pt-1.5 text-[11px] font-semibold tracking-wider text-cb-text-4 md:block">
              数据与治理
            </div>
            <div className="mt-2 md:mt-0">{governanceNav.map(renderLink)}</div>
          </div>

          <div className="border-t border-cb-border pt-2.5">
            <button
              type="button"
              onClick={handleLogoutOrSwitch}
              title={USE_MOCK ? "切换登录页" : "退出登录"}
              className="flex w-full items-center justify-center gap-2 rounded-lg px-2 py-2 text-[13px] font-medium text-cb-text-2 hover:bg-cb-surface-2 hover:text-cb-text md:justify-start md:px-2.5"
            >
              {USE_MOCK ? (
                <LogIn className="h-4 w-4 shrink-0" />
              ) : (
                <LogOut className="h-4 w-4 shrink-0" />
              )}
              <span className="hidden md:inline">
                {USE_MOCK ? "切换登录页" : "退出登录"}
              </span>
            </button>
          </div>
        </nav>

        <main
          key={
            pathname === "/tenants"
              ? "platform-tenants"
              : activeTenant?.id ?? user?.tenant_id ?? "home"
          }
          className="flex min-w-0 flex-1 flex-col overflow-hidden"
        >
          {visible(pathname)?<React.Fragment key={user?.access_revision}>{children}</React.Fragment>:
            <div className="m-auto text-center"><h2 className="mb-4 text-xl font-semibold">{isAdmin?"系统管理":"当前账号没有此菜单权限"}</h2>
            <div className="flex flex-wrap gap-2">{[...primaryNav,...governanceNav].map(renderLink)}</div>
            <p className="mt-4 text-sm text-slate-500">{isAdmin?"管理身份不自动获得业务数据访问权限。":"请在个人中心查看已授权范围。"}</p></div>}
        </main>
      </div>

      {/* Reusable Global Overlays */}
      <AgentTraceSheet />
      <MetricQuickPopover />
      <GlobalMetricDetailSheet />
    </div>
  );
}
