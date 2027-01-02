"use client";

import * as React from "react";
import { AlertTriangle, CheckCircle2, Info, X } from "lucide-react";
import type { SyncOutcomeSummary } from "@/lib/embedding-sync";
import { cn } from "@/lib/utils";

export function SyncOutcomeBanner({
  outcome,
  onDismiss,
}: {
  outcome: SyncOutcomeSummary;
  onDismiss?: () => void;
}) {
  const tone =
    outcome.kind === "updated"
      ? {
          wrap: "border-cb-emerald-border bg-cb-emerald-bg text-emerald-950",
          title: "text-cb-emerald",
          Icon: CheckCircle2,
        }
      : outcome.kind === "skipped_only"
      ? {
          wrap: "border-amber-200 bg-amber-50 text-amber-950",
          title: "text-amber-800",
          Icon: Info,
        }
      : {
          wrap: "border-cb-rose-border bg-cb-rose-bg text-rose-950",
          title: "text-cb-rose",
          Icon: AlertTriangle,
        };
  const Icon = tone.Icon;

  return (
    <div
      role="status"
      aria-live="polite"
      className={cn(
        "flex items-start justify-between gap-2 rounded-lg border px-3 py-2 text-[12px]",
        tone.wrap
      )}
    >
      <div className="flex min-w-0 items-start gap-2">
        <Icon className={cn("mt-0.5 h-3.5 w-3.5 shrink-0", tone.title)} />
        <div className="min-w-0 space-y-0.5">
          <div className="font-medium leading-snug">{outcome.message}</div>
          {outcome.targetHint && (
            <div className="text-[11.5px] opacity-90">{outcome.targetHint}</div>
          )}
          {outcome.detailHint && (
            <div className="text-[11.5px] opacity-85">{outcome.detailHint}</div>
          )}
        </div>
      </div>
      {onDismiss && (
        <button
          type="button"
          onClick={onDismiss}
          aria-label="关闭同步结果提示"
          className="shrink-0 rounded p-0.5 opacity-60 transition hover:opacity-100"
        >
          <X className="h-3.5 w-3.5" />
        </button>
      )}
    </div>
  );
}
