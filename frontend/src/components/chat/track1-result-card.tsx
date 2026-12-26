"use client";

import * as React from "react";
import {
  ArrowUpDown,
  BarChart3,
  BookOpen,
  ChevronDown,
  Code2,
  Copy,
  Gauge,
  LineChart,
  PieChart,
  Shield,
  Table2,
  ThumbsDown,
  ThumbsUp,
  Zap,
} from "lucide-react";
import {
  flexRender,
  getCoreRowModel,
  getSortedRowModel,
  useReactTable,
  type ColumnDef,
  type SortingState,
} from "@tanstack/react-table";
import type { EChartsOption } from "echarts";
import { QueryCaliber } from "@/components/chat/caliber-badge";
import { TrustBadge } from "@/components/shared/trust-badge";
import { Button } from "@/components/ui/button";
import { EChartsBox } from "@/components/shared/echarts-box";
import { SqlCodeBlock } from "@/components/shared/sql-viewer";
import { useApp } from "@/components/providers/app-provider";
import { cn, formatNumber } from "@/lib/utils";
import type {
  ChartViewMode,
  RecomputeResponse,
  Track1DimKey,
  Track1ExcludeKey,
  Track1MetricKey,
  Track1RangeKey,
  Track1Row,
} from "@/types/contracts";

const CHART_COLORS = [
  "#1D4ED8",
  "#0EA5E9",
  "#10B981",
  "#F59E0B",
  "#6366F1",
  "#64748B",
];

function renderBoldText(text: string): React.ReactNode[] {
  return text.split(/(\*\*[^*]+\*\*)/g).map((part, i) => {
    if (part.startsWith("**") && part.endsWith("**")) {
      return (
        <strong key={i} className="font-semibold text-cb-text">
          {part.slice(2, -2)}
        </strong>
      );
    }
    return <span key={i}>{part}</span>;
  });
}

function Track1DetailTable({
  rows,
  dimLabel,
  metricLabel,
}: {
  rows: Track1Row[];
  dimLabel: string;
  metricLabel: string;
}) {
  const [sorting, setSorting] = React.useState<SortingState>([]);

  const columns = React.useMemo<ColumnDef<Track1Row>[]>(
    () => [
      {
        accessorKey: "name",
        header: dimLabel,
        cell: ({ getValue }) => (
          <span className="font-semibold text-cb-text">
            {String(getValue())}
          </span>
        ),
      },
      {
        accessorKey: "val",
        header: `${metricLabel}(万元)`,
        cell: ({ getValue }) => (
          <span className="tabular font-semibold text-cb-text">
            {formatNumber(Number(getValue()), 1)}
          </span>
        ),
      },
      {
        accessorKey: "target",
        header: "目标(万元)",
        cell: ({ getValue }) => (
          <span className="tabular text-cb-text-3">
            {formatNumber(Number(getValue()), 1)}
          </span>
        ),
      },
      {
        accessorKey: "achievePct",
        header: "达成率",
        cell: ({ getValue }) => {
          const pct = Number(getValue());
          return (
            <div className="flex items-center justify-end gap-1.5">
              <span className="hidden h-1.5 w-16 overflow-hidden rounded-full bg-slate-200 sm:inline-block">
                <span
                  className={cn(
                    "block h-full rounded-full",
                    pct >= 100 ? "bg-emerald-500" : "bg-cb-primary"
                  )}
                  style={{ width: `${Math.min(100, pct)}%` }}
                />
              </span>
              <span
                className={cn(
                  "tabular font-semibold",
                  pct >= 100 ? "text-cb-emerald" : "text-cb-amber"
                )}
              >
                {pct.toFixed(1)}%
              </span>
            </div>
          );
        },
      },
      {
        accessorKey: "yoy",
        header: "同比",
        cell: ({ getValue }) => {
          const v = Number(getValue());
          return (
            <span
              className={cn(
                "tabular font-semibold",
                v >= 0 ? "text-cb-emerald" : "text-cb-rose"
              )}
            >
              {v >= 0 ? `+${v.toFixed(1)}%` : `${v.toFixed(1)}%`}
            </span>
          );
        },
      },
      {
        accessorKey: "mom",
        header: "环比",
        cell: ({ getValue }) => {
          const v = Number(getValue());
          return (
            <span
              className={cn(
                "tabular font-semibold",
                v >= 0 ? "text-cb-emerald" : "text-cb-rose"
              )}
            >
              {v >= 0 ? `+${v.toFixed(1)}%` : `${v.toFixed(1)}%`}
            </span>
          );
        },
      },
    ],
    [dimLabel, metricLabel]
  );

  const table = useReactTable({
    data: rows,
    columns,
    state: { sorting },
    onSortingChange: setSorting,
    getCoreRowModel: getCoreRowModel(),
    getSortedRowModel: getSortedRowModel(),
  });

  const totalVal = rows.reduce((s, r) => s + r.val, 0);
  const totalTarget = rows.reduce((s, r) => s + r.target, 0);
  const totalPct = (totalVal / Math.max(totalTarget, 0.1)) * 100;

  return (
    <div className="overflow-x-auto rounded-lg border border-cb-border">
      <table className="w-full border-collapse text-[12.5px]">
        <thead>
          {table.getHeaderGroups().map((hg) => (
            <tr key={hg.id} className="bg-cb-bg">
              {hg.headers.map((header, idx) => (
                <th
                  key={header.id}
                  onClick={header.column.getToggleSortingHandler()}
                  className={cn(
                    "cursor-pointer select-none whitespace-nowrap border-b border-cb-border px-3 py-2 font-semibold text-cb-text-3 hover:bg-cb-surface-2 hover:text-cb-primary",
                    idx === 0 ? "text-left" : "text-right"
                  )}
                >
                  <span className="inline-flex items-center gap-1">
                    {flexRender(
                      header.column.columnDef.header,
                      header.getContext()
                    )}
                    <ArrowUpDown className="h-3 w-3 opacity-60" />
                  </span>
                </th>
              ))}
            </tr>
          ))}
        </thead>
        <tbody>
          {table.getRowModel().rows.map((row) => (
            <tr
              key={row.id}
              className="border-b border-slate-100 hover:bg-[#F8FAFF]"
            >
              {row.getVisibleCells().map((cell, idx) => (
                <td
                  key={cell.id}
                  className={cn(
                    "px-3 py-2",
                    idx === 0 ? "text-left" : "text-right"
                  )}
                >
                  {flexRender(cell.column.columnDef.cell, cell.getContext())}
                </td>
              ))}
            </tr>
          ))}
          <tr className="border-t border-cb-border-strong bg-cb-bg font-semibold text-cb-text">
            <td className="px-3 py-2">合计</td>
            <td className="tabular px-3 py-2 text-right">
              {formatNumber(totalVal, 1)}
            </td>
            <td className="tabular px-3 py-2 text-right">
              {formatNumber(totalTarget, 1)}
            </td>
            <td className="tabular px-3 py-2 text-right text-cb-emerald">
              {totalPct.toFixed(1)}%
            </td>
            <td className="px-3 py-2 text-right">—</td>
            <td className="px-3 py-2 text-right">—</td>
          </tr>
        </tbody>
      </table>
    </div>
  );
}

export function Track1ResultCard({
  metric,
  range,
  exclude,
  dim,
  data,
  isRecomputing,
  recomputeFlashKey,
  onChangeParam,
  onOpenFeedback,
  feedbackState,
  onVoteUp,
}: {
  metric: Track1MetricKey;
  range: Track1RangeKey;
  exclude: Track1ExcludeKey;
  dim: Track1DimKey;
  data: RecomputeResponse;
  isRecomputing: boolean;
  recomputeFlashKey: number;
  onChangeParam: (patch: {
    metric?: Track1MetricKey;
    range?: Track1RangeKey;
    exclude?: Track1ExcludeKey;
    dim?: Track1DimKey;
  }) => void;
  onOpenFeedback: () => void;
  feedbackState: "none" | "up" | "down";
  onVoteUp: () => void;
}) {
  const { canViewDevTrace, openTraceDrawer, openMetricPopover, copyText } =
    useApp();
  const [viewMode, setViewMode] = React.useState<ChartViewMode>("bar");
  const [sqlOpen, setSqlOpen] = React.useState(false);

  const barOption = React.useMemo<EChartsOption>(
    () => ({
      tooltip: { trigger: "axis", axisPointer: { type: "shadow" } },
      legend: { top: 0, right: 0, textStyle: { fontSize: 12, color: "#64748B" } },
      grid: { left: 48, right: 16, top: 34, bottom: 28 },
      xAxis: {
        type: "category",
        data: data.rows.map((r) => r.name),
        axisLine: { lineStyle: { color: "#E2E8F0" } },
        axisLabel: { color: "#475569", fontSize: 12 },
      },
      yAxis: {
        type: "value",
        name: "万元",
        nameTextStyle: { color: "#94A3B8", fontSize: 11 },
        splitLine: { lineStyle: { color: "#F1F5F9" } },
        axisLabel: { color: "#64748B", fontSize: 11 },
      },
      series: [
        {
          name: data.metricLabel,
          type: "bar",
          data: data.rows.map((r) => r.val),
          barMaxWidth: 28,
          itemStyle: { color: "#1D4ED8", borderRadius: [4, 4, 0, 0] },
        },
        {
          name: "目标值",
          type: "bar",
          data: data.rows.map((r) => r.target),
          barMaxWidth: 28,
          itemStyle: { color: "#CBD5E1", borderRadius: [4, 4, 0, 0] },
        },
      ],
    }),
    [data]
  );

  const lineOption = React.useMemo<EChartsOption>(
    () => ({
      tooltip: { trigger: "axis" },
      grid: { left: 48, right: 20, top: 24, bottom: 28 },
      xAxis: {
        type: "category",
        data: data.trendLabels,
        axisLine: { lineStyle: { color: "#E2E8F0" } },
        axisLabel: { color: "#475569", fontSize: 12 },
      },
      yAxis: {
        type: "value",
        name: "万元",
        splitLine: { lineStyle: { color: "#F1F5F9" } },
        axisLabel: { color: "#64748B", fontSize: 11 },
      },
      series: [
        {
          name: data.metricLabel,
          type: "line",
          smooth: true,
          data: data.trendValues,
          lineStyle: { color: "#1D4ED8", width: 2.5 },
          itemStyle: { color: "#1D4ED8" },
          areaStyle: {
            color: {
              type: "linear",
              x: 0,
              y: 0,
              x2: 0,
              y2: 1,
              colorStops: [
                { offset: 0, color: "rgba(29, 78, 216, 0.22)" },
                { offset: 1, color: "rgba(29, 78, 216, 0.01)" },
              ],
            },
          },
        },
      ],
    }),
    [data]
  );

  const pieOption = React.useMemo<EChartsOption>(
    () => ({
      tooltip: { trigger: "item", formatter: "{b}: {c} 万元 ({d}%)" },
      legend: {
        orient: "vertical",
        right: 16,
        top: "center",
        textStyle: { fontSize: 12, color: "#334155" },
      },
      series: [
        {
          name: data.metricLabel,
          type: "pie",
          radius: ["45%", "72%"],
          center: ["38%", "50%"],
          itemStyle: { borderColor: "#fff", borderWidth: 2 },
          label: { show: false },
          data: data.rows.map((r, i) => ({
            name: r.name,
            value: r.val,
            itemStyle: { color: CHART_COLORS[i % CHART_COLORS.length] },
          })),
        },
      ],
    }),
    [data]
  );

  const views: { key: ChartViewMode; label: string; icon: React.ComponentType<{ className?: string }> }[] = [
    { key: "kpi", label: "KPI 概览", icon: Gauge },
    { key: "bar", label: "柱状图", icon: BarChart3 },
    { key: "line", label: "折线图", icon: LineChart },
    { key: "pie", label: "占比饼图", icon: PieChart },
    { key: "table", label: "明细表", icon: Table2 },
  ];

  return (
    <div className="overflow-hidden rounded-[14px] border border-cb-border bg-cb-surface shadow-cb-sm">
      {/* Header */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-cb-border bg-[#FAFBFD] px-4 py-2.5">
        <div className="flex flex-wrap items-center gap-1.5">
          <QueryCaliber badge="certified" />
          <TrustBadge variant="indigo">
            <Shield className="h-3 w-3" />
            RLS 已生效：华东大区
          </TrustBadge>
          <TrustBadge variant="slate">本地规则摘要 · 明细未出网</TrustBadge>
        </div>
        <div className="flex flex-wrap items-center gap-2 text-[11.5px] text-cb-text-3">
          <span className="tabular">
            {isRecomputing ? "重算中..." : `耗时 1.42s · PG 16`}
          </span>
          <Button
            variant="trace"
            size="xs"
            onClick={() => openTraceDrawer(data.traceId)}
          >
            <Zap className="h-3 w-3" />
            执行链路 · 1.42s（6 步）
          </Button>
        </div>
      </div>

      {/* Body */}
      <div className="flex flex-col gap-3.5 p-4">
        {/* Interpretation Bar — zero-LLM instant recompute */}
        <div className="flex flex-wrap items-center justify-between gap-2.5 rounded-[10px] border border-cb-border bg-cb-bg px-3 py-2.5">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-[12px] font-semibold text-cb-text">
              口径确认
            </span>
            <label className="inline-flex items-center gap-1.5 rounded-[7px] border border-cb-border-strong bg-cb-surface px-2 py-[3px] text-[12px]">
              <span className="text-[11.5px] text-cb-text-3">指标</span>
              <select
                value={metric}
                onChange={(e) =>
                  onChangeParam({ metric: e.target.value as Track1MetricKey })
                }
                className="cursor-pointer bg-transparent font-semibold outline-none"
              >
                <option value="net_rev">净销售额</option>
                <option value="gmv">含税 GMV</option>
              </select>
            </label>

            <button
              type="button"
              onClick={(e) => openMetricPopover(e.currentTarget, data.metricCode)}
              className="inline-flex items-center gap-1 rounded-full border border-cb-primary-border bg-cb-primary-soft px-2.5 py-[3px] text-[11.5px] font-semibold text-cb-primary hover:bg-blue-100"
            >
              <BookOpen className="h-3 w-3" />
              {data.metricLabel} {data.metricVersion} · 查口径
            </button>

            <label className="inline-flex items-center gap-1.5 rounded-[7px] border border-cb-border-strong bg-cb-surface px-2 py-[3px] text-[12px]">
              <span className="text-[11.5px] text-cb-text-3">时间范围</span>
              <select
                value={range}
                onChange={(e) =>
                  onChangeParam({ range: e.target.value as Track1RangeKey })
                }
                className="cursor-pointer bg-transparent font-semibold outline-none"
              >
                <option value="last_month">上月</option>
                <option value="last_3m">近 3 个月</option>
                <option value="q4_ytd">Q4 累计（至今日）</option>
              </select>
            </label>

            <label className="inline-flex items-center gap-1.5 rounded-[7px] border border-cb-border-strong bg-cb-surface px-2 py-[3px] text-[12px]">
              <span className="text-[11.5px] text-cb-text-3">剔除规则</span>
              <select
                value={exclude}
                onChange={(e) =>
                  onChangeParam({ exclude: e.target.value as Track1ExcludeKey })
                }
                className="cursor-pointer bg-transparent font-semibold outline-none"
              >
                <option value="all">全品类</option>
                <option value="no_clearance">剔除清仓特卖品</option>
                <option value="no_sample">剔除测试样品单</option>
              </select>
            </label>

            <label className="inline-flex items-center gap-1.5 rounded-[7px] border border-cb-border-strong bg-cb-surface px-2 py-[3px] text-[12px]">
              <span className="text-[11.5px] text-cb-text-3">拆分维度</span>
              <select
                value={dim}
                onChange={(e) =>
                  onChangeParam({ dim: e.target.value as Track1DimKey })
                }
                className="cursor-pointer bg-transparent font-semibold outline-none"
              >
                <option value="city">按城市</option>
                <option value="category">按产品线</option>
              </select>
            </label>
          </div>

          <button
            type="button"
            key={recomputeFlashKey}
            onClick={() =>
              openTraceDrawer(data.traceId, canViewDevTrace ? "dev" : "biz")
            }
            title="点击查看免 LLM 重算（0 次 LLM 调用）完整链路"
            className={cn(
              "tabular inline-flex cursor-pointer items-center gap-1 rounded-full border border-cb-emerald-border bg-cb-emerald-bg px-2.5 py-[3px] text-[11.5px] font-semibold text-cb-emerald transition hover:bg-emerald-100",
              recomputeFlashKey > 0 && "animate-recompute-flash"
            )}
          >
            ⚡ 已免 LLM 重算 · {data.durationMs}ms · 查看 0-LLM 链路 ↗
          </button>
        </div>

        {/* Summary */}
        <div className="rounded-r-lg border-l-[3px] border-cb-primary bg-cb-bg px-3.5 py-2.5 text-[13px] leading-[1.6] text-cb-text-2">
          {renderBoldText(data.summaryText)}
        </div>

        {/* 5-view Toolbar */}
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="inline-flex flex-wrap gap-0.5 rounded-lg border border-cb-border bg-cb-surface-2 p-[3px]">
            {views.map((v) => {
              const Icon = v.icon;
              const active = viewMode === v.key;
              return (
                <button
                  key={v.key}
                  type="button"
                  onClick={() => setViewMode(v.key)}
                  className={cn(
                    "inline-flex items-center gap-1 rounded-md px-2.5 py-1 text-[12px] font-medium transition",
                    active
                      ? "bg-cb-surface font-semibold text-cb-primary shadow-sm"
                      : "text-cb-text-3 hover:text-cb-text"
                  )}
                >
                  <Icon className="h-3.5 w-3.5" />
                  {v.label}
                </button>
              );
            })}
          </div>
          <span className="text-[11.5px] text-cb-text-3">
            切换视图即时生效 · 所有数值启用 tabular-nums
          </span>
        </div>

        {/* Visualization Stage */}
        <div className="rounded-[10px] border border-cb-border bg-cb-surface p-3.5">
          {viewMode === "kpi" && (
            <div className="grid grid-cols-2 gap-2.5 lg:grid-cols-4">
              <div className="rounded-[10px] border border-cb-border bg-[#FAFBFD] p-3">
                <div className="text-[12px] text-cb-text-3">
                  {data.metricLabel}合计
                </div>
                <div className="tabular mt-1 text-[22px] font-bold text-cb-text">
                  {formatNumber(data.totalVal, 1)}
                  <span className="ml-1 text-[12px] font-normal text-cb-text-3">
                    万元
                  </span>
                </div>
                <div className="mt-1 text-[11.5px] text-cb-emerald">
                  ▲ 同比 +{data.avgYoy}%
                </div>
              </div>
              <div className="rounded-[10px] border border-cb-border bg-[#FAFBFD] p-3">
                <div className="text-[12px] text-cb-text-3">目标值合计</div>
                <div className="tabular mt-1 text-[22px] font-bold text-cb-text">
                  {formatNumber(data.totalTarget, 1)}
                  <span className="ml-1 text-[12px] font-normal text-cb-text-3">
                    万元
                  </span>
                </div>
                <div className="mt-1 text-[11.5px] text-cb-text-3">
                  {data.rangeLabel}
                </div>
              </div>
              <div className="rounded-[10px] border border-cb-border bg-[#FAFBFD] p-3">
                <div className="text-[12px] text-cb-text-3">综合目标达成率</div>
                <div className="tabular mt-1 text-[22px] font-bold text-cb-emerald">
                  {data.totalAchievePct}%
                </div>
                <div className="mt-1 text-[11.5px] text-cb-text-3">
                  {data.excludeLabel}
                </div>
              </div>
              <div className="rounded-[10px] border border-cb-border bg-[#FAFBFD] p-3">
                <div className="text-[12px] text-cb-text-3">Top 1 {data.dimLabel}</div>
                <div className="mt-1 text-[20px] font-bold text-cb-text">
                  {data.rows[0]?.name}
                </div>
                <div className="tabular mt-1 text-[11.5px] text-cb-primary">
                  贡献 {formatNumber(data.rows[0]?.val ?? 0, 1)} 万元
                </div>
              </div>
            </div>
          )}
          {viewMode === "bar" && <EChartsBox option={barOption} height={245} />}
          {viewMode === "line" && <EChartsBox option={lineOption} height={245} />}
          {viewMode === "pie" && <EChartsBox option={pieOption} height={245} />}
          {viewMode === "table" && (
            <Track1DetailTable
              rows={data.rows}
              dimLabel={data.dimLabel}
              metricLabel={data.metricLabel}
            />
          )}
        </div>

        {/* SQL Provenance Collapsible — strictly privileged dev/admin/audit roles only */}
        {canViewDevTrace ? (
          <div className="overflow-hidden rounded-lg border border-cb-border">
            <button
              type="button"
              onClick={() => setSqlOpen((o) => !o)}
              className="flex w-full items-center justify-between bg-cb-bg px-3 py-2 text-[12px] font-medium text-cb-text-2 hover:bg-cb-surface-2"
            >
              <span className="inline-flex items-center gap-1.5">
                <Code2 className="h-3.5 w-3.5 text-cb-indigo" />
                SQL 溯源预览（已高亮 AST 自动注入的 RLS / BR 默认过滤行）
              </span>
              <ChevronDown
                className={cn(
                  "h-3.5 w-3.5 text-cb-text-3 transition-transform",
                  sqlOpen && "rotate-180"
                )}
              />
            </button>
            {sqlOpen && (
              <div className="relative bg-slate-900 p-2">
                <button
                  type="button"
                  onClick={() => copyText(data.sql, "已复制 SQL 到剪贴板")}
                  className="absolute right-3 top-3 inline-flex items-center gap-1 rounded bg-slate-700 px-2 py-1 text-[11px] text-slate-200 hover:bg-slate-600"
                >
                  <Copy className="h-3 w-3" />
                  复制 SQL
                </button>
                <SqlCodeBlock sql={data.sql} className="rounded-none p-2" />
              </div>
            )}
          </div>
        ) : (
          <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-cb-border bg-cb-bg px-3 py-2 text-[12px] text-cb-text-2">
            <span className="inline-flex items-center gap-1.5">
              <Shield className="h-3.5 w-3.5 text-cb-indigo" />
              认证口径溯源：<strong>{data.metricLabel} {data.metricVersion}</strong>（{data.rangeLabel} · {data.excludeLabel} · 按{data.dimLabel}）
            </span>
            <span className="text-[11px] text-cb-text-4">
              SQL 与物理表名仅研发/管理员可见
            </span>
          </div>
        )}
      </div>

      {/* Footer */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-t border-cb-border bg-[#FAFBFD] px-4 py-2.5">
        <div className="flex items-center gap-1.5">
          <button
            type="button"
            onClick={onVoteUp}
            className={cn(
              "inline-flex items-center gap-1 rounded-md border px-2.5 py-1 text-[12px] transition",
              feedbackState === "up"
                ? "border-cb-emerald-border bg-cb-emerald-bg font-semibold text-cb-emerald"
                : "border-cb-border bg-cb-surface text-cb-text-3 hover:text-cb-text"
            )}
          >
            <ThumbsUp className="h-3.5 w-3.5" />
            准确有用
          </button>
          <button
            type="button"
            onClick={onOpenFeedback}
            className={cn(
              "inline-flex items-center gap-1 rounded-md border px-2.5 py-1 text-[12px] transition",
              feedbackState === "down"
                ? "border-cb-rose-border bg-cb-rose-bg font-semibold text-cb-rose"
                : "border-cb-border bg-cb-surface text-cb-text-3 hover:text-cb-text"
            )}
          >
            <ThumbsDown className="h-3.5 w-3.5" />
            结果有误 / 点踩
          </button>
        </div>
        <div className="flex items-center gap-2 text-[11.5px] text-cb-text-3">
          <span>
            trace_id:{" "}
            <code className="font-mono text-cb-indigo">{data.traceId}</code>
          </span>
          <Button
            variant="ghost"
            size="xs"
            onClick={() => openTraceDrawer(data.traceId)}
          >
            查看完整执行链路 ↗
          </Button>
        </div>
      </div>
    </div>
  );
}
