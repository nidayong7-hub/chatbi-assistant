"use client";

import * as React from "react";
import { Search, Shield, Zap } from "lucide-react";
import { useApp } from "@/components/providers/app-provider";
import { Button } from "@/components/ui/button";
import { TrustBadge } from "@/components/shared/trust-badge";
import { cn } from "@/lib/utils";
import type { TraceStatus } from "@/types/contracts";

function traceStatusBadge(status: TraceStatus, label: string) {
  if (status === "success")
    return <TrustBadge variant="emerald">✓ {label}</TrustBadge>;
  if (status === "repaired")
    return <TrustBadge variant="amber">⚡ {label}</TrustBadge>;
  return <TrustBadge variant="rose">🛡 {label}</TrustBadge>;
}

export default function GovernancePage() {
  const { traces, openTraceDrawer } = useApp();
  const [statusFilter, setStatusFilter] = React.useState<"all" | TraceStatus>(
    "all"
  );
  const [keyword, setKeyword] = React.useState("");

  const traceList = React.useMemo(() => {
    const kw = keyword.trim().toLowerCase();
    return Object.values(traces).filter((t) => {
      if (statusFilter !== "all" && t.status !== statusFilter) return false;
      if (!kw) return true;
      return (
        t.id.toLowerCase().includes(kw) ||
        t.user.toLowerCase().includes(kw) ||
        t.query.toLowerCase().includes(kw)
      );
    });
  }, [keyword, statusFilter, traces]);

  return (
    <div className="flex-1 overflow-y-auto px-5 py-5 sm:px-6">
      <div className="mx-auto max-w-[1280px] space-y-4">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <h1 className="text-[19px] font-bold tracking-tight text-cb-text">
              权限审计与智能体链路追踪（Agent Trace）
            </h1>
            <p className="mt-1 text-[13px] text-cb-text-3">
              点击任意查询记录展开全链路瀑布时间轴（Waterfall），排查语义检索、DLP 脱敏、AST RLS 改写、SQL 自修复与越权拦截全过程。
            </p>
          </div>
          <div className="flex flex-wrap gap-2">
            <Button
              variant="trace"
              size="sm"
              onClick={() => openTraceDrawer("tr_20251225_74c2e")}
            >
              <Zap className="h-3.5 w-3.5" />
              查看 SQL 自修复案例
            </Button>
            <Button
              variant="danger"
              size="sm"
              onClick={() => openTraceDrawer("tr_20251225_51b09")}
            >
              <Shield className="h-3.5 w-3.5" />
              查看越权/DDL拦截案例
            </Button>
          </div>
        </div>

        {/* Audit Trace Table */}
        <div className="rounded-[14px] border border-cb-border bg-cb-surface p-4 shadow-cb-xs">
          <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
            <div className="inline-flex flex-wrap gap-0.5 rounded-lg border border-cb-border bg-cb-surface-2 p-[3px]">
              {[
                ["all", "全部链路"],
                ["success", "✓ 成功"],
                ["repaired", "⚡ 含自修复"],
                ["blocked", "🛡 被拦截"],
                ["disliked", "👎 已点踩"],
              ].map(([key, label]) => (
                <button
                  key={key}
                  type="button"
                  onClick={() =>
                    setStatusFilter(key as "all" | TraceStatus)
                  }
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

          <div className="overflow-x-auto rounded-lg border border-cb-border">
            <table className="w-full border-collapse text-[12.5px]">
              <thead>
                <tr className="bg-cb-bg text-left text-cb-text-3">
                  <th className="px-3 py-2 font-semibold">时间 / Trace ID</th>
                  <th className="px-3 py-2 font-semibold">用户</th>
                  <th className="px-3 py-2 font-semibold">提问内容</th>
                  <th className="px-3 py-2 font-semibold">轨道 / RLS</th>
                  <th className="px-3 py-2 text-right font-semibold">耗时</th>
                  <th className="px-3 py-2 font-semibold">状态</th>
                  <th className="px-3 py-2 text-right font-semibold">操作</th>
                </tr>
              </thead>
              <tbody>
                {traceList.map((t) => (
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
                    <td className="max-w-[300px] truncate px-3 py-2.5 font-medium text-cb-text">
                      {t.query}
                    </td>
                    <td className="px-3 py-2.5">
                      <div className="text-[12px] text-cb-text-2">{t.track}</div>
                      <div className="font-mono text-[11px] text-cb-indigo">
                        {t.rlsSummary}
                      </div>
                    </td>
                    <td className="tabular px-3 py-2.5 text-right font-semibold text-cb-text-2">
                      {(t.totalMs / 1000).toFixed(2)}s
                    </td>
                    <td className="px-3 py-2.5">
                      {traceStatusBadge(t.status, t.statusLabel)}
                    </td>
                    <td className="px-3 py-2.5 text-right">
                      <Button
                        variant="trace"
                        size="xs"
                        onClick={() => openTraceDrawer(t.id)}
                      >
                        查看全链路
                      </Button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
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
