"use client";

import * as React from "react";
import { useRouter, useSearchParams } from "next/navigation";
import {
  Database,
  Lock,
  Search,
  Shield,
  Sparkles,
  Table2,
  Eye,
} from "lucide-react";
import { EXPLORER_TABLES } from "@/lib/mock-data";
import { useApp } from "@/components/providers/app-provider";
import { TrustBadge } from "@/components/shared/trust-badge";
import { Button } from "@/components/ui/button";
import { SqlCodeBlock } from "@/components/shared/sql-viewer";
import { cn } from "@/lib/utils";
import type { ClsStatus } from "@/types/contracts";

const DS_OPTIONS = [
  { id: "all", label: "全部已连通数据源 (4)" },
  { id: "ds1", label: "核心交易集市 (PG 16)" },
  { id: "ds2", label: "CRM 客户主数据 (MySQL 8.0)" },
  { id: "ds3", label: "订单宽表引擎 (ClickHouse)" },
  { id: "ds5", label: "DuckDB 本地文件沙箱" },
];

function ClsBadge({ status }: { status: ClsStatus }) {
  if (status === "masked") {
    return (
      <span className="inline-flex items-center rounded border border-cb-amber-border bg-cb-amber-bg px-1.5 py-[1px] text-[11px] font-medium text-cb-amber">
        CLS 脱敏
      </span>
    );
  }
  if (status === "denied") {
    return (
      <span className="inline-flex items-center rounded border border-cb-rose-border bg-cb-rose-bg px-1.5 py-[1px] text-[11px] font-medium text-cb-rose">
        CLS 禁访
      </span>
    );
  }
  return (
    <span className="inline-flex items-center rounded border border-cb-border bg-cb-surface-2 px-1.5 py-[1px] text-[11px] text-cb-text-3">
      正常可读
    </span>
  );
}

export function DataExplorer() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const { openMetricDrawer, openMetricPopover, toast } = useApp();

  const [dsFilter, setDsFilter] = React.useState("all");
  const [search, setSearch] = React.useState("");
  const [activeTableId, setActiveTableId] = React.useState(
    "dws_sales_order_day"
  );
  const [activeTab, setActiveTab] = React.useState<
    "preview" | "schema" | "semantic"
  >("preview");

  React.useEffect(() => {
    const tblParam = searchParams.get("table");
    if (tblParam && EXPLORER_TABLES[tblParam]) {
      setActiveTableId(tblParam);
      setActiveTab("preview");
    }
  }, [searchParams]);

  const allTables = React.useMemo(() => Object.values(EXPLORER_TABLES), []);
  const filteredTables = React.useMemo(() => {
    const kw = search.trim().toLowerCase();
    return allTables.filter((t) => {
      const mDs = dsFilter === "all" || t.dsId === dsFilter;
      const mKw =
        !kw ||
        t.id.toLowerCase().includes(kw) ||
        t.cnName.toLowerCase().includes(kw) ||
        t.domain.toLowerCase().includes(kw) ||
        t.schema.toLowerCase().includes(kw);
      return mDs && mKw;
    });
  }, [allTables, dsFilter, search]);

  const groupedByDs = React.useMemo(() => {
    const map = new Map<string, { dsName: string; tables: typeof allTables }>();
    for (const t of filteredTables) {
      const existing = map.get(t.dsId);
      if (existing) existing.tables.push(t);
      else map.set(t.dsId, { dsName: t.dsName, tables: [t] });
    }
    return Array.from(map.entries());
  }, [filteredTables]);

  const activeTable =
    EXPLORER_TABLES[activeTableId] ?? EXPLORER_TABLES.dws_sales_order_day;

  const askFromExplorerTable = () => {
    router.push(
      `/?domain=${activeTable.domainKey}&table=${encodeURIComponent(`${activeTable.schema}.${activeTable.id}`)}`
    );
    toast(`已挂载表 ${activeTable.schema}.${activeTable.id} 至问数工作台`);
  };

  return (
    <div className="flex min-h-0 flex-1 overflow-hidden">
      {/* Left Object Tree */}
      <aside className="flex w-[240px] shrink-0 flex-col overflow-hidden border-r border-cb-border bg-[#FCFDFE] lg:w-[286px]">
        <div className="flex flex-col gap-2 border-b border-cb-border bg-cb-surface p-3">
          <div className="text-[12px] font-semibold text-cb-text-2">
            已连接数据源切换
          </div>
          <select
            value={dsFilter}
            onChange={(e) => setDsFilter(e.target.value)}
            className="w-full rounded-[7px] border border-cb-border-strong bg-cb-surface px-2 py-1.5 text-[12.5px] outline-none focus:border-cb-primary"
          >
            {DS_OPTIONS.map((opt) => (
              <option key={opt.id} value={opt.id}>
                {opt.label}
              </option>
            ))}
          </select>
          <div className="relative">
            <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-cb-text-4" />
            <input
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="搜索表名、中文注释或主题域..."
              className="w-full rounded-[7px] border border-cb-border-strong bg-cb-surface py-1.5 pl-8 pr-2.5 text-[12px] outline-none focus:border-cb-primary"
            />
          </div>
        </div>

        <div className="flex-1 overflow-y-auto p-2.5">
          {groupedByDs.length === 0 ? (
            <div className="py-8 text-center text-[12px] text-cb-text-3">
              未匹配到授权表对象
            </div>
          ) : (
            groupedByDs.map(([dsId, group]) => (
              <div key={dsId} className="mb-3">
                <div className="flex items-center justify-between px-1.5 py-1 text-[11.5px] font-bold text-cb-text-2">
                  <span className="inline-flex items-center gap-1.5 truncate">
                    <Database className="h-3.5 w-3.5 text-cb-indigo" />
                    {group.dsName}
                  </span>
                  <span className="tabular text-[11px] font-normal text-cb-text-4">
                    {group.tables.length}
                  </span>
                </div>
                {group.tables.map((t) => {
                  const selected = t.id === activeTable.id;
                  return (
                    <button
                      key={t.id}
                      type="button"
                      onClick={() => setActiveTableId(t.id)}
                      className={cn(
                        "mb-1 flex w-full flex-col gap-0.5 rounded-lg border px-2.5 py-2 text-left transition",
                        selected
                          ? "border-cb-primary-border bg-cb-primary-soft"
                          : "border-transparent hover:bg-cb-surface-2"
                      )}
                    >
                      <div className="font-mono text-[10.5px] text-cb-text-4">
                        {t.schema}
                      </div>
                      <div className="flex items-center justify-between gap-1.5">
                        <span
                          className={cn(
                            "truncate font-mono text-[12px] font-semibold",
                            selected ? "text-cb-primary" : "text-cb-text"
                          )}
                        >
                          {t.id}
                        </span>
                        <span className="shrink-0 rounded bg-cb-surface-2 px-1.5 py-[1px] text-[10px] font-semibold text-slate-600">
                          {t.type}
                        </span>
                      </div>
                      <div className="flex items-center justify-between gap-1 text-[11px] text-cb-text-3">
                        <span className="truncate">{t.cnName}</span>
                        <span className="tabular shrink-0">{t.rowsEst}</span>
                      </div>
                    </button>
                  );
                })}
              </div>
            ))
          )}
        </div>
      </aside>

      {/* Right Detail & 3-Tab Panel */}
      <div className="flex min-w-0 flex-1 flex-col overflow-hidden bg-cb-bg">
        {/* Topbar */}
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-cb-border bg-cb-surface px-5 py-3">
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <Table2 className="h-4 w-4 text-cb-primary" />
              <span className="font-mono text-[15px] font-bold text-cb-text">
                {activeTable.schema}.{activeTable.id}
              </span>
              <TrustBadge variant={activeTable.certified ? "emerald" : "amber"}>
                {activeTable.certified ? "✓ 已认证宽表" : "探索性沙箱表"}
              </TrustBadge>
              <TrustBadge variant="slate">{activeTable.type}</TrustBadge>
              <TrustBadge variant="blue">{activeTable.domain}</TrustBadge>
            </div>
            <div className="mt-1 flex flex-wrap items-center gap-2 text-[12px] text-cb-text-3">
              <span>{activeTable.cnName}</span>
              <span>·</span>
              <span>数据源：{activeTable.dsName}</span>
              <span>·</span>
              <span className="tabular">元数据估算：{activeTable.rowsEst}</span>
              <span>·</span>
              <span className="inline-flex items-center gap-1 text-cb-indigo">
                <Lock className="h-3 w-3" />
                严格只读（禁止任意手写 SQL / 编辑）
              </span>
            </div>
          </div>
          <Button size="sm" onClick={askFromExplorerTable}>
            <Sparkles className="h-3.5 w-3.5" />
            基于此表发起问数 →
          </Button>
        </div>

        {/* Content */}
        <div className="flex flex-1 flex-col gap-3.5 overflow-y-auto px-5 py-4">
          {/* Guardrail Banner */}
          <div className="flex items-start gap-2 rounded-lg border border-cb-indigo-border bg-cb-indigo-bg px-3.5 py-2.5 text-[12.5px] leading-relaxed text-indigo-950">
            <Shield className="mt-0.5 h-4 w-4 shrink-0 text-cb-indigo" />
            <div>
              <strong>安全护栏生效中：</strong>
              {activeTable.guardrail}
            </div>
          </div>

          {/* 3-Tab Switcher */}
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="inline-flex flex-wrap gap-0.5 rounded-lg border border-cb-border bg-cb-surface-2 p-[3px]">
              {[
                { key: "preview" as const, label: "数据预览（只读受控 LIMIT 50）" },
                { key: "schema" as const, label: "表结构 (Schema)" },
                { key: "semantic" as const, label: "关联语义与快捷问数" },
              ].map((tab) => (
                <button
                  key={tab.key}
                  type="button"
                  onClick={() => setActiveTab(tab.key)}
                  className={cn(
                    "rounded-md px-3 py-1 text-[12px] font-medium transition",
                    activeTab === tab.key
                      ? "bg-cb-surface font-semibold text-cb-primary shadow-sm"
                      : "text-cb-text-3 hover:text-cb-text"
                  )}
                >
                  {tab.label}
                </button>
              ))}
            </div>
            <span className="inline-flex items-center gap-1 text-[11.5px] text-cb-text-3">
              <Eye className="h-3.5 w-3.5" />
              严禁自动 SELECT COUNT(*)，仅元数据估算
            </span>
          </div>

          {/* Tab A: Controlled Preview */}
          {activeTab === "preview" && (
            <div className="overflow-hidden rounded-[12px] border border-cb-border bg-cb-surface shadow-cb-xs">
              <div className="overflow-x-auto">
                <table className="w-full border-collapse text-[12.5px]">
                  <thead>
                    <tr className="bg-cb-bg">
                      {activeTable.columns.map((col) => (
                        <th
                          key={col.name}
                          className="whitespace-nowrap border-b border-cb-border px-3 py-2 text-left"
                        >
                          <div className="flex items-center gap-1.5">
                            <span className="font-mono text-[12px] font-semibold text-cb-text">
                              {col.name}
                            </span>
                            {col.cls !== "normal" && <ClsBadge status={col.cls} />}
                          </div>
                          <div className="text-[11px] font-normal text-cb-text-4">
                            {col.cn} · {col.type}
                          </div>
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {activeTable.rows.map((row, ri) => (
                      <tr
                        key={ri}
                        className="border-t border-slate-100 hover:bg-[#F8FAFF]"
                      >
                        {activeTable.columns.map((col) => {
                          const val = row[col.name];
                          const isNum =
                            typeof val === "number" &&
                            col.cls === "normal";
                          return (
                            <td
                              key={col.name}
                              className={cn(
                                "whitespace-nowrap px-3 py-2",
                                isNum && "tabular text-right font-medium text-cb-text"
                              )}
                            >
                              {val === "__DENIED__" ? (
                                <span className="inline-flex items-center gap-1 rounded border border-cb-rose-border bg-cb-rose-bg px-1.5 py-[1px] text-[11.5px] font-medium text-cb-rose">
                                  <Lock className="h-3 w-3" />
                                  无权查看 (CLS)
                                </span>
                              ) : col.cls === "masked" ? (
                                <span className="rounded border border-cb-amber-border bg-cb-amber-bg px-1.5 py-[1px] font-mono text-[12px] text-cb-amber">
                                  {String(val)}
                                </span>
                              ) : isNum ? (
                                Number(val).toLocaleString("zh-CN")
                              ) : (
                                <span className="text-cb-text-2">
                                  {String(val)}
                                </span>
                              )}
                            </td>
                          );
                        })}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <div className="flex items-center justify-between border-t border-cb-border bg-[#FAFBFD] px-3.5 py-2 text-[11.5px] text-cb-text-3">
                <span>
                  当前预览 {activeTable.rows.length} 行（受控上限 LIMIT 50 · 已写入审计 execution_track=&quot;explorer_preview&quot;）
                </span>
                <span className="font-mono text-cb-indigo">QueryGuardrail: PASS</span>
              </div>
            </div>
          )}

          {/* Tab B: Schema */}
          {activeTab === "schema" && (
            <div className="overflow-hidden rounded-[12px] border border-cb-border bg-cb-surface shadow-cb-xs">
              <div className="overflow-x-auto">
                <table className="w-full border-collapse text-[12.5px]">
                  <thead>
                    <tr className="bg-cb-bg text-left text-cb-text-3">
                      <th className="px-3.5 py-2.5 font-semibold">物理字段名</th>
                      <th className="px-3.5 py-2.5 font-semibold">中文注释</th>
                      <th className="px-3.5 py-2.5 font-semibold">数据类型</th>
                      <th className="px-3.5 py-2.5 font-semibold">键 / 分区角色</th>
                      <th className="px-3.5 py-2.5 font-semibold">CLS 安全分级</th>
                      <th className="px-3.5 py-2.5 font-semibold">语义层映射</th>
                    </tr>
                  </thead>
                  <tbody>
                    {activeTable.columns.map((col) => (
                      <tr
                        key={col.name}
                        className="border-t border-slate-100 hover:bg-[#F8FAFF]"
                      >
                        <td className="px-3.5 py-2.5 font-mono text-[12px] font-semibold text-cb-text">
                          {col.name}
                        </td>
                        <td className="px-3.5 py-2.5 text-cb-text-2">
                          {col.cn}
                        </td>
                        <td className="px-3.5 py-2.5 font-mono text-[12px] text-cb-text-3">
                          {col.type}
                        </td>
                        <td className="px-3.5 py-2.5">
                          {col.key === "—" ? (
                            <span className="text-cb-text-4">—</span>
                          ) : (
                            <TrustBadge
                              variant={
                                col.key.includes("RLS") ? "indigo" : "blue"
                              }
                            >
                              {col.key}
                            </TrustBadge>
                          )}
                        </td>
                        <td className="px-3.5 py-2.5">
                          <ClsBadge status={col.cls} />
                        </td>
                        <td className="px-3.5 py-2.5 text-cb-text-2">
                          {col.semantic}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}

          {/* Tab C: Linked Semantics & Quick Ask */}
          {activeTab === "semantic" && (
            <div className="grid grid-cols-1 gap-3.5 xl:grid-cols-2">
              <div className="rounded-[12px] border border-cb-border bg-cb-surface p-4 shadow-cb-xs">
                <div className="mb-3 flex items-center justify-between">
                  <div className="text-[14px] font-bold text-cb-text">
                    关联指标口径（{activeTable.metrics.length}）
                  </div>
                  <Button
                    variant="outline"
                    size="xs"
                    onClick={() => router.push("/semantic?tab=metrics")}
                  >
                    管理全部指标 ↗
                  </Button>
                </div>
                <div className="flex flex-col gap-2">
                  {activeTable.metrics.map((m) => (
                    <div
                      key={m.code}
                      onClick={() => openMetricDrawer(m.code)}
                      className="cursor-pointer rounded-[9px] border border-cb-border bg-[#FAFBFD] p-3 transition hover:border-cb-primary hover:bg-[#F5F9FF]"
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="text-[13px] font-semibold text-cb-text">
                          {m.name}
                        </span>
                        <button
                          type="button"
                          onClick={(e) => {
                            e.stopPropagation();
                            openMetricPopover(e.currentTarget, m.code);
                          }}
                          className="rounded-full border border-cb-primary-border bg-cb-primary-soft px-2 py-[1px] text-[11px] font-semibold text-cb-primary"
                        >
                          速查口径
                        </button>
                      </div>
                      <code className="mt-1.5 block truncate font-mono text-[11.5px] text-cb-indigo">
                        {m.expr}
                      </code>
                    </div>
                  ))}
                </div>
              </div>

              <div className="rounded-[12px] border border-cb-border bg-cb-surface p-4 shadow-cb-xs">
                <div className="mb-3 flex items-center justify-between">
                  <div className="text-[14px] font-bold text-cb-text">
                    推荐标准问法（点击直达问数台）
                  </div>
                  <Button size="xs" onClick={askFromExplorerTable}>
                    基于此表问数 →
                  </Button>
                </div>
                <div className="flex flex-col gap-3">
                  {activeTable.goldenSqls.map((g, idx) => (
                    <div
                      key={idx}
                      className="rounded-[9px] border border-cb-border bg-[#FAFBFD] p-3"
                    >
                      <div className="mb-2 flex items-center justify-between gap-2">
                        <span className="text-[13px] font-semibold text-cb-text">
                          {g.q}
                        </span>
                        <Button
                          variant="outline"
                          size="xs"
                          onClick={() =>
                            router.push(
                              `/?domain=${activeTable.domainKey}&table=${encodeURIComponent(`${activeTable.schema}.${activeTable.id}`)}&q=${encodeURIComponent(g.q)}`
                            )
                          }
                        >
                          去问数台试问 →
                        </Button>
                      </div>
                      <SqlCodeBlock sql={g.sql} className="text-[11px]" />
                    </div>
                  ))}
                </div>
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
