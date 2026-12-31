"use client";

import * as React from "react";
import { useApp } from "@/components/providers/app-provider";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog-sheet";
import { api, getSessionEpoch, isAbortError, USE_MOCK } from "@/lib/api";
import { formatSafeErrorForUser, isAdminUser } from "@/lib/authz";
import type {
  Aggregate,
  MetricDataset,
  MetricTrialResult,
  PythonMetricConfig,
  SemanticDomainItem,
  SemanticMetric,
} from "@/types/contracts";

const field =
  "mt-1 block w-full rounded-[7px] border border-cb-border-strong bg-white px-2.5 py-1.5 text-[13px] font-normal outline-none focus:border-cb-primary disabled:bg-cb-bg";
const initial: PythonMetricConfig = {
  python_source_type: "custom",
  scope: "group",
  dependencies: [],
  pre_aggregate: {},
  pre_filter: "",
  max_input_rows: 50000,
  code: "",
};
const aggregates: Aggregate[] = ["sum", "avg", "count", "min", "max"];

export function MetricDialog({
  metric,
  domain,
  onClose,
  onSaved,
}: {
  metric: SemanticMetric | null;
  domain?: SemanticDomainItem;
  onClose: () => void;
  onSaved: () => void;
}) {
  const { toast, setMetrics, canViewDevTrace, user } = useApp();
  const [name, setName] = React.useState(metric?.name ?? "");
  const [code, setCode] = React.useState(metric?.code ?? "");
  const [description, setDescription] = React.useState(metric?.bizDef ?? "");
  const [unit, setUnit] = React.useState(metric?.unit ?? "");
  const [synonyms, setSynonyms] = React.useState(
    metric?.synonyms.join(", ") ?? "",
  );
  const [privateMetric, setPrivate] = React.useState(metric?.noEgress ?? false);
  const [datasets, setDatasets] = React.useState<MetricDataset[]>([]);
  const [dataset, setDataset] = React.useState(metric?.datasetId ?? "");
  const [mode, setMode] = React.useState(metric?.compute_mode ?? "sql");
  const [sql, setSql] = React.useState(metric?.expr ?? "");
  const [config, setConfig] = React.useState(metric?.python_config ?? initial);
  const [trialMode, setTrialMode] = React.useState<"mock" | "real">("mock");
  const [groups, setGroups] = React.useState<string[]>([]);
  const [mock, setMock] = React.useState("[]");
  const [result, setResult] = React.useState<MetricTrialResult | null>(null);
  const [error, setError] = React.useState("");
  const [pending, setPending] = React.useState<"trial" | "save" | null>(null);
  const [certify, setCertify] = React.useState(false);

  const domainId = domain?.id;
  React.useEffect(() => {
    if (USE_MOCK) {
      const table = metric?.table ?? "dw_sales.dws_sales_order_day";
      setDatasets([
        {
          id: "demo",
          name: "演示表",
          source_table: table,
          columns_json: [
            "order_date",
            "city_name",
            "region_code",
            "paid_amt",
            "refund_amt",
            "order_status",
          ].map((name) => ({ name })),
        },
      ]);
      setDataset("demo");
      return;
    }
    if (!domainId) return;
    const controller = new AbortController();
    api
      .getMetricDatasets(domainId, controller.signal)
      .then((data) => {
        if (controller.signal.aborted) return;
        setDatasets(data);
        setDataset(metric?.datasetId ?? data[0]?.id ?? "");
        if (!data.length) setError("请先在当前主题域配置可用数据集。");
      })
      .catch((err) => {
        if (!isAbortError(err))
          setError(
            formatSafeErrorForUser(err, canViewDevTrace, "数据集加载失败"),
          );
      });
    return () => controller.abort();
  }, [domainId, metric, canViewDevTrace]);

  const selected = datasets.find((d) => d.id === dataset);
  const python = mode === "python";
  const valid = !!(
    selected &&
    code.trim() &&
    (python
      ? config.code.trim() &&
        config.dependencies.length &&
        Number.isInteger(config.max_input_rows) &&
        config.max_input_rows > 0 &&
        config.max_input_rows < 100000
      : sql.trim())
  );
  const signature =
    config.scope === "group"
      ? "def compute(df, params) -> float | int | None:"
      : "def compute_table(df, group_cols, params) -> pd.DataFrame:";
  const update = (patch: Partial<PythonMetricConfig>) =>
    setConfig((prev) => ({ ...prev, ...patch }));

  async function submit(action: "trial" | "save") {
    const epoch = getSessionEpoch();
    setPending(action);
    setError("");
    try {
      const identity = { dataset_id: dataset, code: code.trim() };
      if (action === "trial") {
        setResult(null);
        const rows = trialMode === "mock" ? JSON.parse(mock) : [];
        if (!Array.isArray(rows)) throw new SyntaxError();
        const response = await api.trialMetric({
          ...identity,
          python_config: config,
          mode: trialMode,
          rows,
          group_cols: groups,
        });
        if (epoch === getSessionEpoch()) setResult(response);
        return;
      }
      const aliases = synonyms
        .split(/[,，、]/)
        .map((x) => x.trim())
        .filter(Boolean);
      if (USE_MOCK) {
        const demo: SemanticMetric = {
          aliases: [],
          domain: domain?.name ?? "",
          domainKey: domain?.code ?? "",
          version: "v1.0",
          table: selected?.source_table ?? "",
          timeField: "order_date",
          timeDesc: "",
          defaultFilter: "",
          dims: [],
          owner: user?.display_name ?? "",
          team: "",
          changeNote: "",
          confusedWith: [],
          goldenSqls: [],
          sampleSeries: [],
          ...metric,
          name: name.trim(),
          code: identity.code,
          bizDef: description,
          synonyms: aliases,
          compute_mode: mode,
          python_config: python ? config : null,
          unit,
          noEgress: privateMetric,
          formula: python ? "Python" : sql,
          expr: python ? "" : sql,
          status: "草稿",
          updatedAt: new Date().toISOString().slice(0, 10),
        };
        setMetrics((prev) =>
          metric ? prev.map((m) => (m === metric ? demo : m)) : [demo, ...prev],
        );
        toast("已保存本地演示草稿");
      } else {
        const saved = await api.saveMetric(metric?.recordId, {
          ...(!metric
            ? { ...identity, status: certify ? "certified" : "draft" }
            : {}),
          name: name.trim(),
          description,
          unit,
          synonyms_json: aliases,
          no_egress: privateMetric,
          compute_mode: mode,
          expression_sql: python ? "" : sql.trim(),
          python_config: python ? config : null,
        });
        if (epoch !== getSessionEpoch()) return;
        toast(
          saved.status === "draft"
            ? "已保存草稿，可在指标详情中申请认证"
            : "指标已保存",
        );
        onSaved();
      }
      onClose();
    } catch (err) {
      if (epoch === getSessionEpoch() && !isAbortError(err))
        setError(
          err instanceof SyntaxError
            ? "Mock 数据应为合法的 JSON 对象数组。"
            : formatSafeErrorForUser(
                err,
                canViewDevTrace,
                action === "trial"
                  ? "校验失败，请检查输入列和函数签名。"
                  : "保存失败，请检查定义和认证状态。",
              ),
        );
    } finally {
      setPending(null);
    }
  }

  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open && !pending) onClose();
      }}
    >
      <DialogContent widthClass="w-[700px]" aria-describedby={undefined}>
        <DialogHeader>
          <DialogTitle className="text-[15px] font-bold">
            {metric ? "编辑" : "新建"}语义指标定义
          </DialogTitle>
        </DialogHeader>
        <div className="overflow-y-auto p-5 text-[12px] text-cb-text-2">
          <fieldset
            disabled={!!pending}
            className="grid min-w-0 gap-3 font-semibold sm:grid-cols-2"
            onChange={() => {
              setError("");
              setResult(null);
            }}
          >
            <label>
              指标名称 *
              <input
                className={field}
                value={name}
                onChange={(e) => setName(e.target.value)}
              />
            </label>
            <label>
              英文编码 *
              <input
                className={field}
                placeholder="metric_code"
                disabled={!!metric}
                value={code}
                onChange={(e) => setCode(e.target.value)}
              />
            </label>
            <label>
              来源数据集 · {domain?.name ?? "暂无可用主题域"}
              <select
                className={field}
                disabled={!!metric}
                value={dataset}
                onChange={(e) => {
                  setDataset(e.target.value);
                  setGroups([]);
                  update({
                    dependencies: [],
                    pre_aggregate: {},
                    pre_filter: "",
                  });
                }}
              >
                {datasets.map((d) => (
                  <option key={d.id} value={d.id}>
                    {d.name} ·{" "}
                    {[d.source_schema, d.source_table]
                      .filter(Boolean)
                      .join(".")}
                  </option>
                ))}
              </select>
            </label>
            <label>
              单位
              <input
                className={field}
                value={unit}
                onChange={(e) => setUnit(e.target.value)}
              />
            </label>
            <label>
              业务口径
              <input
                className={field}
                value={description}
                onChange={(e) => setDescription(e.target.value)}
              />
            </label>
            <label>
              同义词（逗号分隔）
              <input
                className={field}
                value={synonyms}
                onChange={(e) => setSynonyms(e.target.value)}
              />
            </label>
            <div className="flex gap-1 rounded-lg bg-cb-bg p-1 sm:col-span-2">
              {(["sql", "python"] as const).map((x) => (
                <button
                  type="button"
                  key={x}
                  aria-pressed={mode === x}
                  className="flex-1 rounded-md py-2 aria-pressed:bg-white aria-pressed:text-cb-primary aria-pressed:shadow-sm"
                  onClick={() => {
                    setMode(x);
                    setResult(null);
                    setCertify(false);
                    setError("");
                  }}
                >
                  {x === "sql" ? "SQL 表达式" : "Python 计算"}
                </button>
              ))}
            </div>
            {!python ? (
              <label className="sm:col-span-2">
                SQL 表达式 *
                <textarea
                  className={field + " font-mono"}
                  rows={4}
                  value={sql}
                  onChange={(e) => setSql(e.target.value)}
                />
              </label>
            ) : (
              <>
                <div className="sm:col-span-2">
                  依赖物理列 * · SQL 预聚合（可选）
                  <div className="mt-1 grid max-h-40 gap-1.5 overflow-auto rounded-lg border border-cb-border p-2 sm:grid-cols-2">
                    {!selected?.columns_json.length && (
                      <span>请先为数据集登记物理列。</span>
                    )}
                    {selected?.columns_json.map(({ name: col }) => {
                      const checked = config.dependencies.includes(col);
                      return (
                        <div
                          key={col}
                          className="flex items-center justify-between gap-2"
                        >
                          <label className="flex min-w-0 items-center gap-2 font-mono font-normal">
                            <input
                              type="checkbox"
                              checked={checked}
                              onChange={() => {
                                const next = { ...config.pre_aggregate };
                                delete next[col];
                                update({
                                  dependencies: checked
                                    ? config.dependencies.filter(
                                        (x) => x !== col,
                                      )
                                    : [...config.dependencies, col],
                                  pre_aggregate: next,
                                });
                              }}
                            />
                            <span className="truncate" title={col}>
                              {col}
                            </span>
                          </label>
                          {checked && (
                            <select
                              aria-label={col + " 预聚合"}
                              className="rounded border p-1 font-normal"
                              value={config.pre_aggregate[col] ?? ""}
                              onChange={(e) => {
                                const next = { ...config.pre_aggregate };
                                if (e.target.value)
                                  next[col] = e.target.value as Aggregate;
                                else delete next[col];
                                update({ pre_aggregate: next });
                              }}
                            >
                              <option value="">原值</option>
                              {aggregates.map((a) => (
                                <option key={a} value={a}>
                                  {a.toUpperCase()}
                                </option>
                              ))}
                            </select>
                          )}
                        </div>
                      );
                    })}
                  </div>
                  <p className="mt-1 font-normal text-cb-text-3">
                    启用预聚合后，保留原值的依赖列会一起参与分组。
                  </p>
                </div>
                <label className="sm:col-span-2">
                  前置过滤（可选）
                  <input
                    className={field + " font-mono"}
                    placeholder="列名与常量比较，无需 WHERE"
                    value={config.pre_filter ?? ""}
                    onChange={(e) => update({ pre_filter: e.target.value })}
                  />
                </label>
                <label>
                  计算作用域
                  <select
                    className={field}
                    value={config.scope}
                    onChange={(e) =>
                      update({
                        scope: e.target.value === "table" ? "table" : "group",
                      })
                    }
                  >
                    <option value="group">按组计算 · group</option>
                    <option value="table">整表计算 · table（高级）</option>
                  </select>
                </label>
                <label>
                  输入行数上限（超限阻断）
                  <input
                    className={field}
                    type="number"
                    min={1}
                    max={99999}
                    value={config.max_input_rows || ""}
                    onChange={(e) =>
                      update({ max_input_rows: Number(e.target.value) })
                    }
                  />
                </label>
                <label className="sm:col-span-2">
                  自定义脚本 * · math / numpy / pandas
                  <code className="mt-1 block font-normal text-cb-indigo">
                    {signature}
                  </code>
                  <textarea
                    spellCheck={false}
                    rows={6}
                    className={field + " font-mono"}
                    value={config.code}
                    placeholder={signature}
                    onChange={(e) => update({ code: e.target.value })}
                  />
                  {config.scope === "table" && (
                    <span className="font-normal">
                      返回全部分组列和数值列
                      value，每组恰好一行。无分组时仅返回一行 value。
                    </span>
                  )}
                </label>
                <section className="rounded-lg border border-cb-border bg-cb-bg p-3 sm:col-span-2">
                  <div className="flex flex-wrap items-center gap-4">
                    样例试跑
                    {(["mock", "real"] as const).map((m) => (
                      <label
                        key={m}
                        className="flex items-center gap-1 font-normal"
                      >
                        <input
                          type="radio"
                          checked={trialMode === m}
                          onChange={() => setTrialMode(m)}
                        />
                        {m === "mock" ? "Mock JSON" : "目标表 · 受控真实数据"}
                      </label>
                    ))}
                  </div>
                  <div className="mt-2 flex flex-wrap gap-2 font-normal">
                    试跑分组列
                    {selected?.columns_json.map(({ name: c }) => (
                      <label className="flex items-center gap-1" key={c}>
                        <input
                          type="checkbox"
                          checked={groups.includes(c)}
                          onChange={() =>
                            setGroups(
                              groups.includes(c)
                                ? groups.filter((x) => x !== c)
                                : [...groups, c],
                            )
                          }
                        />
                        {c}
                      </label>
                    ))}
                  </div>
                  {trialMode === "mock" && (
                    <label className="mt-2 block font-normal">
                      传入 SQL 处理后的对象数组，包含分组列和全部依赖列
                      <textarea
                        rows={3}
                        className={field + " font-mono"}
                        spellCheck={false}
                        value={mock}
                        onChange={(e) => setMock(e.target.value)}
                      />
                    </label>
                  )}
                  <Button
                    variant="outline"
                    size="sm"
                    className="mt-2"
                    disabled={!valid || USE_MOCK || !!pending}
                    onClick={() => void submit("trial")}
                  >
                    {pending === "trial" ? "计算中…" : "运行样例"}
                  </Button>
                  {USE_MOCK && (
                    <p className="mt-2 text-cb-amber">
                      当前为前端演示模式，连接后端后可使用隔离试跑和认证。
                    </p>
                  )}
                  {result && (
                    <div role="status" className="mt-2 text-cb-emerald">
                      校验通过 · 输入 {result.input_rows} 行 ·{" "}
                      {result.duration_ms} ms · 最多显示 20 组
                      <pre className="mt-1 overflow-auto font-normal">
                        {[result.columns, ...result.rows]
                          .map((r) => JSON.stringify(r))
                          .join("\n")}
                      </pre>
                    </div>
                  )}
                </section>
              </>
            )}
            <label className="flex items-center gap-2">
              <input
                type="checkbox"
                checked={privateMetric}
                onChange={(e) => setPrivate(e.target.checked)}
              />
              禁止指标出网
            </label>
            {!metric && !USE_MOCK && isAdminUser(user) && (
              <label className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={certify}
                  onChange={(e) => setCertify(e.target.checked)}
                />
                保存并认证{python ? "（需已试跑）" : ""}
              </label>
            )}
          </fieldset>
        </div>
        <div className="flex items-center gap-2 border-t bg-cb-bg px-5 py-3 text-[12px]">
          <div className="flex-1">
            {error ? (
              <span role="alert" className="text-cb-rose">
                {error}
              </span>
            ) : (
              (python || metric?.compute_mode === "python") &&
              "修改已认证 Python 配置会保留快照，并退回草稿。"
            )}
          </div>
          <Button
            size="sm"
            variant="outline"
            disabled={!!pending}
            onClick={onClose}
          >
            取消
          </Button>
          <Button
            size="sm"
            disabled={!valid || !name.trim() || !!pending}
            onClick={() => void submit("save")}
          >
            {pending === "save"
              ? "保存中…"
              : certify
                ? "保存并认证"
                : "保存指标"}
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}
