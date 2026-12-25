"use client";

import * as React from "react";
import {
  AlertTriangle,
  Check,
  Clock,
  HelpCircle,
  Loader2,
  RotateCcw,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

export const SSE_STAGE_LABELS = [
  { key: "rewrite", label: "改写" },
  { key: "retrieve", label: "检索语义" },
  { key: "plan", label: "生成规划" },
  { key: "guardrail", label: "AST 安全校验" },
  { key: "execute", label: "执行查询" },
  { key: "summary", label: "本地摘要" },
];

export type StepperStatus =
  | "running"
  | "done"
  | "error"
  | "clarification_required"
  | "async_submitted";

export function SseStageStepper({
  activeIndex,
  status,
  errorDetail,
  onRetry,
}: {
  activeIndex: number;
  status: StepperStatus;
  errorDetail?: string | null;
  onRetry?: () => void;
}) {
  return (
    <div className="flex flex-col gap-2">
      <div className="flex flex-wrap items-center gap-1.5 rounded-lg border border-cb-border bg-cb-bg px-3 py-2 text-[12px]">
        {SSE_STAGE_LABELS.map((step, idx) => {
          const isDone =
            status === "done" || idx < activeIndex;
          const isRunning =
            status === "running" && idx === activeIndex;
          const isPaused =
            (status === "clarification_required" ||
              status === "async_submitted") &&
            idx === activeIndex;
          const isError =
            status === "error" && idx === activeIndex;

          return (
            <React.Fragment key={step.key}>
              <span
                className={cn(
                  "inline-flex items-center gap-1 rounded-md px-2 py-[2px] text-[12px] transition",
                  isDone && "bg-cb-emerald-bg font-medium text-cb-emerald",
                  isRunning &&
                    "animate-pulse-soft bg-cb-primary-soft font-semibold text-cb-primary",
                  isPaused &&
                    status === "clarification_required" &&
                    "bg-blue-100 font-semibold text-blue-800",
                  isPaused &&
                    status === "async_submitted" &&
                    "bg-indigo-100 font-semibold text-indigo-800",
                  isError && "bg-cb-rose-bg font-semibold text-cb-rose",
                  !isDone && !isRunning && !isPaused && !isError && "text-cb-text-4"
                )}
              >
                {isDone && <Check className="h-3 w-3" />}
                {isRunning && <Loader2 className="h-3 w-3 animate-spin" />}
                {isPaused && status === "clarification_required" && (
                  <HelpCircle className="h-3 w-3" />
                )}
                {isPaused && status === "async_submitted" && (
                  <Clock className="h-3 w-3" />
                )}
                {isError && <AlertTriangle className="h-3 w-3" />}
                {step.label}
              </span>
              {idx < SSE_STAGE_LABELS.length - 1 && (
                <span className="text-[11px] text-cb-text-4">→</span>
              )}
            </React.Fragment>
          );
        })}
      </div>

      {status === "error" && (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-cb-rose-border bg-cb-rose-bg px-3 py-2 text-[12.5px] text-rose-900">
          <div className="flex items-start gap-2">
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-cb-rose" />
            <span>{errorDetail ?? "执行过程中出现异常，已保留已完成步骤。"}</span>
          </div>
          {onRetry && (
            <Button variant="danger" size="xs" onClick={onRetry}>
              <RotateCcw className="h-3 w-3" />
              重试查询
            </Button>
          )}
        </div>
      )}
    </div>
  );
}
