"use client";
import { useState } from "react";
import type { EChartsOption } from "echarts";
import type { ChartSpec } from "@/types/contracts";
import { EChartsBox } from "./echarts-box";

export type Comparison = {
  kind: string;
  base_start: string;
  base_end: string;
  base_value: number | null;
  change: number | null;
  reason?: string;
  points?: boolean;
};
export type ChartData = {
  columns: string[];
  column_types?: string[];
  rows: unknown[][];
  chart_spec?: ChartSpec | null;
  comparisons?: Comparison[];
  point_refs?: (string | null)[];
  truncated?: boolean;
};
export const display = (v: unknown) =>
  v == null
    ? "—"
    : typeof v === "number"
      ? v.toLocaleString("zh-CN", { maximumFractionDigits: 8 })
      : String(v);
export function delta(c: Comparison) {
  if (c.change == null) return "—";
  const n = c.change * (c.points ? 1 : 100);
  return (
    (n > 0 ? "+" : "") + Number(n.toFixed(2)) + (c.points ? " 个百分点" : "%")
  );
}
const numeric = (v: unknown) =>
  typeof v === "number"
    ? Number.isFinite(v)
    : typeof v === "string" &&
      /^-?\d+(\.\d+)?$/.test(v) &&
      Number.isFinite(Number(v));
export function ChartRenderer({
  data,
  unit,
  onPoint,
  height = 235,
  table,
  onToggle,
}: {
  data: ChartData;
  unit?: string | null;
  onPoint?: (ref: string) => void;
  height?: number;
  table?: boolean;
  onToggle?: () => void;
}) {
  const [local, setLocal] = useState(false);
  const { columns, rows, chart_spec: spec, point_refs: refs } = data;
  if (!rows.length)
    return (
      <p className="py-8 text-center text-slate-500">当前可见范围内暂无数据</p>
    );
  const kind = spec?.chart_type ?? "table",
    x = columns.indexOf(spec?.x_field ?? ""),
    ys = (Array.isArray(spec?.y_fields) ? spec.y_fields : []).map((y) =>
      columns.indexOf(y),
    );
  const valid =
    ys.length > 0 &&
    ys.every(
      (y) =>
        y >= 0 &&
        rows.every((r) => numeric(r[y]) || (kind === "line" && r[y] == null)),
    ) &&
    new Set(columns).size === columns.length &&
    rows.every((r) => r.length === columns.length);
  const kpi = valid && kind === "kpi" && rows.length === 1 && ys.length === 1;
  const pie =
    kind === "pie" &&
    ys.length === 1 &&
    !data.truncated &&
    rows.every((r) => Number(r[ys[0]]) >= 0) &&
    rows.some((r) => Number(r[ys[0]]) > 0);
  const graph =
    valid &&
    x >= 0 &&
    !ys.includes(x) &&
    (pie ||
      kind === "bar" ||
      (kind === "line" &&
        rows.every((r, i) => !i || String(rows[i - 1][x]) <= String(r[x]))));
  const draw = (graph || kpi) && !(table ?? local);
  const labels = rows.map((r) => String(r[x] ?? "—"));
  const bar = kind === "bar";
  const colors = ["#2563eb", "#0d9488", "#818cf8", "#e9a43d", "#c65f83"];
  const cat = {
    type: "category" as const,
    data: labels,
    inverse: bar,
    axisLabel: { width: 110, overflow: "truncate" as const },
  };
  const val = {
    type: "value" as const,
    splitLine: { lineStyle: { color: "#e2e8f0", type: "dashed" as const } },
  };
  const option: EChartsOption = {
    color: colors,
    tooltip: { renderMode: "richText", trigger: pie ? "item" : "axis" },
    legend: { show: pie || ys.length > 1, bottom: 0 },
    ...(pie
      ? {
          series: [
            {
              type: "pie",
              radius: ["47%", "72%"],
              center: ["50%", "44%"],
              label: { formatter: "{b} {d}%" },
              data: rows.map((r, i) => ({
                name: labels[i],
                value: Number(r[ys[0]]),
              })),
            },
          ],
        }
      : {
          grid: {
            left: 8,
            right: 28,
            top: 18,
            bottom: ys.length > 1 ? 32 : 8,
            containLabel: true,
          },
          xAxis: bar ? val : cat,
          yAxis: bar ? cat : val,
          series: ys.map((y) => ({
            name: columns[y],
            type: bar ? ("bar" as const) : ("line" as const),
            barMaxWidth: 18,
            areaStyle: bar ? undefined : { opacity: 0.08 },
            symbolSize: 7,
            data: rows.map((r) => (r[y] == null ? null : Number(r[y]))),
          })),
        }),
  };
  function select(i: number) {
    const ref = refs?.[i];
    if (ref) onPoint?.(ref);
  }
  return (
    <div className="min-w-0 text-[13px]">
      {!onToggle && (graph || kpi) && (
        <button
          className="mb-1 text-xs text-blue-700"
          onClick={() => setLocal(!local)}
        >
          {local ? "查看图形" : "查看表格"}
        </button>
      )}
      {draw ? (
        kpi ? (
          <div>
            <b className="text-[32px] font-semibold tracking-tight">
              {display(rows[0][ys[0]])}
            </b>
            　{unit}
          </div>
        ) : (
          <EChartsBox
            option={option}
            height={height}
            onPoint={onPoint ? select : undefined}
          />
        )
      ) : (
        <>
          {!graph && !kpi && kind !== "table" && (
            <small>数据与图型不兼容，已显示表格</small>
          )}
          <div className="max-h-96 overflow-auto">
            <table className="w-full text-right">
              <thead>
                <tr>
                  {columns.map((v, i) => (
                    <th key={i} className="bg-slate-50 p-2 first:text-left">
                      {v}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {rows.map((r, i) => (
                  <tr key={i} className="border-b border-slate-100">
                    {r.map((v, j) => (
                      <td key={j} className="p-2 first:text-left">
                        {!j && onPoint && refs?.[i] ? (
                          <button
                            className="text-blue-700"
                            onClick={() => select(i)}
                          >
                            {display(v)}
                          </button>
                        ) : (
                          display(v)
                        )}
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
      <div className="flex flex-wrap gap-3 text-xs text-slate-500">
        {data.comparisons?.map((c) => (
          <span
            key={c.kind}
            tabIndex={0}
            title={
              c.base_start +
              " 至 " +
              c.base_end +
              " · " +
              display(c.base_value) +
              " " +
              (c.reason ?? "")
            }
          >
            {c.kind === "yoy" ? "同比" : "环比"}{" "}
            <b
              className={
                (c.change ?? 0) < 0 ? "text-rose-700" : "text-emerald-700"
              }
            >
              {delta(c)}
            </b>
          </span>
        ))}
      </div>
    </div>
  );
}
