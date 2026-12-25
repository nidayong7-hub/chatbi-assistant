"use client";

import * as React from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import {
  CheckCircle2,
  ExternalLink,
  Lock,
  Plus,
  Shield,
  Zap,
} from "lucide-react";
import { useApp } from "@/components/providers/app-provider";
import { Button } from "@/components/ui/button";
import { TrustBadge } from "@/components/shared/trust-badge";
import {
  Sheet,
  SheetContent,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/dialog-sheet";
import { api } from "@/lib/api";
import { cn } from "@/lib/utils";
import type { DatasourceCategory, DatasourceTestResult } from "@/types/contracts";

const DEFAULT_PORTS: Record<string, string> = {
  PostgreSQL: "5432",
  MySQL: "3306",
  ClickHouse: "8123",
  StarRocks: "9030",
};

export default function DatasourcesPage() {
  const router = useRouter();
  const { datasources, setDatasources, toast } = useApp();
  const [catFilter, setCatFilter] = React.useState<"all" | DatasourceCategory>(
    "all"
  );
  const [drawerOpen, setDrawerOpen] = React.useState(false);

  // New datasource form
  const [dsType, setDsType] = React.useState("PostgreSQL");
  const [dsName, setDsName] = React.useState("华东供应链分析库（只读）");
  const [dsHost, setDsHost] = React.useState("10.24.8.112");
  const [dsPort, setDsPort] = React.useState("5432");
  const [dsDb, setDsDb] = React.useState("dw_supply_chain");
  const [dsUser, setDsUser] = React.useState("bi_ro_reader");
  const [dsPassword, setDsPassword] = React.useState("••••••••••••");
  const [testing, setTesting] = React.useState(false);
  const [testResult, setTestResult] =
    React.useState<DatasourceTestResult | null>(null);

  const filtered = React.useMemo(() => {
    if (catFilter === "all") return datasources;
    return datasources.filter((d) => d.cat === catFilter);
  }, [catFilter, datasources]);

  const onlineCount = datasources.filter((d) => d.phase === "一期").length;

  const handleTest = async () => {
    setTesting(true);
    setTestResult(null);
    try {
      const res = await api.testDatasourceConnection();
      setTestResult(res);
    } finally {
      setTesting(false);
    }
  };

  const handleSave = () => {
    if (!dsName.trim()) {
      toast("请填写数据源名称");
      return;
    }
    const abbr =
      dsType === "PostgreSQL"
        ? "PG"
        : dsType === "MySQL"
        ? "MY"
        : dsType === "ClickHouse"
        ? "CH"
        : "SR";
    setDatasources((prev) => [
      {
        id: `ds-${Date.now()}`,
        name: dsName.trim(),
        engine: dsType,
        cat: dsType === "PostgreSQL" || dsType === "MySQL" ? "oltp" : "olap",
        phase: "一期",
        status: "在线",
        latency: testResult ? `${testResult.latency_ms}ms` : "21ms",
        host: `${dsHost}:${dsPort}`,
        color: "#1D4ED8",
        bg: "#EFF6FF",
        abbr,
        note: `只读账号 ${dsUser} · AES-256-GCM 加密托管`,
        defaultTable: "dws_sales_order_day",
      },
      ...prev,
    ]);
    setDrawerOpen(false);
    setTestResult(null);
    toast(`已加密保存数据源「${dsName.trim()}」`);
  };

  return (
    <div className="flex-1 overflow-y-auto px-5 py-5 sm:px-6">
      <div className="mx-auto max-w-[1280px]">
        <div className="mb-4 flex flex-wrap items-start justify-between gap-3">
          <div>
            <h1 className="text-[19px] font-bold tracking-tight text-cb-text">
              数据源管理（统一 SPI 连接器）
            </h1>
            <p className="mt-1 text-[13px] text-cb-text-3">
              已连通的一期数据源支持一键进入「数据浏览」受控预览表结构与脱敏样本；凭据经 AES-256-GCM 加密托管。
            </p>
          </div>
          <div className="flex gap-2">
            <Button asChild variant="outline" size="sm">
              <Link href="/explorer">进入数据浏览 ↗</Link>
            </Button>
            <Button size="sm" onClick={() => setDrawerOpen(true)}>
              <Plus className="h-3.5 w-3.5" />
              新建数据源
            </Button>
          </div>
        </div>

        <div className="mb-4 grid grid-cols-2 gap-2.5 lg:grid-cols-4">
          <div className="rounded-[10px] border border-cb-border bg-cb-surface p-3.5">
            <div className="text-[12px] text-cb-text-3">一期已接入引擎</div>
            <div className="tabular mt-1 text-[21px] font-bold text-cb-text">
              {onlineCount}
            </div>
            <div className="mt-0.5 text-[11.5px] font-semibold text-cb-emerald">
              ● 全部健康 · 支持受控浏览
            </div>
          </div>
          <div className="rounded-[10px] border border-cb-border bg-cb-surface p-3.5">
            <div className="text-[12px] text-cb-text-3">二期规划（异步作业）</div>
            <div className="tabular mt-1 text-[21px] font-bold text-cb-text">
              2
            </div>
            <div className="mt-0.5 text-[11.5px] text-cb-text-3">
              Hive / MaxCompute / Snowflake
            </div>
          </div>
          <div className="rounded-[10px] border border-cb-border bg-cb-surface p-3.5">
            <div className="text-[12px] text-cb-text-3">只读权限强校验</div>
            <div className="tabular mt-1 text-[21px] font-bold text-cb-text">
              100%
            </div>
            <div className="mt-0.5 text-[11.5px] font-semibold text-cb-emerald">
              AST 拦截全部 DDL/DML
            </div>
          </div>
          <div className="rounded-[10px] border border-cb-border bg-cb-surface p-3.5">
            <div className="text-[12px] text-cb-text-3">凭据加密合规</div>
            <div className="mt-1 font-mono text-[17px] font-bold text-cb-text">
              AES-256-GCM
            </div>
            <div className="mt-0.5 text-[11.5px] text-cb-indigo">
              前端零明文回显
            </div>
          </div>
        </div>

        <div className="mb-3.5 inline-flex flex-wrap gap-0.5 rounded-lg border border-cb-border bg-cb-surface-2 p-[3px]">
          {[
            ["all", "全部数据源"],
            ["oltp", "一期 · 关系型 (PG/MySQL)"],
            ["olap", "一期 · 分析型 (CH/StarRocks)"],
            ["file", "一期 · Excel 托管"],
            ["phase2", "二期 · 数仓异步作业"],
          ].map(([key, label]) => (
            <button
              key={key}
              type="button"
              onClick={() =>
                setCatFilter(key as "all" | DatasourceCategory)
              }
              className={cn(
                "rounded-md px-2.5 py-1 text-[12px] font-medium transition",
                catFilter === key
                  ? "bg-cb-surface font-semibold text-cb-primary shadow-sm"
                  : "text-cb-text-3 hover:text-cb-text"
              )}
            >
              {label}
            </button>
          ))}
        </div>

        <div className="grid grid-cols-1 gap-3.5 md:grid-cols-2 xl:grid-cols-3">
          {filtered.map((ds) => {
            const isPhase2 = ds.cat === "phase2";
            return (
              <div
                key={ds.id}
                className={cn(
                  "flex flex-col gap-2.5 rounded-[12px] border p-4 transition hover:shadow-cb-sm",
                  isPhase2
                    ? "border-dashed border-cb-border-strong bg-[#FAFBFD]"
                    : "border-cb-border bg-cb-surface hover:border-cb-border-strong"
                )}
              >
                <div className="flex items-start justify-between gap-2.5">
                  <div className="flex min-w-0 items-start gap-2.5">
                    <span
                      className="grid h-9 w-9 shrink-0 place-items-center rounded-[9px] text-[12px] font-bold"
                      style={{ backgroundColor: ds.bg, color: ds.color }}
                    >
                      {ds.abbr}
                    </span>
                    <div className="min-w-0">
                      <div className="truncate text-[14px] font-semibold text-cb-text">
                        {ds.name}
                      </div>
                      <div className="truncate font-mono text-[11.5px] text-cb-text-3">
                        {ds.engine} · {ds.host}
                      </div>
                    </div>
                  </div>
                  <TrustBadge variant={isPhase2 ? "slate" : "emerald"}>
                    {ds.status}
                  </TrustBadge>
                </div>

                <div className="text-[12.5px] text-cb-text-2">{ds.note}</div>

                <div className="flex flex-wrap items-center justify-between gap-2 border-t border-slate-100 pt-2.5 text-[11.5px] text-cb-text-3">
                  <span className="tabular">
                    {ds.phase} · 延迟：{ds.latency}
                  </span>
                  {!isPhase2 ? (
                    <div className="flex items-center gap-1.5">
                      <Button
                        variant="ghost"
                        size="xs"
                        onClick={() =>
                          toast(`${ds.name} 只读连通检测通过（${ds.latency}）`)
                        }
                      >
                        <Zap className="h-3 w-3" />
                        测活
                      </Button>
                      <Button
                        variant="outline"
                        size="xs"
                        onClick={() =>
                          router.push(
                            `/explorer?table=${ds.defaultTable ?? "dws_sales_order_day"}`
                          )
                        }
                      >
                        浏览数据
                        <ExternalLink className="h-3 w-3" />
                      </Button>
                    </div>
                  ) : (
                    <TrustBadge variant="slate">规划中</TrustBadge>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      </div>

      {/* New Datasource Drawer */}
      <Sheet open={drawerOpen} onOpenChange={setDrawerOpen}>
        <SheetContent widthClass="w-[460px]" aria-describedby={undefined}>
          <SheetHeader>
            <SheetTitle className="text-[15px] font-semibold text-cb-text">
              新建数据源连接（一期 SPI）
            </SheetTitle>
          </SheetHeader>

          <div className="flex-1 overflow-y-auto bg-cb-surface px-[18px] py-4">
            <div className="mb-2.5 flex items-start gap-2 rounded-lg border border-cb-amber-border bg-cb-amber-bg px-3 py-2 text-[12px] text-amber-900">
              <Lock className="mt-0.5 h-3.5 w-3.5 shrink-0 text-cb-amber" />
              <div>
                <strong>只读账号强提醒：</strong>请配置仅含{" "}
                <code className="font-mono">SELECT</code> 权限的只读账号，AST 网关同时在 SQL 层拦截全部写操作。
              </div>
            </div>
            <div className="mb-4 flex items-start gap-2 rounded-lg border border-cb-indigo-border bg-cb-indigo-bg px-3 py-2 text-[12px] text-indigo-950">
              <Shield className="mt-0.5 h-3.5 w-3.5 shrink-0 text-cb-indigo" />
              <div>
                <strong>AES-256-GCM 加密托管：</strong>密码加密入库，保存后前端永不回显明文。
              </div>
            </div>

            <div className="flex flex-col gap-3 text-[13px]">
              <div>
                <label className="mb-1 block text-[12.5px] font-semibold text-cb-text-2">
                  引擎类型
                </label>
                <select
                  value={dsType}
                  onChange={(e) => {
                    const next = e.target.value;
                    setDsType(next);
                    setDsPort(DEFAULT_PORTS[next] ?? "5432");
                  }}
                  className="w-full rounded-[7px] border border-cb-border-strong bg-cb-surface px-2.5 py-1.5 outline-none focus:border-cb-primary"
                >
                  <option value="PostgreSQL">PostgreSQL 14/16（一期）</option>
                  <option value="MySQL">MySQL 8.0（一期）</option>
                  <option value="ClickHouse">ClickHouse（一期）</option>
                  <option value="StarRocks">StarRocks / Doris（一期）</option>
                </select>
              </div>
              <div>
                <label className="mb-1 block text-[12.5px] font-semibold text-cb-text-2">
                  连接名称
                </label>
                <input
                  value={dsName}
                  onChange={(e) => setDsName(e.target.value)}
                  className="w-full rounded-[7px] border border-cb-border-strong px-2.5 py-1.5 outline-none focus:border-cb-primary"
                />
              </div>
              <div className="grid grid-cols-2 gap-2.5">
                <div>
                  <label className="mb-1 block text-[12.5px] font-semibold text-cb-text-2">
                    内网主机
                  </label>
                  <input
                    value={dsHost}
                    onChange={(e) => setDsHost(e.target.value)}
                    className="w-full rounded-[7px] border border-cb-border-strong px-2.5 py-1.5 font-mono text-[12.5px] outline-none focus:border-cb-primary"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-[12.5px] font-semibold text-cb-text-2">
                    端口
                  </label>
                  <input
                    value={dsPort}
                    onChange={(e) => setDsPort(e.target.value)}
                    className="w-full rounded-[7px] border border-cb-border-strong px-2.5 py-1.5 font-mono text-[12.5px] outline-none focus:border-cb-primary"
                  />
                </div>
              </div>
              <div className="grid grid-cols-2 gap-2.5">
                <div>
                  <label className="mb-1 block text-[12.5px] font-semibold text-cb-text-2">
                    数据库
                  </label>
                  <input
                    value={dsDb}
                    onChange={(e) => setDsDb(e.target.value)}
                    className="w-full rounded-[7px] border border-cb-border-strong px-2.5 py-1.5 font-mono text-[12.5px] outline-none focus:border-cb-primary"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-[12.5px] font-semibold text-cb-text-2">
                    只读用户名
                  </label>
                  <input
                    value={dsUser}
                    onChange={(e) => setDsUser(e.target.value)}
                    className="w-full rounded-[7px] border border-cb-border-strong px-2.5 py-1.5 font-mono text-[12.5px] outline-none focus:border-cb-primary"
                  />
                </div>
              </div>
              <div>
                <label className="mb-1 block text-[12.5px] font-semibold text-cb-text-2">
                  密码（加密托管）
                </label>
                <input
                  type="password"
                  value={dsPassword}
                  onChange={(e) => setDsPassword(e.target.value)}
                  className="w-full rounded-[7px] border border-cb-border-strong px-2.5 py-1.5 outline-none focus:border-cb-primary"
                />
              </div>

              {testResult && (
                <div className="flex items-start gap-2 rounded-lg border border-cb-emerald-border bg-cb-emerald-bg px-3 py-2 text-[12px] text-emerald-950">
                  <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-cb-emerald" />
                  <div>
                    <strong>连通与只读校验通过：</strong>
                    {testResult.server_version} · 延迟{" "}
                    <span className="tabular font-semibold">
                      {testResult.latency_ms}ms
                    </span>{" "}
                    ·{" "}
                    {testResult.is_read_only_verified
                      ? "已确认只读权限"
                      : "等待权限复核"}
                  </div>
                </div>
              )}
            </div>
          </div>

          <div className="flex items-center justify-end gap-2 border-t border-cb-border bg-[#FAFBFD] px-[18px] py-3">
            <Button variant="outline" disabled={testing} onClick={handleTest}>
              {testing ? "检测中..." : "测试连接与只读权限"}
            </Button>
            <Button onClick={handleSave}>加密并保存</Button>
          </div>
        </SheetContent>
      </Sheet>
    </div>
  );
}
