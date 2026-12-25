"use client";

import * as React from "react";
import { Loader2, Search, Shield, Zap } from "lucide-react";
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

function traceStatusBadge(status: TraceStatus, label: string) {
  if (status === "recompute")
    return <TrustBadge variant="emerald">⚡ {label}</TrustBadge>;
  if (status === "success")
    return <TrustBadge variant="emerald">✓ {label}</TrustBadge>;
  if (status === "repaired")
    return <TrustBadge variant="amber">⚡ {label}</TrustBadge>;
  return <TrustBadge variant="rose">🛡 {label}</TrustBadge>;
}

export default function GovernancePage() {
  const { user, canViewDevTrace, traces, upsertTrace, openTraceDrawer } =
    useApp();
  const [statusFilter, setStatusFilter] = React.useState<"all" | TraceStatus>(
    "all"
  );
  const [keyword, setKeyword] = React.useState("");
  const [liveTraces, setLiveTraces] = React.useState<AgentTrace[]>([]);
  const [loading, setLoading] = React.useState(!USE_MOCK);
  const [loadError, setLoadError] = React.useState<string | null>(null);

  React.useEffect(() => {
    if (USE_MOCK) return;
    let cancelled = false;
    const reqEpoch = getSessionEpoch();
    const controller = new AbortController();
    setLiveTraces([]);
    setLoading(true);
    setLoadError(null);
    api
      .getTraces({ includeDevFields: canViewDevTrace, signal: controller.signal })
      .then((list) => {
        if (cancelled || reqEpoch !== getSessionEpoch()) return;
        setLiveTraces(list);
        list.forEach((tr) => upsertTrace(tr));
      })
      .catch((err) => {
        if (
          cancelled ||
          reqEpoch !== getSessionEpoch() ||
          isAbortError(err)
        ) {
          return;
        }
        setLiveTraces([]);
        setLoadError(
          formatSafeErrorForUser(
            err,
            canViewDevTrace,
            "加载审计链路列表失败，请稍后重试。"
          )
        );
      })
      .finally(() => {
        if (!cancelled && reqEpoch === getSessionEpoch()) setLoading(false);
      });
    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [canViewDevTrace, upsertTrace, user?.id]);

  const traceList = React.useMemo(() => {
    const source = USE_MOCK ? Object.values(traces) : liveTraces;
    const kw = keyword.trim().toLowerCase();
    return source.filter((t) => {
      if (statusFilter !== "all" && t.status !== statusFilter) return false;
      if (!kw) return true;
      return (
        t.id.toLowerCase().includes(kw) ||
        t.user.toLowerCase().includes(kw) ||
        t.query.toLowerCase().includes(kw)
      );
    });
  }, [keyword, liveTraces, statusFilter, traces]);

  const targetMode = canViewDevTrace ? "dev" : "biz";

  return (
    <div className="flex-1 overflow-y-auto px-5 py-5 sm:px-6">
      <div className="mx-auto max-w-[1280px] space-y-4">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <h1 className="text-[19px] font-bold tracking-tight text-cb-text">
              权限审计与智能体链路追踪（Langfuse 观测版）
            </h1>
            <p className="mt-1 text-[13px] text-cb-text-3">
              {canViewDevTrace
                ? "当前为研发/管理员视角：点击任意记录可进入 Langfuse 嵌套 Span 树、LLM Token/DLP 脱敏占位符与 SQL Diff 检查器。"
                : "当前为业务/分析师视角：已按权限隐藏 Prompt、SQL Diff 与调试载荷，仅展示脱敏业务执行摘要（研发视图仅限 admin/developer/engineer）。"}
            </p>
          </div>
          {USE_MOCK && (
            <div className="flex flex-wrap gap-2">
              <Button
                variant="trace"
                size="sm"
                onClick={() =>
                  openTraceDrawer("tr_20251225_74c2e", targetMode)
                }
              >
                <Zap className="h-3.5 w-3.5" />
                SQL 自修复（3 LLM）
              </Button>
              <Button
                variant="outline"
                size="sm"
                className="border-cb-emerald-border bg-cb-emerald-bg text-cb-emerald hover:bg-emerald-100"
                onClick={() =>
                  openTraceDrawer("tr_20251225_recomp", targetMode)
                }
              >
                ⚡ 查看免 LLM 重算（0 LLM）
              </Button>
              <Button
                variant="danger"
                size="sm"
                onClick={() =>
                  openTraceDrawer("tr_20251225_51b09", targetMode)
                }
              >
                <Shield className="h-3.5 w-3.5" />
                查看越权/DDL拦截
              </Button>
            </div>
          )}
        </div>

        {/* Audit Trace Table */}
        <div className="rounded-[14px] border border-cb-border bg-cb-surface p-4 shadow-cb-xs">
          <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
            <div className="inline-flex flex-wrap gap-0.5 rounded-lg border border-cb-border bg-cb-surface-2 p-[3px]">
              {[
                ["all", "全部链路"],
                ["success", "✓ 成功"],
                ["recompute", "⚡ 0-LLM 重算"],
                ["repaired", "⚡ 含自修复"],
                ["blocked", "🛡 被拦截"],
                ["disliked", "👎 已点踩"],
              ].map(([key, label]) => (
                <button
                  key={key}
                  type="button"
                  onClick={() => setStatusFilter(key as "all" | TraceStatus)}
                  className={cn(
                    "rounded-md px-2.5 py-1 text-[12px] font-medium",
                    statusFilter === key
                      ? "bg-cb-surface font-semibold text-cb-primary shadow-sm"
                      : "text-cb-text-3 hover:text-cb-text"
                  )}
                >
                  {label}
                </button>
              ))}
            </div>
            <div className="relative">
              <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-cb-text-4" />
              <input
                value={keyword}
                onChange={(e) => setKeyword(e.target.value)}
                placeholder="按 trace_id / 用户 / 关键词筛选..."
                className="w-[260px] rounded-[7px] border border-cb-border-strong py-1.5 pl-8 pr-2.5 font-mono text-[12px] outline-none focus:border-cb-primary"
              />
            </div>
          </div>

          {loading ? (
            <div className="flex items-center justify-center gap-2 py-12 text-[13px] text-cb-text-3">
              <Loader2 className="h-4 w-4 animate-spin text-cb-primary" />
              正在查询 /api/v1/audit/traces...
            </div>
          ) : loadError ? (
            <div className="rounded-lg border border-cb-rose-border bg-cb-rose-bg p-4 text-[12.5px] text-rose-900">
              无法加载审计链路：{loadError}
            </div>
          ) : (
            <div className="overflow-x-auto rounded-lg border border-cb-border">
              <table className="w-full border-collapse text-[12.5px]">
                <thead>
                  <tr className="bg-cb-bg text-left text-cb-text-3">
                    <th className="px-3 py-2 font-semibold">时间 / Trace ID</th>
                    <th className="px-3 py-2 font-semibold">用户</th>
                    <th className="px-3 py-2 font-semibold">提问内容</th>
                    <th className="px-3 py-2 font-semibold">轨道 / 权限</th>
                    <th className="px-3 py-2 text-center font-semibold">
                      LLM 调用次数
                    </th>
                    <th className="px-3 py-2 text-right font-semibold">耗时</th>
                    <th className="px-3 py-2 font-semibold">状态</th>
                    <th className="px-3 py-2 text-right font-semibold">操作</th>
                  </tr>
                </thead>
                <tbody>
                  {traceList.length === 0 ? (
                    <tr>
                      <td
                        colSpan={8}
                        className="px-3 py-8 text-center text-[12.5px] text-cb-text-3"
                      >
                        暂无匹配的链路记录
                      </td>
                    </tr>
                  ) : (
                    traceList.map((t) => {
                      const llmCalls = t.isRecompute ? 0 : t.llmCount ?? 0;
                      return (
                        <tr
                          key={t.id}
                          className="border-t border-slate-100 hover:bg-[#F8FAFF]"
                        >
                          <td className="px-3 py-2.5">
                            <div className="tabular font-mono text-[11.5px] font-semibold text-cb-indigo">
                              {t.id}
                            </div>
                            <div className="tabular text-[11px] text-cb-text-4">
                              {t.time}
                            </div>
                          </td>
                          <td className="whitespace-nowrap px-3 py-2.5 text-cb-text-2">
                            {t.user}
                          </td>
                          <td className="max-w-[280px] truncate px-3 py-2.5 font-medium text-cb-text">
                            {t.query}
                          </td>
                          <td className="px-3 py-2.5">
                            <div className="text-[12px] text-cb-text-2">
                              {t.track}
                            </div>
                            <div className="font-mono text-[11px] text-cb-indigo">
                              {canViewDevTrace
                                ? t.rlsSummary
                                : "已按角色权限过滤"}
                            </div>
                          </td>
                          <td className="px-3 py-2.5 text-center">
                            {llmCalls === 0 ? (
                              <span className="tabular inline-flex items-center gap-1 rounded-full border border-emerald-200 bg-emerald-50 px-2 py-[2px] text-[11px] font-semibold text-emerald-700">
                                ⚡ 0 次
                              </span>
                            ) : (
                              <span className="tabular inline-flex items-center gap-1 rounded-full border border-purple-200 bg-purple-50 px-2 py-[2px] text-[11px] font-semibold text-purple-700">
                                ✦ {llmCalls} 次
                              </span>
                            )}
                          </td>
                          <td className="tabular px-3 py-2.5 text-right font-semibold text-cb-text-2">
                            {t.totalMs >= 1000
                              ? `${(t.totalMs / 1000).toFixed(2)}s`
                              : `${t.totalMs}ms`}
                          </td>
                          <td className="px-3 py-2.5">
                            {traceStatusBadge(t.status, t.statusLabel)}
                          </td>
                          <td className="px-3 py-2.5 text-right">
                            <Button
                              variant="trace"
                              size="xs"
                              onClick={() => openTraceDrawer(t.id, targetMode)}
                            >
                              {canViewDevTrace ? "查看全链路" : "查看业务摘要"}
                            </Button>
                          </td>
                        </tr>
                      );
                    })
                  )}
                </tbody>
              </table>
            </div>
          )}
        </div>

        {/* RLS / CLS Policy Matrix */}
        <div className="rounded-[14px] border border-cb-border bg-cb-surface p-4 shadow-cb-xs">
          <div className="mb-3 text-[14px] font-semibold text-cb-text">
            行/列级安全策略矩阵（sqlglot AST 强制改写）
          </div>
          <div className="overflow-x-auto rounded-lg border border-cb-border">
            <table className="w-full border-collapse text-[12.5px]">
              <thead>
                <tr className="bg-cb-bg text-left text-cb-text-3">
                  <th className="px-3.5 py-2 font-semibold">业务角色</th>
                  <th className="px-3.5 py-2 font-semibold">所属主题域</th>
                  <th className="px-3.5 py-2 font-semibold">
                    行级权限注入 (AST WHERE)
                  </th>
                  <th className="px-3.5 py-2 font-semibold">列级脱敏 (CLS)</th>
                  <th className="px-3.5 py-2 font-semibold">外部大模型策略</th>
                </tr>
              </thead>
              <tbody>
                <tr className="border-t border-slate-100">
                  <td className="px-3.5 py-2.5 font-semibold text-cb-text">
                    大区经理（王明）
                  </td>
                  <td className="px-3.5 py-2.5 text-cb-text-2">销售分析域</td>
                  <td className="px-3.5 py-2.5 font-mono text-[12px] text-cb-indigo">
                    region_code = &apos;EAST_CN&apos;
                  </td>
                  <td className="px-3.5 py-2.5 text-cb-text-2">
                    禁止访问 <code className="font-mono">unit_cost</code>；脱敏客户手机号
                  </td>
                  <td className="px-3.5 py-2.5">
                    <TrustBadge variant="slate">
                      本地规则模板 · 明细不出网
                    </TrustBadge>
                  </td>
                </tr>
                <tr className="border-t border-slate-100">
                  <td className="px-3.5 py-2.5 font-semibold text-cb-text">
                    财务分析专员
                  </td>
                  <td className="px-3.5 py-2.5 text-cb-text-2">
                    财务域 <TrustBadge variant="rose">高敏域</TrustBadge>
                  </td>
                  <td className="px-3.5 py-2.5 font-mono text-[12px] text-cb-indigo">
                    entity_id IN (&apos;CN01&apos;,&apos;CN02&apos;)
                  </td>
                  <td className="px-3.5 py-2.5 text-cb-text-2">
                    手机号/身份证 SHA-256 + 掩码
                  </td>
                  <td className="px-3.5 py-2.5">
                    <TrustBadge variant="rose">强制禁用外部 AI 解读</TrustBadge>
                  </td>
                </tr>
                <tr className="border-t border-slate-100">
                  <td className="px-3.5 py-2.5 font-semibold text-cb-text">
                    普通业务分析师
                  </td>
                  <td className="px-3.5 py-2.5 text-cb-text-2">我的 Excel 沙箱</td>
                  <td className="px-3.5 py-2.5 font-mono text-[12px] text-cb-indigo">
                    owner_uid = current_user.id
                  </td>
                  <td className="px-3.5 py-2.5 text-cb-text-2">
                    仅本人上传表可见
                  </td>
                  <td className="px-3.5 py-2.5">
                    <TrustBadge variant="slate">
                      仅传表头元数据，0 行明细出网
                    </TrustBadge>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>
      </div>
    </div>
  );
}
