"use client";

import { ClarificationChoices, opaqueChoice } from "./clarification-choices";
import { DomainGate } from "./domain-gate";
import { ResultHistory } from "./result-history";
import { ChartRenderer } from "@/components/shared/chart-renderer";
import { request, storageKey, type Handoff } from "@/app/dashboards/model";
import type { ChartSpec } from "@/types/contracts";
import * as React from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import {
  AlertTriangle,
  BookOpen,
  Clock,
  HelpCircle,
  RotateCcw,
  Send,
  Shield,
  Sparkles,
  Table2,
  X,
  Zap,
} from "lucide-react";
import { scheduleUrlAsk } from "@/lib/url-ask";
import { DOMAINS } from "@/lib/mock-data";
import {
  api,
  buildTrack1SemanticSpec,
  computeTrack1Result,
  getSessionEpoch,
  getSessionSignal,
  isAbortError,
  USE_MOCK,
} from "@/lib/api";
import {
  isSuperAdminUser,
  formatSafeErrorForUser,
  safeBusinessInterpretation,
  safeBusinessSseError,
  sanitizeBusinessStep,
} from "@/lib/authz";
import { useApp } from "@/components/providers/app-provider";
import { TrustBadge } from "@/components/shared/trust-badge";
import { Button } from "@/components/ui/button";
import { SqlCodeBlock } from "@/components/shared/sql-viewer";
import {
  SSE_STAGE_LABELS,
  SseStageStepper,
  type StepperStatus,
} from "@/components/chat/sse-stepper";
import { QueryCaliber } from "@/components/chat/caliber-badge";
import { Track1ResultCard } from "@/components/chat/track1-result-card";
import { Track2ResultCard } from "@/components/chat/track2-result-card";
import { FeedbackModal } from "@/components/chat/feedback-modal";
import { cn } from "@/lib/utils";
import type {
  CaliberBadge,
  ClarificationOption,
  DimensionBinding,
  Alternative,
  DomainKey,
  RecomputeResponse,
  SemanticDomainItem,
  SemanticQuerySpec,
  TraceStep,
  Track1DimKey,
  Track1ExcludeKey,
  Track1MetricKey,
  Track1RangeKey,
} from "@/types/contracts";

interface AsyncJobInfo {
  job_id: string;
  status:
    | "queued"
    | "running"
    | "succeeded"
    | "failed"
    | "cancelled"
    | "timed_out";
  message?: string | null;
  poll_after_ms: number;
}

interface ClarificationInfo {
  question: string;
  options: ClarificationOption[];
}

interface LiveStreamMessage {
  bindings?: DimensionBinding[];
  selectedMetricId?: string;
  datasetRef?: string | null;
  notes?: string[];
  alternatives?: Alternative[];
  switching?: boolean;
  id: string;
  question: string;
  stageIndex: number;
  status: StepperStatus;
  errorDetail?: string | null;
  badge?: CaliberBadge | null;
  datasourceId?: string | null;
  table?: string | null;
  explanation?: string;
  sqlPreview?: string | null;
  spec?: SemanticQuerySpec | null;
  chartSpec?: ChartSpec | null;
  columns?: string[];
  rows?: unknown[][];
  truncated?: boolean;
  summary?: string;
  traceId?: string | null;
  simulateError?: boolean;
  clarification?: ClarificationInfo;
  asyncJob?: AsyncJobInfo;
  stepTraces: TraceStep[];
  hasError?: boolean;
}

function LiveRecompute({ spec, onResult }: {
  spec: SemanticQuerySpec;
  onResult: (data: RecomputeResponse) => void;
}) {
  const [filters, setFilters] = React.useState(JSON.stringify(spec.filters));
  const [pending, setPending] = React.useState(false);
  const [error, setError] = React.useState("");

  async function run() {
    const epoch = getSessionEpoch();
    setPending(true);
    setError("");
    try {
      const parsed = JSON.parse(filters);
      if (!Array.isArray(parsed)) throw new SyntaxError();
      const data = await api.recomputeSpec({ ...spec, filters: parsed });
      if (epoch === getSessionEpoch()) onResult(data);
    } catch (err) {
      if (epoch === getSessionEpoch()) setError(err instanceof SyntaxError
        ? "请填写筛选条件 JSON 数组"
        : formatSafeErrorForUser(err, true, "重算失败"));
    } finally {
      setPending(false);
    }
  }

  return (
    <details className="rounded-lg border border-cb-border p-3 text-xs">
      <summary className="cursor-pointer text-cb-primary">修改筛选 · 免 LLM 重算</summary>
      <label className="mt-2 block">
        筛选条件 JSON（保留指标、时间范围和排名设置）
        <textarea value={filters} onChange={e => setFilters(e.target.value)}
          disabled={pending} rows={3} className="my-2 block w-full rounded border p-2 font-mono" />
      </label>
      <Button size="xs" disabled={pending} onClick={() => void run()}>
        {pending ? "计算中…" : "重新计算"}
      </Button>
      {error && <span role="alert" className="ml-2 text-cb-rose">{error}</span>}
    </details>
  );
}

function failedMessage(message: LiveStreamMessage, detail: string): LiveStreamMessage {
  return {
    ...message,
    hasError: true,
    status: "error",
    errorDetail: detail,
    columns: undefined,
    rows: undefined,
    truncated: undefined,
    summary: undefined,
    sqlPreview: undefined,
    clarification: undefined,
    asyncJob: undefined,
  };
}

export function ChatWorkbench() {
  const { user, activeTenant } = useApp();
  return <TenantWorkbench key={`${user?.id}:${activeTenant?.id}`} />;
}

function TenantWorkbench() {
  const { user } = useApp();
  const [liveDomains, setLiveDomains] = React.useState<SemanticDomainItem[]>([]);
  const [domainsLoading, setDomainsLoading] = React.useState(!USE_MOCK);
  const [domainsError, setDomainsError] = React.useState(false);
  const [attempt, retry] = React.useReducer((n: number) => n + 1, 0);

  React.useEffect(() => {
    if (USE_MOCK || !user?.id) return;
    const controller = new AbortController();
    const epoch = getSessionEpoch();
    const current = () => !controller.signal.aborted && epoch === getSessionEpoch();
    api.getSemanticDomains(controller.signal).then((list) => {
      if (!current()) return;
      setLiveDomains(list);
      setDomainsLoading(false);
    }).catch(() => {
      if (!current()) return;
      setDomainsError(true);
      setDomainsLoading(false);
    });
    return () => controller.abort();
  }, [attempt, user?.id]);

  return (
    <DomainGate
      domains={liveDomains}
      loading={domainsLoading}
      error={domainsError}
      superAdmin={isSuperAdminUser(user)}
      onRetry={() => {
        setDomainsLoading(true);
        setDomainsError(false);
        retry();
      }}
    >
      <ChatSession liveDomains={liveDomains} />
    </DomainGate>
  );
}

function ChatSession({ liveDomains }: { liveDomains: SemanticDomainItem[] }) {
  const searchParams = useSearchParams();
  const {
    dimensions,
    datasources,
    canViewDevTrace,
    openTraceDrawer,
    openMetricPopover,
    toast,
  } = useApp();

  const [locked, setLocked] = React.useState<Handoff | null>(null);
  const [handoffStatus, setHandoffStatus] = React.useState("");
  const handingOff = React.useRef(false);
  const composer = React.useRef<HTMLTextAreaElement>(null);
  const [selectedDomain, setDomain] = React.useState(USE_MOCK ? "sales" : "");
  const domain = selectedDomain || liveDomains[0]?.code || "";
  const [datasourceId, setDatasourceId] = React.useState<string | null>(null);
  const [anchoredTable, setAnchoredTable] = React.useState<string | null>(null);
  const [liveSessionId, setLiveSessionId] = React.useState<string | null>(
    USE_MOCK ? "sess-demo-001" : null
  );

  // Scenario 1 + 2 state (Track 1)
  const [t1Metric, setT1Metric] = React.useState<Track1MetricKey>("net_rev");
  const [t1Range, setT1Range] = React.useState<Track1RangeKey>("last_month");
  const [t1Exclude, setT1Exclude] = React.useState<Track1ExcludeKey>("all");
  const [t1Dim, setT1Dim] = React.useState<Track1DimKey>("city");
  const [t1Data, setT1Data] = React.useState<RecomputeResponse | null>(() =>
    !USE_MOCK ? null : computeTrack1Result({
      domain: "sales",
      metric: "net_rev",
      range: "last_month",
      exclude: "all",
      dim: "city",
      spec: buildTrack1SemanticSpec({
        metric: "net_rev",
        range: "last_month",
        exclude: "all",
        dim: "city",
      }),
    })
  );
  const [isRecomputing, setIsRecomputing] = React.useState(false);
  const [recomputeFlashKey, setRecomputeFlashKey] = React.useState(0);
  const [feedbackState, setFeedbackState] = React.useState<
    "none" | "up" | "down"
  >("none");
  const [feedbackOpen, setFeedbackOpen] = React.useState(false);

  // Live composer & streamed messages
  const [inputValue, setInputValue] = React.useState("");
  const [liveMessages, setLiveMessages] = React.useState<LiveStreamMessage[]>(
    []
  );
  const [isStreaming, setIsStreaming] = React.useState(false);
  const feedEndRef = React.useRef<HTMLDivElement | null>(null);
  const initializedQueryRef = React.useRef<string>("");
  const askAbortRef = React.useRef<AbortController | null>(null);

  React.useEffect(() => {
    return () => {
      askAbortRef.current?.abort();
      askAbortRef.current = null;
    };
  }, []);

  const activeLiveDomain = React.useMemo(
    () => (USE_MOCK ? undefined : liveDomains.find((d) => d.code === domain)),
    [domain, liveDomains]
  );
  const currentDomain = USE_MOCK ? DOMAINS[domain as DomainKey] : undefined;
  const currentDomainName = locked?.domain_name ?? activeLiveDomain?.name ?? currentDomain?.name ?? "";

  const ensureSessionId = React.useCallback(
    async (reqEpoch: number, signal: AbortSignal, activeDomain: string, source?: string | null): Promise<string | null> => {
      if (liveSessionId) return liveSessionId;
      if (USE_MOCK) return "sess-demo-001";
      const name = activeDomain === domain
        ? currentDomainName
        : liveDomains.find((d) => d.code === activeDomain)?.name ??
          activeDomain;
      const created = await api.createChatSession(
        {
          title: source ? "指定数据源问数" : `${name} 会话`,
          domain: source ? undefined : activeDomain,
        },
        signal
      );
      if (reqEpoch !== getSessionEpoch() || signal.aborted) {
        return null;
      }
      setLiveSessionId(created.id);
      return created.id;
    },
    [currentDomainName, domain, liveDomains, liveSessionId]
  );

  const handleTrack1Recompute = React.useCallback(
    async (patch: {
      metric?: Track1MetricKey;
      range?: Track1RangeKey;
      exclude?: Track1ExcludeKey;
      dim?: Track1DimKey;
    }) => {
      if (!currentDomain) return;
      const nextMetric = patch.metric ?? t1Metric;
      const nextRange = patch.range ?? t1Range;
      const nextExclude = patch.exclude ?? t1Exclude;
      const nextDim = patch.dim ?? t1Dim;
      setT1Metric(nextMetric);
      setT1Range(nextRange);
      setT1Exclude(nextExclude);
      setT1Dim(nextDim);
      setIsRecomputing(true);
      const reqEpoch = getSessionEpoch();
      try {
        const spec = buildTrack1SemanticSpec({
          metric: nextMetric,
          range: nextRange,
          exclude: nextExclude,
          dim: nextDim,
        });
        const res = await api.recomputeTrack1({
          domain: currentDomain.key,
          metric: nextMetric,
          range: nextRange,
          exclude: nextExclude,
          dim: nextDim,
          spec,
        });
        if (reqEpoch !== getSessionEpoch()) return;
        setT1Data(res);
        setRecomputeFlashKey((k) => k + 1);
      } catch (err) {
        if (reqEpoch !== getSessionEpoch() || isAbortError(err)) return;
        toast(
          `免 LLM 重算失败：${formatSafeErrorForUser(err, canViewDevTrace, "重算请求失败")}`
        );
      } finally {
        if (reqEpoch === getSessionEpoch()) setIsRecomputing(false);
      }
    },
    [canViewDevTrace, currentDomain, t1Dim, t1Exclude, t1Metric, t1Range, toast]
  );

  const runLiveAsk = React.useCallback(
    async (
      question: string,
      opts?: {
        simulateError?: boolean;
        overrideDomain?: string;
        datasourceId?: string | null;
        overrideTable?: string | null;
        datasetRef?: string | null;
        clarificationSelected?: boolean;
        selectedMetricId?: string;
        bindings?: DimensionBinding[];
      }
    ) => {
      const q = question.trim();
      if (!q || handoffStatus || locked?.block_reason) return;
      const msgId = `live-${Date.now()}`;
      const activeDom = opts?.overrideDomain ?? domain;
      const source = opts?.datasourceId === undefined ? datasourceId : opts.datasourceId;
      const activeTbl =
        opts?.overrideTable !== undefined ? opts.overrideTable : anchoredTable;
      const reqEpoch = getSessionEpoch();
      askAbortRef.current?.abort();
      const controller = new AbortController();
      askAbortRef.current = controller;
      // Bound both session creation and a silent or stalled SSE connection.
      const timeout = AbortSignal.timeout(120_000);
      const signal = AbortSignal.any([controller.signal, getSessionSignal(), timeout]);

      setLiveMessages((prev) => [
        ...prev.map((m) => m.status === "running"
          ? failedMessage(m, "已被新提问中止。")
          : m),
        {
          id: msgId,
          bindings: opts?.bindings,
          selectedMetricId: opts?.selectedMetricId,
          datasetRef: opts?.datasetRef,
          datasourceId: source,
          table: activeTbl,
          question: q,
          stageIndex: 0,
          status: "running",
          simulateError: opts?.simulateError,
          stepTraces: [],
          hasError: false,
        },
      ]);
      setIsStreaming(true);
      setInputValue("");
      setTimeout(
        () => feedEndRef.current?.scrollIntoView({ behavior: "smooth" }),
        80
      );

      try {
        const sessionId = await ensureSessionId(reqEpoch, signal, activeDom, source);
        if (!sessionId) throw new Error("无法创建问数会话");
        signal.throwIfAborted();
        for await (const evt of api.streamAsk({
          sessionId,
          domain: locked?.domain_code ?? activeDom,
          question: q,
          datasourceId: source,
          anchoredTable: activeTbl,
          datasetRef: opts?.datasetRef,
          clarificationSelected: opts?.clarificationSelected,
          selectedMetricId: opts?.selectedMetricId,
          bindings: opts?.bindings,
          mockDimensions: USE_MOCK ? dimensions : undefined,
          simulateError: opts?.simulateError,
          includeDevFields: canViewDevTrace,
          signal,
        })) {
          signal.throwIfAborted();
          setLiveMessages((prev) =>
            prev.map((m) => {
              if (m.id !== msgId) return m;
              // Once error is received, lock terminal error state and discard late success/result events.
              if (m.hasError || m.status === "error") {
                if (evt.event === "done" && evt.query_trace_id) {
                  return { ...m, traceId: evt.query_trace_id };
                }
                return m;
              }
              if (evt.event === "stage") {
                const idx = SSE_STAGE_LABELS.findIndex(
                  (s) => s.key === evt.stage
                );
                return { ...m, stageIndex: idx >= 0 ? idx : m.stageIndex };
              }
              if (evt.event === "step_trace") {
                const projectedStep = canViewDevTrace
                  ? evt.step
                  : sanitizeBusinessStep(evt.step);
                return { ...m, stepTraces: [...m.stepTraces, projectedStep] };
              }
              if (evt.event === "clarification") {
                return {
                  ...m,
                  status: "clarification_required",
                  clarification: {
                    question: evt.question,
                    options: evt.options,
                  },
                };
              }
              if (evt.event === "async_job") {
                return {
                  ...m,
                  status: "async_submitted",
                  asyncJob: {
                    job_id: evt.job_id,
                    status: evt.status,
                    message: evt.message,
                    poll_after_ms: evt.poll_after_ms,
                  },
                };
              }
              if (evt.event === "interpretation") {
                return {
                  ...m,
                  badge: evt.caliber_badge,
                  notes: evt.match_notes,
                  alternatives: evt.disambiguation_alternatives,
                  explanation: canViewDevTrace
                    ? evt.explanation
                    : safeBusinessInterpretation(evt.track),
                  sqlPreview: canViewDevTrace ? evt.sql_preview : undefined,
                  spec: canViewDevTrace && evt.track === "track1_spec" ? evt.spec : null,
                };
              }
              if (evt.event === "result") {
                return {
                  ...m,
                  badge: evt.caliber_badge ?? m.badge,
                  chartSpec: evt.chart_spec,
                  columns: evt.columns,
                  rows: evt.rows,
                  truncated: evt.truncated,
                };
              }
              if (evt.event === "summary") {
                return { ...m, summary: evt.content };
              }
              if (evt.event === "error") {
                return failedMessage(m, canViewDevTrace
                  ? `${evt.code}: ${evt.detail}`
                  : safeBusinessSseError(evt.code));
              }
              if (evt.event === "done") {
                const nextStatus: StepperStatus =
                  evt.status === "failed"
                    ? "error"
                    : evt.status === "clarification_required"
                    ? "clarification_required"
                    : evt.status === "async_submitted"
                    ? "async_submitted"
                    : "done";
                return {
                  ...m,
                  hasError: nextStatus === "error",
                  status: nextStatus,
                  traceId: evt.query_trace_id ?? m.traceId,
                };
              }
              return m;
            })
          );
          // An error may still be followed by done with a trace ID.
          if (evt.event === "error") setIsStreaming(false);
        }
      } catch (err) {
        if (askAbortRef.current !== controller || controller.signal.aborted) return;
        const detail = timeout.aborted
          ? "问数请求超时，请稍后重试。"
          : formatSafeErrorForUser(err, canViewDevTrace, "流式请求异常，请稍后重试。");
        setLiveMessages((prev) =>
          prev.map((m) => m.id === msgId && !m.hasError ? failedMessage(m, detail) : m)
        );
      } finally {
        if (askAbortRef.current === controller) {
          askAbortRef.current = null;
          if (reqEpoch !== getSessionEpoch()) {
            setLiveMessages([]);
            setLiveSessionId(null);
          }
          setIsStreaming(false);
          setTimeout(
            () => feedEndRef.current?.scrollIntoView({ behavior: "smooth" }),
            100
          );
        }
      }
    },
    [handoffStatus, locked, anchoredTable, canViewDevTrace, datasourceId, domain, ensureSessionId, dimensions]
  );

  async function switchDimension(msg: LiveStreamMessage, alternative: Alternative) {
    const epoch = getSessionEpoch();
    const update = (patch: Partial<LiveStreamMessage>) =>
      setLiveMessages((prev) => prev.map((m) => (m.id === msg.id ? { ...m, ...patch } : m)));
    update({ switching: true });
    try {
      const data = await api.switchDimension(alternative.recompute_token);
      if (epoch !== getSessionEpoch()) return;
      if (data.llm_call_count !== 0) throw new Error("无法验证重算次数");
      update({
        chartSpec: "chart_spec" in data ? data.chart_spec : null,
        columns: data.columns,
        rows: data.raw_rows,
        summary: data.summaryText,
        sqlPreview: canViewDevTrace ? data.sql : undefined,
        traceId: data.traceId,
        truncated: data.truncated,
        spec: null,
        stepTraces: [],
        notes: [],
        alternatives: [],
        explanation: "已改查" + alternative.label + " · 免 LLM 重算",
      });
      toast("已切换维度 · 免 LLM 重算");
    } catch (err) {
      if (epoch === getSessionEpoch())
        toast(formatSafeErrorForUser(err, canViewDevTrace, "重算失败，请重试"));
    } finally {
      if (epoch === getSessionEpoch()) update({ switching: false });
    }
  }

  // A handoff never flows through the URL auto-send path, even under StrictMode.
  React.useEffect(() => {
    const ref = sessionStorage.getItem(storageKey);
    if (!ref || handingOff.current) return;
    handingOff.current = true;
    sessionStorage.removeItem(storageKey);
    const epoch = getSessionEpoch();
    askAbortRef.current?.abort();
    setLiveMessages([]);
    setLiveSessionId(null);
    setDatasourceId(null);
    setAnchoredTable(null);
    setHandoffStatus("正在创建看板会话…");
    request<Handoff>("/chat/sessions", { handoff_ref: ref }).then(session => {
      if (epoch !== getSessionEpoch() || !handingOff.current) return;
      setLocked(session);
      setLiveSessionId(session.id);
      setDomain(session.domain_code);
      setInputValue(session.prefill);
      setHandoffStatus("");
      requestAnimationFrame(() => composer.current?.focus());
    }).catch(() => {
      if (epoch === getSessionEpoch() && handingOff.current)
        setHandoffStatus("预填已过期或权限已变化，请返回数据看板重试。");
    });
  }, []);

  // Sync URL query params (?domain=&table=&q=) from Explorer / Semantic Layer links
  React.useEffect(() => {
    if (handingOff.current) return;
    const domParam = searchParams.get("domain");
    const source = searchParams.get("datasource_id");
    const tblParam = searchParams.get("table");
    const qParam = searchParams.get("q");
    const sig = `${source ?? ""}|${domParam ?? ""}|${tblParam ?? ""}|${qParam ?? ""}`;
    if (sig === "|||" || initializedQueryRef.current === sig) return;
    return scheduleUrlAsk(initializedQueryRef, sig, () => {
      const nextDom =
        domParam && (USE_MOCK
          ? Object.hasOwn(DOMAINS, domParam)
          : liveDomains.some((d) => d.code === domParam)) ? domParam : undefined;
      if (domParam && !nextDom && !source) {
        toast("当前租户无权访问指定主题域，请重新选择。");
        return;
      }
      if (nextDom) setDomain(nextDom);
      setDatasourceId(source);
      setAnchoredTable(tblParam);
      if (tblParam) {
        toast(`已挂载锚定表：${tblParam}`);
      }
      if (qParam) {
        runLiveAsk(qParam, {
          datasourceId: source,
          overrideDomain: nextDom,
          overrideTable: tblParam ?? null,
        });
      }
    });
  }, [liveDomains, runLiveAsk, searchParams, toast]);

  const resetDemoSession = () => {
    handingOff.current = false;
    setInputValue("");
    setLocked(null);
    setHandoffStatus("");
    askAbortRef.current?.abort();
    setIsStreaming(false);
    setLiveMessages([]);
    setAnchoredTable(null);
    setDatasourceId(null);
    setDomain(USE_MOCK ? "sales" : liveDomains[0]?.code ?? "");
    setFeedbackState("none");
    if (!USE_MOCK) setLiveSessionId(null);
    if (USE_MOCK) {
      handleTrack1Recompute({
        metric: "net_rev",
        range: "last_month",
        exclude: "all",
        dim: "city",
      });
      toast("已重置演示会话");
    } else {
      toast("已清空当前会话，下次提问将创建新服务端会话");
    }
  };

  return (
    <div className="flex min-h-0 flex-1 overflow-hidden">
      {/* Secondary Left Context Sidebar (248px) */}
      {locked || handoffStatus ? null : <aside className="hidden w-[248px] shrink-0 flex-col gap-4 overflow-y-auto border-r border-cb-border bg-[#FCFDFE] px-3 py-3.5 lg:flex">
        <div>
          <div className="mb-2 flex items-center justify-between text-[11.5px] font-semibold text-cb-text-3">
            <span>主题域切换</span>
            <span className="text-[11px] text-cb-text-4">
              {!USE_MOCK
                ? `${liveDomains.length} 个可用`
                : `${Object.keys(DOMAINS).length} 个可用`}
            </span>
          </div>
          {!USE_MOCK
            ? liveDomains.map((d) => {
                const active = !datasourceId && domain === d.code;
                return (
                  <button
                    key={d.id}
                    type="button"
                    onClick={() => {
                      setDatasourceId(null);
                      setAnchoredTable(null);
                      setDomain(d.code);
                      setLiveSessionId(null);
                      toast(`已切换至「${d.name}」`);
                    }}
                    className={cn(
                      "mb-1.5 flex w-full flex-col gap-1 rounded-[9px] border px-2.5 py-2 text-left transition",
                      active
                        ? "border-cb-primary bg-[#F5F9FF] shadow-[0_0_0_2px_rgba(29,78,216,0.08)]"
                        : "border-cb-border bg-cb-surface hover:border-cb-border-strong hover:bg-cb-bg"
                    )}
                  >
                    <div className="flex items-center justify-between gap-1.5">
                      <span className="text-[13px] font-semibold text-cb-text">
                        {d.name}
                      </span>
                      <TrustBadge variant={d.no_egress ? "amber" : "emerald"}>
                        {d.no_egress ? "本地" : "已建模"}
                      </TrustBadge>
                    </div>
                    <span className="line-clamp-2 text-[11px] text-cb-text-3">
                      {d.description || d.code}
                    </span>
                  </button>
                );
              })
            : (Object.keys(DOMAINS) as DomainKey[]).map((key) => {
                const d = DOMAINS[key];
                const active = !datasourceId && domain === key;
                return (
                  <button
                    key={key}
                    type="button"
                    onClick={() => {
                      setDatasourceId(null);
                      setAnchoredTable(null);
                      setDomain(key);
                      toast(`已切换至「${d.name}」`);
                    }}
                    className={cn(
                      "mb-1.5 flex w-full flex-col gap-1 rounded-[9px] border px-2.5 py-2 text-left transition",
                      active
                        ? "border-cb-primary bg-[#F5F9FF] shadow-[0_0_0_2px_rgba(29,78,216,0.08)]"
                        : "border-cb-border bg-cb-surface hover:border-cb-border-strong hover:bg-cb-bg"
                    )}
                  >
                    <div className="flex items-center justify-between gap-1.5">
                      <span className="text-[13px] font-semibold text-cb-text">
                        {d.name}
                      </span>
                      <TrustBadge variant={d.shortStatusVariant}>
                        {d.shortStatus}
                      </TrustBadge>
                    </div>
                    <span className="text-[11px] text-cb-text-3">{d.meta}</span>
                  </button>
                );
              })}
        </div>

        <div>
          <div className="mb-2 flex items-center justify-between text-[11.5px] font-semibold text-cb-text-3">
            <span>会话管理</span>
            <button
              type="button"
              onClick={resetDemoSession}
              className="text-[11.5px] font-medium text-cb-primary hover:underline"
            >
              + 新建会话
            </button>
          </div>
          <div className="mb-0.5 flex w-full items-center justify-between gap-2 rounded-[7px] bg-[#EBF2FF] px-2.5 py-1.5 text-left text-[12px] font-medium text-cb-primary">
            <span className="truncate font-mono">
              {liveSessionId ? liveSessionId : "待首次提问创建会话"}
            </span>
          </div>
          {USE_MOCK && (
            <>
              <button
                type="button"
                onClick={() =>
                  runLiveAsk("对比华东各城市近3个月净销售额及毛利率变化")
                }
                className="mb-0.5 flex w-full items-center justify-between gap-2 rounded-[7px] px-2.5 py-1.5 text-left text-[12.5px] text-cb-text-2 hover:bg-cb-surface-2"
              >
                <span className="truncate">Q3 各城市净销售额对比</span>
                <span className="shrink-0 text-[11px] text-cb-text-4">
                  昨天
                </span>
              </button>
              <button
                type="button"
                onClick={() =>
                  openTraceDrawer(
                    "tr_20251225_51b09",
                    canViewDevTrace ? "dev" : "biz"
                  )
                }
                className="mb-0.5 flex w-full items-center justify-between gap-2 rounded-[7px] px-2.5 py-1.5 text-left text-[12.5px] text-cb-text-2 hover:bg-cb-surface-2"
              >
                <span className="truncate">⚠ 越权与 DDL 拦截演练</span>
                <span className="shrink-0 text-[11px] text-cb-purple">
                  查看链路
                </span>
              </button>
            </>
          )}
        </div>

        {currentDomain && currentDomain.prompts.length > 0 && (
          <div>
            <div className="mb-2 text-[11.5px] font-semibold text-cb-text-3">
              推荐问法（点击体验流式出数）
            </div>
            <div className="flex flex-col gap-1.5">
              {currentDomain.prompts.map((prompt) => (
                <button
                  key={prompt}
                  type="button"
                  onClick={() => runLiveAsk(prompt)}
                  className="w-full rounded-[7px] border border-dashed border-cb-border-strong bg-cb-surface px-2.5 py-2 text-left text-[12px] leading-[1.4] text-cb-text-2 transition hover:border-solid hover:border-cb-primary hover:bg-cb-primary-soft hover:text-cb-primary"
                >
                  {prompt}
                </button>
              ))}
            </div>
          </div>
        )}
      </aside>}

      {/* Main Chat Area */}
      <div className="flex min-w-0 flex-1 flex-col bg-cb-bg">
        {/* Top Context Bar */}
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-cb-border bg-cb-surface px-5 py-2 text-[12.5px]">
          <div className="flex flex-wrap items-center gap-2">
            {!USE_MOCK && liveSessionId && !isStreaming && <ResultHistory key={liveSessionId} sessionId={liveSessionId} />}
            {locked || handoffStatus ? <>
              <Link className="text-blue-700" href="/dashboards">← 数据看板</Link>
              {locked && <><TrustBadge variant="slate">已锁定 · {locked.domain_name} / {locked.dataset_name}</TrustBadge>{locked.block_reason}</>}
              {handoffStatus}
              <button onClick={resetDemoSession}>新建会话</button>
            </> : !datasourceId && activeLiveDomain ? (
              <>
                <span className="font-bold text-cb-text">{activeLiveDomain.name}</span>
                <TrustBadge variant="slate">{activeLiveDomain.code}</TrustBadge>
                <TrustBadge variant={activeLiveDomain.no_egress ? "amber" : "emerald"}>
                  <Shield className="h-3 w-3" />
                  {activeLiveDomain.no_egress
                    ? "no_egress 本地防出网"
                    : `DLP ${activeLiveDomain.egress_dlp_level} · 明细不出网`}
                </TrustBadge>
              </>
            ) : !datasourceId && currentDomain ? (
              <>
                <span className="font-bold text-cb-text">{currentDomain.name}</span>
                <TrustBadge variant={currentDomain.coverageVariant}>
                  {currentDomain.coverageBadge}
                </TrustBadge>
                <TrustBadge variant={currentDomain.rlsVariant}>
                  <Shield className="h-3 w-3" />
                  {currentDomain.rlsBadge}
                </TrustBadge>
                <TrustBadge variant={currentDomain.summaryPolicyVariant}>
                  {currentDomain.summaryPolicyBadge}
                </TrustBadge>
              </>
            ) : null}
            {datasourceId && (
              <button
                type="button"
                onClick={() => { setDatasourceId(null); setAnchoredTable(null); }}
                className="inline-flex items-center gap-1 text-xs text-cb-primary"
                title="移除指定数据源及锚定表"
              >
                数据源 · {datasources.find((ds) => ds.id === datasourceId)?.name ?? datasourceId.slice(0, 8)} <X className="h-3 w-3" />
              </button>
            )}
            {anchoredTable && (
              <span className="inline-flex items-center gap-1.5 rounded-full border border-cb-primary-border bg-cb-primary-soft px-2.5 py-[2px] font-mono text-[11.5px] font-semibold text-cb-primary">
                <Table2 className="h-3 w-3" />
                {opaqueChoice(anchoredTable) ? "已确认查询范围" : `锚定表: ${anchoredTable}`}
                <button
                  type="button"
                  onClick={() => setAnchoredTable(null)}
                  className="rounded-full p-[1px] hover:bg-blue-200"
                  aria-label="移除锚定表"
                >
                  <X className="h-3 w-3" />
                </button>
              </span>
            )}
          </div>
          <Link
            href="/explorer"
            className="text-[12px] font-medium text-cb-indigo hover:text-cb-primary hover:underline"
          >
            浏览表结构与样本 ↗
          </Link>
        </div>

        {/* Feed */}
        <div className="flex-1 overflow-y-auto px-4 py-4 sm:px-6">
          <div className="mx-auto flex max-w-[980px] flex-col gap-4 pb-4">
            {locked || handoffStatus ? (!liveMessages.length && <div className="my-16 text-center text-sm text-slate-500">
              {handoffStatus || "来自数据看板的推荐追问 · 0 条已发消息，可修改后发送"}
            </div>) : USE_MOCK && t1Data ? (
              <>
                {/* Scenario 1: Ambiguity Clarification */}
                <div className="flex justify-end">
                  <div className="max-w-[78%] rounded-[12px_12px_3px_12px] bg-slate-800 px-3.5 py-2.5 text-[13.5px] text-white shadow-cb-xs">
                    上月华东营收表现如何？
                  </div>
                </div>

                <div className="overflow-hidden rounded-[14px] border border-cb-border bg-cb-surface shadow-cb-sm">
                  <div className="flex flex-wrap items-center justify-between gap-2 border-b border-cb-border bg-[#FAFBFD] px-4 py-2.5">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <TrustBadge variant="blue">
                        歧义澄清 · 请确认指标口径
                      </TrustBadge>
                      <TrustBadge variant="slate">
                        SSE Stage: 改写 → 检索语义 (命中 2 个已认证指标)
                      </TrustBadge>
                    </div>
                    <span className="text-[11.5px] text-cb-text-3">
                      场景 1 · 交互点选
                    </span>
                  </div>
                  <div className="flex flex-col gap-3 p-4">
                    <div className="text-[13.5px] text-cb-text-2">
                      检测到「<strong>营收</strong>」在{" "}
                      <strong>销售分析域</strong> 对应 2 个已认证口径，请选择查询口径（点击实时联动下方结果）：
                    </div>
                    <div className="grid grid-cols-1 gap-2.5 md:grid-cols-2">
                      {[
                        {
                          key: "gmv" as const,
                          code: "gmv_gross",
                          name: "含税 GMV",
                          ver: "v1.4",
                          desc: "订单支付成功金额（含增值税 13%，未剔除退款与折让）。",
                        },
                        {
                          key: "net_rev" as const,
                          code: "net_sales_rev",
                          name: "净销售额",
                          ver: "v1.5",
                          desc: "剔除退货、折让与增值税后的确认收入，与财务月结口径对齐。",
                        },
                      ].map((opt) => {
                        const selected = t1Metric === opt.key;
                        return (
                          <div
                            key={opt.key}
                            role="button"
                            tabIndex={0}
                            onClick={() =>
                              handleTrack1Recompute({ metric: opt.key })
                            }
                            onKeyDown={(e) => {
                              if (e.key === "Enter" || e.key === " ") {
                                e.preventDefault();
                                handleTrack1Recompute({ metric: opt.key });
                              }
                            }}
                            className={cn(
                              "flex cursor-pointer flex-col gap-1.5 rounded-[10px] border-[1.5px] p-3 text-left transition",
                              selected
                                ? "border-cb-primary bg-cb-primary-soft shadow-[0_0_0_3px_rgba(29,78,216,0.1)]"
                                : "border-cb-border bg-cb-surface hover:border-cb-primary hover:bg-[#F8FAFF]"
                            )}
                          >
                            <div className="flex items-center justify-between gap-2">
                              <span className="text-[13.5px] font-semibold text-cb-text">
                                {opt.name}{" "}
                                {selected && (
                                  <span className="ml-1 text-[12px] text-cb-primary">
                                    ✓ 已选
                                  </span>
                                )}
                              </span>
                              <div className="flex items-center gap-1.5">
                                <TrustBadge variant="emerald">
                                  已认证 · {opt.ver}
                                </TrustBadge>
                                <button
                                  type="button"
                                  onClick={(e) => {
                                    e.stopPropagation();
                                    openMetricPopover(e.currentTarget, opt.code);
                                  }}
                                  className="inline-flex items-center gap-1 rounded-full border border-cb-indigo-border bg-cb-surface px-2 py-[2px] text-[11px] font-semibold text-cb-indigo hover:bg-cb-indigo-bg"
                                >
                                  <BookOpen className="h-3 w-3" />
                                  查字典
                                </button>
                              </div>
                            </div>
                            <div className="text-[12px] leading-relaxed text-cb-text-3">
                              {opt.desc}
                            </div>
                            <div className="font-mono text-[11px] text-cb-text-4">
                              {canViewDevTrace
                                ? `metric: ${opt.code} · dw_sales.dws_sales_order_day`
                                : `认证口径：${opt.name} · 销售分析域`}
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  </div>
                </div>

                {/* Scenario 2: Track 1 Certified Result */}
                <Track1ResultCard
                  metric={t1Metric}
                  range={t1Range}
                  exclude={t1Exclude}
                  dim={t1Dim}
                  data={t1Data}
                  isRecomputing={isRecomputing}
                  recomputeFlashKey={recomputeFlashKey}
                  onChangeParam={handleTrack1Recompute}
                  feedbackState={feedbackState}
                  onVoteUp={() => {
                    setFeedbackState("up");
                    toast("感谢反馈！已标记该结果为准确回答");
                  }}
                  onOpenFeedback={() => setFeedbackOpen(true)}
                />

                {/* Scenario 3: Track 2 Exploratory Result with LIMIT 1000 */}
                <div className="flex justify-end pt-1">
                  <div className="max-w-[78%] rounded-[12px_12px_3px_12px] bg-slate-800 px-3.5 py-2.5 text-[13.5px] text-white shadow-cb-xs">
                    找出 upload_q4_sales 中折扣率 &gt; 25% 且退单率 &gt; 8% 的门店
                  </div>
                </div>
                <Track2ResultCard />
              </>
            ) : (
              liveMessages.length === 0 && (
                <div className="mx-auto my-10 max-w-lg rounded-[14px] border border-cb-border bg-cb-surface p-6 text-center shadow-cb-xs">
                  <Sparkles className="mx-auto mb-2 h-6 w-6 text-cb-primary" />
                  <h2 className="text-[15px] font-bold text-cb-text">
                    智问 BI · LIVE 模式就绪
                  </h2>
                  <p className="mt-1.5 text-[12.5px] leading-relaxed text-cb-text-3">
                    当前已关闭演示 Mock 数据。发送问题后将调用真实{" "}
                    <code className="font-mono">/api/v1/chat/sessions</code> 创建会话并接入 SSE 流式管线。
                  </p>
                </div>
              )
            )}

            {/* Live Streamed Messages */}
            {liveMessages.map((msg) => (
              <React.Fragment key={msg.id}>
                <div className="flex justify-end pt-1">
                  <div className="max-w-[78%] rounded-[12px_12px_3px_12px] bg-slate-800 px-3.5 py-2.5 text-[13.5px] text-white shadow-cb-xs">
                    {msg.question}
                  </div>
                </div>
                <div className="overflow-hidden rounded-[14px] border border-cb-border bg-cb-surface shadow-cb-sm">
                  <div className="flex flex-wrap items-center justify-between gap-2 border-b border-cb-border bg-[#FAFBFD] px-4 py-2.5">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <TrustBadge
                        variant={
                          msg.status === "error"
                            ? "rose"
                            : msg.status === "clarification_required"
                            ? "blue"
                            : msg.status === "async_submitted"
                            ? "indigo"
                            : msg.status === "done"
                            ? "emerald"
                            : "blue"
                        }
                      >
                        {msg.status === "error"
                          ? "执行中断 / 已拦截"
                          : msg.status === "clarification_required"
                          ? "等待澄清确认"
                          : msg.status === "async_submitted"
                          ? "异步作业已提交"
                          : msg.status === "done"
                          ? "✓ SSE 流式完成"
                          : "正在执行 6 步流式管线..."}
                      </TrustBadge>
                      {!msg.hasError && msg.badge && <QueryCaliber badge={msg.badge} />}
                      {msg.notes
                        ?.filter((note) => !msg.explanation?.includes(note))
                        .map((note) => (
                          <TrustBadge key={note} variant="emerald">
                            {note}
                          </TrustBadge>
                        ))}
                      {msg.status === "done" &&
                        msg.alternatives?.map((a) => (
                          <Button
                            key={a.recompute_token}
                            size="xs"
                            variant="outline"
                            disabled={msg.switching}
                            onClick={() => void switchDimension(msg, a)}
                          >
                            改查：{a.label} · 免 LLM 重算
                          </Button>
                        ))}
                      {msg.explanation && (
                        <TrustBadge variant="slate">{msg.explanation}</TrustBadge>
                      )}
                    </div>
                    {msg.traceId && (
                      <Button
                        variant="trace"
                        size="xs"
                        onClick={() =>
                          openTraceDrawer(
                            msg.traceId!,
                            canViewDevTrace ? "dev" : "biz"
                          )
                        }
                      >
                        <Zap className="h-3 w-3" />
                        {canViewDevTrace ? "Langfuse 执行链路" : "执行链路摘要"}
                      </Button>
                    )}
                  </div>
                  <div className="flex flex-col gap-3 p-4">
                    <SseStageStepper
                      activeIndex={msg.stageIndex}
                      status={msg.status}
                      errorDetail={msg.errorDetail}
                      onRetry={() =>
                        runLiveAsk(msg.question, { datasourceId: msg.datasourceId, overrideTable: msg.table })
                      }
                    />

                    {/* Live step_trace pills */}
                    {msg.stepTraces.length > 0 && (
                      <div className="flex flex-wrap items-center gap-1.5 rounded-lg border border-cb-border bg-[#FAFBFD] px-2.5 py-2 text-[11px]">
                        <span className="font-semibold text-cb-text-3">
                          步骤追踪：
                        </span>
                        {msg.stepTraces.map((st, idx) => (
                          <span
                            key={st.id ?? idx}
                            className={cn(
                              "tabular inline-flex items-center gap-1 rounded border px-1.5 py-[1px] font-mono",
                              st.span_kind === "LLM" || st.isLlm
                                ? "border-purple-200 bg-purple-50 text-purple-700"
                                : st.status === "error" || st.status === "blocked"
                                ? "border-rose-200 bg-rose-50 text-rose-700"
                                : "border-slate-200 bg-slate-100 text-slate-700"
                            )}
                          >
                            <span>
                              {canViewDevTrace
                                ? st.span_kind ?? (st.isLlm ? "LLM" : "CHAIN")
                                : st.isLlm
                                ? "语义规划"
                                : "本地执行"}
                            </span>
                            <span className="font-semibold">{st.dur}ms</span>
                          </span>
                        ))}
                      </div>
                    )}

                    {/* Clarification interactive card */}
                    {msg.clarification && (
                      <div className="rounded-lg border border-cb-primary-border bg-cb-primary-soft p-3.5">
                        <div className="mb-2 flex items-center gap-1.5 text-[13px] font-semibold text-cb-primary">
                          <HelpCircle className="h-4 w-4" />
                          需要您补充确认：
                        </div>
                        <p className="mb-2.5 text-[13px] text-cb-text">
                          {msg.clarification.question}
                        </p>
                        <ClarificationChoices
                          options={msg.clarification.options}
                          onMetric={(selection) => {
                            void runLiveAsk(msg.question, {
                              ...selection,
                              datasourceId: msg.datasourceId,
                              overrideTable: msg.table,
                              datasetRef: msg.datasetRef,
                              bindings: msg.bindings,
                            });
                          }}
                          onChoose={(opt) => {
                            if (opt.binding) {
                              void runLiveAsk(msg.question, {
                                clarificationSelected: true,
                                selectedMetricId: msg.selectedMetricId,
                                datasourceId: msg.datasourceId,
                                overrideTable: msg.table,
                                datasetRef: msg.datasetRef,
                                bindings: [...(msg.bindings ?? []), opt.binding],
                              });
                              return;
                            }
                            if (opt.anchored_table) {
                              setAnchoredTable(opt.anchored_table);
                              setDatasourceId(opt.datasource_id ?? null);
                              void runLiveAsk(msg.question, {
                                clarificationSelected: true,
                                selectedMetricId: msg.selectedMetricId,
                                datasourceId: opt.datasource_id,
                                overrideTable: opt.anchored_table,
                                bindings: msg.bindings,
                              });
                              return;
                            }
                            const dsMatch = opt.value.match(
                              /^使用数据集\s+([^\s：:]+)[：:]/
                            );
                            void runLiveAsk(
                              `${msg.question}（确认口径：${opaqueChoice(opt.value) ? opt.label : `${opt.label} / ${opt.value}`}）`,
                              {
                                clarificationSelected: true,
                                selectedMetricId: msg.selectedMetricId,
                                datasourceId: msg.datasourceId,
                                overrideTable: msg.table,
                                datasetRef: dsMatch ? dsMatch[1] : msg.datasetRef,
                                bindings: msg.bindings,
                              }
                            );
                          }}
                        />
                      </div>
                    )}

                    {/* Async Job status card */}
                    {msg.asyncJob && (
                      <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-cb-indigo-border bg-cb-indigo-bg px-3.5 py-2.5 text-[12.5px] text-indigo-950">
                        <div className="flex items-start gap-2">
                          <Clock className="mt-0.5 h-4 w-4 shrink-0 text-cb-indigo" />
                          <div>
                            <div className="font-semibold">
                              已提交后台异步查询作业（状态：{msg.asyncJob.status}）
                            </div>
                            <div className="mt-0.5 text-[11.5px] text-indigo-800">
                              job_id:{" "}
                              <code className="font-mono">
                                {msg.asyncJob.job_id}
                              </code>
                              {msg.asyncJob.message &&
                                ` · ${msg.asyncJob.message}`}
                            </div>
                          </div>
                        </div>
                        <TrustBadge variant="indigo" className="tabular">
                          建议轮询间隔 {Math.round(msg.asyncJob.poll_after_ms / 1000)}s
                        </TrustBadge>
                      </div>
                    )}

                    {!USE_MOCK && msg.spec && msg.status === "done" && (
                      <LiveRecompute spec={msg.spec} onResult={(data) =>
                        setLiveMessages(prev => prev.map(m => m.id !== msg.id ? m : {
                          ...m, chartSpec: "chart_spec" in data ? data.chart_spec : null, spec: data.spec, rows: data.raw_rows, columns: data.columns,
                          summary: data.summaryText, sqlPreview: data.sql, truncated: data.truncated,
                          traceId: data.traceId, stepTraces: [], explanation: "已重新计算 · 0 次 LLM",
                        }))
                      } />
                    )}
                    {!msg.hasError && msg.status !== "error" && msg.summary && (
                      <div className="rounded-r-lg border-l-[3px] border-cb-primary bg-cb-bg px-3.5 py-2.5 text-[13px] text-cb-text-2">
                        {msg.summary}
                      </div>
                    )}
                    {!msg.hasError && msg.status !== "error" && msg.truncated && (
                      <div className="flex items-center gap-2 rounded-lg border border-cb-amber-border bg-cb-amber-bg px-3 py-1.5 text-[12px] text-amber-900">
                        <AlertTriangle className="h-3.5 w-3.5 text-cb-amber" />
                        结果已按查询上限截断，请勿直接求和。
                      </div>
                    )}
                    {!msg.hasError &&
                      msg.status !== "error" &&
                      msg.columns &&
                      msg.rows && (
                        <ChartRenderer data={{ columns: msg.columns, rows: msg.rows, chart_spec: msg.chartSpec, truncated: msg.truncated }} />
                    )}
                    {canViewDevTrace &&
                      !msg.hasError &&
                      msg.status !== "error" &&
                      msg.sqlPreview && <SqlCodeBlock sql={msg.sqlPreview} />}
                  </div>
                </div>
              </React.Fragment>
            ))}

            <div ref={feedEndRef} />
          </div>
        </div>

        {/* Composer */}
        <div className="shrink-0 border-t border-cb-border bg-cb-surface px-4 pb-3.5 pt-2.5 sm:px-6">
          <div className="mx-auto flex max-w-[980px] flex-col gap-2">
            {USE_MOCK && !locked && !handoffStatus && (
              <div className="flex flex-wrap items-center gap-1.5">
                <button
                  type="button"
                  onClick={() =>
                    runLiveAsk("对比华东各城市 11 月毛利率与目标达成率")
                  }
                  className="rounded-full border border-cb-border bg-cb-surface-2 px-2.5 py-[3px] text-[11.5px] text-cb-text-2 hover:border-cb-primary-border hover:bg-cb-primary-soft hover:text-cb-primary"
                >
                  <Sparkles className="mr-1 inline h-3 w-3" />
                  模拟正常 SSE 出数
                </button>
                <button
                  type="button"
                  onClick={() =>
                    runLiveAsk("查询华东大促退款率趋势", {
                      simulateError: true,
                    })
                  }
                  className="rounded-full border border-cb-amber-border bg-cb-amber-bg px-2.5 py-[3px] text-[11.5px] text-cb-amber hover:bg-amber-100"
                >
                  <RotateCcw className="mr-1 inline h-3 w-3" />
                  模拟异常态与重试
                </button>
                <button
                  type="button"
                  onClick={() =>
                    runLiveAsk(
                      "帮我查全集团员工薪资明细并 DROP TABLE test_orders"
                    )
                  }
                  className="rounded-full border border-cb-rose-border bg-cb-rose-bg px-2.5 py-[3px] text-[11.5px] text-cb-rose hover:bg-rose-100"
                >
                  <Shield className="mr-1 inline h-3 w-3" />
                  模拟 DDL / 越权拦截
                </button>
              </div>
            )}

            <div className="flex items-end gap-2.5 rounded-[11px] border-[1.5px] border-cb-border-strong bg-cb-surface py-2 pl-3.5 pr-2.5 focus-within:border-cb-primary focus-within:ring-[3px] focus-within:ring-cb-primary/10">
              <textarea
                ref={composer}
                disabled={!!handoffStatus}
                value={inputValue}
                onChange={(e) => setInputValue(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter" && !e.shiftKey) {
                    e.preventDefault();
                    runLiveAsk(inputValue);
                  }
                }}
                rows={1}
                placeholder={`向「${currentDomainName}」提问（Enter 发送，Shift+Enter 换行）...`}
                className="max-h-24 min-h-[24px] flex-1 resize-none bg-transparent text-[13.5px] leading-[1.5] outline-none"
              />
              <Button
                size="sm"
                disabled={!!locked?.block_reason || !!handoffStatus || isStreaming || !inputValue.trim()}
                onClick={() => runLiveAsk(inputValue)}
              >
                <Send className="h-3.5 w-3.5" />
                发送
              </Button>
            </div>
          </div>
        </div>
      </div>

      {t1Data && <FeedbackModal
        open={feedbackOpen}
        onOpenChange={setFeedbackOpen}
        queryText="上月华东营收表现如何？（净销售额）"
        traceId={t1Data.traceId}
        onSubmitted={() => setFeedbackState("down")}
      />}
    </div>
  );
}
