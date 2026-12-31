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
import type {
  AgentTrace,
  SpanKind,
  TraceSpan,
  TraceSpanContextMeta,
  TraceSpanRetrieverMatch,
  TraceSpanSelectionMeta,
  TraceSpanTwoStageSummary,
} from "@/types/contracts";

const SCORE_DIM_LABELS: Record<string, string> = {
  metric: "指标",
  dimension_filter: "维度/筛选",
  time: "时间",
  granularity: "粒度",
  semantic: "业务语义",
  authority: "权威性",
};

const ASSET_TYPE_LABELS: Record<string, string> = {
  metric: "指标",
  dimension: "维度",
  column: "字段",
  business_rule: "业务规则",
  golden_sql: "标准问答",
};

const FILTER_REASON_LABELS: Record<string, string> = {
  unauthorized_domain: "无域权限",
  inactive_domain: "域已停用",
  inactive_dataset: "表已停用",
  domain_mismatch: "非当前域",
  datasource_mismatch: "非当前数据源",
  inactive_datasource: "数据源停用",
  inaccessible_datasource: "数据源无权",
  dataset_mismatch: "非目标表",
  uncertified_python_metric: "未认证 Python 指标",
  ineligible_golden_sql: "未验证标准问答",
  embedding_skipped_no_egress: "禁出网跳过向量",
};

const CHANNEL_LABELS: Record<string, string> = {
  keyword: "关键词召回",
  fuzzy: "模糊文本召回",
  vector: "向量语义召回",
};

const CHANNEL_STATUS_CLS: Record<string, string> = {
  ok: "border-emerald-300 bg-emerald-50 text-emerald-800",
  fallback: "border-amber-300 bg-amber-50 text-amber-800",
  skipped: "border-slate-300 bg-slate-100 text-slate-600",
  error: "border-rose-300 bg-rose-50 text-rose-800",
};

const MATCH_REASONS: Record<string, string> = {
  core_name: "核心词匹配表名或别名",
  core_metadata: "核心词匹配表或字段说明",
  certified_name: "已认证指标名称",
  certified_synonym: "已认证指标同义词",
  verified_question: "已验证标准问答",
  verified_similar_question: "高置信相似标准问答",
};

const FALLBACK_STATUS = { planned: "已计划", blocked: "已拦截", submitted: "已提交，待完成", failed: "执行失败", executed: "已执行" };

export function TwoStageSummaryPanel({
  summary,
}: {
  summary: TraceSpanTwoStageSummary;
}) {
  return (
    <div className="rounded-lg border border-sky-200 bg-sky-50/60 p-2.5 text-[11px] text-sky-950">
      <div className="flex flex-wrap items-center gap-1.5">
        <strong>两级表目录检索：</strong>
        <span className="rounded border border-sky-300 bg-white px-1.5 py-[0.5px] font-mono text-[10px]">
          {summary.catalogAvailable ? "目录已启用" : "目录为空（回退旧路径）"}
        </span>
        <span className="rounded border border-indigo-200 bg-white px-1.5 py-[0.5px] font-mono text-[10px]">
          目录建议 · {summary.preferredRoute}
        </span>
        {summary.coreTerms.length > 0 && (
          <span className="text-sky-800">
            核心词：{summary.coreTerms.join(" / ")}
          </span>
        )}
      </div>
      {summary.strongBypass && (
        <div className="mt-1.5 flex flex-wrap gap-2">
          <strong>强语义旁路</strong>
          {summary.strongBypass.length === 0 ? "无命中" : summary.strongBypass.map((h, i) => {
            const target = h.datasetId && summary.stage1Candidates.find(
              (candidate) => candidate.datasetId === h.datasetId
            )?.displayName;
            return (
              <span key={i}>
                {MATCH_REASONS[h.matchReason] ?? h.type} {h.score?.toFixed(2)}
                {target && ` · ${target}`}
              </span>
            );
          })}
        </div>
      )}
      {summary.arbitrationLevel !== undefined && (
        <div className="mt-1.5 space-y-1 border-t border-sky-200 pt-1.5">
          <strong>第 {summary.arbitrationLevel} 级仲裁 · {summary.arbitrationRule}</strong>
          <p>{summary.arbitrationReason}</p>
        </div>
      )}
      {(summary.modeledFallbackStatus || summary.modeledFallback !== undefined) && (
        <p>已建模表受控兜底 · {summary.modeledFallbackStatus
          ? FALLBACK_STATUS[summary.modeledFallbackStatus]
          : summary.modeledFallback ? "已进入" : "未进入"}</p>
      )}
      {summary.stage1Candidates.length > 0 && (
        <div className="mt-1.5 space-y-1">
          {summary.stage1Candidates.slice(0, 6).map((c, idx) => (
            <div
              key={`${c.tableRef}-${idx}`}
              className="flex flex-wrap items-center gap-1.5 rounded border border-sky-100 bg-white px-2 py-1 font-mono text-[10px]"
            >
              <span
                className={cn(
                  "rounded border px-1 py-[0.5px] text-[9.5px] font-bold",
                  c.isModeled
                    ? "border-emerald-300 bg-emerald-50 text-emerald-800"
                    : "border-amber-300 bg-amber-50 text-amber-800"
                )}
              >
                {c.isModeled ? "已建模" : "未建模"}
              </span>
              <strong className="text-cb-text">{c.displayName}</strong>
              <span className="text-cb-text-3">({c.tableRef})</span>
              {c.tableRole && <span>{c.tableRole === "bridge" ? "关系表" : "实体表"}</span>}
              <span className="font-bold text-sky-700">综合分 {c.score.toFixed(2)}</span>
              {c.keywordScore !== undefined && <span>关键词 {c.keywordScore.toFixed(2)}</span>}
              {c.fuzzyScore !== undefined && <span>模糊 {c.fuzzyScore.toFixed(2)}</span>}
              {c.vectorScore !== undefined && <span>向量 {c.vectorScore.toFixed(2)}</span>}
              {c.fusedScore !== undefined && <span>融合 {c.fusedScore.toFixed(2)}</span>}
              {c.matchReason && c.matchReason !== "none" && (
                <span>{MATCH_REASONS[c.matchReason] ?? c.matchReason}</span>
              )}
              <span className="text-indigo-700">
                覆盖={(c.coverageRatio * 100).toFixed(0)}%
              </span>
              {c.gatedOut && c.gateReason && (
                <span className="text-rose-700">已门控拦截：{c.gateReason}</span>
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

function MatchScoreBreakdown({ m }: { m: TraceSpanRetrieverMatch }) {
  return (
    <div className="mt-1 flex flex-wrap gap-1 font-mono text-[9.5px] text-cb-text-3">
      {m.rank !== undefined && (
        <span className="rounded border border-slate-300 bg-slate-100 px-1 py-[0.5px] font-bold text-slate-700">
          #{m.rank}
        </span>
      )}
      {m.rawScore !== undefined && (
        <span className="rounded border border-sky-200 bg-sky-50 px-1 py-[0.5px] text-sky-800">
          raw:{m.rawScore.toFixed(4)}
        </span>
      )}
      {m.channelScores &&
        Object.entries(m.channelScores).map(([ck, cv]) => (
          <span
            key={ck}
            className="rounded border border-slate-200 bg-white px-1 py-[0.5px]"
          >
            {ck}:{cv.toFixed(4)}
            {m.channelRanks?.[ck] !== undefined ? `(#${m.channelRanks[ck]})` : ""}
          </span>
        ))}
      {m.rrfScore !== undefined && (
        <span className="rounded border border-indigo-200 bg-indigo-50 px-1 py-[0.5px] text-indigo-800">
          rrf:{m.rrfScore.toFixed(4)}
          {m.rrfNorm !== undefined ? ` (norm:${m.rrfNorm.toFixed(3)})` : ""}
        </span>
      )}
      {m.fusedBase !== undefined && (
        <span className="rounded border border-violet-200 bg-violet-50 px-1 py-[0.5px] text-violet-800">
          base:{m.fusedBase.toFixed(4)}
        </span>
      )}
      {m.rerankDelta !== undefined && m.rerankDelta !== 0 && (
        <span className="rounded border border-emerald-200 bg-emerald-50 px-1 py-[0.5px] text-emerald-800">
          重排:{m.rerankDelta > 0 ? "+" : ""}
          {m.rerankDelta.toFixed(2)}
        </span>
      )}
      {m.weakVectorOnly && (
        <span className="rounded border border-amber-300 bg-amber-50 px-1 py-[0.5px] text-amber-800">
          弱向量(免加分)
        </span>
      )}
      {(m.rerankReasons ?? []).map((rr) => (
        <span
          key={rr}
          className="rounded border border-amber-200 bg-amber-50 px-1 py-[0.5px] text-amber-800"
        >
          {rr}
        </span>
      ))}
    </div>
  );
}

function PayloadBlock({
  title,
  value,
  onCopy,
}: {
  title: string;
  value: unknown;
  onCopy: (text: string, msg?: string) => void;
}) {
  if (value === undefined || value === null) return null;
  const text =
    typeof value === "string" ? value : JSON.stringify(value, null, 2);
  return (
    <div>
      <div className="mb-1 flex items-center justify-between text-[11.5px] font-bold text-cb-text-2">
        <span>{title}</span>
        <Button
          variant="outline"
          size="xs"
          onClick={() => onCopy(text, `已复制 ${title}`)}
        >
          <Copy className="h-3 w-3" />
          复制
        </Button>
      </div>
      <pre className="max-h-64 overflow-auto whitespace-pre-wrap break-words rounded-lg bg-slate-900 px-3 py-2 font-mono text-[11px] leading-[1.5] text-slate-200">
        {text}
      </pre>
    </div>
  );
}

function SelectionDecisionPanel({ meta }: { meta: TraceSpanSelectionMeta }) {
  const filteredEntries = Object.entries(meta.filteredOutSummary ?? {});
  return (
    <div className="flex flex-col gap-2.5">
      <div className="flex flex-wrap items-center gap-1.5 rounded-lg border border-sky-200 bg-sky-50 px-3 py-2 text-[11.5px] text-sky-950">
        <strong>选表分支：</strong>
        <span className="rounded border border-sky-300 bg-white px-1.5 py-[1px] font-mono text-[10.5px] font-bold text-sky-800">
          {meta.branch}
        </span>
        <span className="text-sky-800">
          · 入选：
          <strong className="font-mono">
            {meta.selectedDataset
              ? `${meta.selectedDataset.name} (${meta.selectedDataset.code})`
              : "未直接选定（澄清/冷启动）"}
          </strong>
        </span>
        <span className="text-sky-700">· 评估候选 {meta.candidateCount} 张</span>
      </div>

      {meta.twoStageSummary && <TwoStageSummaryPanel summary={meta.twoStageSummary} />}
      {meta.clarificationReason && (
        <div className="rounded-lg border border-amber-300 bg-amber-50 px-3 py-1.5 text-[11.5px] font-medium text-amber-900">
          ⚠ 触发澄清/降级原因：{meta.clarificationReason}
        </div>
      )}

      {((meta.coreTerms ?? []).length > 0 ||
        (meta.gatedOutCandidates ?? []).length > 0) && (
        <div className="rounded-lg border border-rose-200 bg-rose-50/40 px-3 py-2 text-[11px] text-rose-950">
          {(meta.coreTerms ?? []).length > 0 && (
            <div>
              <strong>核心业务词：</strong>
              <span className="font-mono">{meta.coreTerms!.join(" / ")}</span>
            </div>
          )}
          {(meta.gatedOutCandidates ?? []).map((g, i) => (
            <div key={`${g.code}-${i}`} className="mt-1 text-rose-800">
              门控拦截 <strong>{g.name}</strong> ({g.code})：{g.reason}
            </div>
          ))}
        </div>
      )}

      {meta.llmAssist && (
        <div
          className={cn(
            "rounded-lg border px-3 py-2 text-[11.5px]",
            meta.llmAssist.triggered
              ? meta.llmAssist.validationPassed
                ? "border-purple-200 bg-purple-50 text-purple-950"
                : "border-amber-300 bg-amber-50 text-amber-950"
              : "border-slate-200 bg-slate-50 text-slate-700"
          )}
        >
          <div className="flex flex-wrap items-center gap-1.5">
            <strong>受限 LLM 辅助选表：</strong>
            <span className="rounded border bg-white px-1.5 py-[1px] font-mono text-[10px] font-bold">
              {meta.llmAssist.triggered ? "已触发" : "未触发（0 LLM）"}
            </span>
            {meta.llmAssist.decision && (
              <span className="font-mono text-[10.5px]">
                decision={meta.llmAssist.decision}
              </span>
            )}
            {meta.llmAssist.selectedCode && (
              <span className="font-mono text-[10.5px] font-bold text-emerald-700">
                → {meta.llmAssist.selectedCode}
              </span>
            )}
            {meta.llmAssist.confidence !== null &&
              meta.llmAssist.confidence !== undefined && (
                <span className="tabular font-mono text-[10.5px]">
                  conf={meta.llmAssist.confidence.toFixed(2)}
                </span>
              )}
          </div>
          {meta.llmAssist.triggerReason && (
            <div className="mt-1 text-[10.5px] opacity-85">
              触发依据：{meta.llmAssist.triggerReason}
            </div>
          )}
          {meta.llmAssist.skippedReason && (
            <div className="mt-1 text-[10.5px] opacity-85">
              跳过原因：{meta.llmAssist.skippedReason}
            </div>
          )}
          {meta.llmAssist.allowedCandidates.length > 0 && (
            <div className="mt-1 text-[10.5px] opacity-85">
              候选范围：{meta.llmAssist.allowedCandidates.join(", ")}
            </div>
          )}
          {meta.llmAssist.rejectedReason && (
            <div className="mt-1 text-[10.5px] font-semibold text-amber-900">
              校验/回退：{meta.llmAssist.rejectedReason}
            </div>
          )}
          {meta.llmAssist.reason && (
            <div className="mt-1 text-[10.5px] opacity-90">
              说明：{meta.llmAssist.reason}
            </div>
          )}
        </div>
      )}

      {filteredEntries.length > 0 && (
        <div className="flex flex-wrap items-center gap-1.5 text-[11px] text-cb-text-3">
          <span className="font-semibold text-cb-text-2">前置过滤汇总：</span>
          {filteredEntries.map(([k, count]) => (
            <span
              key={k}
              className="rounded border border-slate-200 bg-slate-50 px-1.5 py-[1px] font-mono text-[10.5px] text-slate-700"
            >
              {FILTER_REASON_LABELS[k] ?? k}: {count}
            </span>
          ))}
        </div>
      )}

      {meta.candidates.length > 0 && (
        <div className="space-y-2">
          <div className="text-[11.5px] font-bold text-cb-text-2">
            第二级语义证据评分（缺失证据记 0）
          </div>
          {meta.candidates.map((c, idx) => {
            const isSelected = c.status === "selected";
            const isTied = c.status === "tied_candidate";
            return (
              <div
                key={`${c.code}-${idx}`}
                className={cn(
                  "rounded-lg border p-2.5 text-[11.5px]",
                  isSelected
                    ? "border-emerald-300 bg-emerald-50/50"
                    : isTied
                    ? "border-amber-300 bg-amber-50/50"
                    : "border-cb-border bg-cb-surface"
                )}
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex min-w-0 items-center gap-1.5">
                    <span
                      className={cn(
                        "rounded border px-1.5 py-[1px] text-[10px] font-bold",
                        isSelected
                          ? "border-emerald-400 bg-emerald-100 text-emerald-800"
                          : isTied
                          ? "border-amber-400 bg-amber-100 text-amber-800"
                          : "border-slate-300 bg-slate-100 text-slate-600"
                      )}
                    >
                      {isSelected ? "已入选" : isTied ? "并列待澄清" : "已淘汰"}
                    </span>
                    <strong className="truncate text-cb-text">{c.name}</strong>
                    <span className="font-mono text-[10.5px] text-cb-text-3">
                      ({c.code})
                    </span>
                  </div>
                  <span className="tabular font-mono text-[12px] font-bold text-slate-800">
                    语义总分 {c.totalScore.toFixed(3)}
                  </span>
                </div>

                {/* 6-Dimension Score Bars */}
                <div className="mt-2 grid grid-cols-2 gap-x-3 gap-y-1 sm:grid-cols-3">
                  {Object.entries(SCORE_DIM_LABELS).map(([key, label]) => {
                    const val = c.scores[key] ?? 0;
                    const weight = meta.weights[key];
                    return (
                      <div
                        key={key}
                        className="flex items-center gap-1.5"
                        title={
                          weight !== undefined
                            ? `${label}（权重 ${(weight * 100).toFixed(0)}%）`
                            : label
                        }
                      >
                        <span className="w-[56px] shrink-0 text-[10.5px] text-cb-text-3">
                          {label}
                        </span>
                        <div className="h-1.5 flex-1 overflow-hidden rounded-full bg-slate-200">
                          <div
                            className={cn(
                              "h-full rounded-full",
                              val > 0 ? "bg-sky-600" : "bg-transparent"
                            )}
                            style={{
                              width: `${Math.min(100, Math.round(val * 100))}%`,
                            }}
                          />
                        </div>
                        <span className="tabular w-[30px] shrink-0 text-right font-mono text-[10px] text-cb-text-2">
                          {val.toFixed(2)}
                        </span>
                      </div>
                    );
                  })}
                </div>

                {c.evidenceTypes.length > 0 && (
                  <div className="mt-1.5 flex flex-wrap gap-1">
                    {c.evidenceTypes.map((et) => (
                      <span
                        key={et}
                        className="rounded border border-sky-200 bg-white px-1.5 py-[0.5px] font-mono text-[9.5px] text-sky-700"
                      >
                        {et}
                      </span>
                    ))}
                  </div>
                )}

                {c.reasons.length > 0 && (
                  <div className="mt-1.5 text-[11px] text-emerald-800">
                    依据：{c.reasons.join("；")}
                  </div>
                )}
                {c.eliminationReasons.length > 0 && (
                  <div className="mt-1 text-[11px] text-rose-700">
                    排除/扣分：{c.eliminationReasons.join("；")}
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}

function ContextAssemblyPanel({ meta }: { meta: TraceSpanContextMeta }) {
  const countEntries = Object.entries(meta.summaryCounts);
  const includedEntries = Object.entries(meta.included).filter(
    ([, items]) => items.length > 0
  );
  const excludedEntries = Object.entries(meta.excluded).filter(
    ([, items]) => items.length > 0
  );

  return (
    <div className="flex flex-col gap-2.5">
      <div className="rounded-lg border border-indigo-200 bg-indigo-50 px-3 py-2 text-[11.5px] text-indigo-950">
        <strong>提示词上下文筛排：</strong>模式{" "}
        <code className="font-mono font-bold">{meta.mode}</code>
        （先校验合规与结构化契约，再按相关性截取）
      </div>

      {countEntries.length > 0 && (
        <div className="grid grid-cols-2 gap-1.5 sm:grid-cols-5">
          {countEntries.map(([k, v]) => (
            <div
              key={k}
              className="rounded-md border border-cb-border bg-cb-surface px-2 py-1.5 text-[11px]"
            >
              <div className="text-[10px] text-cb-text-4">
                {ASSET_TYPE_LABELS[k] ?? k}
              </div>
              <div className="tabular mt-0.5 font-mono text-[11.5px] font-bold text-cb-text">
                {v.included}
                <span className="font-normal text-cb-text-3">/{v.before}</span>
              </div>
              <div className="text-[9.5px] text-cb-text-3">
                排除 {v.excluded}
              </div>
            </div>
          ))}
        </div>
      )}

      {includedEntries.length > 0 && (
        <div className="rounded-lg border border-emerald-200 bg-emerald-50/40 p-2.5">
          <div className="mb-1.5 text-[11px] font-bold text-emerald-900">
            ✓ 入选资产与保留依据
          </div>
          <div className="space-y-1.5 text-[11px]">
            {includedEntries.map(([type, items]) => (
              <div key={type}>
                <div className="mb-0.5 font-semibold text-emerald-800">
                  {ASSET_TYPE_LABELS[type] ?? type} ({items.length})
                </div>
                <div className="flex flex-wrap gap-1">
                  {items.map((it, i) => (
                    <span
                      key={`${it.code}-${i}`}
                      className="rounded border border-emerald-200 bg-white px-1.5 py-[1px] text-[10.5px] text-emerald-900"
                      title={it.reason}
                    >
                      <span className="font-mono font-semibold">{it.code}</span>
                      <span className="ml-1 text-emerald-700">· {it.reason}</span>
                    </span>
                  ))}
                </div>
              </div>
            ))}
          </div>
        </div>
      )}

      {excludedEntries.length > 0 && (
        <div className="rounded-lg border border-rose-200 bg-rose-50/40 p-2.5">
          <div className="mb-1.5 text-[11px] font-bold text-rose-900">
            ✕ 排除/跳过资产与原因
          </div>
          <div className="space-y-1.5 text-[11px]">
            {excludedEntries.map(([type, items]) => (
              <div key={type}>
                <div className="mb-0.5 font-semibold text-rose-800">
                  {ASSET_TYPE_LABELS[type] ?? type} ({items.length})
                </div>
                <div className="flex flex-wrap gap-1">
                  {items.map((it, i) => (
                    <span
                      key={`${it.code}-${i}`}
                      className="rounded border border-rose-200 bg-white px-1.5 py-[1px] text-[10.5px] text-rose-900"
                      title={`${it.name}: ${it.reason}`}
                    >
                      <span className="font-mono font-semibold">{it.code}</span>
                      <span className="ml-1 text-rose-700">· {it.reason}</span>
                    </span>
                  ))}
                </div>
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}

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
    stage: span.stage,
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
    ...(span.inputPayload !== undefined
      ? { input_payload: span.inputPayload }
      : {}),
    ...(span.outputPayload !== undefined
      ? { output_payload: span.outputPayload }
      : {}),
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
              <PayloadBlock
                title="Input · 校验输入"
                value={span.inputPayload}
                onCopy={onCopy}
              />
              <PayloadBlock
                title="Output · 校验输出"
                value={span.outputPayload}
                onCopy={onCopy}
              />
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
              <PayloadBlock
                title="Input · 执行参数"
                value={span.inputPayload}
                onCopy={onCopy}
              />
              <PayloadBlock
                title="Output · 执行结果摘要"
                value={span.outputPayload}
                onCopy={onCopy}
              />
            </>
          ) : span.type === "RETRIEVER" ? (
            <>
              <div className="rounded-lg border border-sky-200 bg-sky-50 px-3 py-2 text-[11.5px] text-sky-950">
                <strong>⌕ 权限裁剪与语义检索（0 LLM）：</strong>引擎{" "}
                <code className="font-mono">
                  {span.retrieverMeta?.engine ?? "unknown"}
                </code>
                {span.retrieverMeta?.vectorStatus && (
                  <>
                    {" "}
                    · 向量状态{" "}
                    <code className="font-mono font-semibold">
                      {span.retrieverMeta.vectorStatus}
                    </code>
                  </>
                )}{" "}
                · 内网本地编排执行。
              </div>
              {span.retrieverMeta?.degradationReason && (
                <div className="rounded-lg border border-amber-300 bg-amber-50 px-3 py-2 text-[11.5px] text-amber-950">
                  <strong>⚠ 降级/隔离说明：</strong>
                  <code className="mr-1 rounded border border-amber-300 bg-white px-1 py-[0.5px] font-mono text-[10px] font-bold">
                    {span.retrieverMeta.degradationReason}
                  </code>
                  <span>
                    {span.retrieverMeta.degradationMessage ??
                      "向量通道未生效，已按真实原因回退文本检索。"}
                  </span>
                </div>
              )}
              {(span.retrieverMeta?.channels ?? []).length > 0 && (
                <div className="grid grid-cols-1 gap-1.5 sm:grid-cols-3">
                  {span.retrieverMeta!.channels!.map((ch, idx) => (
                    <div
                      key={`${ch.channel}-${idx}`}
                      className="rounded-md border border-cb-border bg-cb-surface px-2.5 py-2 text-[11px]"
                    >
                      <div className="flex items-center justify-between gap-1">
                        <strong className="text-cb-text">
                          {CHANNEL_LABELS[ch.channel] ?? ch.channel}
                        </strong>
                        <span
                          className={cn(
                            "rounded border px-1 py-[0.5px] font-mono text-[9.5px] font-bold",
                            CHANNEL_STATUS_CLS[ch.status] ??
                              CHANNEL_STATUS_CLS.skipped
                          )}
                        >
                          {ch.status}
                        </span>
                      </div>
                      <div className="mt-1 space-y-0.5 font-mono text-[10px] text-cb-text-3">
                        <div>engine: {ch.engine}</div>
                        <div>
                          hits: {ch.hitCount} · {ch.latencyMs}ms ·{" "}
                          {ch.invoked ? "已调用" : "未调用"}
                        </div>
                        {ch.modelName && (
                          <div className="truncate text-sky-800">
                            {ch.modelName}@{ch.modelVersion ?? "v1"}(
                            {ch.dimension ?? "?"}d)
                          </div>
                        )}
                        {ch.indexCoverage !== null &&
                          ch.indexCoverage !== undefined && (
                            <div>
                              索引覆盖: {(ch.indexCoverage * 100).toFixed(0)}% (
                              {ch.indexedCount ?? 0}/{ch.eligibleCount ?? 0})
                            </div>
                          )}
                        {ch.errorCode && (
                          <div className="text-amber-800">{ch.errorCode}</div>
                        )}
                      </div>
                    </div>
                  ))}
                </div>
              )}
              {span.retrieverMeta?.twoStageSummary && (
                <TwoStageSummaryPanel
                  summary={span.retrieverMeta.twoStageSummary}
                />
              )}
              {span.retrieverMeta?.fusionSummary && (
                <div className="flex flex-wrap items-center gap-2 rounded-lg border border-indigo-200 bg-indigo-50/70 px-3 py-1.5 text-[11px] text-indigo-950">
                  <strong>RRF 融合：</strong>
                  <span className="font-mono">
                    k={span.retrieverMeta.fusionSummary.rrfK ?? 60}
                  </span>
                  {span.retrieverMeta.fusionSummary.activeChannels && (
                    <span className="font-mono">
                      通道: {span.retrieverMeta.fusionSummary.activeChannels.join("+")}
                    </span>
                  )}
                  <span className="font-mono">
                    去重: {span.retrieverMeta.fusionSummary.preDedup ?? 0}→
                    {span.retrieverMeta.fusionSummary.postDedup ?? 0}
                  </span>
                  <span className="font-mono">
                    重排: {span.retrieverMeta.fusionSummary.rerankedCount ?? 0}
                  </span>
                </div>
              )}
              <p className="text-[12.5px] leading-relaxed text-cb-text-2">
                <strong className="text-cb-text">检索结论：</strong>
                {span.summary}
              </p>
              {span.retrieverMeta?.perTypeCounts && (
                <div className="flex flex-wrap gap-1.5">
                  {Object.entries(span.retrieverMeta.perTypeCounts).map(
                    ([k, v]) => (
                      <span
                        key={k}
                        className="rounded border border-sky-200 bg-white px-2 py-[2px] font-mono text-[10.5px] font-semibold text-sky-800"
                      >
                        {k}: {v}
                      </span>
                    )
                  )}
                </div>
              )}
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
                    🛡 已裁剪/过滤汇总
                  </div>
                  <div className="mt-1 space-y-0.5 font-mono text-[11px] font-semibold text-cb-rose">
                    {(span.retrieverMeta?.prunedTables ?? []).length > 0
                      ? span.retrieverMeta!.prunedTables.map((t) => (
                          <div key={t}>{t}</div>
                        ))
                      : span.retrieverMeta?.filteredOutSummary &&
                        Object.keys(span.retrieverMeta.filteredOutSummary)
                          .length > 0
                      ? Object.entries(
                          span.retrieverMeta.filteredOutSummary
                        ).map(([k, v]) => (
                          <div key={k}>
                            {FILTER_REASON_LABELS[k] ?? k}: {v}
                          </div>
                        ))
                      : "无（全部已授权）"}
                  </div>
                </div>
              </div>
              {(span.retrieverMeta?.matches ?? []).length > 0 && (
                <div>
                  <div className="mb-1.5 text-[11.5px] font-bold text-cb-text-2">
                    召回语义指标 / 候选对象与计分拆解
                  </div>
                  <div className="space-y-1.5">
                    {span.retrieverMeta!.matches.map((m, idx) => (
                      <div
                        key={idx}
                        className="rounded-md border border-cb-border bg-cb-bg px-2.5 py-1.5 text-[12px]"
                      >
                        <div className="flex items-center gap-2">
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
                              style={{
                                width: `${Math.min(100, Math.round(m.score * 100))}%`,
                              }}
                            />
                          </div>
                          <span className="tabular font-mono text-[11px] font-bold text-sky-700">
                            {m.score.toFixed(4)}
                          </span>
                        </div>
                        <MatchScoreBreakdown m={m} />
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
              <PayloadBlock
                title="Input · 检索输入（已脱敏）"
                value={span.inputPayload}
                onCopy={onCopy}
              />
              <PayloadBlock
                title="Output · 检索输出（已脱敏）"
                value={span.outputPayload}
                onCopy={onCopy}
              />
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
              {span.selectionMeta && (
                <SelectionDecisionPanel meta={span.selectionMeta} />
              )}
              {span.contextMeta && (
                <ContextAssemblyPanel meta={span.contextMeta} />
              )}
              {span.stage === "retrieve_fusion" &&
                span.retrieverMeta?.fusionSummary && (
                  <div className="space-y-2">
                    {span.retrieverMeta.twoStageSummary && (
                      <TwoStageSummaryPanel
                        summary={span.retrieverMeta.twoStageSummary}
                      />
                    )}
                    <div className="flex flex-wrap items-center gap-2 rounded-lg border border-indigo-200 bg-indigo-50 px-3 py-2 text-[11.5px] text-indigo-950">
                      <strong>RRF 去重融合与业务重排：</strong>
                      <span className="font-mono">
                        k={span.retrieverMeta.fusionSummary.rrfK ?? 60}
                      </span>
                      <span className="font-mono">
                        去重 {span.retrieverMeta.fusionSummary.preDedup ?? 0}→
                        {span.retrieverMeta.fusionSummary.postDedup ?? 0}
                      </span>
                      <span className="font-mono">
                        重排 {span.retrieverMeta.fusionSummary.rerankedCount ?? 0}
                      </span>
                    </div>
                    {(span.retrieverMeta.matches ?? []).length > 0 && (
                      <div className="space-y-1">
                        {span.retrieverMeta.matches.map((m, i) => (
                          <div
                            key={`${m.code ?? m.name}-${i}`}
                            className="rounded border border-cb-border bg-cb-bg px-2 py-1.5 font-mono text-[10.5px]"
                          >
                            <div className="flex flex-wrap items-center gap-1.5">
                              <strong className="text-cb-text">{m.name}</strong>
                              <span className="text-sky-700">
                                final={m.score.toFixed(4)}
                              </span>
                            </div>
                            <MatchScoreBreakdown m={m} />
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                )}
              <PayloadBlock
                title="Input · 步骤输入（已脱敏）"
                value={span.inputPayload}
                onCopy={onCopy}
              />
              <PayloadBlock
                title="Output · 步骤输出（已脱敏）"
                value={span.outputPayload}
                onCopy={onCopy}
              />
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
