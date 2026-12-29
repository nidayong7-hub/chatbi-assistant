"use client";

import * as React from "react";
import {
  AlertTriangle,
  Loader2,
  RefreshCw,
  Search,
  Zap,
} from "lucide-react";
import { useApp } from "@/components/providers/app-provider";
import { Button } from "@/components/ui/button";
import { TrustBadge } from "@/components/shared/trust-badge";
import {
  api,
  getSessionEpoch,
  isAbortError,
  USE_MOCK,
} from "@/lib/api";
import { formatSafeErrorForUser } from "@/lib/authz";
import { cn } from "@/lib/utils";
import type { AgentTrace, TraceStatus } from "@/types/contracts";

function statusVariant(status: TraceStatus) {
  if (status === "success" || status === "recompute") return "emerald" as const;
  if (status === "repaired") return "amber" as const;
  return "rose" as const;
}

export default function TracesPage() {
  const { user, activeTenant, canViewDevTrace, openTraceDrawer } = useApp();

  const [traces, setTraces] = React.useState<AgentTrace[]>([]);
  const [loading, setLoading] = React.useState(true);
  const [error, setError] = React.useState<string | null>(null);
  const [reloadTick, setReloadTick] = React.useState(0);

  const [keyword, setKeyword] = React.useState("");
  const [statusFilter, setStatusFilter] = React.useState<
    "all" | TraceStatus
  >("all");
  const [trackFilter, setTrackFilter] = React.useState<string>("all");

  React.useEffect(() => {
    let cancelled = false;
    const reqEpoch = getSessionEpoch();
    const controller = new AbortController();
    setLoading(true);
    setError(null);
    api
      .getTraces({
        includeDevFields: canViewDevTrace,
        signal: controller.signal,
      })
      .then((list) => {
        if (cancelled || reqEpoch !== getSessionEpoch()) return;
        setTraces(list);
      })
      .catch((err) => {
        if (cancelled || reqEpoch !== getSessionEpoch() || isAbortError(err)) {
          return;
        }
        setTraces([]);
        setError(
          formatSafeErrorForUser(
            err,
            canViewDevTrace,
            "加载智能体链路追踪列表失败，请稍后重试。"
          )
        );
      })
      .finally(() => {
        if (!cancelled && reqEpoch === getSessionEpoch()) {
          setLoading(false);
        }
      });
    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [activeTenant?.id, canViewDevTrace, reloadTick, user?.id]);

  const trackOptions = React.useMemo(() => {
    const set = new Set<string>();
    for (const tr of traces) {
      if (tr.track) set.add(tr.track);
    }
    return Array.from(set);
  }, [traces]);

  const filtered = React.useMemo(() => {
    const kw = keyword.trim().toLowerCase();
    return traces.filter((tr) => {
      if (statusFilter !== "all" && tr.status !== statusFilter) return false;
      if (trackFilter !== "all" && tr.track !== trackFilter) return false;
      if (!kw) return true;
      return (
        tr.id.toLowerCase().includes(kw) ||
        tr.query.toLowerCase().includes(kw) ||
        tr.user.toLowerCase().includes(kw) ||
        tr.track.toLowerCase().includes(kw)
      );
    });
  }, [keyword, statusFilter, trackFilter, traces]);

  const stats = React.useMemo(() => {
    const total = traces.length;
    const recompute = traces.filter((t) => t.isRecompute || t.llmCount === 0).length;
    const repaired = traces.filter((t) => t.status === "repaired").length;
    const blocked = traces.filter((t) => t.status === "blocked").length;
    const totalLlmCalls = traces.reduce(
      (sum, t) => sum + (t.isRecompute ? 0 : t.llmCount || 0),
      0
    );
    return { total, recompute, repaired, blocked, totalLlmCalls };
  }, [traces]);

  return (
    <div className="flex-1 overflow-y-auto px-5 py-5 sm:px-6">
      <div className="mx-auto max-w-[1280px] space-y-4">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <h1 className="flex items-center gap-2 text-[19px] font-bold tracking-tight text-cb-text">
              <Zap className="h-5 w-5 text-cb-purple" />
              智能体链路追踪
            </h1>
            <p className="mt-1 text-[13px] text-cb-text-3">
              检索并检视问数执行链路、Span 耗时瀑布树、LLM 调用与 AST 安全校验详情。
            </p>
          </div>
          <Button
            variant="outline"
            size="sm"
            disabled={loading}
            onClick={() => setReloadTick((v) => v + 1)}
          >
            <RefreshCw className={cn("h-3.5 w-3.5", loading && "animate-spin")} />
            刷新列表
          </Button>
        </div>

        {!USE_MOCK && (
          <div className="rounded-lg border border-cb-border bg-cb-surface px-3.5 py-2 text-[12px] text-cb-text-3">
            数据来源：<code className="font-mono text-cb-text-2">GET /api/v1/audit/traces</code>
            。按既有后端权限策略，平台超管可查看当前租户全部链路，研发角色仅查看本人当前权限快照下的执行记录。
          </div>
        )}

        <div className="grid grid-cols-2 gap-2.5 lg:grid-cols-5">
          <div className="rounded-[10px] border border-cb-border bg-cb-surface p-3.5">
            <div className="text-[12px] text-cb-text-3">链路总数</div>
            <div className="tabular mt-1 text-[21px] font-bold text-cb-text">
              {stats.total}
            </div>
          </div>
          <div className="rounded-[10px] border border-cb-border bg-cb-surface p-3.5">
            <div className="text-[12px] text-cb-text-3">LLM 调用累计</div>
            <div className="tabular mt-1 text-[21px] font-bold text-purple-700">
              {stats.totalLlmCalls}
            </div>
          </div>
          <div className="rounded-[10px] border border-cb-border bg-cb-surface p-3.5">
            <div className="text-[12px] text-cb-text-3">免 LLM / 0 调用</div>
            <div className="tabular mt-1 text-[21px] font-bold text-cb-emerald">
              {stats.recompute}
            </div>
          </div>
          <div className="rounded-[10px] border border-cb-border bg-cb-surface p-3.5">
            <div className="text-[12px] text-cb-text-3">含自修复</div>
            <div className="tabular mt-1 text-[21px] font-bold text-cb-amber">
              {stats.repaired}
            </div>
          </div>
          <div className="rounded-[10px] border border-cb-border bg-cb-surface p-3.5">
            <div className="text-[12px] text-cb-text-3">安全拦截 / 失败</div>
            <div className="tabular mt-1 text-[21px] font-bold text-cb-rose">
              {stats.blocked}
            </div>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2 rounded-xl border border-cb-border bg-cb-surface p-3">
          <div className="relative min-w-[220px] flex-1">
            <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-cb-text-4" />
            <input
              type="text"
              value={keyword}
              onChange={(e) => setKeyword(e.target.value)}
              placeholder="搜索提问内容、Trace ID、发起人或执行轨道..."
              className="w-full rounded-lg border border-cb-border-strong bg-cb-bg py-1.5 pl-8 pr-3 text-[12.5px] outline-none focus:border-cb-primary"
            />
          </div>

          <div className="inline-flex flex-wrap gap-0.5 rounded-lg border border-cb-border bg-cb-bg p-0.5 text-[12px]">
            {(
              [
                ["all", "全部状态"],
                ["success", "成功"],
                ["recompute", "免 LLM"],
                ["repaired", "含自修复"],
                ["blocked", "拦截/失败"],
              ] as const
            ).map(([val, label]) => (
              <button
                key={val}
                type="button"
                onClick={() => setStatusFilter(val)}
                className={cn(
                  "rounded-md px-2.5 py-1 font-medium transition",
                  statusFilter === val
                    ? "bg-cb-surface font-semibold text-cb-primary shadow-sm"
                    : "text-cb-text-3 hover:text-cb-text"
                )}
              >
                {label}
              </button>
            ))}
          </div>

          {trackOptions.length > 0 && (
            <select
              value={trackFilter}
              onChange={(e) => setTrackFilter(e.target.value)}
              className="rounded-lg border border-cb-border-strong bg-cb-surface px-2.5 py-1.5 text-[12px] outline-none focus:border-cb-primary"
            >
              <option value="all">全部轨道</option>
              {trackOptions.map((opt) => (
                <option key={opt} value={opt}>
                  {opt}
                </option>
              ))}
            </select>
          )}
        </div>

        {error && (
          <div className="flex items-start gap-2 rounded-lg border border-cb-rose-border bg-cb-rose-bg px-3.5 py-2.5 text-[12.5px] text-rose-900">
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-cb-rose" />
            <span>{error}</span>
          </div>
        )}

        <div className="overflow-hidden rounded-[12px] border border-cb-border bg-cb-surface shadow-cb-xs">
          {loading ? (
            <div className="flex items-center justify-center gap-2 py-16 text-[13px] text-cb-text-3">
              <Loader2 className="h-4 w-4 animate-spin text-cb-purple" />
              正在加载执行链路...
            </div>
          ) : filtered.length === 0 ? (
            <div className="py-14 text-center text-[13px] text-cb-text-3">
              {error ? "暂无可展示的执行链路" : "当前筛选条件下暂无链路记录"}
            </div>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full min-w-[780px] border-collapse text-left text-[12.5px]">
                <thead>
                  <tr className="border-b border-cb-border bg-cb-bg text-cb-text-3">
                    <th className="px-4 py-2.5 font-semibold">时间 / 发起人</th>
                    <th className="px-4 py-2.5 font-semibold">用户提问 / Trace ID</th>
                    <th className="px-4 py-2.5 font-semibold">执行轨道</th>
                    <th className="px-4 py-2.5 font-semibold">状态</th>
                    <th className="px-4 py-2.5 font-semibold">耗时 / LLM</th>
                    <th className="px-4 py-2.5 text-right font-semibold">操作</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {filtered.map((tr) => (
                    <tr key={tr.id} className="hover:bg-[#F8FAFF]">
                      <td className="whitespace-nowrap px-4 py-3">
                        <div className="font-medium text-cb-text">{tr.user}</div>
                        <div className="tabular text-[11px] text-cb-text-4">
                          {tr.time}
                        </div>
                      </td>
                      <td className="max-w-[360px] px-4 py-3">
                        <div className="truncate font-medium text-cb-text" title={tr.query}>
                          {tr.query}
                        </div>
                        <div className="mt-0.5 truncate font-mono text-[11px] text-cb-text-4">
                          {tr.id}
                        </div>
                      </td>
                      <td className="whitespace-nowrap px-4 py-3 text-cb-text-2">
                        {tr.track}
                      </td>
                      <td className="whitespace-nowrap px-4 py-3">
                        <TrustBadge variant={statusVariant(tr.status)}>
                          {tr.statusLabel}
                        </TrustBadge>
                      </td>
                      <td className="whitespace-nowrap px-4 py-3 tabular">
                        <div className="font-semibold text-cb-text">
                          {tr.totalMs >= 1000
                            ? `${(tr.totalMs / 1000).toFixed(2)}s`
                            : `${tr.totalMs}ms`}
                        </div>
                        <div className="text-[11px] text-cb-text-3">
                          {tr.isRecompute || tr.llmCount === 0
                            ? "0 次 LLM"
                            : `${tr.llmCount} 次 LLM`}
                        </div>
                      </td>
                      <td className="whitespace-nowrap px-4 py-3 text-right">
                        <Button
                          variant="trace"
                          size="xs"
                          onClick={() => openTraceDrawer(tr.id, "dev")}
                        >
                          <Zap className="h-3 w-3" />
                          查看链路
                        </Button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
