"use client";
import * as React from "react";
import { Button } from "@/components/ui/button";
import {
  Sheet,
  SheetContent,
  SheetHeader,
  SheetTitle,
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog-sheet";
import { TrustBadge } from "@/components/shared/trust-badge";
import { useApp } from "@/components/providers/app-provider";
import { api, USE_MOCK, getSessionEpoch } from "@/lib/api";
import { formatSafeErrorForUser } from "@/lib/authz";
import type {
  SemanticDomainItem,
  MetricDataset,
  SemanticDimension as Dim,
  TimeGranularity,
  ValueMode,
  ValueConflict,
} from "@/types/contracts";

export const modes = {
  time: "时间维度",
  enum: "封闭枚举",
  open_entity: "高基数开放实体",
};
const grains = {
  hour: "小时",
  day: "日",
  week: "周",
  month: "月",
  quarter: "季度",
  year: "年",
};
const status: Record<string, string> = {
  idle: "未同步",
  success: "同步成功",
  failed: "同步失败",
  capped: "已达上限",
};
export function mode(d: Dim): ValueMode {
  return d.value_mode ?? (d.type === "time" ? "time" : "enum");
}
export function ModeBadge({ d }: { d: Dim }) {
  return (
    <TrustBadge variant={mode(d) === "time" ? "indigo" : mode(d) === "enum" ? "slate" : "emerald"}>
      {modes[mode(d)]}
    </TrustBadge>
  );
}
export function summary(d: Dim) {
  if (mode(d) === "time")
    return d.default_time_granularity
      ? "默认按" + grains[d.default_time_granularity]
      : "按原始时间";
  if (mode(d) === "enum") return d.enumValues.length + " 个枚举值";
  return (
    (status[d.sync_status ?? "idle"] ?? d.sync_status) + " · " + (d.synced_value_count ?? 0) + " 条"
  );
}
export function mockConflicts(dims: Dim[]): ValueConflict[] {
  const hits = new Map<string, Set<Dim>>();
  for (const d of dims.filter((d) => mode(d) === "enum")) {
    for (const e of d.enumValues)
      for (const raw of [e.code, e.label, ...e.alias.split(/[/，,、|]/)]) {
        const term = raw.trim().toLowerCase();
        if (!term) continue;
        const key = d.domain + "|" + term;
        if (!hits.has(key)) hits.set(key, new Set());
        hits.get(key)?.add(d);
      }
  }
  return Array.from(hits)
    .filter(([, ds]) => ds.size > 1)
    .map(([key, ds]) => {
      const dimensions = [...ds].sort(
        (a, b) => (b.disambiguation_priority ?? 0) - (a.disambiguation_priority ?? 0)
      );
      const preferred =
        dimensions.every((d) => d.ambiguity_policy === "default_priority") &&
        (dimensions[0].disambiguation_priority ?? 0) > (dimensions[1].disambiguation_priority ?? 0);
      return {
        term: key.split("|")[1],
        dimensions,
        strategy: preferred ? "default_priority" : "force_clarify",
        default_dimension: preferred ? dimensions[0].code : null,
      };
    });
}
export function Conflicts({ items }: { items: ValueConflict[] }) {
  if (!items.length) return null;
  return (
    <div className="max-h-40 space-y-1 overflow-auto rounded-lg border border-amber-200 bg-amber-50 px-4 py-3 text-xs text-amber-950">
      <strong>跨维度同名值 · {items.length} 处</strong>
      {items.map((c, i) => (
        <div key={i}>
          「{c.term}」 {c.dimensions.map((d) => d.name).join(" / ")} ·{" "}
          {c.default_dimension
            ? "默认按" + c.dimensions.find((d) => d.code === c.default_dimension)?.name
            : "需要澄清"}
        </div>
      ))}
    </div>
  );
}
export function DimensionDetail({
  d,
  close,
  edit,
  conflicts,
}: {
  d: Dim;
  close: () => void;
  edit: () => void;
  conflicts: ValueConflict[];
}) {
  const { openMetricDrawer } = useApp();
  return (
    <Sheet open onOpenChange={(v) => !v && close()}>
      <SheetContent aria-describedby={undefined}>
        <SheetHeader>
          <SheetTitle className="font-bold">{d.name}</SheetTitle>
          <ModeBadge d={d} />
        </SheetHeader>
        <div className="space-y-5 overflow-auto p-5 text-sm">
          <p className="font-mono text-xs text-cb-text-3">
            {d.code} · {d.table}.{d.column}
          </p>
          <p>{d.desc || "尚未填写业务口径"}</p>
          <Conflicts items={conflicts} />
          <p>
            冲突策略 ·{" "}
            {d.ambiguity_policy === "default_priority"
              ? "默认优先，权重 " + (d.disambiguation_priority ?? 0)
              : "强制澄清"}
          </p>
          <section className="space-y-2 rounded-lg bg-cb-bg p-4">
            <strong>{summary(d)}</strong>
            {mode(d) === "time" && (
              <p>
                允许粒度 ·{" "}
                {d.allowed_granularities_json?.map((g) => grains[g]).join("、") || "全部"}
              </p>
            )}
            {mode(d) === "enum" &&
              d.enumValues.map((e, i) => (
                <p key={i}>
                  {e.label} <code>{e.code}</code> · {e.alias || "无别名"}
                </p>
              ))}
            {mode(d) === "open_entity" && (
              <>
                <p>本机 pg_trgm · {d.multi_match_policy === "clarify" ? "弹澄清卡" : "模糊包含"}</p>
                <p>
                  上次同步 ·{" "}
                  {d.last_synced_at ? new Date(d.last_synced_at).toLocaleString() : "暂无"}
                </p>
                <p className="text-cb-emerald">名录仅存本机 · 零出网</p>
              </>
            )}
          </section>
          {d.hierarchy.length > 0 && <p>{d.hierarchy.join(" → ")}</p>}
          <div className="flex flex-wrap gap-2">
            {d.linkedMetrics.map((m) => (
              <button
                key={m}
                className="text-cb-primary"
                onClick={() => {
                  close();
                  openMetricDrawer(m);
                }}
              >
                {m} ↗
              </button>
            ))}
          </div>
          <Button onClick={edit}>编辑维度</Button>
        </div>
      </SheetContent>
    </Sheet>
  );
}

const field =
  "mt-1 block w-full rounded-md border border-cb-border-strong bg-white px-2.5 py-1.5 text-[13px] font-normal outline-none focus:border-cb-primary disabled:bg-cb-bg";
const mockDs: MetricDataset = {
  id: "demo",
  name: "演示数据集",
  source_table: "dw_sales.dws_sales_order_day",
  columns_json: [],
};

export function DimensionDialog({
  initial,
  domain,
  close,
  reload,
}: {
  initial: Dim | null;
  domain?: SemanticDomainItem;
  close: () => void;
  reload: () => void;
}) {
  const { setDimensions, toast, canViewDevTrace } = useApp();
  const [datasets, setDatasets] = React.useState<MetricDataset[]>(USE_MOCK ? [mockDs] : []);
  const [d, set] = React.useState<Dim>(
    initial ?? {
      code: "",
      name: "",
      domain: domain?.name ?? "",
      type: "enum",
      table: "",
      column: "",
      synonyms: [],
      hierarchy: [],
      allowGroup: true,
      allowFilter: true,
      pgTrgmLocal: false,
      trgmThreshold: 0.35,
      noEgressEntity: false,
      desc: "",
      enumValues: [],
      linkedMetrics: [],
      owner: "",
      updatedAt: "",
    }
  );
  const [synonyms, setSynonyms] = React.useState(d.synonyms.join("，"));
  const [busy, setBusy] = React.useState(false);
  const [error, setError] = React.useState("");
  const [samples, setSamples] = React.useState<string[]>([]);
  const [truncated, setTruncated] = React.useState(false);
  const ds = datasets.find((x) => x.id === d.dataset_id) ?? datasets[0];
  const kind = mode(d);
  function patch(changes: Partial<Dim>) {
    set((old) => ({ ...old, ...changes }));
  }
  const domainId = domain?.id;
  React.useEffect(() => {
    if (USE_MOCK || !domainId) return;
    const controller = new AbortController();
    api
      .getMetricDatasets(domainId, controller.signal)
      .then(setDatasets)
      .catch(() => {
        if (!controller.signal.aborted) setError("无法加载数据集");
      });
    return () => controller.abort();
  }, [domainId]);
  const [persisted, setPersisted] = React.useState(initial);
  const saved = Boolean(d.recordId || (USE_MOCK && initial));
  const canSync =
    saved &&
    persisted &&
    mode(persisted) === kind &&
    d.column === persisted.column &&
    d.sync_source_table === persisted.sync_source_table &&
    d.sync_source_column === persisted.sync_source_column &&
    d.sync_max_values === persisted.sync_max_values;
  function updateMock(next: Dim) {
    setDimensions((prev) => [next, ...prev.filter((x) => x !== initial && x.code !== next.code)]);
  }
  async function action(sync: boolean) {
    const epoch = getSessionEpoch();
    if (!d.code.trim() || !d.name.trim() || !d.column.trim() || !ds)
      return setError("请填写名称、编码、数据集和物理字段");
    if (
      kind === "time" &&
      d.allowed_granularities_json?.length &&
      d.default_time_granularity &&
      !d.allowed_granularities_json.includes(d.default_time_granularity)
    )
      return setError("请选择允许范围内的默认粒度");
    if (kind === "enum" && d.enumValues.some((e) => !e.code.trim()))
      return setError("枚举存储值不能为空");
    setBusy(true);
    setError("");
    try {
      const items =
        kind === "enum" ? d.enumValues.map((e) => ({ ...e, label: e.label || e.code })) : [];
      const next: Dim = {
        ...d,
        value_mode: kind,
        type: kind === "time" ? "time" : "enum",
        pgTrgmLocal: kind === "open_entity",
        table: d.table || [ds.source_schema, ds.source_table].filter(Boolean).join("."),
        enumValues: items,
        synonyms: synonyms
          .split(/[,，、]/)
          .map((s) => s.trim())
          .filter(Boolean),
        updatedAt: new Date().toISOString().slice(0, 10),
      };
      const payload = {
        ...(!saved ? { dataset_id: ds.id, code: d.code } : {}),
        name: d.name,
        description: d.desc,
        column_expr: d.column,
        value_mode: kind,
        default_time_granularity: kind === "time" ? (d.default_time_granularity ?? null) : null,
        allowed_granularities_json: kind === "time" ? (d.allowed_granularities_json ?? []) : [],
        synonyms_json: next.synonyms,
        enum_values_json: items.map((e) => e.code),
        metadata_json: {
          ...d.metadata,
          dim_type: next.type,
          pg_trgm_local: next.pgTrgmLocal,
          enum_items: items,
        },
        ambiguity_policy: d.ambiguity_policy ?? "force_clarify",
        disambiguation_priority: d.disambiguation_priority ?? 0,
        multi_match_policy: d.multi_match_policy ?? "contains",
        no_egress: !!d.no_egress,
        is_sensitive: !!d.is_sensitive,
        sync_source_table: kind === "open_entity" ? d.sync_source_table || null : null,
        sync_source_column: kind === "open_entity" ? d.sync_source_column || null : null,
        sync_max_values: d.sync_max_values ?? 20000,
      };
      if (!sync || !canSync) {
        if (USE_MOCK) {
          next.recordId = next.code;
          updateMock(next);
        } else next.recordId = (await api.saveDimension(d.recordId ?? undefined, payload)).id;
        if (epoch !== getSessionEpoch()) return;
        set(next);
        setPersisted(next);
        reload();
      }
      if (sync) {
        const info = USE_MOCK
          ? {
              sample: ["堂食", "外卖", "自提"],
              sync_status: "success",
              synced_value_count: 2,
              last_synced_at: new Date().toISOString(),
              truncated: false,
            }
          : await api.syncDimension(next.recordId!);
        if (epoch !== getSessionEpoch()) return;
        if (kind === "enum") {
          setSamples(info.sample);
          setTruncated(info.truncated);
          if (!info.sample.length) setError("未采集到非空值");
        } else {
          const updated = {
            ...next,
            synced_value_count: info.synced_value_count,
            last_synced_at: info.last_synced_at,
            sync_status: info.sync_status,
            sync_error: null,
          };
          set(updated);
          if (USE_MOCK) updateMock(updated);
          toast("本机索引已刷新");
          reload();
        }
      } else {
        toast("维度已保存");
        close();
      }
    } catch (err) {
      if (epoch === getSessionEpoch()) {
        setError(formatSafeErrorForUser(err, canViewDevTrace, "操作失败，请检查数据源和管理权限"));
      }
    } finally {
      setBusy(false);
    }
  }
  return (
    <Dialog open onOpenChange={(v) => !v && !busy && close()}>
      <DialogContent widthClass="w-[680px]" aria-describedby={undefined}>
        <DialogHeader>
          <DialogTitle className="font-bold">{saved ? "编辑" : "新建"}维度</DialogTitle>
          <ModeBadge d={d} />
        </DialogHeader>
        <div className="space-y-4 overflow-y-auto p-5 text-[13px]">
          <div className="flex rounded-lg bg-cb-bg p-1">
            {(Object.keys(modes) as ValueMode[]).map((k) => (
              <button
                key={k}
                className={
                  "flex-1 rounded-md py-2 " +
                  (kind === k
                    ? "bg-white font-semibold text-cb-primary shadow-sm"
                    : "text-cb-text-3")
                }
                onClick={() => {
                  patch({ value_mode: k });
                  setSamples([]);
                }}
              >
                {modes[k]}
              </button>
            ))}
          </div>
          <div className="grid grid-cols-2 gap-3">
            <label>
              名称
              <input
                className={field}
                value={d.name}
                onChange={(e) => patch({ name: e.target.value })}
              />
            </label>
            <label>
              编码
              <input
                disabled={saved}
                className={field}
                value={d.code}
                onChange={(e) => patch({ code: e.target.value })}
              />
            </label>
            <label>
              数据集
              <select
                className={field}
                value={ds?.id ?? ""}
                disabled={saved}
                onChange={(e) => patch({ dataset_id: e.target.value, column: "" })}
              >
                {datasets.map((x) => (
                  <option key={x.id} value={x.id}>
                    {x.name}
                  </option>
                ))}
              </select>
            </label>
            <label>
              物理字段
              <input
                list="dim-cols"
                className={field}
                value={d.column}
                onChange={(e) => patch({ column: e.target.value })}
              />
              <datalist id="dim-cols">
                {ds?.columns_json.map((c) => <option key={c.name} value={c.name} />)}
              </datalist>
            </label>
          </div>
          <label className="block">
            维度同义词
            <input
              className={field}
              value={synonyms}
              placeholder="多个词用逗号分隔"
              onChange={(e) => setSynonyms(e.target.value)}
            />
          </label>
          {kind === "time" ? (
            <div className="space-y-3 rounded-lg bg-cb-bg p-4">
              <label>
                默认粒度
                <select
                  className={field}
                  value={d.default_time_granularity ?? ""}
                  onChange={(e) =>
                    patch({
                      default_time_granularity: (e.target.value as TimeGranularity) || null,
                    })
                  }
                >
                  <option value="">原始时间</option>
                  {Object.entries(grains).map(([k, v]) => (
                    <option key={k} value={k}>
                      {v}
                    </option>
                  ))}
                </select>
              </label>
              <div className="flex flex-wrap gap-3">
                允许粒度（留空不限）
                {(Object.keys(grains) as TimeGranularity[]).map((g) => (
                  <label key={g}>
                    <input
                      type="checkbox"
                      checked={d.allowed_granularities_json?.includes(g) ?? false}
                      onChange={(e) =>
                        patch({
                          allowed_granularities_json: e.target.checked
                            ? [...(d.allowed_granularities_json ?? []), g]
                            : d.allowed_granularities_json?.filter((v) => v !== g),
                        })
                      }
                    />{" "}
                    {grains[g]}
                  </label>
                ))}
              </div>
            </div>
          ) : kind === "enum" ? (
            <div className="space-y-2 rounded-lg bg-cb-bg p-4">
              <div className="flex items-center justify-between">
                <b>枚举值与别名</b>
                <Button size="sm" variant="outline" disabled={busy || !ds} onClick={() => action(true)}>
                  {!canSync && "保存并"}从表采样（≤50）
                </Button>
              </div>
              {samples.length > 0 && (
                <div className="rounded border border-amber-200 bg-amber-50 p-2">
                  {truncated && "已截断至前 50 项，建议改为开放实体。"}
                  {samples.join("、")}{" "}
                  <button
                    className="text-cb-primary"
                    onClick={() => {
                      patch({
                        enumValues: [
                          ...d.enumValues,
                          ...samples
                            .filter((code) => !d.enumValues.some((v) => v.code === code))
                            .map((code) => ({
                              code,
                              label: code,
                              alias: "",
                              note: "",
                            })),
                        ],
                      });
                      setSamples([]);
                    }}
                  >
                    确认追加
                  </button>
                </div>
              )}
              {d.enumValues.map((item, i) => (
                <div key={i} className="flex items-center gap-2">
                  {(["code", "label", "alias"] as const).map((key, j) => (
                    <input
                      key={key}
                      className={field}
                      value={item[key]}
                      placeholder={["存储值", "显示名称", "别名用 / 分隔"][j]}
                      onChange={(e) =>
                        patch({
                          enumValues: d.enumValues.map((v, n) =>
                            n === i ? { ...v, [key]: e.target.value } : v
                          ),
                        })
                      }
                    />
                  ))}
                  <button
                    className="shrink-0 text-cb-rose"
                    onClick={() =>
                      patch({
                        enumValues: d.enumValues.filter((_, n) => n !== i),
                      })
                    }
                  >
                    移除
                  </button>
                </div>
              ))}
              <button
                className="text-cb-primary"
                onClick={() =>
                  patch({
                    enumValues: [...d.enumValues, { code: "", label: "", alias: "", note: "" }],
                  })
                }
              >
                ＋ 添加枚举值
              </button>
            </div>
          ) : (
            <div className="space-y-3 rounded-lg border border-emerald-200 bg-emerald-50 p-4">
              <div className="flex items-center justify-between">
                <strong>本机 pg_trgm 值索引</strong>
                <Button size="sm" disabled={busy || !ds} onClick={() => action(true)}>
                  {!canSync && "保存并"}立即同步
                </Button>
              </div>
              <p>
                {summary(d)} · 上次同步{" "}
                {d.last_synced_at ? new Date(d.last_synced_at).toLocaleString() : "暂无"}{" "}
                {d.sync_error}
              </p>
              <div className="grid grid-cols-2 gap-3">
                <label>
                  来源表
                  <input
                    className={field}
                    placeholder="默认绑定表，可填同域已登记维表"
                    value={d.sync_source_table ?? ""}
                    onChange={(e) => patch({ sync_source_table: e.target.value })}
                  />
                </label>
                <label>
                  来源列
                  <input
                    className={field}
                    placeholder={d.column || "默认物理字段"}
                    value={d.sync_source_column ?? ""}
                    onChange={(e) => patch({ sync_source_column: e.target.value })}
                  />
                </label>
                <label>
                  同步上限
                  <input
                    type="number"
                    min={1}
                    max={20000}
                    className={field}
                    value={d.sync_max_values ?? 20000}
                    onChange={(e) => patch({ sync_max_values: Number(e.target.value) })}
                  />
                </label>
                <label>
                  多命中策略
                  <select
                    className={field}
                    value={d.multi_match_policy ?? "contains"}
                    onChange={(e) =>
                      patch({
                        multi_match_policy: e.target.value as Dim["multi_match_policy"],
                      })
                    }
                  >
                    <option value="contains">模糊包含</option>
                    <option value="clarify">弹澄清卡</option>
                  </select>
                </label>
              </div>
              <p className="text-xs font-semibold text-emerald-800">名录仅存本机 · 零出网</p>
            </div>
          )}
          <div className="grid grid-cols-2 gap-3">
            <label>
              跨维度冲突策略
              <select
                className={field}
                value={d.ambiguity_policy ?? "force_clarify"}
                onChange={(e) =>
                  patch({
                    ambiguity_policy: e.target.value as Dim["ambiguity_policy"],
                  })
                }
              >
                <option value="force_clarify">强制澄清</option>
                <option value="default_priority">默认优先</option>
              </select>
            </label>
            <label>
              优先级权重（越大越优先）
              <input
                type="number"
                className={field}
                value={d.disambiguation_priority ?? 0}
                onChange={(e) => patch({ disambiguation_priority: Number(e.target.value) })}
              />
            </label>
          </div>
          <label className="block">
            业务口径界定
            <textarea
              className={field}
              value={d.desc}
              placeholder="说明这个维度适用的统计范围，帮助用户区分同名值"
              onChange={(e) => patch({ desc: e.target.value })}
            />
          </label>
          <div className="flex gap-4">
            <label>
              <input
                type="checkbox"
                checked={!!d.is_sensitive}
                onChange={(e) => patch({ is_sensitive: e.target.checked })}
              />{" "}
              敏感维度
            </label>
            <label>
              <input
                type="checkbox"
                checked={!!d.no_egress}
                onChange={(e) => patch({ no_egress: e.target.checked })}
              />{" "}
              禁止出网
            </label>
          </div>
        </div>
        <div className="flex items-center justify-end gap-3 border-t p-4">
          <span role="alert" className="text-xs text-cb-rose">
            {error}
          </span>
          <Button variant="outline" disabled={busy} onClick={close}>
            取消
          </Button>
          <Button disabled={busy || !ds} onClick={() => action(false)}>
            {busy ? "处理中…" : "保存维度"}
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}
