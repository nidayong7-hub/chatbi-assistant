"use client";

import * as React from "react";
import type { EChartsOption } from "echarts";
import { Zap } from "lucide-react";
import { useApp } from "@/components/providers/app-provider";
import { TrustBadge } from "@/components/shared/trust-badge";
import { Button } from "@/components/ui/button";
import { EChartsBox } from "@/components/shared/echarts-box";
import { EVAL_TREND_DATA } from "@/lib/mock-data";

export default function EvaluationPage() {
  const { evalFeedbacks, updateFeedbackStatus, openTraceDrawer, toast } =
    useApp();

  const pendingCount = evalFeedbacks.filter((f) => f.status === "待复核").length;

  const trendOption = React.useMemo<EChartsOption>(
    () => ({
      tooltip: { trigger: "axis" },
      legend: { top: 0, right: 0, textStyle: { fontSize: 12, color: "#64748B" } },
      grid: { left: 44, right: 20, top: 34, bottom: 26 },
      xAxis: {
        type: "category",
        data: EVAL_TREND_DATA.weeks,
        axisLine: { lineStyle: { color: "#E2E8F0" } },
        axisLabel: { color: "#475569", fontSize: 12 },
      },
      yAxis: {
        type: "value",
        min: 60,
        max: 100,
        axisLabel: { formatter: "{value}%", color: "#64748B", fontSize: 11 },
        splitLine: { lineStyle: { color: "#F1F5F9" } },
      },
      series: [
        {
          name: "AST 安全首次通过率",
          type: "line",
          smooth: true,
          data: EVAL_TREND_DATA.astPass,
          lineStyle: { color: "#047857", width: 2.5 },
          itemStyle: { color: "#047857" },
        },
        {
          name: "全量问数准确率",
          type: "line",
          smooth: true,
          data: EVAL_TREND_DATA.accuracy,
          lineStyle: { color: "#1D4ED8", width: 2.5 },
          itemStyle: { color: "#1D4ED8" },
        },
        {
          name: "Track 1 语义覆盖率",
          type: "line",
          smooth: true,
          data: EVAL_TREND_DATA.track1Coverage,
          lineStyle: { color: "#7C3AED", width: 2, type: "dashed" },
          itemStyle: { color: "#7C3AED" },
        },
      ],
    }),
    []
  );

  return (
    <div className="flex-1 overflow-y-auto px-5 py-5 sm:px-6">
      <div className="mx-auto max-w-[1280px] space-y-4">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <h1 className="text-[19px] font-bold tracking-tight text-cb-text">
              问数质量评测看板
            </h1>
            <p className="mt-1 text-[13px] text-cb-text-3">
              追踪 Track 1 口径覆盖率、AST 安全通过率、SQL 自修复成功率与用户点踩反馈闭环。
            </p>
          </div>
          <TrustBadge variant="emerald">Golden Set v1.4 · 120 条用例</TrustBadge>
        </div>

        <div className="grid grid-cols-2 gap-2.5 lg:grid-cols-4">
          <div className="rounded-[10px] border border-cb-border bg-cb-surface p-3.5">
            <div className="text-[12px] text-cb-text-3">Track 1 已认证命中率</div>
            <div className="tabular mt-1 text-[21px] font-bold text-cb-text">
              82.4%
            </div>
            <div className="mt-0.5 text-[11.5px] font-semibold text-cb-emerald">
              ▲ +3.1% · 目标 75–85%
            </div>
          </div>
          <div className="rounded-[10px] border border-cb-border bg-cb-surface p-3.5">
            <div className="text-[12px] text-cb-text-3">AST 安全首次通过率</div>
            <div className="tabular mt-1 text-[21px] font-bold text-cb-text">
              96.8%
            </div>
            <div className="mt-0.5 text-[11.5px] font-semibold text-cb-emerald">
              0 次越权泄露
            </div>
          </div>
          <div className="rounded-[10px] border border-cb-border bg-cb-surface p-3.5">
            <div className="text-[12px] text-cb-text-3">
              受控 SQL 自修复成功率
            </div>
            <div className="tabular mt-1 text-[21px] font-bold text-cb-text">
              88.9%
            </div>
            <div className="mt-0.5 text-[11.5px] text-cb-amber">
              最多 2 次重试上限
            </div>
          </div>
          <div className="rounded-[10px] border border-cb-border bg-cb-surface p-3.5">
            <div className="text-[12px] text-cb-text-3">
              免 LLM 重算平均耗时
            </div>
            <div className="tabular mt-1 text-[21px] font-bold text-cb-text">
              44 ms
            </div>
            <div className="mt-0.5 text-[11.5px] text-cb-primary">
              节省 38% LLM Token
            </div>
          </div>
        </div>

        <div className="rounded-[14px] border border-cb-border bg-cb-surface p-4 shadow-cb-xs">
          <div className="mb-2 text-[14px] font-semibold text-cb-text">
            近 6 周问数准确率与 Track 1 覆盖率趋势
          </div>
          <EChartsBox option={trendOption} height={225} />
        </div>

        <div className="rounded-[14px] border border-cb-border bg-cb-surface p-4 shadow-cb-xs">
          <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
            <div className="text-[14px] font-semibold text-cb-text">
              点踩反馈待处理队列（支持一键直达对应执行链路）
            </div>
            <TrustBadge variant="amber">{pendingCount} 条待复核</TrustBadge>
          </div>

          <div className="overflow-x-auto rounded-lg border border-cb-border">
            <table className="w-full border-collapse text-[12.5px]">
              <thead>
                <tr className="bg-cb-bg text-left text-cb-text-3">
                  <th className="px-3 py-2 font-semibold">时间 / 用户</th>
                  <th className="px-3 py-2 font-semibold">问题</th>
                  <th className="px-3 py-2 font-semibold">问题标签</th>
                  <th className="px-3 py-2 font-semibold">补充说明</th>
                  <th className="px-3 py-2 font-semibold">处理状态</th>
                  <th className="px-3 py-2 text-right font-semibold">操作</th>
                </tr>
              </thead>
              <tbody>
                {evalFeedbacks.map((fb) => (
                  <tr
                    key={fb.id}
                    className="border-t border-slate-100 hover:bg-[#F8FAFF]"
                  >
                    <td className="whitespace-nowrap px-3 py-2.5">
                      <div className="font-medium text-cb-text">{fb.user}</div>
                      <div className="tabular text-[11px] text-cb-text-4">
                        {fb.time}
                      </div>
                    </td>
                    <td className="px-3 py-2.5 font-medium text-cb-text">
                      {fb.query}
                    </td>
                    <td className="px-3 py-2.5">
                      <div className="flex flex-wrap gap-1">
                        {fb.tags.map((tag) => (
                          <TrustBadge key={tag} variant="rose">
                            {tag}
                          </TrustBadge>
                        ))}
                      </div>
                    </td>
                    <td className="max-w-[260px] px-3 py-2.5 text-cb-text-2">
                      {fb.note}
                    </td>
                    <td className="px-3 py-2.5">
                      <TrustBadge
                        variant={
                          fb.status === "待复核"
                            ? "amber"
                            : fb.status === "已晋升 Golden SQL"
                            ? "emerald"
                            : "indigo"
                        }
                      >
                        {fb.status}
                      </TrustBadge>
                    </td>
                    <td className="px-3 py-2.5 text-right">
                      <div className="flex justify-end gap-1.5">
                        <Button
                          variant="trace"
                          size="xs"
                          onClick={() => openTraceDrawer(fb.traceId)}
                        >
                          <Zap className="h-3 w-3" />
                          执行链路
                        </Button>
                        {fb.status === "待复核" && (
                          <Button
                            variant="outline"
                            size="xs"
                            onClick={() => {
                              updateFeedbackStatus(fb.id, "已晋升 Golden SQL");
                              toast("已标记晋升至标准问答 Golden SQL 候选池");
                            }}
                          >
                            晋升用例
                          </Button>
                        )}
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      </div>
    </div>
  );
}
