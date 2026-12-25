"use client";

import * as React from "react";
import { AlertTriangle, BarChart3, ChevronDown, Code2, Table2, Zap } from "lucide-react";
import type { EChartsOption } from "echarts";
import { TrustBadge } from "@/components/shared/trust-badge";
import { Button } from "@/components/ui/button";
import { EChartsBox } from "@/components/shared/echarts-box";
import { SqlCodeBlock } from "@/components/shared/sql-viewer";
import { useApp } from "@/components/providers/app-provider";
import { TRACK2_ROWS } from "@/lib/mock-data";
import { cn, formatInt } from "@/lib/utils";

const TRACK2_SQL = `SELECT store_name, city, promo_date, ROUND(gmv_amount, 2) AS gmv_amount,
  TRY_CAST(REPLACE(discount_rate_raw, '%', '') AS DOUBLE) / 100.0 AS discount_rate,
  return_rate
FROM sandbox_u1024."upload_q4_sales"
WHERE TRY_CAST(REPLACE(discount_rate_raw, '%', '') AS DOUBLE) > 25.0
  AND return_rate > 0.08
ORDER BY return_rate DESC
LIMIT 1000; /* [AST Forced Row Cap · truncated=true] */`;

export function Track2ResultCard() {
  const { canViewDevTrace, openTraceDrawer } = useApp();
  const [view, setView] = React.useState<"table" | "bar">("table");
  const [sqlOpen, setSqlOpen] = React.useState(false);

  const barOption = React.useMemo<EChartsOption>(
    () => ({
      tooltip: { trigger: "axis", axisPointer: { type: "shadow" } },
      grid: { left: 132, right: 28, top: 18, bottom: 26 },
      xAxis: {
        type: "value",
        name: "退单率(%)",
        axisLabel: { color: "#64748B", fontSize: 11 },
        splitLine: { lineStyle: { color: "#F1F5F9" } },
      },
      yAxis: {
        type: "category",
        data: [...TRACK2_ROWS].reverse().map((r) => r.store),
        axisLabel: { color: "#334155", fontSize: 12 },
      },
      series: [
        {
          name: "退单率(%)",
          type: "bar",
          data: [...TRACK2_ROWS].reverse().map((r) => r.ret),
          barMaxWidth: 20,
          itemStyle: { color: "#D97706", borderRadius: [0, 4, 4, 0] },
        },
      ],
    }),
    []
  );

  return (
    <div className="overflow-hidden rounded-[14px] border border-cb-border bg-cb-surface shadow-cb-sm">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-cb-border bg-[#FAFBFD] px-4 py-2.5">
        <div className="flex flex-wrap items-center gap-1.5">
          <TrustBadge variant="amber">⚠ 探索性口径 · Track 2 (DuckDB)</TrustBadge>
          <TrustBadge variant="indigo">含 1 次 SQL 自修复</TrustBadge>
          <TrustBadge variant="slate">明细 0 出网</TrustBadge>
        </div>
        <Button
          variant="trace"
          size="xs"
          onClick={() => openTraceDrawer("tr_20251225_74c2e")}
        >
          <Zap className="h-3 w-3" />
          查看自修复链路 · 2.18s（7 步）
        </Button>
      </div>

      <div className="flex flex-col gap-3 p-4">
        {/* Amber LIMIT Truncation Banner */}
        <div className="flex items-start gap-2 rounded-lg border border-cb-amber-border bg-cb-amber-bg px-3 py-2 text-[12.5px] leading-relaxed text-amber-900">
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-cb-amber" />
          <div>
            <strong>LIMIT 1000 截断告警：</strong>本次查询实际命中{" "}
            <strong className="tabular">2,348</strong> 行，已按安全上限截断返回前{" "}
            <strong className="tabular">1,000</strong>{" "}
            行（下方预览前 6 条异常样本）。<strong>请勿直接对截断结果求和</strong>
            ，如需全量汇总请添加聚合维度或筛选条件。
          </div>
        </div>

        <div className="flex items-center justify-between gap-2">
          <div className="inline-flex rounded-lg border border-cb-border bg-cb-surface-2 p-[3px]">
            <button
              type="button"
              onClick={() => setView("table")}
              className={cn(
                "inline-flex items-center gap-1 rounded-md px-2.5 py-1 text-[12px] font-medium",
                view === "table"
                  ? "bg-cb-surface font-semibold text-cb-primary shadow-sm"
                  : "text-cb-text-3"
              )}
            >
              <Table2 className="h-3.5 w-3.5" />
              明细样本表
            </button>
            <button
              type="button"
              onClick={() => setView("bar")}
              className={cn(
                "inline-flex items-center gap-1 rounded-md px-2.5 py-1 text-[12px] font-medium",
                view === "bar"
                  ? "bg-cb-surface font-semibold text-cb-primary shadow-sm"
                  : "text-cb-text-3"
              )}
            >
              <BarChart3 className="h-3.5 w-3.5" />
              退单率横向柱图
            </button>
          </div>
          <span className="text-[11.5px] text-cb-text-3">
            已自动修复 VARCHAR(%) → DOUBLE 类型转换
          </span>
        </div>

        {view === "table" ? (
          <div className="overflow-x-auto rounded-lg border border-cb-border">
            <table className="w-full border-collapse text-[12.5px]">
              <thead>
                <tr className="bg-cb-bg text-cb-text-3">
                  <th className="px-3 py-2 text-left font-semibold">门店名称</th>
                  <th className="px-3 py-2 text-left font-semibold">城市</th>
                  <th className="px-3 py-2 text-left font-semibold">促销日期</th>
                  <th className="px-3 py-2 text-right font-semibold">
                    促销成交额(元)
                  </th>
                  <th className="px-3 py-2 text-right font-semibold">折扣率</th>
                  <th className="px-3 py-2 text-right font-semibold">退单率</th>
                </tr>
              </thead>
              <tbody>
                {TRACK2_ROWS.map((r) => (
                  <tr
                    key={r.store}
                    className="border-t border-slate-100 hover:bg-[#F8FAFF]"
                  >
                    <td className="px-3 py-2 font-medium text-cb-text">
                      {r.store}
                    </td>
                    <td className="px-3 py-2 text-cb-text-2">{r.city}</td>
                    <td className="tabular px-3 py-2 font-mono text-[12px] text-cb-text-3">
                      {r.date}
                    </td>
                    <td className="tabular px-3 py-2 text-right text-cb-text">
                      {formatInt(r.gmv)}
                    </td>
                    <td className="tabular px-3 py-2 text-right font-semibold text-cb-amber">
                      {r.discount.toFixed(1)}%
                    </td>
                    <td className="tabular px-3 py-2 text-right font-semibold text-cb-rose">
                      {r.ret.toFixed(1)}%
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <div className="rounded-lg border border-cb-border bg-cb-surface p-3">
            <EChartsBox option={barOption} height={220} />
          </div>
        )}

        {canViewDevTrace ? (
          <div className="overflow-hidden rounded-lg border border-cb-border">
            <button
              type="button"
              onClick={() => setSqlOpen((o) => !o)}
              className="flex w-full items-center justify-between bg-cb-bg px-3 py-2 text-[12px] font-medium text-cb-text-2 hover:bg-cb-surface-2"
            >
              <span className="inline-flex items-center gap-1.5">
                <Code2 className="h-3.5 w-3.5 text-cb-indigo" />
                SQL 溯源预览（含自修复后 DuckDB 方言与 LIMIT 1000）
              </span>
              <ChevronDown
                className={cn(
                  "h-3.5 w-3.5 transition-transform",
                  sqlOpen && "rotate-180"
                )}
              />
            </button>
            {sqlOpen && (
              <SqlCodeBlock sql={TRACK2_SQL} className="rounded-none" />
            )}
          </div>
        ) : (
          <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-cb-border bg-cb-bg px-3 py-2 text-[12px] text-cb-text-2">
            <span>探索性沙箱查询 · 已按安全上限保护（明细 0 出网）</span>
            <span className="text-[11px] text-cb-text-4">
              SQL 与物理表名仅研发/管理员可见
            </span>
          </div>
        )}
      </div>
    </div>
  );
}
