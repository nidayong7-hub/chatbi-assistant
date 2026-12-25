"use client";

import * as React from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import {
  Activity,
  BookOpen,
  Database,
  FileSpreadsheet,
  Lock,
  LogIn,
  MessageSquare,
  Shield,
  Table2,
  Zap,
} from "lucide-react";
import { useApp } from "@/components/providers/app-provider";
import { Button } from "@/components/ui/button";
import { AgentTraceSheet } from "@/components/shared/agent-trace-sheet";
import {
  GlobalMetricDetailSheet,
  MetricQuickPopover,
} from "@/components/shared/metric-quick-popover";
import { USE_MOCK } from "@/lib/api";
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
  const {
    user,
    datasources,
    metrics,
    dimensions,
    rules,
    goldenSqls,
    evalFeedbacks,
    openTraceDrawer,
  } = useApp();

  if (pathname === "/login") {
    return <>{children}</>;
  }

  const semanticTotal =
    metrics.length + dimensions.length + rules.length + goldenSqls.length;
  const pendingEvalCount = evalFeedbacks.filter(
    (f) => f.status === "待复核"
  ).length;

  const primaryNav: NavItem[] = [
    { href: "/", label: "智能问数", icon: MessageSquare },
    { href: "/explorer", label: "数据浏览", icon: Table2, badge: "NEW" },
    { href: "/uploads", label: "Excel 上传", icon: FileSpreadsheet, count: 2 },
  ];

  const governanceNav: NavItem[] = [
    {
      href: "/datasources",
      label: "数据源管理",
      icon: Database,
      count: datasources.length,
    },
    {
      href: "/semantic",
      label: "语义层管理",
      icon: BookOpen,
      count: semanticTotal,
      badge: "v1.3",
    },
    { href: "/governance", label: "权限与链路", icon: Lock, badge: "NEW" },
    {
      href: "/evaluation",
      label: "评测看板",
      icon: Activity,
      count: pendingEvalCount,
    },
  ];

  const renderLink = (item: NavItem) => {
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

  return (
    <div className="flex h-screen min-h-[640px] flex-col overflow-hidden bg-cb-bg">
      {/* Top global security bar (52px) */}
      <header className="z-20 flex h-[52px] shrink-0 items-center justify-between gap-3 border-b border-cb-border bg-cb-surface px-4">
        <div className="flex min-w-0 items-center gap-2.5">
          <Link href="/" className="flex items-center gap-2 whitespace-nowrap font-bold text-[15px] text-cb-text">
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
              {USE_MOCK ? "v1.3 演示" : "LIVE API"}
            </span>
          </Link>
          <div className="hidden h-[18px] w-px bg-cb-border sm:block" />
          <span className="hidden items-center gap-1.5 whitespace-nowrap rounded-full border border-cb-indigo-border bg-cb-indigo-bg px-2.5 py-[3px] text-[12px] font-medium text-cb-indigo sm:inline-flex">
            <Shield className="h-3.5 w-3.5" />
            私有化部署 · 明细不出网 · AST 安全网关
          </span>
        </div>

        <div className="flex items-center gap-2">
          <Button
            asChild
            variant="outline"
            size="sm"
            className="hidden border-cb-primary-border bg-cb-primary-soft text-cb-primary hover:bg-blue-100 lg:inline-flex"
          >
            <Link href="/semantic">
              <BookOpen className="h-3.5 w-3.5" />
              语义层管理
            </Link>
          </Button>
          <Button
            variant="trace"
            size="sm"
            onClick={() => openTraceDrawer("tr_20251225_74c2e")}
            title="快速体验含 SQL 自修复的智能体全链路追踪"
          >
            <Zap className="h-3.5 w-3.5" />
            <span className="hidden sm:inline">体验链路追踪</span>
          </Button>
          <Button asChild variant="outline" size="sm" className="hidden sm:inline-flex">
            <Link href="/login">登录页</Link>
          </Button>
          <div
            className="flex items-center gap-2 rounded-full border border-cb-border bg-cb-surface py-[3px] pl-1 pr-2.5 text-[12.5px]"
            title="当前登录用户及 RLS 身份属性"
          >
            <span className="grid h-6 w-6 place-items-center rounded-full bg-slate-800 text-[11px] font-semibold text-white">
              {user.display_name.slice(0, 1)}
            </span>
            <div className="hidden leading-tight sm:block">
              <div className="font-semibold text-cb-text">{user.display_name}</div>
              <div className="text-[11px] text-cb-text-3">
                {String(user.attributes_json.title ?? "业务分析师")} · RLS
              </div>
            </div>
          </div>
        </div>
      </header>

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
            <Link
              href="/login"
              title="切换登录页"
              className="flex w-full items-center justify-center gap-2 rounded-lg px-2 py-2 text-[13px] font-medium text-cb-text-2 hover:bg-cb-surface-2 hover:text-cb-text md:justify-start md:px-2.5"
            >
              <LogIn className="h-4 w-4 shrink-0" />
              <span className="hidden md:inline">切换登录页</span>
            </Link>
          </div>
        </nav>

        <main className="flex min-w-0 flex-1 flex-col overflow-hidden">
          {children}
        </main>
      </div>

      {/* Reusable Global Overlays */}
      <AgentTraceSheet />
      <MetricQuickPopover />
      <GlobalMetricDetailSheet />
    </div>
  );
}
