"use client";

import * as React from "react";
import { AlertTriangle, CheckCircle2, Eye, Loader2, ShieldAlert } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  Sheet,
  SheetContent,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/dialog-sheet";
import { TrustBadge } from "@/components/shared/trust-badge";
import { SqlCodeBlock } from "@/components/shared/sql-viewer";
import { api } from "@/lib/api";
import { formatSafeErrorForUser } from "@/lib/authz";
import type {
  EffectiveAccessPreviewResponse,
  GovernanceDatasetOption,
  GovernanceUserItem,
} from "@/types/contracts";

interface AccessPreviewDrawerProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  users: GovernanceUserItem[];
  datasets: GovernanceDatasetOption[];
  initialUserId?: string;
}

export function AccessPreviewDrawer({
  open,
  onOpenChange,
  users,
  datasets,
  initialUserId,
}: AccessPreviewDrawerProps) {
  const [userId, setUserId] = React.useState(initialUserId ?? "");
  const [datasetId, setDatasetId] = React.useState("");
  const [loading, setLoading] = React.useState(false);
  const [error, setError] = React.useState<string | null>(null);
  const [result, setResult] =
    React.useState<EffectiveAccessPreviewResponse | null>(null);

  React.useEffect(() => {
    if (open) {
      if (initialUserId) setUserId(initialUserId);
      else if (!userId && users[0]) setUserId(users[0].id);
      if (!datasetId && datasets[0]) setDatasetId(datasets[0].id);
    }
  }, [datasets, datasetId, initialUserId, open, userId, users]);

  const runPreview = React.useCallback(
    async (uid: string, dsId: string) => {
      if (!uid) return;
      setLoading(true);
      setError(null);
      try {
        const res = await api.previewEffectiveAccess({
          user_id: uid,
          dataset_id: dsId || undefined,
        });
        setResult(res);
      } catch (err) {
        setResult(null);
        setError(
          formatSafeErrorForUser(err, true, "仿真预览失败，请检查所选用户与数据集。")
        );
      } finally {
        setLoading(false);
      }
    },
    []
  );

  React.useEffect(() => {
    if (open && userId && datasetId) {
      runPreview(userId, datasetId);
    }
  }, [datasetId, open, runPreview, userId]);

  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent widthClass="w-[680px]">
        <SheetHeader>
          <Eye className="h-4 w-4 text-cb-indigo" />
          <SheetTitle className="text-[15px] font-bold text-cb-text">
            权限生效仿真预览（真实 SqlGlotQueryGuardrail 推演）
          </SheetTitle>
        </SheetHeader>

        <div className="flex-1 space-y-4 overflow-y-auto p-5">
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-[1fr_1fr_auto]">
            <div>
              <label className="mb-1 block text-[11.5px] font-semibold text-cb-text-2">
                目标用户
              </label>
              <select
                value={userId}
                onChange={(e) => setUserId(e.target.value)}
                className="w-full rounded-lg border border-cb-border-strong bg-cb-surface px-2.5 py-1.5 text-[12.5px] outline-none"
              >
                {users.map((u) => (
                  <option key={u.id} value={u.id}>
                    {u.display_name} ({u.username}) · {u.roles.join(",")}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label className="mb-1 block text-[11.5px] font-semibold text-cb-text-2">
                目标数据集
              </label>
              <select
                value={datasetId}
                onChange={(e) => setDatasetId(e.target.value)}
                className="w-full rounded-lg border border-cb-border-strong bg-cb-surface px-2.5 py-1.5 text-[12.5px] outline-none"
              >
                {datasets.map((d) => (
                  <option key={d.id} value={d.id}>
                    {d.name} ({d.source_table})
                  </option>
                ))}
              </select>
            </div>
            <div className="flex items-end">
              <Button
                size="sm"
                disabled={loading || !userId}
                onClick={() => runPreview(userId, datasetId)}
              >
                {loading ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : "重新推演"}
              </Button>
            </div>
          </div>

          {error && (
            <div className="rounded-lg border border-cb-rose-border bg-cb-rose-bg p-3 text-[12.5px] text-cb-rose">
              {error}
            </div>
          )}

          {loading && !result && (
            <div className="flex items-center justify-center gap-2 py-12 text-[13px] text-cb-text-3">
              <Loader2 className="h-4 w-4 animate-spin text-cb-primary" />
              正在按真实安全上下文执行 AST 改写...
            </div>
          )}

          {result && (
            <div className="space-y-4">
              {result.fail_closed_triggered && (
                <div className="flex items-start gap-2 rounded-lg border border-amber-300 bg-amber-50 p-3 text-[12.5px] text-amber-950">
                  <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-600" />
                  <div>
                    <div className="font-semibold">
                      已触发 Fail-Closed 保护（强制注入 1 = 0）
                    </div>
                    <div className="text-[11.5px] text-amber-800">
                      该用户缺少 RLS 所需行权属性，真实查询将安全返回 0 行而非越权泄露全表数据。
                    </div>
                  </div>
                </div>
              )}

              {!result.target_domain_accessible && result.dataset_id && (
                <div className="flex items-start gap-2 rounded-lg border border-cb-rose-border bg-cb-rose-bg p-3 text-[12.5px] text-rose-900">
                  <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0 text-cb-rose" />
                  <div>
                    该用户当前无目标数据集所属主题域访问权，真实问数与数据浏览将被 403 拦截。
                  </div>
                </div>
              )}

              {/* Accessible Domains */}
              <div className="rounded-xl border border-cb-border bg-cb-bg p-3.5">
                <div className="mb-2 text-[12px] font-semibold text-cb-text-2">
                  可访问主题域（{result.accessible_domains.length}）
                </div>
                <div className="flex flex-wrap gap-1.5">
                  {result.accessible_domains.length === 0 ? (
                    <span className="text-[12px] text-cb-text-4">无授权主题域</span>
                  ) : (
                    result.accessible_domains.map((dom) => (
                      <TrustBadge
                        key={dom.id}
                        variant={dom.access === "admin" ? "indigo" : "emerald"}
                      >
                        {dom.name} ({dom.access})
                      </TrustBadge>
                    ))
                  )}
                </div>
              </div>

              {/* RLS Match Details */}
              <div className="space-y-2">
                <div className="text-[12.5px] font-semibold text-cb-text">
                  生效的行级策略（RLS）
                </div>
                {result.matched_rls_policies.length === 0 ? (
                  <div className="rounded-lg border border-cb-border px-3 py-2 text-[12px] text-cb-text-3">
                    该数据集未命中活跃 RLS 策略
                  </div>
                ) : (
                  result.matched_rls_policies.map((m) => (
                    <div
                      key={m.policy_id}
                      className="flex items-center justify-between gap-2 rounded-lg border border-cb-border px-3 py-2 text-[12px]"
                    >
                      <div>
                        <div className="font-semibold text-cb-text">{m.name}</div>
                        <div className="font-mono text-[11px] text-cb-text-3">
                          {m.detail}
                        </div>
                      </div>
                      <TrustBadge
                        variant={
                          m.status === "fail_closed"
                            ? "amber"
                            : m.status === "bypassed"
                            ? "emerald"
                            : "indigo"
                        }
                      >
                        {m.status}
                      </TrustBadge>
                    </div>
                  ))
                )}
              </div>

              {/* Guarded SQL */}
              {result.guarded_sql && (
                <div className="space-y-1.5">
                  <div className="flex items-center gap-1.5 text-[12.5px] font-semibold text-cb-text">
                    <CheckCircle2 className="h-3.5 w-3.5 text-emerald-600" />
                    改写后实际执行 SQL（{result.dialect}）
                  </div>
                  <SqlCodeBlock sql={result.guarded_sql} />
                </div>
              )}

              {result.guardrail_error_code && (
                <div className="rounded-lg border border-cb-rose-border bg-cb-rose-bg p-3 font-mono text-[12px] text-rose-900">
                  {result.guardrail_error_code}: {result.guardrail_error_detail}
                </div>
              )}

              {/* Column-level CLS table */}
              {result.column_policies.length > 0 && (
                <div className="space-y-1.5">
                  <div className="text-[12.5px] font-semibold text-cb-text">
                    列级权限（CLS）明细
                  </div>
                  <div className="overflow-hidden rounded-lg border border-cb-border">
                    <table className="w-full border-collapse text-[12px]">
                      <thead>
                        <tr className="bg-cb-bg text-left text-cb-text-3">
                          <th className="px-3 py-1.5 font-semibold">列名</th>
                          <th className="px-3 py-1.5 font-semibold">生效动作</th>
                          <th className="px-3 py-1.5 font-semibold">说明</th>
                        </tr>
                      </thead>
                      <tbody>
                        {result.column_policies.map((cp) => (
                          <tr key={cp.column_name} className="border-t border-slate-100">
                            <td className="px-3 py-1.5 font-mono font-medium text-cb-text">
                              {cp.column_name}
                            </td>
                            <td className="px-3 py-1.5">
                              <TrustBadge
                                variant={
                                  cp.action === "deny"
                                    ? "rose"
                                    : cp.action === "allow"
                                    ? "emerald"
                                    : "indigo"
                                }
                              >
                                {cp.action}
                              </TrustBadge>
                            </td>
                            <td className="px-3 py-1.5 text-cb-text-3">
                              {cp.description}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>
              )}
            </div>
          )}
        </div>
      </SheetContent>
    </Sheet>
  );
}
