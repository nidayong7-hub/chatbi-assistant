"use client";

import * as React from "react";
import { api, getSessionEpoch, USE_MOCK } from "@/lib/api";
import { formatSafeErrorForUser } from "@/lib/authz";
import { useRouter } from "next/navigation";
import { ArrowRight, BookOpen, Shield, X } from "lucide-react";
import { useApp } from "@/components/providers/app-provider";
import { TrustBadge } from "@/components/shared/trust-badge";
import { Button } from "@/components/ui/button";
import {
  Sheet,
  SheetContent,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/dialog-sheet";
import { SqlCodeBlock } from "@/components/shared/sql-viewer";

export function MetricStatusBadge({ status }: { status: string }) {
  if (status === "已认证")
    return <TrustBadge variant="emerald">✓ 已认证</TrustBadge>;
  if (status === "草稿")
    return <TrustBadge variant="amber">✎ 草稿</TrustBadge>;
  return <TrustBadge variant="slate">⊘ 已废弃</TrustBadge>;
}

export function MetricQuickPopover() {
  const {
    metricPopover,
    closeMetricPopover,
    getMetricByCode,
    openMetricDrawer,
    toast,
  } = useApp();
  const router = useRouter();
  const ref = React.useRef<HTMLDivElement | null>(null);

  React.useEffect(() => {
    if (!metricPopover) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") closeMetricPopover();
    };
    const onClick = (e: MouseEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) {
        closeMetricPopover();
      }
    };
    window.addEventListener("keydown", onKey);
    const t = setTimeout(() => window.addEventListener("mousedown", onClick), 50);
    return () => {
      clearTimeout(t);
      window.removeEventListener("keydown", onKey);
      window.removeEventListener("mousedown", onClick);
    };
  }, [metricPopover, closeMetricPopover]);

  if (!metricPopover) return null;
  const metric = getMetricByCode(metricPopover.code);
  if (!metric) return null;

  const vw = typeof window !== "undefined" ? window.innerWidth : 1280;
  const vh = typeof window !== "undefined" ? window.innerHeight : 800;
  const popWidth = Math.min(416, vw - 24);
  const left = Math.max(
    12,
    Math.min(metricPopover.rect.left, vw - popWidth - 12)
  );
  const top =
    metricPopover.rect.bottom + 320 > vh
      ? Math.max(12, metricPopover.rect.top - 310)
      : metricPopover.rect.bottom + 8;

  return (
    <div
      ref={ref}
      role="dialog"
      aria-label="指标字典速查卡"
      style={{ top, left, width: popWidth }}
      className="fixed z-[75] overflow-hidden rounded-xl border border-cb-border-strong bg-cb-surface shadow-cb-lg"
    >
      <div className="flex items-start justify-between gap-2 border-b border-cb-border bg-[#FAFBFD] px-3.5 py-2.5">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-1.5">
            <BookOpen className="h-3.5 w-3.5 text-cb-primary" />
            <span className="text-[14px] font-bold text-cb-text">
              {metric.name}
            </span>
            <span className="font-mono text-[11px] text-cb-text-3">
              {metric.code}
            </span>
            <TrustBadge variant="blue">{metric.version}</TrustBadge>
            <MetricStatusBadge status={metric.status} />
          </div>
          <div className="mt-1 flex flex-wrap items-center gap-1.5 text-[11px] text-cb-text-3">
            <span>{metric.domain}</span>
            <span>·</span>
            <span>认证人：{metric.owner}</span>
            {metric.noEgress && (
              <TrustBadge variant="rose">
                <Shield className="h-3 w-3" />
                no_egress
              </TrustBadge>
            )}
          </div>
        </div>
        <button
          type="button"
          onClick={closeMetricPopover}
          className="rounded p-0.5 text-cb-text-3 hover:bg-cb-surface-2"
        >
          <X className="h-3.5 w-3.5" />
        </button>
      </div>

      <div className="flex max-h-[60vh] flex-col gap-2.5 overflow-y-auto px-3.5 py-3 text-[12.5px]">
        <div className="rounded-r-lg border-l-[3px] border-cb-primary bg-[#F8FAFF] px-3 py-2 leading-relaxed text-cb-text">
          {metric.bizDef}
        </div>
        <div>
          <div className="text-[11px] font-semibold text-cb-text-3">
            计算公式
          </div>
          <div className="mt-0.5 font-medium text-cb-text">{metric.formula}</div>
        </div>
        <div>
          <div className="text-[11px] font-semibold text-cb-text-3">
            {metric.python_config ? "Python 计算" : "SQL 聚合表达式"}
          </div>
          <code className="mt-1 block rounded-md bg-slate-900 px-2.5 py-1.5 font-mono text-[11.5px] text-blue-200">
            {metric.python_config?.dependencies.join(", ") ?? metric.expr}
          </code>
        </div>
        <div>
          <div className="text-[11px] font-semibold text-cb-text-3">
            前置默认过滤
          </div>
          <code className="mt-1 block rounded-md border border-cb-indigo-border bg-cb-indigo-bg px-2.5 py-1.5 font-mono text-[11px] text-cb-indigo">
            {metric.defaultFilter}
          </code>
        </div>
      </div>

      <div className="flex items-center justify-between gap-2 border-t border-cb-border bg-[#FAFBFD] px-3.5 py-2">
        <Button
          variant="outline"
          size="xs"
          onClick={() => openMetricDrawer(metric.code)}
        >
          查看完整详情抽屉
        </Button>
        <Button
          size="xs"
          onClick={() => {
            closeMetricPopover();
            router.push(
              `/?domain=${metric.domainKey}&q=${encodeURIComponent(`查询上月华东各城市${metric.name}`)}`
            );
            toast(`已带入指标「${metric.name}」发起问数`);
          }}
        >
          用此指标问数
          <ArrowRight className="h-3 w-3" />
        </Button>
      </div>
    </div>
  );
}

export function GlobalMetricDetailSheet() {
  const {
    metricDrawerCode,
    canViewDevTrace,
    closeMetricDrawer,
    getMetricByCode,
    setMetrics,
    openMetricDrawer,
    toast,
  } = useApp();
  const router = useRouter();
  const [newSyn, setNewSyn] = React.useState("");

  const metric = metricDrawerCode ? getMetricByCode(metricDrawerCode) : null;

  const handleAddSynonym = () => {
    const val = newSyn.trim();
    if (!val || !metric) return;
    if (metric.synonyms.includes(val)) {
      toast("该同义词已存在");
      return;
    }
    setMetrics((prev) =>
      prev.map((m) =>
        m.code === metric.code ? { ...m, synonyms: [...m.synonyms, val] } : m
      )
    );
    setNewSyn("");
    toast(`已追加同义词「${val}」`);
  };

  const handleRemoveSynonym = (syn: string) => {
    if (!metric) return;
    setMetrics((prev) =>
      prev.map((m) =>
        m.code === metric.code
          ? { ...m, synonyms: m.synonyms.filter((s) => s !== syn) }
          : m
      )
    );
  };

  const handleStatusChange = async (status: "已认证" | "已废弃") => {
    if (!metric) return;
    if (USE_MOCK && metric.python_config && status === "已认证") {
      toast("Python 指标需要在后端通过试跑后认证");
      return;
    }
    if (!USE_MOCK) {
      if (!metric.recordId) return;
      const epoch = getSessionEpoch();
      try {
        await api.setMetricStatus(metric.recordId, status === "已认证" ? "certified" : "deprecated");
        if (epoch !== getSessionEpoch()) return;
      } catch (error) {
        if (epoch === getSessionEpoch()) toast(formatSafeErrorForUser(error, canViewDevTrace, "状态变更失败，请检查认证权限和试跑结果"));
        return;
      }
    }
    setMetrics((prev) =>
      prev.map((m) => (m === metric ? { ...m, status } : m))
    );
    toast(
      status === "已认证"
        ? `指标「${metric.name}」已通过认证并上线 Track 1`
        : `指标「${metric.name}」已标记为废弃`
    );
  };

  return (
    <Sheet
      open={Boolean(metricDrawerCode)}
      onOpenChange={(open) => !open && closeMetricDrawer()}
    >
      <SheetContent widthClass="w-[690px]" aria-describedby={undefined}>
        <SheetHeader>
          <SheetTitle className="flex flex-wrap items-center gap-2 text-[15px] font-bold text-cb-text">
            {metric ? (
              <>
                <BookOpen className="h-4 w-4 text-cb-primary" />
                <span>{metric.name}</span>
                <span className="font-mono text-[12px] font-normal text-cb-text-3">
                  {metric.code}
                </span>
                <TrustBadge variant="blue">{metric.version}</TrustBadge>
                <MetricStatusBadge status={metric.status} />
                {metric.noEgress && (
                  <TrustBadge variant="rose">no_egress</TrustBadge>
                )}
              </>
            ) : (
              "指标口径详情"
            )}
          </SheetTitle>
        </SheetHeader>

        <div className="flex-1 overflow-y-auto bg-cb-bg p-4 sm:px-[18px]">
          {metric && (
            <div className="flex flex-col gap-3">
              <div className="rounded-[10px] border border-cb-border bg-cb-surface p-3.5">
                <div className="mb-2 text-[12.5px] font-bold text-cb-text">
                  1. 业务口径定义与前置过滤
                </div>
                <div className="rounded-r-lg border-l-[3px] border-cb-primary bg-[#F8FAFF] px-3.5 py-2.5 text-[13px] leading-relaxed text-cb-text">
                  {metric.bizDef}
                </div>
                <div className="mt-2.5 rounded-lg border border-cb-indigo-border bg-cb-indigo-bg px-3 py-2">
                  <div className="text-[11px] font-semibold text-cb-indigo">
                    前置默认过滤条件（AST 编译自动注入）
                  </div>
                  <code className="mt-0.5 block font-mono text-[11.5px] text-cb-indigo">
                    {metric.defaultFilter}
                  </code>
                </div>
              </div>

              <div className="rounded-[10px] border border-cb-border bg-cb-surface p-3.5">
                <div className="mb-2 text-[12.5px] font-bold text-cb-text">
                  2. 技术计算逻辑与物理血缘
                </div>
                <div className="grid grid-cols-1 gap-2 text-[12.5px] sm:grid-cols-2">
                  <div className="rounded-md border border-cb-border bg-[#FAFBFD] px-3 py-2">
                    <div className="text-[11px] text-cb-text-4">计算公式</div>
                    <div className="mt-0.5 font-medium text-cb-text">
                      {metric.formula}
                    </div>
                  </div>
                  <div className="rounded-md border border-cb-border bg-[#FAFBFD] px-3 py-2">
                    <div className="text-[11px] text-cb-text-4">物理来源表</div>
                    <button
                      type="button"
                      onClick={() => {
                        closeMetricDrawer();
                        const shortName =
                          metric.table.split(".")[1] ?? metric.table;
                        router.push(`/explorer?table=${shortName}`);
                      }}
                      className="mt-0.5 font-mono text-[12px] text-cb-indigo underline decoration-dotted hover:text-cb-primary"
                    >
                      {metric.table} ↗
                    </button>
                  </div>
                </div>
                {metric.python_config ? (
                  <div className="mt-2 text-xs">
                    Python · {metric.python_config.scope} · 上限 {metric.python_config.max_input_rows} 行
                    <pre className="mt-2 overflow-auto rounded-lg bg-slate-900 p-3 text-slate-100">{metric.python_config.code}</pre>
                  </div>
                ) : <SqlCodeBlock sql={metric.expr} className="mt-2.5 py-2.5" />}
                <div className="mt-2 text-[11.5px] text-cb-text-3">
                  时间字段：<code className="font-mono">{metric.timeField}</code>{" "}
                  · {metric.timeDesc}
                </div>
              </div>

              <div className="rounded-[10px] border border-cb-border bg-cb-surface p-3.5">
                <div className="mb-2 text-[12.5px] font-bold text-cb-text">
                  3. 可搭配维度与业务同义词
                </div>
                <div className="mb-3 flex flex-wrap gap-1.5">
                  {metric.dims.map((dim) => (
                    <button
                      key={dim}
                      type="button"
                      onClick={() => {
                        closeMetricDrawer();
                        router.push(`/semantic?tab=dimensions&q=${encodeURIComponent(dim)}`);
                      }}
                      className="inline-flex items-center rounded-full border border-cb-primary-border bg-cb-primary-soft px-2.5 py-[3px] text-[11.5px] font-medium text-cb-primary hover:bg-blue-100"
                    >
                      {dim} ↗
                    </button>
                  ))}
                </div>
                <div className="mb-2 flex flex-wrap gap-1.5">
                  {metric.synonyms.map((syn) => (
                    <span
                      key={syn}
                      className="inline-flex items-center gap-1 rounded-[5px] border border-cb-border bg-cb-surface-2 px-2 py-[2px] text-[11.5px] text-cb-text-2"
                    >
                      {syn}
                      <button
                        type="button"
                        onClick={() => handleRemoveSynonym(syn)}
                        className="text-cb-text-4 hover:text-cb-rose"
                        title="移除同义词"
                      >
                        ×
                      </button>
                    </span>
                  ))}
                </div>
                <div className="flex gap-2">
                  <input
                    value={newSyn}
                    onChange={(e) => setNewSyn(e.target.value)}
                    onKeyDown={(e) => e.key === "Enter" && handleAddSynonym()}
                    placeholder="追加业务同义词后回车..."
                    className="flex-1 rounded-md border border-cb-border-strong px-2.5 py-1 text-[12.5px] outline-none focus:border-cb-primary"
                  />
                  <Button variant="outline" size="sm" onClick={handleAddSynonym}>
                    + 追加
                  </Button>
                </div>
              </div>

              {metric.confusedWith.length > 0 && (
                <div className="rounded-[10px] border border-cb-border bg-cb-surface p-3.5">
                  <div className="mb-2 text-[12.5px] font-bold text-cb-text">
                    4. 易混淆指标辨析
                  </div>
                  <div className="overflow-hidden rounded-lg border border-cb-border">
                    <table className="w-full border-collapse text-[12px]">
                      <thead>
                        <tr className="bg-cb-bg text-left text-cb-text-3">
                          <th className="px-3 py-2 font-semibold">对比指标</th>
                          <th className="px-3 py-2 font-semibold">核心差异</th>
                        </tr>
                      </thead>
                      <tbody>
                        {metric.confusedWith.map((c) => (
                          <tr key={c.targetCode} className="border-t border-cb-border">
                            <td className="whitespace-nowrap px-3 py-2 align-top">
                              <button
                                type="button"
                                onClick={() => openMetricDrawer(c.targetCode)}
                                className="font-semibold text-cb-primary hover:underline"
                              >
                                {c.targetName}
                              </button>
                            </td>
                            <td className="px-3 py-2 text-cb-text-2">{c.diff}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>
              )}

              {metric.goldenSqls.length > 0 && (
                <div className="rounded-[10px] border border-cb-border bg-cb-surface p-3.5">
                  <div className="mb-2 text-[12.5px] font-bold text-cb-text">
                    5. 关联标准问答 (Golden SQL)
                  </div>
                  {metric.goldenSqls.map((g, idx) => (
                    <div key={idx} className="mb-2 last:mb-0">
                      <div className="mb-1 text-[12.5px] font-medium text-cb-text">
                        {g.q}
                      </div>
                      <SqlCodeBlock sql={g.sql} className="text-[11.5px]" />
                    </div>
                  ))}
                </div>
              )}

              <div className="rounded-[10px] border border-cb-border bg-cb-surface p-3.5 text-[12px] text-cb-text-3">
                <div>
                  认证人：<strong className="text-cb-text">{metric.owner}</strong>（
                  {metric.team}） · 最近更新：{metric.updatedAt}
                </div>
                <div className="mt-1">变更说明：{metric.changeNote}</div>
              </div>
            </div>
          )}
        </div>

        {metric && (
          <div className="flex flex-wrap items-center justify-between gap-2 border-t border-cb-border bg-[#FAFBFD] px-[18px] py-3">
            <div className="flex items-center gap-2">
              {metric.status === "草稿" && (
                <Button
                  variant="outline"
                  size="sm"
                  className="border-cb-emerald-border bg-cb-emerald-bg text-cb-emerald hover:bg-emerald-100"
                  onClick={() => handleStatusChange("已认证")}
                >
                  ✓ 通过认证
                </Button>
              )}
              {metric.status !== "已废弃" && (
                <Button
                  variant="outline"
                  size="sm"
                  onClick={() => handleStatusChange("已废弃")}
                >
                  标记废弃
                </Button>
              )}
            </div>
            <div className="flex items-center gap-2">
              <Button
                variant="outline"
                size="sm"
                onClick={() => {
                  closeMetricDrawer();
                  const shortName = metric.table.split(".")[1] ?? metric.table;
                  router.push(`/explorer?table=${shortName}`);
                }}
              >
                浏览源表 ↗
              </Button>
              <Button
                size="sm"
                onClick={() => {
                  closeMetricDrawer();
                  router.push(
                    `/?domain=${metric.domainKey}&q=${encodeURIComponent(`查询上月华东各城市${metric.name}`)}`
                  );
                }}
              >
                用此指标问数 →
              </Button>
            </div>
          </div>
        )}
      </SheetContent>
    </Sheet>
  );
}
