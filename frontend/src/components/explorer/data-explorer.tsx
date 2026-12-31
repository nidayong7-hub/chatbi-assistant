"use client";

import * as React from "react";
import { useRouter, useSearchParams } from "next/navigation";
import {
  AlertTriangle,
  Database,
  Eye,
  Loader2,
  Lock,
  Search,
  Shield,
  Sparkles,
  Table2,
} from "lucide-react";
import { api, ApiError, USE_MOCK } from "@/lib/api";
import { EXPLORER_TABLES } from "@/lib/mock-data";
import { useApp } from "@/components/providers/app-provider";
import { TrustBadge } from "@/components/shared/trust-badge";
import { Button } from "@/components/ui/button";
import { SqlCodeBlock } from "@/components/shared/sql-viewer";
import { cn } from "@/lib/utils";
import type {
  ClsStatus,
  DatasourceItem,
  ExplorerColumn,
  ExplorerPreviewResponse,
  ExplorerTable,
} from "@/types/contracts";

const MOCK_DS_OPTIONS = [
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
  const { user, openMetricDrawer, openMetricPopover, toast } = useApp();

  // Real datasource list in LIVE mode (no hardcoded "all" / "default")
  const [liveDatasources, setLiveDatasources] = React.useState<DatasourceItem[]>(
    []
  );
  const [selectedDsId, setSelectedDsId] = React.useState<string>(
    USE_MOCK ? "all" : ""
  );
  const [dsLoading, setDsLoading] = React.useState(!USE_MOCK);
  const [dsError, setDsError] = React.useState<string | null>(null);

  const [tables, setTables] = React.useState<ExplorerTable[]>(() =>
    USE_MOCK ? Object.values(EXPLORER_TABLES) : []
  );
  const [treeLoading, setTreeLoading] = React.useState(false);
  const [treeError, setTreeError] = React.useState<string | null>(null);

  const [search, setSearch] = React.useState("");
  const [activeTableId, setActiveTableId] = React.useState<string>(
    USE_MOCK ? "dws_sales_order_day" : ""
  );
  const [activeTab, setActiveTab] = React.useState<
    "preview" | "schema" | "semantic"
  >("preview");

  // Real schema & preview state
  const [schemaCols, setSchemaCols] = React.useState<ExplorerColumn[] | null>(
    null
  );
  const [schemaLoading, setSchemaLoading] = React.useState(false);
  const [schemaError, setSchemaError] = React.useState<string | null>(null);

  const [previewResult, setPreviewResult] =
    React.useState<ExplorerPreviewResponse | null>(null);
  const [previewLoading, setPreviewLoading] = React.useState(false);
  const [previewError, setPreviewError] = React.useState<string | null>(null);

  // 1. Load real datasources in LIVE mode (reset completely on user switch or error)
  React.useEffect(() => {
    if (USE_MOCK) return;
    let cancelled = false;
    setLiveDatasources([]);
    setSelectedDsId("");
    setTables([]);
    setActiveTableId("");
    setSchemaCols(null);
    setPreviewResult(null);
    setTreeError(null);
    setSchemaError(null);
    setPreviewError(null);
    setDsLoading(true);
    setDsError(null);
    api
      .getDatasources()
      .then((list) => {
        if (cancelled) return;
        setLiveDatasources(list);
        const paramDs = searchParams.get("datasourceId");
        const chosen =
          paramDs && list.some((d) => d.id === paramDs)
            ? paramDs
            : list[0]?.id ?? "";
        setSelectedDsId(chosen);
      })
      .catch((err) => {
        if (cancelled) return;
        setLiveDatasources([]);
        setSelectedDsId("");
        setTables([]);
        setActiveTableId("");
        setDsError(
          err instanceof Error ? err.message : "加载数据源列表失败"
        );
      })
      .finally(() => {
        if (!cancelled) setDsLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [searchParams, user?.id]);

  // 2. Load table tree when selectedDsId changes
  React.useEffect(() => {
    if (USE_MOCK) {
      const all = Object.values(EXPLORER_TABLES);
      setTables(
        selectedDsId === "all"
          ? all
          : all.filter((t) => t.dsId === selectedDsId)
      );
      return;
    }
    if (!selectedDsId) {
      setTables([]);
      return;
    }
    let cancelled = false;
    setTreeLoading(true);
    setTreeError(null);
    setActiveTableId("");
    setPreviewResult(null);
    setSchemaCols(null);
    api
      .getExplorerTree(selectedDsId)
      .then((list) => {
        if (cancelled) return;
        setTables(list);
        const tblParam = searchParams.get("table");
        const matched = tblParam
          ? list.find(
              (t) => t.id === tblParam || `${t.schema}.${t.id}` === tblParam
            )
          : undefined;
        setActiveTableId(matched?.id ?? list[0]?.id ?? "");
      })
      .catch((err) => {
        if (cancelled) return;
        setTables([]);
        setTreeError(
          err instanceof Error
            ? err.message
            : "加载表结构树失败（请确认后端 explorer/tree 端点已就绪）"
        );
      })
      .finally(() => {
        if (!cancelled) setTreeLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [searchParams, selectedDsId]);

  // Sync URL ?table= param in MOCK mode
  React.useEffect(() => {
    if (!USE_MOCK) return;
    const tblParam = searchParams.get("table");
    if (tblParam && EXPLORER_TABLES[tblParam]) {
      setActiveTableId(tblParam);
      setActiveTab("preview");
    }
  }, [searchParams]);

  const filteredTables = React.useMemo(() => {
    const kw = search.trim().toLowerCase();
    return tables.filter((t) => {
      if (!kw) return true;
      return (
        t.id.toLowerCase().includes(kw) ||
        t.cnName.toLowerCase().includes(kw) ||
        t.domain.toLowerCase().includes(kw) ||
        t.schema.toLowerCase().includes(kw)
      );
    });
  }, [search, tables]);

  const groupedByDs = React.useMemo(() => {
    const map = new Map<string, { dsName: string; tables: ExplorerTable[] }>();
    for (const t of filteredTables) {
      const existing = map.get(t.dsId);
      if (existing) existing.tables.push(t);
      else map.set(t.dsId, { dsName: t.dsName, tables: [t] });
    }
    return Array.from(map.entries());
  }, [filteredTables]);

  const activeTable = React.useMemo(
    () =>
      tables.find((t) => t.id === activeTableId) ??
      (USE_MOCK ? EXPLORER_TABLES.dws_sales_order_day : null),
    [activeTableId, tables]
  );

  // 3. Fetch real schema & preview when activeTable changes in LIVE mode
  React.useEffect(() => {
    if (!activeTable || USE_MOCK) {
      setSchemaCols(null);
      setPreviewResult(null);
      setSchemaError(null);
      setPreviewError(null);
      return;
    }
    const dsId = activeTable.dsId || selectedDsId;
    if (!dsId) return;
    const tableRef = activeTable.schema
      ? `${activeTable.schema}.${activeTable.id}`
      : activeTable.id;

    let cancelled = false;
    setSchemaLoading(true);
    setSchemaError(null);
    api
      .getExplorerTableSchema(dsId, tableRef)
      .then((res) => {
        if (!cancelled) setSchemaCols(res.columns);
      })
      .catch((err) => {
        if (!cancelled) {
          setSchemaCols(null);
          setSchemaError(
            err instanceof Error ? err.message : "加载表 Schema 失败"
          );
        }
      })
      .finally(() => {
        if (!cancelled) setSchemaLoading(false);
      });

    setPreviewLoading(true);
    setPreviewError(null);
    setPreviewResult(null);
    api
      .previewExplorerTable(dsId, tableRef, 50)
      .then((res) => {
        if (!cancelled) setPreviewResult(res);
      })
      .catch((err) => {
        if (!cancelled) {
          setPreviewResult(null);
          if (err instanceof ApiError && err.code) {
            setPreviewError(`${err.message}（错误码：${err.code}）`);
          } else {
            setPreviewError(
              err instanceof Error ? err.message : "执行受控预览失败"
            );
          }
        }
      })
      .finally(() => {
        if (!cancelled) setPreviewLoading(false);
      });

    return () => {
      cancelled = true;
    };
  }, [activeTable, selectedDsId]);

  const askFromExplorerTable = () => {
    if (!activeTable) return;
    const fullName = activeTable.schema
      ? `${activeTable.schema}.${activeTable.id}`
      : activeTable.id;
    router.push(
      `/?domain=${activeTable.domainKey}&datasource_id=${encodeURIComponent(activeTable.dsId || selectedDsId || "")}&table=${encodeURIComponent(fullName)}`
    );
    toast(`已挂载表 ${fullName} 至问数工作台`);
  };

  const effectiveColumns: ExplorerColumn[] =
    !USE_MOCK && schemaCols ? schemaCols : activeTable?.columns ?? [];
  const effectiveRows: Record<string, string | number>[] = USE_MOCK
    ? activeTable?.rows ?? []
    : previewResult?.rows ?? [];

  return (
    <div className="flex min-h-0 flex-1 overflow-hidden">
      {/* Left Object Tree */}
      <aside className="flex w-[240px] shrink-0 flex-col overflow-hidden border-r border-cb-border bg-[#FCFDFE] lg:w-[286px]">
        <div className="flex flex-col gap-2 border-b border-cb-border bg-cb-surface p-3">
          <div className="text-[12px] font-semibold text-cb-text-2">
            {USE_MOCK ? "已连接数据源切换（演示）" : "已连接数据源（真实 ID）"}
          </div>
          {USE_MOCK ? (
            <select
              value={selectedDsId}
              onChange={(e) => setSelectedDsId(e.target.value)}
              className="w-full rounded-[7px] border border-cb-border-strong bg-cb-surface px-2 py-1.5 text-[12.5px] outline-none focus:border-cb-primary"
            >
              {MOCK_DS_OPTIONS.map((opt) => (
                <option key={opt.id} value={opt.id}>
                  {opt.label}
                </option>
              ))}
            </select>
          ) : (
            <select
              value={selectedDsId}
              disabled={dsLoading || liveDatasources.length === 0}
              onChange={(e) => setSelectedDsId(e.target.value)}
              className="w-full rounded-[7px] border border-cb-border-strong bg-cb-surface px-2 py-1.5 text-[12.5px] outline-none focus:border-cb-primary disabled:opacity-50"
            >
              {liveDatasources.length === 0 ? (
                <option value="">
                  {dsLoading ? "加载数据源中..." : "暂无可用数据源"}
                </option>
              ) : (
                liveDatasources.map((ds) => (
                  <option key={ds.id} value={ds.id}>
                    {ds.name} ({ds.engine})
                  </option>
                ))
              )}
            </select>
          )}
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
          {dsError ? (
            <div className="rounded-lg border border-cb-rose-border bg-cb-rose-bg p-3 text-[12px] text-rose-900">
              {dsError}
            </div>
          ) : treeLoading ? (
            <div className="flex items-center justify-center gap-2 py-8 text-[12px] text-cb-text-3">
              <Loader2 className="h-4 w-4 animate-spin text-cb-primary" />
              正在拉取表目录...
            </div>
          ) : treeError ? (
            <div className="rounded-lg border border-cb-rose-border bg-cb-rose-bg p-3 text-[12px] text-rose-900">
              {treeError}
            </div>
          ) : groupedByDs.length === 0 ? (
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
                  const selected = t.id === activeTable?.id;
                  return (
                    <button
                      key={`${t.dsId}-${t.schema}-${t.id}`}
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
        {!activeTable ? (
          <div className="flex flex-1 flex-col items-center justify-center gap-2 p-8 text-center text-[13px] text-cb-text-3">
            <Table2 className="h-8 w-8 text-cb-text-4" />
            <div>
              {dsLoading || treeLoading
                ? "正在连接后端数据源..."
                : "请先在左侧选择已连接数据源与授权表对象"}
            </div>
          </div>
        ) : (
          <>
            {/* Topbar */}
            <div className="flex flex-wrap items-center justify-between gap-3 border-b border-cb-border bg-cb-surface px-5 py-3">
              <div className="min-w-0">
                <div className="flex flex-wrap items-center gap-2">
                  <Table2 className="h-4 w-4 text-cb-primary" />
                  <span className="font-mono text-[15px] font-bold text-cb-text">
                    {activeTable.schema}.{activeTable.id}
                  </span>
                  <TrustBadge
                    variant={activeTable.certified ? "emerald" : "amber"}
                  >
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
                  <span className="tabular">
                    元数据估算：{activeTable.rowsEst}
                  </span>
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
                    {
                      key: "preview" as const,
                      label: "数据预览（只读受控 LIMIT 50）",
                    },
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
                  {previewLoading ? (
                    <div className="flex items-center justify-center gap-2 py-14 text-[13px] text-cb-text-3">
                      <Loader2 className="h-4 w-4 animate-spin text-cb-primary" />
                      正在调用 /api/v1/datasources/{activeTable.dsId || selectedDsId}/explorer/tables/.../preview
                    </div>
                  ) : previewError ? (
                    <div className="flex items-start gap-2 bg-cb-rose-bg p-4 text-[12.5px] text-rose-900">
                      <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-cb-rose" />
                      <div>
                        <strong>受控预览失败（未伪造审计写入）：</strong>
                        {previewError}
                      </div>
                    </div>
                  ) : (
                    <>
                      <div className="overflow-x-auto">
                        <table className="w-full border-collapse text-[12.5px]">
                          <thead>
                            <tr className="bg-cb-bg">
                              {effectiveColumns.map((col) => (
                                <th
                                  key={col.name}
                                  className="whitespace-nowrap border-b border-cb-border px-3 py-2 text-left"
                                >
                                  <div className="flex items-center gap-1.5">
                                    <span className="font-mono text-[12px] font-semibold text-cb-text">
                                      {col.name}
                                    </span>
                                    {col.cls !== "normal" && (
                                      <ClsBadge status={col.cls} />
                                    )}
                                  </div>
                                  <div className="text-[11px] font-normal text-cb-text-4">
                                    {col.cn} · {col.type}
                                  </div>
                                </th>
                              ))}
                            </tr>
                          </thead>
                          <tbody>
                            {effectiveRows.length === 0 ? (
                              <tr>
                                <td
                                  colSpan={Math.max(1, effectiveColumns.length)}
                                  className="px-3 py-8 text-center text-[12.5px] text-cb-text-3"
                                >
                                  暂无预览行数据
                                </td>
                              </tr>
                            ) : (
                              effectiveRows.map((row, ri) => (
                                <tr
                                  key={ri}
                                  className="border-t border-slate-100 hover:bg-[#F8FAFF]"
                                >
                                  {effectiveColumns.map((col) => {
                                    const val = row[col.name];
                                    const isNum =
                                      typeof val === "number" &&
                                      col.cls === "normal";
                                    return (
                                      <td
                                        key={col.name}
                                        className={cn(
                                          "whitespace-nowrap px-3 py-2",
                                          isNum &&
                                            "tabular text-right font-medium text-cb-text"
                                        )}
                                      >
                                        {val === "__DENIED__" ? (
                                          <span className="inline-flex items-center gap-1 rounded border border-cb-rose-border bg-cb-rose-bg px-1.5 py-[1px] text-[11.5px] font-medium text-cb-rose">
                                            <Lock className="h-3 w-3" />
                                            无权查看 (CLS)
                                          </span>
                                        ) : col.cls === "masked" ? (
                                          <span className="rounded border border-cb-amber-border bg-cb-amber-bg px-1.5 py-[1px] font-mono text-[12px] text-cb-amber">
                                            {String(val ?? "")}
                                          </span>
                                        ) : isNum ? (
                                          Number(val).toLocaleString("zh-CN")
                                        ) : (
                                          <span className="text-cb-text-2">
                                            {String(val ?? "")}
                                          </span>
                                        )}
                                      </td>
                                    );
                                  })}
                                </tr>
                              ))
                            )}
                          </tbody>
                        </table>
                      </div>
                      <div className="flex flex-wrap items-center justify-between gap-2 border-t border-cb-border bg-[#FAFBFD] px-3.5 py-2 text-[11.5px] text-cb-text-3">
                        {USE_MOCK ? (
                          <span>
                            本地演示样本 {effectiveRows.length} 行（LIMIT 50 · 演示模式未调用后端写入审计）
                          </span>
                        ) : previewResult?.auditWritten ? (
                          <span className="text-cb-emerald">
                            真实预览 {effectiveRows.length} 行（LIMIT 50 · 已写入服务端审计{" "}
                            <code className="font-mono">
                              trace_id={previewResult.traceId}
                            </code>
                            ）
                          </span>
                        ) : (
                          <span>
                            尚未完成真实预览请求，审计状态待确认
                          </span>
                        )}
                        <span className="font-mono text-cb-indigo">
                          {USE_MOCK
                            ? "MOCK PREVIEW"
                            : `QueryGuardrail: ${previewResult?.guardrailStatus ?? "PENDING"}`}
                        </span>
                      </div>
                    </>
                  )}
                </div>
              )}

              {/* Tab B: Schema */}
              {activeTab === "schema" && (
                <div className="overflow-hidden rounded-[12px] border border-cb-border bg-cb-surface shadow-cb-xs">
                  {schemaLoading ? (
                    <div className="flex items-center justify-center gap-2 py-12 text-[13px] text-cb-text-3">
                      <Loader2 className="h-4 w-4 animate-spin text-cb-primary" />
                      正在拉取表结构 Schema...
                    </div>
                  ) : schemaError ? (
                    <div className="bg-cb-rose-bg p-4 text-[12.5px] text-rose-900">
                      Schema 获取失败：{schemaError}
                    </div>
                  ) : (
                    <div className="overflow-x-auto">
                      <table className="w-full border-collapse text-[12.5px]">
                        <thead>
                          <tr className="bg-cb-bg text-left text-cb-text-3">
                            <th className="px-3.5 py-2.5 font-semibold">
                              物理字段名
                            </th>
                            <th className="px-3.5 py-2.5 font-semibold">
                              中文注释
                            </th>
                            <th className="px-3.5 py-2.5 font-semibold">
                              数据类型
                            </th>
                            <th className="px-3.5 py-2.5 font-semibold">
                              键 / 分区角色
                            </th>
                            <th className="px-3.5 py-2.5 font-semibold">
                              CLS 安全分级
                            </th>
                            <th className="px-3.5 py-2.5 font-semibold">
                              语义层映射
                            </th>
                          </tr>
                        </thead>
                        <tbody>
                          {effectiveColumns.map((col) => (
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
                                {!col.key || col.key === "—" ? (
                                  <span className="text-cb-text-4">—</span>
                                ) : (
                                  <div className="flex flex-wrap gap-1">
                                    {col.key
                                      .split(" · ")
                                      .filter((part) => part.trim() && part !== "—")
                                      .map((role) => (
                                        <TrustBadge
                                          key={role}
                                          variant={
                                            role.includes("RLS") ||
                                            role.includes("分区")
                                              ? "indigo"
                                              : role.includes("时间")
                                                ? "slate"
                                                : "blue"
                                          }
                                        >
                                          {role}
                                        </TrustBadge>
                                      ))}
                                  </div>
                                )}
                              </td>
                              <td className="px-3.5 py-2.5">
                                <ClsBadge status={col.cls} />
                              </td>
                              <td className="px-3.5 py-2.5 text-cb-text-2">
                                {col.semantic_mappings &&
                                col.semantic_mappings.length > 0 ? (
                                  <div className="flex flex-wrap gap-1">
                                    {col.semantic_mappings.map((label) => (
                                      <span
                                        key={label}
                                        className={cn(
                                          "inline-flex items-center rounded border px-1.5 py-[1px] text-[11px] font-medium",
                                          label.includes("高敏") ||
                                            label.includes("禁出网")
                                            ? "border-cb-amber-border bg-cb-amber-bg text-cb-amber"
                                            : label.includes("指标")
                                              ? "border-cb-primary-border bg-cb-primary-soft text-cb-primary"
                                              : "border-cb-border bg-cb-surface-2 text-cb-text-2"
                                        )}
                                      >
                                        {label}
                                      </span>
                                    ))}
                                  </div>
                                ) : col.semantic ? (
                                  <span
                                    className={cn(
                                      col.cls === "denied"
                                        ? "text-cb-rose"
                                        : "text-cb-text-2"
                                    )}
                                  >
                                    {col.semantic}
                                  </span>
                                ) : (
                                  <span className="text-cb-text-4">—</span>
                                )}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}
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
                                  `/?domain=${activeTable.domainKey}&datasource_id=${encodeURIComponent(activeTable.dsId || selectedDsId || "")}&table=${encodeURIComponent(`${activeTable.schema}.${activeTable.id}`)}&q=${encodeURIComponent(g.q)}`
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
          </>
        )}
      </div>
    </div>
  );
}
