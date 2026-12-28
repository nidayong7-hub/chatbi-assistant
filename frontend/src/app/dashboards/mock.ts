import { ApiError } from "@/lib/api";
import type {
  Board,
  Card,
  Dataset,
  Domain,
  Editor,
  EditCard,
  Filters,
  Handoff,
  Result,
} from "./model";
import { day } from "./model";
const domains: Domain[] = ["案件态势", "风险研判", "基层台账"].map(
  (name, i) => ({ name, id: String(i), code: "board" + i }),
);
const saved = new Map<string, Editor>();
const snapshots = new Map<string, Result>();
const transfers = new Map<string, { expires: number; data: Handoff }>();
const regions = ["东区", "西区", "南区", "北区"],
  channels = ["线上", "线下"];
const uid = () => crypto.randomUUID();
function editor(id: string): Editor {
  const old = saved.get(id);
  if (old) return structuredClone(old);
  const d = Number(id),
    sets = [
      ["案件集", "线索集", "人员集"],
      ["预警集", "研判集", "专员集"],
      ["巡查台账", "登记台账", "名册"],
    ][d];
  const names = [
    [
      "案件数",
      "线索数",
      "任务数",
      "在册人员",
      "重点案件数",
      "有效线索数",
      "完成任务数",
      "值班人数",
      "待复核数",
      "研判评分",
    ],
    ["预警数", "研判数", "风险评分", "在岗专员"],
    [],
  ][d];
  const datasets: Dataset[] = sets.map((name, i) => ({
    id: "s" + i,
    name,
    timed: i !== 2,
    metrics: names.flatMap((name, j) =>
      [0, 1, 1, 2, 0, 1, 1, 2, 0, 1][j] === i
        ? [
            {
              id: "m" + j,
              name,
              status: d || j >= 8 ? "draft" : "certified",
              groupable: !((d === 1 && j === 2) || j === 9),
            },
          ]
        : [],
    ),
    dimensions: [
      { id: "region", kind: "enum", name: "辖区" },
      ...(!i ? [{ id: "channel", kind: "enum", name: "渠道" }] : []),
    ],
  }));
  const cards: EditCard[] = [];
  function add(
    i: number,
    chart_type: EditCard["chart_type"],
    title = "",
    dim = "",
  ) {
    const ds = datasets[d === 2 ? i : [0, 1, 1, 2][i]];
    cards.push({
      dataset_id: ds.id,
      kind: d === 2 ? "record_count" : "metric",
      metric_id: d === 2 ? null : "m" + i,
      title,
      chart_type,
      width: ["line", "table"].includes(chart_type) ? "full" : "half",
      position: cards.length,
      options: { dimension_ids: dim ? [dim] : [], top_n: 10 },
    });
  }
  for (let i = 0; i < (d === 2 ? 3 : 4); i++) add(i, "kpi");
  add(0, "line", d === 2 ? "记录趋势" : names[0] + "趋势");
  if (d === 2) add(1, "line", "登记趋势");
  else {
    add(0, "bar", "辖区分布", "region");
    add(0, "pie", "渠道占比", "channel");
    add(0, "table", "辖区明细", "region");
  }
  return {
    domain: domains[d],
    revision: 0,
    layout_token: id,
    mode: "auto",
    tier: ["certified", "draft", "inventory"][d],
    range: { kind: "relative", days: 30 },
    can_edit: true,
    datasets,
    filters: [],
    grains: ["day", "week", "month"],
    cards,
    ai: {
      enabled: d !== 1,
      reason: d === 1 ? "所选指标包含禁止外发的口径" : "",
    },
  };
}
function project(e: Editor): Board {
  const cards: Card[] = e.cards.map((c, i) => {
    const ds = e.datasets.find((s) => s.id === c.dataset_id)!,
      m = ds.metrics.find((m) => m.id === c.metric_id),
      name = m?.name ?? ds.name + "记录数";
    return {
      ...c,
      title: c.title || name,
      metric_name: name,
      status: m?.status ?? "inventory",
      unit: m
        ? (["件", "条", "项", "人"][Number(m.id.slice(1))] ?? "条")
        : "行",
      pending: !!m && !m.groupable,
      card_key: "c" + i,
      actions: ["drill", "export", "trace"],
    };
  });
  const filters = ["region", "channel"].map((key, i) => ({
    key,
    label: i ? "渠道" : "辖区",
    dataset_id: i ? "s0" : "",
    applicable_keys: cards
      .filter((c) => !i || c.dataset_id === "s0")
      .map((c) => c.card_key),
  }));
  return { ...e, cards, filters };
}
function calculate(c: Card, e: Editor, f: Filters) {
  const d = Number(e.domain.id),
    s = Number(c.dataset_id.slice(1)),
    m = c.metric_id ? Number(c.metric_id.slice(1)) : s;
  const base = c.metric_id
    ? [
        [1260, 840, 320, 560, 420, 620, 240, 188, 98, 0],
        [630, 420, 0, 280],
      ][d][m]
    : [1470, 920, 560][s];
  const zones = f.enums.find((x) => x.key === "region")?.refs ?? [],
    ch = f.enums.find((x) => x.key === "channel")?.refs ?? [];
  const dim = e.cards[c.position].options.dimension_ids[0];
  const counts = new Map<string, number>(),
    timed = s !== 2;
  const conditions = [
    ...(timed ? [f.start + " 至 " + f.end] : []),
    ...zones,
    ...(!s ? ch : []),
  ];
  const skipped = [
    ...(!timed ? [{ reason: "日期未应用" }] : []),
    ...(s && ch.length ? [{ reason: "渠道未应用" }] : []),
  ];

  const split = [0, 0.4, 0.7, 0.9, 1].map((x) => Math.round(x * base));
  const distribution = regions
    .flatMap((_, z) => {
      const n = split[z + 1] - split[z],
        online = Math.round(n * 0.6);
      return Array.from({ length: n }, (_, j) => ({
        z,
        h: j < online ? 0 : 1,
        order:
          j < online ? (j + 0.5) / online : (j - online + 0.5) / (n - online),
      }));
    })
    .sort((a, b) => a.order - b.order);
  const start = Date.parse(timed ? f.start : "2026-11-01"),
    end = Date.parse(timed ? f.end : "2026-11-30");
  for (let t = start; t <= end; t += 86400000) {
    const dt = day(t);
    if (dt < "2024-01-01" || dt > "2026-11-30") continue;
    const i = Number(dt.slice(8)),
      last = new Date(
        Date.UTC(Number(dt.slice(0, 4)), Number(dt.slice(5, 7)), 0),
      ).getUTCDate();
    const n =
      !d && !m && dt.startsWith("2026-11")
        ? i < 29
          ? 41
          : i === 29
            ? 48
            : 64
        : Math.round((base * i) / last) - Math.round((base * (i - 1)) / last);
    const bucket =
      f.grain === "month"
        ? dt.slice(0, 7) + "-01"
        : f.grain === "week"
          ? day(t - ((t / 86400000 + 3) % 7) * 86400000)
          : dt;
    const offset =
      !d && !m && dt.startsWith("2026-11")
        ? i === 30
          ? 1196
          : (i - 1) * 41
        : Math.round((base * (i - 1)) / last);
    let total = offset;
    for (let j = 0; j < n; j++) {
      const { z, h } = distribution[total++];
      if (
        (zones.length && !zones.includes(regions[z])) ||
        (!s && ch.length && !ch.includes(channels[h]))
      )
        continue;
      const label =
        dim === "channel"
          ? channels[h]
          : dim
            ? regions[z]
            : c.chart_type === "line"
              ? bucket
              : c.metric_name;
      counts.set(label, (counts.get(label) ?? 0) + 1);
    }
  }
  const list = [...counts.entries()],
    value = list.reduce((a, x) => a + x[1], 0);
  if (dim) list.sort((a, b) => b[1] - a[1]);
  const show = list.slice(
    0,
    dim ? e.cards[c.position].options.top_n : undefined,
  );
  if (c.chart_type === "pie" && show.length < list.length)
    show.push(["其他", value - show.reduce((a, x) => a + x[1], 0)]);
  const kpi = c.chart_type === "kpi",
    x = dim === "channel" ? "渠道" : dim ? "辖区" : "日期";
  const table = c.chart_type === "table";
  const rows =
    kpi && list.length
      ? [[value]]
      : table
        ? show.map(([label, n]) => [
            label,
            n,
            value ? Number(((n * 100) / value).toFixed(1)) + "%" : "—",
          ])
        : show;
  const result: Result = {
    card_key: c.card_key,
    result_ref: uid(),
    computed_at: new Date().toISOString(),
    conditions,
    skipped,
    rows,
    columns: kpi
      ? [c.metric_name]
      : [x, c.metric_name, ...(table ? ["占比"] : [])],
    chart_spec: {
      chart_type: c.chart_type,
      x_field: x,
      y_fields: [c.metric_name],
    },
    point_refs: show.map(([label]) => (kpi || label === "其他" ? null : uid())),
    warnings: [],
    comparisons:
      kpi && timed
        ? ["yoy", "mom"].map((kind, i) => ({
            kind,
            base_start: i ? "上月同期" : "去年同期",
            base_end: "",
            base_value: Math.round(value / (i ? 1.05 : 1.12)),
            change: i ? 0.05 : 0.12,
          }))
        : [],
  };
  return result;
}
export async function mockRequest(
  path: string,
  input: unknown,
  signal: AbortSignal,
): Promise<unknown> {
  await new Promise((r) =>
    setTimeout(r, path.endsWith("insights") ? 1200 : 150),
  );
  signal.throwIfAborted();
  const body = input as Editor & {
    filters: Filters;
    result_ref: string;
    point_ref?: string;
    key: string;
    handoff_ref: string;
    dataset_ids: string[];
    result_refs: string[];
  };
  if (path.startsWith("/semantic")) return domains;
  if (path === "/chat/sessions") {
    const x = transfers.get(body.handoff_ref);
    transfers.delete(body.handoff_ref);
    if (!x || x.expires < Date.now()) throw new ApiError(409, "过期");
    return x.data;
  }
  const [, , id, action, key, op] = path.split("/");
  let e = editor(id);
  if (action === "editor") return e;
  if (action === "reset" || (!action && body)) {
    if (body.revision !== e.revision) throw new ApiError(409, "布局版本冲突");
    const revision = e.revision + 1;
    if (action === "reset") {
      saved.delete(id);
      e = editor(id);
    } else
      e = {
        ...e,
        mode: "custom",
        tier: "custom",
        cards: body.cards,
        range: body.range,
      };
    saved.set(id, { ...e, revision });
    e = editor(id);
  }
  const b = project(e);
  if (!action || action === "reset") return b;
  if (action === "filter-options")
    return {
      items: (body.key === "region" ? regions : channels).map((label) => ({
        label,
        ref: label,
      })),
    };
  if (action === "metrics")
    return {
      name: e.datasets.flatMap((x) => x.metrics).find((m) => m.id === key)
        ?.name,
      definition: "汇总授权范围内符合默认业务规则的记录。",
      version: "v1.2",
      dimensions: ["辖区", "业务日期"],
    };
  if (action === "insights")
    return {
      text:
        "K1 本期为 " +
        snapshots.get(body.result_refs[0])?.rows[0]?.[0] +
        "，建议按辖区拆解并核对同期变化。",
      source_keys: [
        b.cards.find(
          (c) => c.card_key === snapshots.get(body.result_refs[0])?.card_key,
        )?.card_key,
      ],
    };
  const f = body.filters;
  if (action === "profile") {
    const sets = b.datasets.filter(
        (x) => !f.dataset_ids.length || f.dataset_ids.includes(x.id),
      ),
      metrics = sets.flatMap((x) => x.metrics),
      eligible = sets.filter((x) => x.timed).length;
    return {
      dataset_count: sets.length,
      table_count: sets.length,
      eligible,
      covered: eligible,
      earliest: eligible ? "2024-01-01" : null,
      latest: eligible ? "2026-11-30" : null,
      certified: metrics.filter((m) => m.status === "certified").length,
      draft: metrics.filter((m) => m.status === "draft").length,
      scope_label: "仅限授权辖区",
      rls: true,
      warnings: [],
    };
  }
  const c = b.cards.find((c) => c.card_key === key)!;
  if (op === "query") {
    const data = calculate(c, e, f);
    snapshots.set(data.result_ref, data);
    if (snapshots.size > 128) snapshots.delete([...snapshots.keys()][0]);
    return data;
  }
  const data = snapshots.get(body.result_ref);
  if (!data) throw new ApiError(409, "结果已过期");
  if (op === "export")
    return new Blob([
      "\ufeff" +
        [data.columns, ...data.rows]
          .map((row) =>
            row
              .map(
                (v) =>
                  '"' +
                  String(v)
                    .replace(/^(\s*[=+@\-\t\r])/, "'$1")
                    .replaceAll('"', '""') +
                  '"',
              )
              .join(","),
          )
          .join("\r\n"),
    ]);
  const ref = uid(),
    idx = data.point_refs?.indexOf(body.point_ref ?? "") ?? -1;
  const point = idx >= 0 ? data.rows[idx][0] : "";
  let context = data.conditions;
  if (point && c.chart_type === "line") {
    const start = String(point);
    const end =
      f.grain === "week"
        ? day(Date.parse(start) + 6 * 86400000)
        : f.grain === "month"
          ? day(Date.UTC(+start.slice(0, 4), +start.slice(5, 7), 0))
          : start;
    context = [
      (start < f.start ? f.start : start) +
        " 至 " +
        (end > f.end ? f.end : end),
      ...context.slice(1),
    ];
  } else if (point) {
    const values =
      e.cards[c.position].options.dimension_ids[0] === "region"
        ? regions
        : channels;
    context = [...context.filter((x) => !values.includes(x)), String(point)];
  }
  transfers.set(ref, {
    expires: Date.now() + 120000,
    data: {
      id: uid(),
      domain_code: e.domain.code,
      domain_name: e.domain.name,
      dataset_name: e.datasets.find((x) => x.id === c.dataset_id)!.name,
      prefill:
        "请分析" +
        context.filter(Boolean).join(" · ") +
        "的" +
        c.metric_name +
        "变化，按辖区拆解主要来源。",
      block_reason: b.ai.reason,
    },
  });
  return { handoff_ref: ref };
}
