"use client";
import { useState } from "react";
import { ApiError } from "@/lib/api";
import {
  request,
  type Board,
  type Chart,
  type Editor,
  type EditCard,
} from "./model";

const types: Record<Chart, string> = {
  kpi: "核心指标",
  line: "趋势",
  bar: "条形",
  pie: "占比",
  table: "分组明细",
};
export function LayoutEditor({
  initial,
  onClose,
  onSaved,
  reload,
}: {
  initial: Editor;
  onClose: () => void;
  onSaved: (b: Board) => void;
  reload: () => void;
}) {
  const [cards, setCards] = useState(initial.cards),
    [index, setIndex] = useState(0),
    [range, setRange] = useState(initial.range),
    [preview, setPreview] = useState(false),
    [saving, setSaving] = useState(false),
    [error, setError] = useState("");
  const c = cards[index],
    ds = initial.datasets.find((s) => s.id === c?.dataset_id),
    dims = ds?.dimensions.filter((d) => d.kind === "enum") ?? [],
    metric = ds?.metrics.find((m) => m.id === c?.metric_id);
  function patch(change: Partial<EditCard>) {
    setCards(
      cards.map((card, i) => (i === index ? { ...card, ...change } : card)),
    );
  }
  function move(a: number, b: number) {
    if (b < 0 || b >= cards.length) return;
    const next = cards.slice();
    next.splice(b, 0, ...next.splice(a, 1));
    setCards(next);
    setIndex(b);
  }
  async function save(reset = false) {
    if (
      !confirm(
        reset
          ? "确认重置？全域成员将立即恢复自动布局。"
          : "将更新全域共享布局，所有获权成员均会看到。确认保存？",
      )
    )
      return;
    setSaving(true);
    const revision = initial.revision;
    try {
      onSaved(
        await request<Board>(
          "/dashboards/" + initial.domain.id + (reset ? "/reset" : ""),
          reset
            ? { revision }
            : {
                revision,
                range,
                cards: cards.map((x, position) => ({ ...x, position })),
              },
          undefined,
          reset ? "POST" : "PUT",
        ),
      );
    } catch (err) {
      if (err instanceof ApiError && [401, 403].includes(err.status)) {
        reload();
        return;
      }
      setError(
        err instanceof ApiError && err.status === 409
          ? "布局版本冲突，本地副本已保留。请记录修改后重载并手动重放。"
          : "保存失败，请检查卡片配置或重试。",
      );
      setSaving(false);
    }
  }
  return (
    <div className="edit-layout" inert={saving}>
      <div className="min-w-0 flex-1">
        <div className="db-grid">
          {cards.map((x, i) => {
            const source = initial.datasets.find((s) => s.id === x.dataset_id);
            return (
              <article
                key={i}
                className={x.width + (i === index && !preview ? " chosen" : "")}
                draggable={!preview}
                onDragStart={(ev) =>
                  ev.dataTransfer.setData("text/plain", String(i))
                }
                onDragOver={(ev) => ev.preventDefault()}
                onDrop={(ev) =>
                  move(Number(ev.dataTransfer.getData("text/plain")), i)
                }
              >
                {!preview && (
                  <div className="between">
                    <span>⠿　卡片 {i + 1}</span>
                    <div>
                      <button onClick={() => move(i, i - 1)} disabled={!i}>
                        ↑
                      </button>
                      <button
                        onClick={() => move(i, i + 1)}
                        disabled={i === cards.length - 1}
                      >
                        ↓
                      </button>
                      <button className="flat" onClick={() => setIndex(i)}>
                        配置
                      </button>
                    </div>
                  </div>
                )}
                <b>
                  {x.title ||
                    source?.metrics.find((m) => m.id === x.metric_id)?.name ||
                    "记录数"}
                </b>
                <small>
                  {source?.name} · {types[x.chart_type]} ·{" "}
                  {x.width === "half" ? "半宽" : "全宽"}
                </small>
                <div className="rounded bg-slate-50 p-6 text-center text-slate-400">
                  {types[x.chart_type]} · 布局预览
                </div>
              </article>
            );
          })}
        </div>
        <div className="save between">
          <b>共享布局 · {cards.length}/16　仅保存布局与默认时间</b>
          <div className="row">
            <button onClick={() => save(true)}>重置默认</button>
            <button onClick={onClose}>取消</button>
            <button onClick={() => setPreview(!preview)}>
              {preview ? "继续编辑" : "预览"}
            </button>
            <button
              className="primary"
              disabled={!cards.length || saving}
              onClick={() => save()}
            >
              {saving ? "保存中…" : "保存布局"}
            </button>
          </div>
          {error && (
            <p role="alert" className="warn">
              {error}
              <button onClick={reload}>重载新版本</button>
            </p>
          )}
        </div>
      </div>
      {!preview && (
        <aside>
          <div className="between">
            <h2>卡片属性</h2>
            <button
              disabled={cards.length >= 16 || !initial.datasets.length}
              onClick={() => {
                setCards([
                  ...cards,
                  {
                    dataset_id: initial.datasets[0].id,
                    metric_id: null,
                    kind: "record_count",
                    title: "",
                    width: "half",
                    chart_type: "kpi",
                    position: cards.length,
                    options: { dimension_ids: [], top_n: 10 },
                  },
                ]);
                setIndex(cards.length);
              }}
            >
              ＋ 新增卡片
            </button>
          </div>
          {c && ds && (
            <>
              <label>
                选择卡片
                <select
                  value={index}
                  onChange={(e) => setIndex(+e.target.value)}
                >
                  {cards.map((x, i) => (
                    <option key={i} value={i}>
                      {i + 1} · {x.title || types[x.chart_type]}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                标题
                <input
                  maxLength={80}
                  placeholder={metric?.name ?? "记录数"}
                  value={c.title ?? ""}
                  onChange={(e) => patch({ title: e.target.value })}
                />
              </label>
              <label>
                数据集
                <select
                  value={ds.id}
                  onChange={(e) =>
                    patch({
                      dataset_id: e.target.value,
                      metric_id: null,
                      kind: "record_count",
                      title: "",
                      chart_type: "kpi",
                      options: { dimension_ids: [], top_n: 10 },
                    })
                  }
                >
                  {initial.datasets.map((x) => (
                    <option key={x.id} value={x.id}>
                      {x.name}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                指标
                <select
                  value={c.metric_id ?? ""}
                  onChange={(e) =>
                    patch({
                      metric_id: e.target.value || null,
                      kind: e.target.value ? "metric" : "record_count",
                      chart_type: "kpi",
                      title: "",
                      options: { dimension_ids: [], top_n: 10 },
                    })
                  }
                >
                  <option value="">记录行数（未去重）</option>
                  {ds.metrics.map((m) => (
                    <option key={m.id} value={m.id}>
                      {m.name} · {m.status === "draft" ? "草稿" : "已认证"}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                图型
                <select
                  value={c.chart_type}
                  onChange={(e) => {
                    const type = e.target.value as Chart;
                    patch({
                      chart_type: type,
                      options: {
                        dimension_ids: ["line", "kpi"].includes(type)
                          ? []
                          : [dims[0].id],
                        top_n: 10,
                      },
                    });
                  }}
                >
                  {Object.entries(types).map(([key, label]) => (
                    <option
                      key={key}
                      value={key}
                      disabled={
                        key !== "kpi" &&
                        (metric?.groupable === false ||
                          (key === "line" ? !ds.timed : !dims.length))
                      }
                    >
                      {label}
                    </option>
                  ))}
                </select>
              </label>
              {c.chart_type === "line" && (
                <small>业务日期 · 跟随全局粒度</small>
              )}
              {!!c.options.dimension_ids.length && (
                <>
                  <label>
                    分组维度
                    <select
                      value={c.options.dimension_ids[0]}
                      onChange={(e) =>
                        patch({
                          options: {
                            ...c.options,
                            dimension_ids: [e.target.value],
                          },
                        })
                      }
                    >
                      {dims.map((d) => (
                        <option key={d.id} value={d.id}>
                          {d.name}
                        </option>
                      ))}
                    </select>
                  </label>
                  <label>
                    Top N
                    <input
                      type="number"
                      min={1}
                      max={50}
                      value={c.options.top_n}
                      onChange={(e) =>
                        patch({
                          options: {
                            ...c.options,
                            top_n: Math.max(
                              1,
                              Math.min(50, Math.floor(+e.target.value)),
                            ),
                          },
                        })
                      }
                    />
                  </label>
                </>
              )}
              <label>
                卡片宽度
                <select
                  value={c.width}
                  onChange={(e) =>
                    patch({
                      width: e.target.value === "half" ? "half" : "full",
                    })
                  }
                >
                  <option value="half">半宽</option>
                  <option value="full">全宽</option>
                </select>
              </label>
              <label>
                看板默认时间
                <select
                  value={range.kind === "relative" ? range.days : 0}
                  onChange={(e) =>
                    setRange({ kind: "relative", days: +e.target.value })
                  }
                >
                  {range.kind === "absolute" && (
                    <option value="0">
                      {range.start} 至 {range.end}
                    </option>
                  )}
                  {[7, 30, 90, 180, 365].map((n) => (
                    <option key={n} value={n}>
                      近 {n} 天
                    </option>
                  ))}
                </select>
              </label>
              <button
                disabled={cards.length === 1}
                onClick={() => {
                  setCards(cards.filter((_, i) => i !== index));
                  setIndex(0);
                }}
              >
                删除当前卡片
              </button>
              <p className="mt-3 text-xs text-slate-500">
                至少保留一张，可重置为自动布局。
              </p>
            </>
          )}
        </aside>
      )}
    </div>
  );
}
