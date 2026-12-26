"use client";

import * as React from "react";
import { Copy, Shield } from "lucide-react";
import { Button } from "@/components/ui/button";
import { TrustBadge } from "@/components/shared/trust-badge";
import {
  DlpHighlightedText,
  SqlDiffView,
} from "@/components/shared/sql-viewer";
import { cn } from "@/lib/utils";
import type { AgentTrace, SpanKind, TraceSpan } from "@/types/contracts";

export const SPAN_TYPE_META: Record<
  SpanKind,
  { label: string; icon: string; color: string; badgeCls: string }
> = {
  LLM: {
    label: "LLM",
    icon: "✦",
    color: "#7C3AED",
    badgeCls: "border-purple-300 bg-purple-50 text-purple-700",
  },
  RETRIEVER: {
    label: "RETRIEVER",
    icon: "⌕",
    color: "#0284C7",
    badgeCls: "border-sky-300 bg-sky-50 text-sky-700",
  },
  GUARDRAIL: {
    label: "GUARDRAIL",
    icon: "🛡",
    color: "#4338CA",
    badgeCls: "border-indigo-300 bg-indigo-50 text-indigo-700",
  },
  DB: {
    label: "DB",
    icon: "⛁",
    color: "#059669",
    badgeCls: "border-emerald-300 bg-emerald-50 text-emerald-700",
  },
  PYTHON_COMPUTE: {
    label: "PYTHON_COMPUTE",
    icon: "ƒ",
    color: "#0D9488",
    badgeCls: "border-teal-300 bg-teal-50 text-teal-700",
  },
  CHAIN: {
    label: "CHAIN",
    icon: "◫",
    color: "#64748B",
    badgeCls: "border-slate-300 bg-slate-100 text-slate-600",
  },
};

export function SpanTypeBadge({
  type,
  className,
}: {
  type: SpanKind;
  className?: string;
}) {
  const meta = SPAN_TYPE_META[type];
  return (
    <span
      className={cn(
        "inline-flex shrink-0 items-center gap-0.5 rounded border px-1.5 py-[1px] font-mono text-[9.5px] font-bold leading-[1.35] tracking-wide",
        meta.badgeCls,
        className
      )}
    >
      <span>{meta.icon}</span>
      <span>{meta.label}</span>
    </span>
  );
}

export function LangfuseSpanInspector({
  trace,
  span,
  inspectorTab,
  onChangeTab,
  onSelectSpan,
  onCopy,
}: {
  trace: AgentTrace;
  span: TraceSpan | null;
  inspectorTab: "structured" | "raw";
  onChangeTab: (tab: "structured" | "raw") => void;
  onSelectSpan: (spanId: string) => void;
  onCopy: (text: string, msg?: string) => void;
}) {
  if (!span) {
    return (
      <div className="flex h-full items-center justify-center p-8 text-center text-[13px] text-cb-text-3">
        请在左侧 Span 树点击任意节点查看详情
      </div>
    );
  }

  const meta = SPAN_TYPE_META[span.type];
  const isLlm = span.type === "LLM";
  const endMs = span.start + span.dur;
  const genMs = isLlm && span.ttft ? Math.max(1, span.dur - span.ttft) : null;
  const tokPerSec =
    isLlm && span.tokensOut && genMs
      ? ((span.tokensOut / genMs) * 1000).toFixed(1)
      : null;

  const rawObj = {
    span_id: span.id,
    parent_step_id: span.parent_step_id ?? span.parentId,
    span_kind: span.type,
    name: span.name,
    status: span.status,
    start_offset_ms: span.start,
    duration_ms: span.dur,
    ...(isLlm
      ? {
          model: span.model,
          temperature: span.temperature,
          ttft_ms: span.ttft,
          usage: {
            input_tokens: span.tokensIn ?? 0,
            output_tokens: span.tokensOut ?? 0,
            total_tokens: (span.tokensIn ?? 0) + (span.tokensOut ?? 0),
          },
          cost_usd: span.cost,
          dlp_masks: span.dlpMasks ?? [],
        }
      : { llm_invoked: false }),
    attributes: span.rawAttrs ?? {},
  };

  const attrEntries = Object.entries(span.rawAttrs ?? {});
  const allSpans = trace.spans ?? [];
  const childSpans = allSpans.filter((c) => c.parentId === span.id);
  const childLlmCount = allSpans.filter(
    (c) => c.type === "LLM" && (c.parentId === span.id || span.parentId === null)
  ).length;

  return (
    <div className="flex h-full min-h-0 flex-col">
      {/* Inspector Header */}
      <div className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-cb-border bg-[#FAFBFD] px-3 py-2">
        <div className="flex min-w-0 flex-wrap items-center gap-1.5">
          <SpanTypeBadge type={span.type} />
          <strong className="truncate text-[13px] text-cb-text">
            {span.name}
          </strong>
          {span.status === "error" ? (
            <TrustBadge variant="amber">⚠ ERROR（触发自修复）</TrustBadge>
          ) : span.status === "blocked" ? (
            <TrustBadge variant="rose">🛡 BLOCKED（安全阻断）</TrustBadge>
          ) : span.status === "repair" ? (
            <TrustBadge variant="amber">⚡ REPAIRED</TrustBadge>
          ) : (
            <TrustBadge variant="emerald">✓ OK</TrustBadge>
          )}
          <button
            type="button"
            onClick={() => onCopy(span.id, `已复制 span_id: ${span.id}`)}
            className="inline-flex items-center gap-1 rounded border border-cb-border bg-cb-surface-2 px-1.5 py-[1px] font-mono text-[10px] text-cb-text-3 hover:border-cb-border-strong"
            title="点击复制 span_id"
          >
            {span.id}
            <Copy className="h-2.5 w-2.5" />
          </button>
        </div>

        <div className="inline-flex rounded-md border border-cb-border bg-cb-surface-2 p-[2px]">
          <button
            type="button"
            onClick={() => onChangeTab("structured")}
            className={cn(
              "rounded px-2 py-[2px] text-[11px] font-medium transition",
              inspectorTab === "structured"
                ? "bg-cb-surface font-semibold text-cb-primary shadow-sm"
                : "text-cb-text-3 hover:text-cb-text"
            )}
          >
            结构化视图
          </button>
          <button
            type="button"
            onClick={() => onChangeTab("raw")}
            className={cn(
              "rounded px-2 py-[2px] text-[11px] font-medium transition",
              inspectorTab === "raw"
                ? "bg-cb-surface font-semibold text-cb-primary shadow-sm"
                : "text-cb-text-3 hover:text-cb-text"
            )}
          >
            原始 JSON
          </button>
        </div>
      </div>

      {/* Inspector Split Body: Main + Right Metadata Sidebar */}
      <div className="grid min-h-0 flex-1 grid-cols-1 overflow-y-auto xl:grid-cols-[1fr_208px] xl:overflow-hidden">
        {/* Main Content */}
        <div className="flex min-w-0 flex-col gap-3 p-3.5 xl:overflow-y-auto">
          {inspectorTab === "raw" ? (
            <div>
              <div className="mb-1.5 flex items-center justify-between text-[11.5px] font-bold text-cb-text-2">
                <span>原始 OpenTelemetry / Langfuse Span Payload</span>
                <Button
                  variant="outline"
                  size="xs"
                  onClick={() =>
                    onCopy(JSON.stringify(rawObj, null, 2), "已复制 Span JSON")
                  }
                >
                  <Copy className="h-3 w-3" />
                  复制 JSON
                </Button>
              </div>
              <pre className="overflow-x-auto whitespace-pre-wrap rounded-lg bg-slate-900 px-3 py-2.5 font-mono text-[11.5px] leading-[1.55] text-slate-200">
                {JSON.stringify(rawObj, null, 2)}
              </pre>
            </div>
          ) : isLlm ? (
            <>
              <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-purple-200 bg-purple-50 px-3 py-2 text-[11.5px] text-purple-950">
                <div className="flex items-center gap-1.5">
                  <Shield className="h-3.5 w-3.5 shrink-0 text-purple-700" />
                  <strong>Egress DLP 出网核验通过：</strong>0 行业务明细出网 · ZDR 零留存
                </div>
                <div className="flex flex-wrap items-center gap-1">
                  <span className="text-purple-800">脱敏占位符：</span>
                  {(span.dlpMasks ?? []).length > 0 ? (
                    span.dlpMasks!.map((m) => (
                      <span
                        key={m}
                        className="inline-flex items-center rounded border border-amber-500 bg-amber-100 px-1.5 py-[1px] font-mono text-[10.5px] font-bold text-amber-900"
                      >
                        🛡 {m}
                      </span>
                    ))
                  ) : (
                    <span className="text-purple-700">无实体需替换</span>
                  )}
                </div>
              </div>

              <p className="text-[12.5px] leading-relaxed text-cb-text-2">
                <strong className="text-cb-text">节点结论：</strong>
                {span.summary}
              </p>

              {/* Structured Messages */}
              <div>
                <div className="mb-1.5 flex items-center justify-between text-[11.5px] font-bold text-cb-text-2">
                  <span>
                    Input · Messages（高亮{" "}
                    <code className="font-mono text-amber-800">&lt;MASK_n&gt;</code>{" "}
                    DLP 占位符）
                  </span>
                  <TrustBadge variant="slate" className="tabular">
                    {span.tokensIn ?? 0} prompt tokens
                  </TrustBadge>
                </div>
                {(span.messages ?? []).length > 0 ? (
                  <div className="flex flex-col gap-2">
                    {span.messages!.map((msg, idx) => (
                      <div
                        key={idx}
                        className="overflow-hidden rounded-lg border border-cb-border bg-cb-surface"
                      >
                        <div
                          className={cn(
                            "flex items-center justify-between border-b border-cb-border px-2.5 py-1 font-mono text-[10.5px] font-bold",
                            msg.role === "SYSTEM"
                              ? "bg-slate-50 text-slate-600"
                              : msg.role === "USER"
                              ? "bg-blue-50 text-blue-700"
                              : "bg-purple-50 text-purple-700"
                          )}
                        >
                          <span>{msg.role}</span>
                          <span className="font-sans text-[10px] font-normal opacity-80">
                            {msg.role === "SYSTEM"
                              ? "系统提示词（已脱敏）"
                              : msg.role === "USER"
                              ? "用户输入载荷（经 Egress DLP 核验）"
                              : "历史助手输出"}
                          </span>
                        </div>
                        <div className="whitespace-pre-wrap break-words bg-white px-2.5 py-2 font-mono text-[11.5px] leading-[1.55] text-cb-text">
                          <DlpHighlightedText text={msg.content} />
                        </div>
                      </div>
                    ))}
                  </div>
                ) : (
                  <div className="rounded-lg border border-dashed border-cb-border px-3 py-2 text-[12px] text-cb-text-3">
                    后端未返回消息明细（已按策略脱敏省略）
                  </div>
                )}
              </div>

              {/* Model Output */}
              <div>
                <div className="mb-1.5 flex items-center justify-between text-[11.5px] font-bold text-cb-text-2">
                  <span>
                    Output · 模型返回 ({span.outputFormat ?? "JSON / SQL"})
                  </span>
                  <div className="flex items-center gap-1.5">
                    <TrustBadge variant="indigo" className="tabular">
                      {span.tokensOut ?? 0} completion tokens
                    </TrustBadge>
                    {span.output && (
                      <Button
                        variant="outline"
                        size="xs"
                        onClick={() => onCopy(span.output!, "已复制模型输出")}
                      >
                        <Copy className="h-3 w-3" />
                        复制
                      </Button>
                    )}
                  </div>
                </div>
                <pre className="overflow-x-auto whitespace-pre-wrap rounded-lg bg-slate-900 px-3 py-2.5 font-mono text-[11.5px] leading-[1.55] text-slate-100">
                  <DlpHighlightedText
                    text={span.output ?? "// 无返回载荷"}
                  />
                </pre>
              </div>
            </>
          ) : span.type === "GUARDRAIL" ? (
            <>
              <div className="rounded-lg border border-indigo-200 bg-indigo-50 px-3 py-2 text-[11.5px] text-indigo-950">
                <strong>🛡 本地确定性 AST 网关（0 LLM）：</strong>纯内网{" "}
                <code className="font-mono">sqlglot</code> AST 静态解析与强制改写，无模型调用。
              </div>
              <p className="text-[12.5px] leading-relaxed text-cb-text-2">
                <strong className="text-cb-text">校验结论：</strong>
                {span.summary}
              </p>
              {(span.guardrailChecks ?? []).length > 0 && (
                <div>
                  <div className="mb-1.5 text-[11.5px] font-bold text-cb-text-2">
                    AST 安全规则检查项
                  </div>
                  <div className="flex flex-wrap gap-1.5">
                    {span.guardrailChecks!.map((c, idx) => (
                      <span
                        key={idx}
                        className={cn(
                          "inline-flex items-center gap-1 rounded-md border px-2 py-1 text-[11px] font-semibold",
                          c.pass
                            ? "border-emerald-200 bg-emerald-50 text-emerald-700"
                            : "border-rose-200 bg-rose-50 text-rose-700"
                        )}
                      >
                        {c.pass ? "✓" : "✕"} {c.label}
                      </span>
                    ))}
                  </div>
                </div>
              )}
              {span.sqlDiff && (
                <SqlDiffView
                  before={span.sqlDiff.before}
                  after={span.sqlDiff.after}
                />
              )}
            </>
          ) : span.type === "DB" ? (
            <>
              <div
                className={cn(
                  "flex flex-wrap items-center justify-between gap-2 rounded-lg border px-3 py-2 text-[11.5px]",
                  span.status === "error"
                    ? "border-amber-200 bg-amber-50 text-amber-900"
                    : "border-emerald-200 bg-emerald-50 text-emerald-900"
                )}
              >
                <div>
                  <strong>⛁ 只读数据源执行（0 LLM）：</strong>
                  {span.dbMeta?.engine ?? "Read-Only DB"} ·{" "}
                  {span.dbMeta?.rows ?? "—"}
                </div>
                <span className="tabular font-bold">耗时 {span.dur} ms</span>
              </div>
              <p className="text-[12.5px] leading-relaxed text-cb-text-2">
                <strong className="text-cb-text">执行说明：</strong>
                {span.summary}
              </p>
              <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
                <div className="rounded-md border border-cb-border bg-cb-surface px-2.5 py-2">
                  <div className="text-[10.5px] text-cb-text-4">
                    执行引擎 / 连接
                  </div>
                  <div className="mt-0.5 break-all font-mono text-[11.5px] font-semibold text-cb-text">
                    {span.dbMeta?.conn ?? "—"}
                  </div>
                </div>
                <div className="rounded-md border border-cb-border bg-cb-surface px-2.5 py-2">
                  <div className="text-[10.5px] text-cb-text-4">
                    返回行数 / 截断状态
                  </div>
                  <div className="mt-0.5 text-[12px] font-semibold text-cb-text">
                    {span.dbMeta?.rows ?? "—"} · 截断：
                    {span.dbMeta?.truncated ?? "否"}
                  </div>
                </div>
                <div className="rounded-md border border-cb-border bg-cb-surface px-2.5 py-2">
                  <div className="text-[10.5px] text-cb-text-4">CLS 列级掩码</div>
                  <div className="mt-0.5 text-[12px] font-semibold text-cb-text">
                    {span.dbMeta?.clsMasked ?? "0 列"}
                  </div>
                </div>
              </div>
              {span.dbMeta?.errorStack && (
                <div>
                  <div className="mb-1 text-[11.5px] font-bold text-amber-800">
                    ⚠ 数据库报错堆栈（经 DLP 脱敏后送自修复）
                  </div>
                  <pre className="overflow-x-auto whitespace-pre-wrap rounded-lg border border-amber-700 bg-[#2A160B] px-3 py-2.5 font-mono text-[11.5px] leading-[1.55] text-amber-200">
                    <DlpHighlightedText text={span.dbMeta.errorStack} />
                  </pre>
                </div>
              )}
              {span.dbMeta?.sql && (
                <div>
                  <div className="mb-1 flex items-center justify-between text-[11.5px] font-bold text-cb-text-2">
                    <span>实际下发执行的只读 SQL</span>
                    <Button
                      variant="outline"
                      size="xs"
                      onClick={() => onCopy(span.dbMeta!.sql!, "已复制执行 SQL")}
                    >
                      <Copy className="h-3 w-3" />
                      复制 SQL
                    </Button>
                  </div>
                  <pre className="overflow-x-auto whitespace-pre-wrap rounded-lg bg-slate-900 px-3 py-2.5 font-mono text-[11.5px] leading-[1.55] text-slate-200">
                    {span.dbMeta.sql}
                  </pre>
                </div>
              )}
            </>
          ) : span.type === "RETRIEVER" ? (
            <>
              <div className="rounded-lg border border-sky-200 bg-sky-50 px-3 py-2 text-[11.5px] text-sky-950">
                <strong>⌕ 权限裁剪与语义检索（0 LLM）：</strong>引擎{" "}
                <code className="font-mono">
                  {span.retrieverMeta?.engine ?? "pgvector"}
                </code>{" "}
                · 内网本地执行。
              </div>
              <p className="text-[12.5px] leading-relaxed text-cb-text-2">
                <strong className="text-cb-text">检索结论：</strong>
                {span.summary}
              </p>
              <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                <div className="rounded-md border border-cb-border bg-cb-surface px-2.5 py-2">
                  <div className="text-[10.5px] text-cb-text-4">
                    ✓ 授权可见表 ({span.retrieverMeta?.visibleTables.length ?? 0})
                  </div>
                  <div className="mt-1 space-y-0.5 font-mono text-[11px] font-semibold text-cb-emerald">
                    {(span.retrieverMeta?.visibleTables ?? []).length > 0
                      ? span.retrieverMeta!.visibleTables.map((t) => (
                          <div key={t}>{t}</div>
                        ))
                      : "无匹配可用表"}
                  </div>
                </div>
                <div className="rounded-md border border-cb-border bg-cb-surface px-2.5 py-2">
                  <div className="text-[10.5px] text-cb-text-4">
                    🛡 已裁剪无权表 ({span.retrieverMeta?.prunedTables.length ?? 0})
                  </div>
                  <div className="mt-1 space-y-0.5 font-mono text-[11px] font-semibold text-cb-rose">
                    {(span.retrieverMeta?.prunedTables ?? []).length > 0
                      ? span.retrieverMeta!.prunedTables.map((t) => (
                          <div key={t}>{t}</div>
                        ))
                      : "无（全部已授权）"}
                  </div>
                </div>
              </div>
              {(span.retrieverMeta?.matches ?? []).length > 0 && (
                <div>
                  <div className="mb-1.5 text-[11.5px] font-bold text-cb-text-2">
                    召回语义指标 / 候选对象与相似度
                  </div>
                  <div className="space-y-1.5">
                    {span.retrieverMeta!.matches.map((m, idx) => (
                      <div
                        key={idx}
                        className="flex items-center gap-2 rounded-md border border-cb-border bg-cb-bg px-2.5 py-1.5 text-[12px]"
                      >
                        <strong className="min-w-0 flex-1 truncate text-cb-text">
                          {m.name}
                        </strong>
                        {m.note && (
                          <span className="hidden text-[11px] text-cb-text-3 sm:inline">
                            {m.note}
                          </span>
                        )}
                        <div className="h-1.5 w-[72px] shrink-0 overflow-hidden rounded-full bg-slate-200">
                          <div
                            className="h-full rounded-full bg-sky-600"
                            style={{ width: `${Math.round(m.score * 100)}%` }}
                          />
                        </div>
                        <span className="tabular font-mono text-[11px] font-bold text-sky-700">
                          {m.score.toFixed(2)}
                        </span>
                      </div>
                    ))}
                  </div>
                </div>
              )}
              {(span.retrieverMeta?.entities ?? []).length > 0 && (
                <div>
                  <div className="mb-1 text-[11.5px] font-bold text-cb-text-2">
                    实体与权限范围解析
                  </div>
                  <pre className="whitespace-pre-wrap rounded-lg border border-cb-border bg-cb-bg px-3 py-2 font-mono text-[11.5px] text-cb-text">
                    {span.retrieverMeta!.entities.join("\n")}
                  </pre>
                </div>
              )}
            </>
          ) : (
            <>
              <div className="rounded-lg border border-slate-300 bg-slate-50 px-3 py-2 text-[11.5px] text-slate-700">
                <strong>◫ 编排 / 本地规则节点（节点本身 0 LLM）：</strong>
                {span.parentId === null
                  ? `整条 Trace 底层共发起 ${trace.llmCount} 次 LLM 调用。`
                  : `本阶段下属子 Span 内含 ${childLlmCount} 次 LLM 调用。`}
              </div>
              <p className="text-[12.5px] leading-relaxed text-cb-text-2">
                <strong className="text-cb-text">阶段摘要：</strong>
                {span.summary}
              </p>
              {childSpans.length > 0 && (
                <div>
                  <div className="mb-1.5 text-[11.5px] font-bold text-cb-text-2">
                    下属子 Span 列表（点击跳转检视）
                  </div>
                  <div className="space-y-1">
                    {childSpans.map((c) => (
                      <button
                        key={c.id}
                        type="button"
                        onClick={() => onSelectSpan(c.id)}
                        className="flex w-full items-center gap-2 rounded-md border border-cb-border bg-cb-bg px-2.5 py-1.5 text-left text-[12px] hover:border-cb-primary hover:bg-cb-primary-soft"
                      >
                        <SpanTypeBadge type={c.type} />
                        <strong className="min-w-0 flex-1 truncate text-cb-text">
                          {c.name}
                        </strong>
                        <span className="tabular font-mono text-[11px] text-cb-text-3">
                          {c.dur} ms
                        </span>
                      </button>
                    ))}
                  </div>
                </div>
              )}
              <div>
                <div className="mb-1 text-[11.5px] font-bold text-cb-text-2">
                  阶段属性 (Attributes)
                </div>
                <pre className="overflow-x-auto whitespace-pre-wrap rounded-lg bg-slate-900 px-3 py-2.5 font-mono text-[11.5px] text-slate-200">
                  {JSON.stringify(span.rawAttrs ?? {}, null, 2)}
                </pre>
              </div>
            </>
          )}
        </div>

        {/* Right Metadata Sidebar */}
        <aside className="flex flex-col gap-3 border-t border-cb-border bg-[#FAFBFD] p-3 xl:overflow-y-auto xl:border-l xl:border-t-0">
          <div>
            <div className="mb-1 text-[10.5px] font-bold uppercase tracking-wider text-cb-text-4">
              Latency &amp; Timing
            </div>
            <div className="divide-y divide-dashed divide-slate-200 text-[11.5px]">
              <div className="flex items-baseline justify-between gap-2 py-1">
                <span className="text-cb-text-3">Span 类型</span>
                <SpanTypeBadge type={span.type} />
              </div>
              <div className="flex items-baseline justify-between gap-2 py-1">
                <span className="text-cb-text-3">调用大模型</span>
                <span
                  className="font-semibold"
                  style={{ color: isLlm ? meta.color : "#047857" }}
                >
                  {isLlm ? `是 (LLM #${span.llmSeq ?? 1})` : "否 (0 LLM)"}
                </span>
              </div>
              <div className="flex items-baseline justify-between gap-2 py-1">
                <span className="text-cb-text-3">总耗时</span>
                <span className="tabular font-semibold text-cb-text">
                  {span.dur} ms
                </span>
              </div>
              <div className="flex items-baseline justify-between gap-2 py-1">
                <span className="text-cb-text-3">时间窗</span>
                <span className="tabular font-mono text-[10.5px] font-semibold text-cb-text">
                  +{span.start}→+{endMs}ms
                </span>
              </div>
              {isLlm && span.ttft !== undefined && (
                <div className="flex items-baseline justify-between gap-2 py-1">
                  <span className="text-cb-text-3">首字 TTFT</span>
                  <span className="tabular font-semibold text-purple-700">
                    {span.ttft} ms
                  </span>
                </div>
              )}
              {tokPerSec && (
                <div className="flex items-baseline justify-between gap-2 py-1">
                  <span className="text-cb-text-3">生成速率</span>
                  <span className="tabular font-semibold text-cb-text">
                    {tokPerSec} tok/s
                  </span>
                </div>
              )}
            </div>
          </div>

          <div>
            <div className="mb-1 text-[10.5px] font-bold uppercase tracking-wider text-cb-text-4">
              Model &amp; Tokens
            </div>
            <div className="divide-y divide-dashed divide-slate-200 text-[11.5px]">
              {isLlm ? (
                <>
                  <div className="flex items-baseline justify-between gap-2 py-1">
                    <span className="text-cb-text-3">Model</span>
                    <span className="font-mono font-semibold text-purple-700">
                      {span.model ?? "—"}
                    </span>
                  </div>
                  <div className="flex items-baseline justify-between gap-2 py-1">
                    <span className="text-cb-text-3">Temperature</span>
                    <span className="tabular font-mono font-semibold text-cb-text">
                      {span.temperature ?? 0}
                    </span>
                  </div>
                  {span.maxTokens !== undefined && (
                    <div className="flex items-baseline justify-between gap-2 py-1">
                      <span className="text-cb-text-3">Max Tokens</span>
                      <span className="tabular font-mono font-semibold text-cb-text">
                        {span.maxTokens}
                      </span>
                    </div>
                  )}
                  <div className="flex items-baseline justify-between gap-2 py-1">
                    <span className="text-cb-text-3">Input Tok</span>
                    <span className="tabular font-semibold text-cb-text">
                      {(span.tokensIn ?? 0).toLocaleString()}
                    </span>
                  </div>
                  <div className="flex items-baseline justify-between gap-2 py-1">
                    <span className="text-cb-text-3">Output Tok</span>
                    <span className="tabular font-semibold text-cb-text">
                      {(span.tokensOut ?? 0).toLocaleString()}
                    </span>
                  </div>
                  <div className="flex items-baseline justify-between gap-2 py-1">
                    <span className="text-cb-text-3">Total Tok</span>
                    <span className="tabular font-semibold text-cb-text">
                      {(
                        (span.tokensIn ?? 0) + (span.tokensOut ?? 0)
                      ).toLocaleString()}
                    </span>
                  </div>
                  <div className="flex items-baseline justify-between gap-2 py-1">
                    <span className="text-cb-text-3">Est. Cost</span>
                    <span className="tabular font-mono font-semibold text-cb-text">
                      {span.cost ?? "—"}
                    </span>
                  </div>
                </>
              ) : (
                <>
                  <div className="flex items-baseline justify-between gap-2 py-1">
                    <span className="text-cb-text-3">Model</span>
                    <span className="font-semibold text-emerald-700">
                      未调用 (0 LLM)
                    </span>
                  </div>
                  <div className="flex items-baseline justify-between gap-2 py-1">
                    <span className="text-cb-text-3">Tokens</span>
                    <span className="tabular font-semibold text-cb-text">
                      0 in → 0 out
                    </span>
                  </div>
                  <div className="flex items-baseline justify-between gap-2 py-1">
                    <span className="text-cb-text-3">Cost</span>
                    <span className="font-mono font-semibold text-cb-text">
                      $0.0000
                    </span>
                  </div>
                </>
              )}
            </div>
          </div>

          <div>
            <div className="mb-1 text-[10.5px] font-bold uppercase tracking-wider text-cb-text-4">
              Metadata
            </div>
            {attrEntries.length === 0 ? (
              <div className="text-[11px] text-cb-text-4">无附加属性</div>
            ) : (
              <div className="divide-y divide-dashed divide-slate-200 text-[11px]">
                {attrEntries.map(([k, v]) => (
                  <div
                    key={k}
                    className="flex items-baseline justify-between gap-2 py-1"
                  >
                    <span className="shrink-0 font-mono text-[10.5px] text-cb-text-3">
                      {k}
                    </span>
                    <span className="break-all text-right font-mono text-[10.5px] font-semibold text-cb-text">
                      {typeof v === "object" ? JSON.stringify(v) : String(v)}
                    </span>
                  </div>
                ))}
              </div>
            )}
          </div>
        </aside>
      </div>
    </div>
  );
}
