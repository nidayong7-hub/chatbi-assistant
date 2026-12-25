"use client";

import * as React from "react";
import { ChevronDown, Copy, Zap } from "lucide-react";
import {
  Sheet,
  SheetContent,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/dialog-sheet";
import { Button } from "@/components/ui/button";
import { TrustBadge } from "@/components/shared/trust-badge";
import { SqlDiffView } from "@/components/shared/sql-viewer";
import { useApp } from "@/components/providers/app-provider";
import { cn } from "@/lib/utils";
import type { TraceStatus } from "@/types/contracts";

function statusBadgeVariant(status: TraceStatus) {
  if (status === "success") return "emerald" as const;
  if (status === "repaired") return "amber" as const;
  return "rose" as const;
}

export function AgentTraceSheet() {
  const { traceDrawerId, traces, openTraceDrawer, closeTraceDrawer, copyText } =
    useApp();
  const [viewMode, setViewMode] = React.useState<"biz" | "dev">("biz");
  const [openSteps, setOpenSteps] = React.useState<Set<number>>(
    () => new Set([3, 4, 5])
  );

  const trace = traceDrawerId ? traces[traceDrawerId] ?? null : null;

  React.useEffect(() => {
    if (trace) {
      const defaults = new Set<number>();
      trace.steps.forEach((s) => {
        if (s.status !== "ok" || s.sqlDiff || s.num === 4) {
          defaults.add(s.num);
        }
      });
      if (defaults.size === 0 && trace.steps[0]) defaults.add(trace.steps[0].num);
      setOpenSteps(defaults);
    }
  }, [trace]);

  const toggleStep = (num: number) => {
    setOpenSteps((prev) => {
      const next = new Set(prev);
      if (next.has(num)) next.delete(num);
      else next.add(num);
      return next;
    });
  };

  return (
    <Sheet
      open={Boolean(traceDrawerId)}
      onOpenChange={(open) => !open && closeTraceDrawer()}
    >
      <SheetContent widthClass="w-[780px]" aria-describedby={undefined}>
        <SheetHeader>
          <SheetTitle className="flex items-center gap-1.5 text-[15px] font-bold text-cb-text">
            <Zap className="h-4 w-4 text-cb-purple" />
            智能体执行链路追踪 (Agent Trace)
          </SheetTitle>
          {trace && (
            <>
              <button
                type="button"
                onClick={() => copyText(trace.id, `已复制 ${trace.id}`)}
                title="点击复制 trace_id"
                className="inline-flex items-center gap-1 rounded-full border border-cb-border bg-cb-surface-2 px-2 py-[2px] font-mono text-[11.5px] font-medium text-slate-600 hover:border-cb-border-strong"
              >
                {trace.id}
                <Copy className="h-3 w-3" />
              </button>
              <TrustBadge variant={statusBadgeVariant(trace.status)}>
                {trace.statusLabel}
              </TrustBadge>
            </>
          )}
          <div className="ml-auto inline-flex rounded-lg border border-cb-border bg-cb-surface-2 p-[3px]">
            <button
              type="button"
              onClick={() => setViewMode("biz")}
              className={cn(
                "rounded-md px-2.5 py-1 text-[12px] font-medium transition",
                viewMode === "biz"
                  ? "bg-cb-surface font-semibold text-cb-primary shadow-sm"
                  : "text-cb-text-3 hover:text-cb-text"
              )}
            >
              业务/分析师视图
            </button>
            <button
              type="button"
              onClick={() => setViewMode("dev")}
              className={cn(
                "rounded-md px-2.5 py-1 text-[12px] font-medium transition",
                viewMode === "dev"
                  ? "bg-cb-surface font-semibold text-cb-primary shadow-sm"
                  : "text-cb-text-3 hover:text-cb-text"
              )}
            >
              完整研发排错视图
            </button>
          </div>
        </SheetHeader>

        <div className="flex-1 overflow-y-auto bg-cb-bg p-4 sm:px-[18px]">
          {!trace ? (
            <div className="py-12 text-center text-[13px] text-cb-text-3">
              未找到对应执行链路记录
            </div>
          ) : (
            <>
              {/* Query Caption */}
              <div className="mb-3 rounded-[10px] border border-cb-border bg-cb-surface px-3.5 py-2.5">
                <div className="text-[11px] font-medium text-cb-text-4">
                  提问内容 · {trace.user} · {trace.time}
                </div>
                <div className="mt-0.5 text-[13.5px] font-semibold text-cb-text">
                  {trace.query}
                </div>
              </div>

              {/* Overview Stats */}
              <div className="mb-3.5 grid grid-cols-2 gap-2 rounded-[10px] border border-cb-border bg-cb-surface p-3 sm:grid-cols-3 lg:grid-cols-6">
                <div>
                  <div className="text-[11px] text-cb-text-4">执行轨道</div>
                  <div className="mt-0.5 text-[12.5px] font-bold text-cb-text">
                    {trace.track}
                  </div>
                </div>
                <div>
                  <div className="text-[11px] text-cb-text-4">总耗时</div>
                  <div className="tabular mt-0.5 text-[13.5px] font-bold text-cb-text">
                    {(trace.totalMs / 1000).toFixed(2)}s
                  </div>
                </div>
                <div>
                  <div className="text-[11px] text-cb-text-4">Token 用量</div>
                  <div className="tabular mt-0.5 text-[12.5px] font-bold text-cb-text">
                    {viewMode === "dev"
                      ? `${trace.tokensIn} / ${trace.tokensOut}`
                      : "已受控"}
                  </div>
                </div>
                <div>
                  <div className="text-[11px] text-cb-text-4">Egress DLP</div>
                  <div className="mt-0.5 text-[12px] font-semibold text-cb-emerald">
                    {trace.dlpCount}
                  </div>
                </div>
                <div>
                  <div className="text-[11px] text-cb-text-4">RLS 锚点</div>
                  <div className="mt-0.5 truncate font-mono text-[11.5px] font-semibold text-cb-indigo">
                    {trace.rlsSummary}
                  </div>
                </div>
                <div>
                  <div className="text-[11px] text-cb-text-4">返回行数</div>
                  <div className="tabular mt-0.5 text-[12px] font-bold text-cb-text">
                    {trace.rowsReturned}
                  </div>
                </div>
              </div>

              {/* Waterfall Timeline */}
              <div className="mb-2 flex items-center justify-between text-[12px] text-cb-text-3">
                <span className="font-semibold text-cb-text-2">
                  步骤级瀑布时间轴（Waterfall · {trace.steps.length} 步）
                </span>
                <span className="tabular font-mono text-[11px]">
                  0ms — {trace.totalMs}ms
                </span>
              </div>

              <div className="flex flex-col gap-2">
                {trace.steps.map((step) => {
                  const isOpen = openSteps.has(step.num);
                  const leftPct = Math.min(
                    96,
                    Math.max(0, (step.start / Math.max(trace.totalMs, 1)) * 100)
                  );
                  const widthPct = Math.max(
                    2.5,
                    (step.dur / Math.max(trace.totalMs, 1)) * 100
                  );
                  return (
                    <div
                      key={step.num}
                      className={cn(
                        "overflow-hidden rounded-[10px] border bg-cb-surface transition",
                        isOpen
                          ? "border-cb-primary-border shadow-cb-xs"
                          : "border-cb-border",
                        step.status === "repair" &&
                          "border-l-[3px] border-l-amber-600",
                        step.status === "blocked" &&
                          "border-l-[3px] border-l-rose-600"
                      )}
                    >
                      <button
                        type="button"
                        onClick={() => toggleStep(step.num)}
                        className="grid w-full grid-cols-[180px_1fr_64px] items-center gap-3 px-3.5 py-2.5 text-left hover:bg-[#F8FAFF] sm:grid-cols-[235px_1fr_76px]"
                      >
                        <div className="flex min-w-0 items-center gap-2">
                          <span
                            className="grid h-[22px] w-[22px] shrink-0 place-items-center rounded-md text-[11px] font-bold text-white"
                            style={{ backgroundColor: step.color }}
                          >
                            {step.num}
                          </span>
                          <span className="truncate text-[12.5px] font-semibold text-cb-text">
                            {step.name}
                          </span>
                        </div>

                        <div className="relative h-[18px] overflow-hidden rounded-[5px] bg-cb-surface-2">
                          <div
                            className="absolute top-[3px] h-3 rounded-[3px]"
                            style={{
                              left: `${leftPct}%`,
                              width: `${Math.min(widthPct, 100 - leftPct)}%`,
                              backgroundColor: step.color,
                            }}
                          />
                        </div>

                        <div className="tabular flex items-center justify-end gap-1 text-[12px] font-semibold text-cb-text-2">
                          {step.dur}ms
                          <ChevronDown
                            className={cn(
                              "h-3.5 w-3.5 text-cb-text-4 transition-transform",
                              isOpen && "rotate-180"
                            )}
                          />
                        </div>
                      </button>

                      {isOpen && (
                        <div className="border-t border-slate-100 bg-[#FAFBFD] px-3.5 py-3 text-[12.5px] text-cb-text-2">
                          <p className="mb-2.5 leading-relaxed">
                            {step.bizSummary}
                          </p>
                          <div className="mb-2 grid grid-cols-1 gap-2 sm:grid-cols-2">
                            {step.kv.map(([k, v], i) => (
                              <div
                                key={i}
                                className="rounded-[7px] border border-cb-border bg-cb-surface px-2.5 py-2"
                              >
                                <div className="text-[11px] text-cb-text-4">
                                  {k}
                                </div>
                                <div className="mt-0.5 break-all text-[12.5px] font-semibold text-cb-text">
                                  {v}
                                </div>
                              </div>
                            ))}
                          </div>
                          {viewMode === "dev" && step.devPayload && (
                            <div className="mt-2">
                              <div className="mb-1 text-[11px] font-semibold text-cb-text-3">
                                脱敏载荷快照（TraceSanitizer 已过滤凭据与明细行）
                              </div>
                              <pre className="overflow-x-auto whitespace-pre-wrap rounded-lg bg-slate-900 px-3 py-2.5 font-mono text-[11.5px] leading-[1.55] text-slate-200">
                                {step.devPayload}
                              </pre>
                            </div>
                          )}
                          {step.sqlDiff &&
                            (viewMode === "dev" ||
                              step.category === "ast" ||
                              step.category === "repair" ||
                              step.category === "blocked") && (
                              <SqlDiffView
                                before={step.sqlDiff.before}
                                after={step.sqlDiff.after}
                              />
                            )}
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>
            </>
          )}
        </div>

        <div className="flex flex-wrap items-center justify-between gap-2 border-t border-cb-border bg-[#FAFBFD] px-[18px] py-3">
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="text-[11.5px] text-cb-text-3">
              快速切换示范链路：
            </span>
            <Button
              variant="outline"
              size="xs"
              onClick={() => openTraceDrawer("tr_20251225_98a1f")}
            >
              Track 1 成功
            </Button>
            <Button
              variant="outline"
              size="xs"
              onClick={() => openTraceDrawer("tr_20251225_74c2e")}
            >
              SQL 自修复
            </Button>
            <Button
              variant="outline"
              size="xs"
              onClick={() => openTraceDrawer("tr_20251225_51b09")}
            >
              越权/DDL拦截
            </Button>
          </div>
          <Button size="sm" onClick={closeTraceDrawer}>
            关闭抽屉
          </Button>
        </div>
      </SheetContent>
    </Sheet>
  );
}
