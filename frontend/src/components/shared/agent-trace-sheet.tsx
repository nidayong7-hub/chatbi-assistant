"use client";

import * as React from "react";
import {
  ChevronDown,
  ChevronRight,
  Copy,
  Loader2,
  Lock,
  Shield,
  Zap,
} from "lucide-react";
import {
  Sheet,
  SheetContent,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/dialog-sheet";
import { Button } from "@/components/ui/button";
import { TrustBadge } from "@/components/shared/trust-badge";
import {
  LangfuseSpanInspector,
  SPAN_TYPE_META,
  SpanTypeBadge,
} from "@/components/shared/langfuse-span-inspector";
import { useApp, type TraceViewMode } from "@/components/providers/app-provider";
import {
  api,
  getSessionEpoch,
  isAbortError,
  USE_MOCK,
} from "@/lib/api";
import {
  canAccessDevTrace,
  formatSafeErrorForUser,
  sanitizeTraceForBusinessView,
} from "@/lib/authz";
import { cn } from "@/lib/utils";
import type { AgentTrace, TraceSpan, TraceStatus } from "@/types/contracts";

function statusBadgeVariant(status: TraceStatus) {
  if (status === "success" || status === "recompute") return "emerald" as const;
  if (status === "repaired") return "amber" as const;
  return "rose" as const;
}

function computeLatencyBreakdown(trace: AgentTrace) {
  const spans = trace.spans ?? [];
  const leafSpans =
    spans.length > 0
      ? spans.filter((s) => !spans.some((c) => c.parentId === s.id))
      : [];

  let llmMs = 0;
  let llmCalls = 0;
  let retGuardMs = 0;
  let dbMs = 0;
  let chainMs = 0;

  if (leafSpans.length > 0) {
    for (const s of leafSpans) {
      if (s.type === "LLM") {
        llmMs += s.dur;
        llmCalls += 1;
      } else if (s.type === "RETRIEVER" || s.type === "GUARDRAIL") {
        retGuardMs += s.dur;
      } else if (s.type === "DB") {
        dbMs += s.dur;
      } else {
        chainMs += s.dur;
      }
    }
  } else {
    for (const st of trace.steps) {
      if (st.isLlm || st.category === "llm") {
        llmMs += st.dur;
        llmCalls += 1;
      } else if (
        st.category === "retrieval" ||
        st.category === "ast" ||
        st.category === "blocked"
      ) {
        retGuardMs += st.dur;
      } else if (st.category === "db") {
        dbMs += st.dur;
      } else {
        chainMs += st.dur;
      }
    }
  }

  const finalLlmCalls = trace.isRecompute ? 0 : trace.llmCount ?? llmCalls;
  const total = Math.max(1, llmMs + retGuardMs + dbMs + chainMs);
  const llmPct = Math.round((llmMs / total) * 100);
  const retGuardPct = Math.round((retGuardMs / total) * 100);
  const dbPct = Math.round((dbMs / total) * 100);
  const chainPct = Math.max(0, 100 - llmPct - retGuardPct - dbPct);

  return {
    llmCalls: finalLlmCalls,
    llmMs,
    llmPct,
    retGuardMs,
    retGuardPct,
    dbMs,
    dbPct,
    chainMs,
    chainPct,
  };
}

export function AgentTraceSheet() {
  const {
    user,
    traceDrawerId,
    traceDrawerInitialMode,
    traces,
    upsertTrace,
    openTraceDrawer,
    closeTraceDrawer,
    copyText,
  } = useApp();

  const allowDev = React.useMemo(() => canAccessDevTrace(user), [user]);

  const [viewMode, setViewMode] = React.useState<TraceViewMode>("biz");
  const [openSteps, setOpenSteps] = React.useState<Set<number>>(
    () => new Set([1])
  );
  const [spanFilter, setSpanFilter] = React.useState<
    "all" | "llm" | "non_llm" | "issue"
  >("all");
  const [collapsedSpans, setCollapsedSpans] = React.useState<Set<string>>(
    () => new Set()
  );
  const [activeSpanId, setActiveSpanId] = React.useState<string | null>(null);
  const [inspectorTab, setInspectorTab] = React.useState<"structured" | "raw">(
    "structured"
  );

  // LIVE fetch state (no silent mock fallback)
  const [loading, setLoading] = React.useState(false);
  const [loadError, setLoadError] = React.useState<string | null>(null);
  const [liveTrace, setLiveTrace] = React.useState<AgentTrace | null>(null);

  // Enforce permission isolation on view mode
  const effectiveMode: TraceViewMode = allowDev ? viewMode : "biz";

  React.useEffect(() => {
    if (!traceDrawerId) return;
    setViewMode(allowDev ? traceDrawerInitialMode : "biz");
    setSpanFilter("all");
    setCollapsedSpans(new Set());
    setInspectorTab("structured");
  }, [allowDev, traceDrawerId, traceDrawerInitialMode]);

  React.useEffect(() => {
    setLiveTrace(null);
    setLoadError(null);
    setLoading(false);
  }, [user?.id]);

  React.useEffect(() => {
    if (!traceDrawerId) {
      setLiveTrace(null);
      setLoadError(null);
      return;
    }
    if (USE_MOCK) {
      setLiveTrace(null);
      setLoadError(null);
      return;
    }
    let cancelled = false;
    const reqEpoch = getSessionEpoch();
    const controller = new AbortController();
    setLoading(true);
    setLoadError(null);
    setLiveTrace(null);
    api
      .getTraceById(traceDrawerId, {
        includeDevFields: allowDev,
        signal: controller.signal,
      })
      .then((res) => {
        if (cancelled || reqEpoch !== getSessionEpoch()) return;
        if (res) {
          const safe = allowDev ? res : sanitizeTraceForBusinessView(res);
          setLiveTrace(safe);
          upsertTrace(safe);
        } else {
          setLiveTrace(null);
          setLoadError("未找到对应执行链路记录");
        }
      })
      .catch((err) => {
        if (
          cancelled ||
          reqEpoch !== getSessionEpoch() ||
          isAbortError(err)
        ) {
          return;
        }
        setLiveTrace(null);
        setLoadError(
          formatSafeErrorForUser(err, allowDev, "查询执行链路失败，请稍后重试。")
        );
      })
      .finally(() => {
        if (!cancelled && reqEpoch === getSessionEpoch()) setLoading(false);
      });
    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [allowDev, traceDrawerId, upsertTrace, user?.id]);

  const rawTrace: AgentTrace | null = traceDrawerId
    ? USE_MOCK
      ? traces[traceDrawerId] ?? null
      : liveTrace
    : null;
  const trace: AgentTrace | null = React.useMemo(() => {
    if (!rawTrace) return null;
    return allowDev ? rawTrace : sanitizeTraceForBusinessView(rawTrace);
  }, [allowDev, rawTrace]);

  React.useEffect(() => {
    if (!trace) return;
    const defaults = new Set<number>();
    trace.steps.forEach((s) => {
      if (s.status !== "ok" || s.num === 4) defaults.add(s.num);
    });
    if (defaults.size === 0 && trace.steps[0]) defaults.add(trace.steps[0].num);
    setOpenSteps(defaults);

    const spans = trace.spans ?? [];
    setActiveSpanId(
      trace.defaultFocusSpan ??
        spans.find((s) => s.type === "LLM")?.id ??
        spans.find((s) => s.status !== "ok")?.id ??
        spans[0]?.id ??
        null
    );
  }, [trace]);

  const toggleStep = (num: number) => {
    setOpenSteps((prev) => {
      const next = new Set(prev);
      if (next.has(num)) next.delete(num);
      else next.add(num);
      return next;
    });
  };

  const toggleSpanCollapse = (e: React.MouseEvent, id: string) => {
    e.stopPropagation();
    setCollapsedSpans((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const isDevLangfuse = effectiveMode === "dev" && Boolean(trace?.spans?.length);
  const bd = trace ? computeLatencyBreakdown(trace) : null;
  const spans = React.useMemo(() => trace?.spans ?? [], [trace]);
  const spanMap = React.useMemo(
    () => new Map<string, TraceSpan>(spans.map((s) => [s.id, s])),
    [spans]
  );
  const parentSet = React.useMemo(
    () =>
      new Set(
        spans
          .map((s) => s.parentId)
          .filter((p): p is string => Boolean(p))
      ),
    [spans]
  );

  const isCollapsedAncestor = React.useCallback(
    (sp: TraceSpan) => {
      let cur = sp.parentId;
      while (cur) {
        if (collapsedSpans.has(cur)) return true;
        cur = spanMap.get(cur)?.parentId ?? null;
      }
      return false;
    },
    [collapsedSpans, spanMap]
  );

  const visibleSpans = React.useMemo(() => {
    return spans.filter((sp) => {
      if (spanFilter === "all") return !isCollapsedAncestor(sp);
      if (spanFilter === "llm") return sp.type === "LLM";
      if (spanFilter === "non_llm")
        return sp.type !== "LLM" && !isCollapsedAncestor(sp);
      if (spanFilter === "issue")
        return (
          sp.status === "error" ||
          sp.status === "blocked" ||
          sp.status === "repair"
        );
      return true;
    });
  }, [isCollapsedAncestor, spanFilter, spans]);

  const issueCount = React.useMemo(
    () =>
      spans.filter(
        (s) =>
          s.status === "error" ||
          s.status === "blocked" ||
          s.status === "repair"
      ).length,
    [spans]
  );

  const activeSpan = activeSpanId
    ? spanMap.get(activeSpanId) ?? spans[0] ?? null
    : spans[0] ?? null;

  const isZeroLlm = Boolean(bd && bd.llmCalls === 0);

  return (
    <Sheet
      open={Boolean(traceDrawerId)}
      onOpenChange={(open) => !open && closeTraceDrawer()}
    >
      <SheetContent
        widthClass={
          effectiveMode === "dev"
            ? "w-[1180px] max-w-[98vw] transition-[width] duration-200"
            : "w-[780px] max-w-[96vw] transition-[width] duration-200"
        }
        aria-describedby={undefined}
      >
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
                {trace.status === "recompute" && "⚡ "}
                {trace.statusLabel}
              </TrustBadge>
            </>
          )}

          <div className="ml-auto inline-flex items-center rounded-lg border border-cb-border bg-cb-surface-2 p-[3px]">
            <button
              type="button"
              onClick={() => setViewMode("biz")}
              className={cn(
                "rounded-md px-2.5 py-1 text-[12px] font-medium transition",
                effectiveMode === "biz"
                  ? "bg-cb-surface font-semibold text-cb-primary shadow-sm"
                  : "text-cb-text-3 hover:text-cb-text"
              )}
            >
              业务/分析师视图
            </button>
            {allowDev ? (
              <button
                type="button"
                onClick={() => setViewMode("dev")}
                className={cn(
                  "rounded-md px-2.5 py-1 text-[12px] font-medium transition",
                  effectiveMode === "dev"
                    ? "bg-cb-surface font-semibold text-cb-purple shadow-sm"
                    : "text-cb-text-3 hover:text-cb-text"
                )}
              >
                完整研发排错视图 · Langfuse
              </button>
            ) : (
              <span
                title="仅 admin / developer / engineer 等授权角色可访问研发排错视图；当前角色已锁定为业务脱敏视角，不保留或展示 Prompt、SQL Diff 或原始调试载荷"
                className="inline-flex cursor-not-allowed items-center gap-1 rounded-md px-2.5 py-1 text-[11.5px] text-cb-text-4"
              >
                <Lock className="h-3 w-3" />
                研发视图受限
              </span>
            )}
          </div>
        </SheetHeader>

        {/* Body */}
        <div
          className={cn(
            "min-h-0 flex-1 bg-cb-bg",
            isDevLangfuse
              ? "flex flex-col gap-2.5 overflow-y-auto p-3 lg:overflow-hidden"
              : "overflow-y-auto p-4 sm:px-[18px]"
          )}
        >
          {loading ? (
            <div className="flex flex-col items-center justify-center gap-2 py-16 text-[13px] text-cb-text-3">
              <Loader2 className="h-5 w-5 animate-spin text-cb-purple" />
              正在加载真实执行链路 ({traceDrawerId})...
            </div>
          ) : loadError ? (
            <div className="mx-auto my-10 max-w-md rounded-xl border border-cb-rose-border bg-cb-rose-bg p-4 text-center text-[13px] text-rose-900">
              <div className="font-semibold">无法获取执行链路详情</div>
              <div className="mt-1 text-[12px]">{loadError}</div>
            </div>
          ) : !trace || !bd ? (
            <div className="py-12 text-center text-[13px] text-cb-text-3">
              未找到对应执行链路记录
            </div>
          ) : isDevLangfuse ? (
            /* =================== v1.4 LANGFUSE DEV VIEW =================== */
            <>
              {/* Top Overview & Breakdown Card */}
              <div className="flex shrink-0 flex-col gap-2.5 rounded-[10px] border border-cb-border bg-cb-surface p-3">
                <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 pb-2 text-[12.5px]">
                  <div className="min-w-0">
                    <span className="text-cb-text-3">用户提问：</span>
                    <strong className="text-cb-text">{trace.query}</strong>
                  </div>
                  <span className="whitespace-nowrap text-[11.5px] text-cb-text-3">
                    {trace.user} · {trace.time}
                  </span>
                </div>

                {/* KPI Strip */}
                <div className="flex flex-wrap items-center gap-1.5">
                  <span className="inline-flex items-center gap-1 rounded-md border border-cb-border bg-cb-bg px-2 py-[3px] text-[11.5px] text-cb-text-2">
                    轨道 <strong className="text-cb-text">{trace.track}</strong>
                  </span>
                  <span className="tabular inline-flex items-center gap-1 rounded-md border border-cb-border bg-cb-bg px-2 py-[3px] text-[11.5px] text-cb-text-2">
                    总耗时{" "}
                    <strong className="text-cb-text">
                      {trace.totalMs >= 1000
                        ? `${(trace.totalMs / 1000).toFixed(2)}s`
                        : `${trace.totalMs}ms`}
                    </strong>
                  </span>
                  <span
                    className={cn(
                      "tabular inline-flex items-center gap-1 rounded-md border px-2 py-[3px] text-[11.5px]",
                      isZeroLlm
                        ? "border-emerald-300 bg-emerald-50 font-semibold text-emerald-800"
                        : "border-purple-200 bg-purple-50 text-purple-800"
                    )}
                  >
                    {isZeroLlm ? (
                      "⚡ 全程 0 次 LLM 调用（免模型重算）"
                    ) : (
                      <>
                        ✦ LLM 调用{" "}
                        <strong className="text-purple-700">
                          {bd.llmCalls} 次
                        </strong>{" "}
                        ({bd.llmPct}%)
                      </>
                    )}
                  </span>
                  <span className="tabular inline-flex items-center gap-1 rounded-md border border-cb-border bg-cb-bg px-2 py-[3px] text-[11.5px] text-cb-text-2">
                    Tokens{" "}
                    <strong className="text-cb-text">
                      {trace.tokensIn.toLocaleString()} →{" "}
                      {trace.tokensOut.toLocaleString()}
                    </strong>
                  </span>
                  {trace.estCost && (
                    <span className="tabular inline-flex items-center gap-1 rounded-md border border-cb-border bg-cb-bg px-2 py-[3px] font-mono text-[11.5px] text-cb-text-2">
                      Cost{" "}
                      <strong className="text-cb-text">{trace.estCost}</strong>
                    </span>
                  )}
                  <span className="inline-flex items-center gap-1 rounded-md border border-indigo-200 bg-indigo-50 px-2 py-[3px] text-[11.5px] text-indigo-800">
                    <Shield className="h-3 w-3" />
                    DLP <strong>{trace.dlpCount}</strong>
                  </span>
                  <span className="inline-flex items-center gap-1 rounded-md border border-cb-border bg-cb-bg px-2 py-[3px] font-mono text-[11px] text-cb-text-2">
                    RLS <strong className="text-cb-indigo">{trace.rlsSummary}</strong>
                  </span>
                </div>

                {/* Latency Breakdown Stacked Bar */}
                <div className="flex flex-col gap-1.5">
                  <div className="flex flex-wrap items-center justify-between gap-2 text-[11.5px]">
                    <strong className="text-cb-text">
                      分段耗时构成对比（一眼识别瓶颈在模型还是数仓）
                    </strong>
                    {isZeroLlm ? (
                      <span className="rounded-full border border-emerald-200 bg-emerald-50 px-2 py-[2px] text-[11px] font-semibold text-emerald-700">
                        ⚡ 免 LLM 重算：全程 0 次模型调用 · {trace.totalMs}ms 极速直出
                      </span>
                    ) : trace.status === "blocked" ? (
                      <span className="rounded-full border border-rose-200 bg-rose-50 px-2 py-[2px] text-[11px] font-semibold text-rose-700">
                        🛡 AST 前置阻断：0 次数据库执行
                      </span>
                    ) : bd.llmPct >= 50 ? (
                      <span className="rounded-full border border-purple-200 bg-purple-50 px-2 py-[2px] text-[11px] font-semibold text-purple-700">
                        主要耗时在 LLM 推理（占 {bd.llmPct}%
                        {trace.status === "repaired" ? " · 含自修复" : ""}）
                      </span>
                    ) : (
                      <span className="rounded-full border border-emerald-200 bg-emerald-50 px-2 py-[2px] text-[11px] font-semibold text-emerald-700">
                        LLM 占比 {bd.llmPct}% · 延迟均衡
                      </span>
                    )}
                  </div>

                  <div className="flex h-2.5 w-full gap-[2px] overflow-hidden rounded-full bg-cb-surface-2 p-[1px]">
                    {bd.llmMs > 0 && (
                      <div
                        className="h-full min-w-[3px] rounded-full bg-[#7C3AED] transition-all"
                        style={{ width: `${bd.llmPct}%` }}
                        title={`LLM 调用 ${bd.llmCalls} 次：${bd.llmMs}ms (${bd.llmPct}%)`}
                      />
                    )}
                    {bd.retGuardMs > 0 && (
                      <div
                        className="h-full min-w-[3px] rounded-full bg-[#0284C7] transition-all"
                        style={{ width: `${bd.retGuardPct}%` }}
                        title={`检索 / 安全校验：${bd.retGuardMs}ms (${bd.retGuardPct}%)`}
                      />
                    )}
                    {bd.dbMs > 0 && (
                      <div
                        className="h-full min-w-[3px] rounded-full bg-[#059669] transition-all"
                        style={{ width: `${bd.dbPct}%` }}
                        title={`DB 执行：${bd.dbMs}ms (${bd.dbPct}%)`}
                      />
                    )}
                    {bd.chainMs > 0 && (
                      <div
                        className="h-full min-w-[3px] rounded-full bg-slate-400 transition-all"
                        style={{ width: `${bd.chainPct}%` }}
                        title={`编排 / 本地摘要：${bd.chainMs}ms (${bd.chainPct}%)`}
                      />
                    )}
                  </div>

                  <div className="tabular flex flex-wrap items-center justify-between gap-2 text-[11px] text-cb-text-2">
                    <div className="flex flex-wrap items-center gap-3">
                      <span className="inline-flex items-center gap-1">
                        <span className="h-2 w-2 rounded-[2px] bg-[#7C3AED]" />
                        <strong>LLM 调用 {bd.llmCalls} 次</strong> · {bd.llmMs}ms ({bd.llmPct}%)
                      </span>
                      <span className="inline-flex items-center gap-1">
                        <span className="h-2 w-2 rounded-[2px] bg-[#0284C7]" />
                        检索 / AST 校验 · {bd.retGuardMs}ms ({bd.retGuardPct}%)
                      </span>
                      <span className="inline-flex items-center gap-1">
                        <span className="h-2 w-2 rounded-[2px] bg-[#059669]" />
                        DB 执行 · {bd.dbMs}ms ({bd.dbPct}%)
                      </span>
                      <span className="inline-flex items-center gap-1">
                        <span className="h-2 w-2 rounded-[2px] bg-slate-400" />
                        编排 / 本地摘要 · {bd.chainMs}ms ({bd.chainPct}%)
                      </span>
                    </div>
                    <span className="text-[10.5px] text-cb-text-4">
                      LLM 瀑布条浅紫=TTFT · 深紫=流式生成
                    </span>
                  </div>
                </div>
              </div>

              {/* Split Left Tree + Right Inspector */}
              <div className="grid min-h-0 flex-1 grid-cols-1 gap-3 lg:grid-cols-[minmax(420px,46%)_1fr]">
                {/* Left Pane: Nested Span Tree */}
                <div className="flex min-h-[280px] flex-col overflow-hidden rounded-[10px] border border-cb-border bg-cb-surface lg:min-h-0">
                  <div className="flex shrink-0 flex-wrap items-center justify-between gap-1.5 border-b border-cb-border bg-[#FAFBFD] px-2.5 py-2">
                    <div className="flex flex-wrap gap-1">
                      <button
                        type="button"
                        onClick={() => setSpanFilter("all")}
                        className={cn(
                          "rounded-md border px-2 py-[2px] text-[11px] font-semibold transition",
                          spanFilter === "all"
                            ? "border-slate-900 bg-slate-900 text-white"
                            : "border-cb-border bg-cb-surface text-cb-text-3 hover:text-cb-text"
                        )}
                      >
                        全部 ({spans.length})
                      </button>
                      <button
                        type="button"
                        onClick={() => setSpanFilter("llm")}
                        className={cn(
                          "rounded-md border px-2 py-[2px] text-[11px] font-semibold transition",
                          spanFilter === "llm"
                            ? "border-purple-700 bg-purple-700 text-white"
                            : "border-cb-border bg-cb-surface text-cb-text-3 hover:text-purple-700"
                        )}
                      >
                        ✦ 仅 LLM ({bd.llmCalls})
                      </button>
                      <button
                        type="button"
                        onClick={() => setSpanFilter("non_llm")}
                        className={cn(
                          "rounded-md border px-2 py-[2px] text-[11px] font-semibold transition",
                          spanFilter === "non_llm"
                            ? "border-slate-900 bg-slate-900 text-white"
                            : "border-cb-border bg-cb-surface text-cb-text-3 hover:text-cb-text"
                        )}
                      >
                        0-LLM
                      </button>
                      {issueCount > 0 && (
                        <button
                          type="button"
                          onClick={() => setSpanFilter("issue")}
                          className={cn(
                            "rounded-md border px-2 py-[2px] text-[11px] font-semibold transition",
                            spanFilter === "issue"
                              ? "border-rose-700 bg-rose-700 text-white"
                              : "border-cb-border bg-cb-surface text-cb-text-3 hover:text-rose-700"
                          )}
                        >
                          ⚠ 异常 ({issueCount})
                        </button>
                      )}
                    </div>

                    <div className="flex gap-1">
                      <Button
                        variant="outline"
                        size="xs"
                        onClick={() => setCollapsedSpans(new Set())}
                      >
                        展开
                      </Button>
                      <Button
                        variant="outline"
                        size="xs"
                        onClick={() => setCollapsedSpans(new Set(parentSet))}
                      >
                        折叠
                      </Button>
                    </div>
                  </div>

                  {/* Waterfall Ruler */}
                  <div className="grid shrink-0 grid-cols-[1fr_140px] items-center gap-2 border-b border-slate-100 bg-cb-bg px-2.5 py-1 text-[10.5px] font-semibold text-cb-text-4">
                    <span>嵌套 Span 树（点击节点检视）</span>
                    <div className="flex justify-between pr-10 font-mono text-[10px]">
                      <span>0</span>
                      <span>{Math.round(trace.totalMs * 0.5)}ms</span>
                      <span>{trace.totalMs}ms</span>
                    </div>
                  </div>

                  {/* Tree Scroll List */}
                  <div className="flex-1 overflow-y-auto p-1.5">
                    {visibleSpans.length === 0 ? (
                      <div className="px-4 py-8 text-center text-[12.5px] text-cb-text-3">
                        {spanFilter === "llm" && isZeroLlm ? (
                          <div className="inline-block rounded-lg border border-emerald-200 bg-emerald-50 px-3.5 py-2.5 font-semibold text-emerald-800">
                            ⚡ 本次请求走{" "}
                            <code className="font-mono">
                              POST /api/v1/chat/recompute
                            </code>{" "}
                            极速通道，全程 0 次 LLM 调用！
                          </div>
                        ) : (
                          "当前筛选条件下无匹配 Span 节点"
                        )}
                      </div>
                    ) : (
                      visibleSpans.map((sp) => {
                        const meta = SPAN_TYPE_META[sp.type];
                        const isParent = parentSet.has(sp.id);
                        const isCollapsed = collapsedSpans.has(sp.id);
                        const isSelected = activeSpan?.id === sp.id;
                        const leftPct = Math.min(
                          97,
                          Math.max(
                            0,
                            (sp.start / Math.max(1, trace.totalMs)) * 100
                          )
                        );
                        const widthPct = Math.max(
                          2.2,
                          (sp.dur / Math.max(1, trace.totalMs)) * 100
                        );
                        const showDepth =
                          spanFilter === "llm" || spanFilter === "issue"
                            ? 0
                            : sp.depth;
                        const ttftShare =
                          sp.type === "LLM" && sp.ttft
                            ? Math.min(
                                85,
                                Math.max(
                                  10,
                                  (sp.ttft / Math.max(1, sp.dur)) * 100
                                )
                              )
                            : 0;

                        return (
                          <div
                            key={sp.id}
                            role="button"
                            tabIndex={0}
                            onClick={() => setActiveSpanId(sp.id)}
                            onKeyDown={(e) => {
                              if (e.key === "Enter" || e.key === " ") {
                                e.preventDefault();
                                setActiveSpanId(sp.id);
                              }
                            }}
                            className={cn(
                              "mb-[2px] grid cursor-pointer grid-cols-[1fr_140px] items-center gap-2 rounded-[7px] border border-transparent px-1.5 py-1.5 text-left transition",
                              sp.type === "LLM"
                                ? isSelected
                                  ? "border-purple-400 border-l-[3px] border-l-purple-700 bg-purple-100/80"
                                  : "border-l-[3px] border-l-purple-600 bg-purple-50/50 hover:bg-purple-50"
                                : sp.status === "error" || sp.status === "repair"
                                ? isSelected
                                  ? "border-amber-400 border-l-[3px] border-l-amber-600 bg-amber-50"
                                  : "border-l-[3px] border-l-amber-500 bg-amber-50/40 hover:bg-amber-50/70"
                                : sp.status === "blocked"
                                ? isSelected
                                  ? "border-rose-400 border-l-[3px] border-l-rose-600 bg-rose-50"
                                  : "border-l-[3px] border-l-rose-600 bg-rose-50/40 hover:bg-rose-50/70"
                                : isSelected
                                ? "border-blue-300 bg-blue-50"
                                : "hover:bg-slate-50"
                            )}
                          >
                            <div className="flex min-w-0 items-start gap-1">
                              {showDepth > 0 && (
                                <span className="inline-flex h-5 shrink-0 items-center">
                                  {Array.from({ length: showDepth }).map(
                                    (_, i) => (
                                      <span
                                        key={i}
                                        className={cn(
                                          "relative ml-1 h-6 w-2.5 border-l border-dashed border-slate-300",
                                          i === showDepth - 1 &&
                                            "after:absolute after:left-0 after:top-3 after:w-2 after:border-t after:border-dashed after:border-slate-300"
                                        )}
                                      />
                                    )
                                  )}
                                </span>
                              )}

                              {isParent && spanFilter === "all" ? (
                                <button
                                  type="button"
                                  onClick={(e) => toggleSpanCollapse(e, sp.id)}
                                  className="grid h-[18px] w-4 shrink-0 place-items-center rounded text-cb-text-4 hover:bg-slate-200 hover:text-cb-text"
                                  aria-label={isCollapsed ? "展开" : "折叠"}
                                >
                                  {isCollapsed ? (
                                    <ChevronRight className="h-3 w-3" />
                                  ) : (
                                    <ChevronDown className="h-3 w-3" />
                                  )}
                                </button>
                              ) : (
                                <span className="w-3 shrink-0" />
                              )}

                              <div className="min-w-0 flex-1">
                                <div className="flex min-w-0 items-center gap-1">
                                  <SpanTypeBadge type={sp.type} />
                                  <span
                                    className="truncate text-[12px] font-semibold text-cb-text"
                                    title={sp.name}
                                  >
                                    {sp.name}
                                  </span>
                                </div>
                                <div className="mt-0.5 flex flex-wrap items-center gap-1 text-[10.5px] text-cb-text-3">
                                  {sp.type === "LLM" ? (
                                    <>
                                      {sp.model && (
                                        <span className="rounded bg-purple-100 px-1 font-mono text-[9.5px] font-semibold text-purple-800">
                                          {sp.model}
                                        </span>
                                      )}
                                      {sp.ttft !== undefined && (
                                        <span className="tabular">
                                          TTFT {sp.ttft}ms
                                        </span>
                                      )}
                                      <span className="tabular">
                                        {sp.tokensIn ?? 0}→{sp.tokensOut ?? 0}{" "}
                                        tok
                                      </span>
                                      {(sp.dlpMasks?.length ?? 0) > 0 && (
                                        <span className="rounded border border-amber-300 bg-amber-100 px-1 text-[9.5px] font-semibold text-amber-900">
                                          🛡 DLP ×{sp.dlpMasks!.length}
                                        </span>
                                      )}
                                    </>
                                  ) : (
                                    <>
                                      <span className="rounded border border-slate-200 bg-slate-100 px-1 font-mono text-[9.5px] font-semibold text-slate-600">
                                        0 LLM
                                      </span>
                                      {sp.badgeText && (
                                        <span className="truncate">
                                          {sp.badgeText}
                                        </span>
                                      )}
                                    </>
                                  )}
                                </div>
                              </div>
                            </div>

                            {/* Waterfall Bar */}
                            <div className="flex items-center gap-1.5">
                              <div className="relative h-3.5 flex-1 overflow-hidden rounded bg-slate-100">
                                {sp.type === "LLM" && ttftShare > 0 ? (
                                  <div
                                    className="absolute top-[2px] flex h-2.5 overflow-hidden rounded-[3px]"
                                    style={{
                                      left: `${leftPct}%`,
                                      width: `${Math.min(widthPct, 100 - leftPct)}%`,
                                    }}
                                    title={`TTFT ${sp.ttft}ms + 生成 ${sp.dur - (sp.ttft ?? 0)}ms = ${sp.dur}ms`}
                                  >
                                    <span
                                      className="h-full shrink-0 bg-purple-300"
                                      style={{ width: `${ttftShare}%` }}
                                    />
                                    <span className="h-full flex-1 bg-purple-700" />
                                  </div>
                                ) : (
                                  <div
                                    className="absolute top-[2px] h-2.5 rounded-[3px]"
                                    style={{
                                      left: `${leftPct}%`,
                                      width: `${Math.min(widthPct, 100 - leftPct)}%`,
                                      backgroundColor:
                                        sp.status === "error"
                                          ? "#D97706"
                                          : sp.status === "blocked"
                                          ? "#E11D48"
                                          : meta.color,
                                      opacity:
                                        sp.type === "CHAIN" && isParent
                                          ? 0.45
                                          : 0.92,
                                    }}
                                  />
                                )}
                              </div>
                              <span className="tabular w-[42px] shrink-0 text-right text-[11px] font-semibold text-cb-text-2">
                                {sp.dur}ms
                              </span>
                            </div>
                          </div>
                        );
                      })
                    )}
                  </div>
                </div>

                {/* Right Pane: Langfuse Inspector */}
                <div className="min-h-[360px] overflow-hidden rounded-[10px] border border-cb-border bg-cb-surface lg:min-h-0">
                  <LangfuseSpanInspector
                    trace={trace}
                    span={activeSpan}
                    inspectorTab={inspectorTab}
                    onChangeTab={setInspectorTab}
                    onSelectSpan={(id) => setActiveSpanId(id)}
                    onCopy={copyText}
                  />
                </div>
              </div>
            </>
          ) : (
            /* =================== BUSINESS / ANALYST VIEW (STRICTLY NO SQL DIFF / DEV PAYLOAD) =================== */
            <>
              <div className="mb-3 rounded-[10px] border border-cb-border bg-cb-surface px-3.5 py-2.5">
                <div className="text-[11px] font-medium text-cb-text-4">
                  提问内容 · {trace.user} · {trace.time}
                </div>
                <div className="mt-0.5 text-[13.5px] font-semibold text-cb-text">
                  {trace.query}
                </div>
              </div>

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
                    {trace.totalMs >= 1000
                      ? `${(trace.totalMs / 1000).toFixed(2)}s`
                      : `${trace.totalMs}ms`}
                  </div>
                </div>
                <div>
                  <div className="text-[11px] text-cb-text-4">LLM 调用次数</div>
                  <div
                    className={cn(
                      "tabular mt-0.5 text-[12.5px] font-bold",
                      bd.llmCalls === 0 ? "text-cb-emerald" : "text-purple-700"
                    )}
                  >
                    {bd.llmCalls === 0 ? "⚡ 0 次（免 LLM）" : `${bd.llmCalls} 次`}
                  </div>
                </div>
                <div>
                  <div className="text-[11px] text-cb-text-4">Egress DLP</div>
                  <div className="mt-0.5 text-[12px] font-semibold text-cb-emerald">
                    {trace.dlpCount}
                  </div>
                </div>
                <div>
                  <div className="text-[11px] text-cb-text-4">权限范围</div>
                  <div className="mt-0.5 truncate text-[11.5px] font-semibold text-cb-indigo">
                    已受控脱敏
                  </div>
                </div>
                <div>
                  <div className="text-[11px] text-cb-text-4">返回行数</div>
                  <div className="tabular mt-0.5 text-[12px] font-bold text-cb-text">
                    {trace.rowsReturned}
                  </div>
                </div>
              </div>

              <div className="mb-2 flex items-center justify-between text-[12px] text-cb-text-3">
                <span className="font-semibold text-cb-text-2">
                  业务执行摘要（共 {trace.steps.length} 步 · 已隐藏 SQL Diff 与调试载荷）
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
                        className="grid w-full grid-cols-[180px_1fr_64px] items-center gap-3 px-3.5 py-2.5 text-left hover:bg-[#F8FAFF] sm:grid-cols-[260px_1fr_76px]"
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
                          <span
                            className={cn(
                              "hidden shrink-0 rounded border px-1 py-0 text-[9.5px] font-semibold sm:inline-flex",
                              step.isLlm
                                ? "border-purple-200 bg-purple-50 text-purple-700"
                                : "border-slate-200 bg-slate-100 text-slate-600"
                            )}
                          >
                            {step.isLlm ? "LLM" : "0 LLM"}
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
                          <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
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
                          {/* Strictly NO sqlDiff or devPayload in Business/Analyst/Viewer view */}
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>
            </>
          )}
        </div>

        {/* Footer */}
        <div className="flex flex-wrap items-center justify-between gap-2 border-t border-cb-border bg-[#FAFBFD] px-[18px] py-3">
          <div className="flex flex-wrap items-center gap-1.5">
            {USE_MOCK ? (
              <>
                <span className="text-[11.5px] text-cb-text-3">
                  快速切换示范链路：
                </span>
                {[
                  ["tr_20251225_98a1f", "Track 1 成功"],
                  ["tr_20251225_recomp", "⚡ 0-LLM 重算"],
                  ["tr_20251225_74c2e", "SQL 自修复"],
                  ["tr_20251225_51b09", "越权/DDL拦截"],
                ].map(([id, label]) => (
                  <Button
                    key={id}
                    variant="outline"
                    size="xs"
                    className={cn(
                      traceDrawerId === id &&
                        "border-cb-primary bg-cb-primary-soft font-semibold text-cb-primary"
                    )}
                    onClick={() => openTraceDrawer(id, effectiveMode)}
                  >
                    {label}
                  </Button>
                ))}
              </>
            ) : (
              <span className="text-[11.5px] text-cb-text-3">
                数据来源：/api/v1/audit/traces/{traceDrawerId}
              </span>
            )}
          </div>
          <Button size="sm" onClick={closeTraceDrawer}>
            关闭抽屉
          </Button>
        </div>
      </SheetContent>
    </Sheet>
  );
}
