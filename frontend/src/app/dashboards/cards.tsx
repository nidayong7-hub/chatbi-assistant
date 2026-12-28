"use client";
import { useState, useEffect, useRef, type ReactNode } from "react";
import { useRouter } from "next/navigation";
import {
  ChartNoAxesColumn,
  Table2,
  Maximize2,
  Download,
  RefreshCw,
  ShieldCheck,
  X,
} from "lucide-react";
import { useApp } from "@/components/providers/app-provider";
import {
  ChartRenderer,
  display,
  delta,
} from "@/components/shared/chart-renderer";
import {
  request,
  storageKey,
  type Board,
  type Filters,
  type Profile,
  type Card,
  type Result,
} from "./model";
import { ApiError, USE_MOCK } from "@/lib/api";

export const clock = (v: string) =>
  new Date(v).toLocaleString("zh-CN", {
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  });
export const badge = (s: string) =>
  s === "invalid"
    ? "引用失效"
    : s === "inventory"
      ? "未建模"
      : s === "draft"
        ? "草稿口径"
        : "已认证";
export type Run = { layout_token: string; filters: Filters };
export type State = Record<string, Result | string | undefined>;
export function Base({
  p,
  retry,
}: {
  p: Profile | string | undefined;
  retry: () => void;
}) {
  if (!p) return <div className="skeleton my-3" />;
  if (typeof p === "string")
    return (
      <p className="warn">
        {p}
        <button onClick={retry}>重试</button>
      </p>
    );
  const n = p.certified + p.draft,
    pct = (x: number) => +((100 * x) / n).toFixed(1) + "%";
  return (
    <>
      <section className="base">
        <div>
          <small>可见数据集 / 表或视图</small>
          <b>
            {p.dataset_count} 集　{p.table_count} 张
          </b>
        </div>
        <div>
          <small>
            全部可见历史 · {p.covered}/{p.eligible} 集有日期
          </small>
          <b>
            {p.earliest
              ? p.earliest + " → " + p.latest
              : p.eligible
                ? "暂无数据"
                : "无时间列"}
          </b>
        </div>
        <div>
          <small>最新数据日</small>
          <b>{p.latest ?? "—"}</b>
        </div>
        <div>
          <small>指标口径</small>
          <b>
            {n ? (
              <>
                <span className="text-emerald-700">
                  认证 {p.certified} · {pct(p.certified)}
                </span>
                　
                <span className="text-amber-700">
                  草稿 {p.draft} · {pct(p.draft)}
                </span>
              </>
            ) : (
              "未建模"
            )}
          </b>
        </div>
        <div>
          <small>数据范围 · {p.rls ? "RLS 生效" : "当前权限"}</small>
          <b
            className="text-emerald-700"
            title="仅统计你有权查看的数据"
            tabIndex={0}
          >
            <ShieldCheck size={16} className="inline" /> {p.scope_label}
          </b>
        </div>
      </section>
      {!!p.warnings.length && (
        <p className="warn">
          {p.warnings[0]} <button onClick={retry}>重试</button>
        </p>
      )}
    </>
  );
}

function Modal({
  title,
  wide,
  close,
  children,
}: {
  title: string;
  wide?: boolean;
  close: () => void;
  children: ReactNode;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const el = ref.current!;
    el.showModal();
    return () => el.close();
  }, []);
  return (
    <dialog
      ref={ref}
      className={wide ? "" : "side"}
      onCancel={close}
      aria-label={title}
    >
      <div className="between mb-5">
        <h2>{title}</h2>
        <button className="icon" onClick={close} aria-label="关闭">
          <X size={17} />
        </button>
      </div>
      {children}
    </dialog>
  );
}
type Detail = {
  definition?: string;
  version?: string;
  dimensions: string[];
  expression_sql?: string;
  compute_mode?: string;
};
export function Tile({
  board,
  c,
  state,
  run,
  refresh,
  fail,
  signal,
  drillLock,
}: {
  board: Board;
  c: Card;
  state: State[string];
  run: Run;
  refresh: () => void;
  fail: (e: unknown) => void;
  signal: AbortSignal;
  drillLock: { current: boolean };
}) {
  const { canViewDevTrace,user } = useApp(),
    router = useRouter();
  const [table, setTable] = useState(false),
    [big, setBig] = useState(false),
    [details, setDetails] = useState<Detail>(),
    [trace, setTrace] = useState(false);
  const data = typeof state === "object" ? state : null;
  const ds = board.datasets.find((x) => x.id === c.dataset_id)!;
  const path = "/dashboards/" + board.domain.id;
  const endpoint = path + "/cards/" + c.card_key;
  async function act(op: "export" | "drill", point_ref?: string) {
    if (!data || drillLock.current) return;
    if (op === "export" && !confirm("仅导出当前聚合结果，继续下载 CSV？"))
      return;
    const body = { ...run, result_ref: data.result_ref, point_ref };
    try {
      if (op === "drill") {
        drillLock.current = true;
        const item = await request<{ handoff_ref: string }>(
          endpoint + "/drill",
          body,
          signal,
        );
        sessionStorage.setItem(storageKey, item.handoff_ref);
        router.push("/");
      } else {
        const blob = await request<Blob>(endpoint + "/export", body, signal);
        const a = document.createElement("a");
        a.href = URL.createObjectURL(blob);
        a.download = "看板聚合.csv";
        a.click();
        setTimeout(() => URL.revokeObjectURL(a.href), 1000);
      }
    } catch (e) {
      if (signal.aborted) return;
      drillLock.current = false;
      fail(e);
    }
  }
  async function detail() {
    if (!c.metric_id) {
      setDetails({
        definition: "统计授权范围内的记录行数，不去重。",
        dimensions: [],
      });
      return;
    }
    try {
      setDetails(
        await request<Detail>(
          path + "/metrics/" + c.metric_id,
          undefined,
          signal,
        ),
      );
    } catch (e) {
      if (!signal.aborted) fail(e);
    }
  }
  const compact = board.mode === "auto" && c.chart_type === "kpi" && !big;
  function icon(label: string, child: ReactNode, action: () => void) {
    return (
      <button
        title={label}
        aria-label={label}
        className="icon"
        onClick={action}
      >
        {child}
      </button>
    );
  }
  const tools = (
    <div className="tools">
      {data &&
        c.chart_type !== "table" &&
        icon(
          table ? "切换图形" : "切换表格",
          table ? <ChartNoAxesColumn size={15} /> : <Table2 size={15} />,
          () => setTable(!table),
        )}
      {!big && icon("全屏", <Maximize2 size={15} />, () => setBig(true))}
      {state &&
        !c.pending &&
        icon("单卡刷新", <RefreshCw size={15} />, refresh)}
      {data && user?.capabilities?.includes("results:export") && icon("导出 CSV", <Download size={15} />, () => act("export"))}
      {data && canViewDevTrace && c.actions.includes("trace") && (
        <button className="flat" onClick={() => setTrace(true)}>
          SQL / Trace
        </button>
      )}
    </div>
  );
  const content = (
    <>
      <div className="between">
        <div className="row">
          <button className="title" onClick={detail}>
            {c.title}
          </button>
          <span className={c.status === "certified" ? "ok" : "warn"}>
            {badge(c.status)}
          </span>
          {data?.skipped.map((x) => (
            <span key={x.reason} className="warn">
              {x.reason}
            </span>
          ))}
        </div>
        {!compact && tools}
      </div>
      <small>
        {ds.name} · {c.title !== c.metric_name ? c.metric_name + " · " : ""}
        {c.metric_id ? c.unit : "行数，未去重"}　{data?.conditions.join(" · ")}
      </small>
      {c.pending ? (
        <p className="warn">Python 草稿口径 · 认证后可计算</p>
      ) : !state ? (
        <div className="skeleton" />
      ) : typeof state === "string" ? (
        <div className="py-7 text-center">
          {state} <button onClick={refresh}>重试</button>
        </div>
      ) : (
        <>
          {state.warnings.map((x) => (
            <span key={x} className="warn">
              {x}
            </span>
          ))}
          <ChartRenderer
            data={state}
            table={table}
            onToggle={() => setTable(!table)}
            onPoint={(ref) => act("drill", ref)}
            unit={c.unit}
            height={big ? 450 : 224}
          />
        </>
      )}
      <footer className="between">
        <small title="查询更新时间">
          {data ? clock(data.computed_at).slice(-8) : "—"}
        </small>
        {compact && tools}
        {data && (
          <button className="flat" onClick={() => act("drill")}>
            去问数深挖 ↗
          </button>
        )}
      </footer>
    </>
  );
  return (
    <article className={compact ? "" : c.width}>
      {big ? (
        <Modal title="全屏查看　·　Esc 返回" wide close={() => setBig(false)}>
          <article>{content}</article>
        </Modal>
      ) : (
        content
      )}
      {details && (
        <Modal title="指标口径 · 只读" close={() => setDetails(undefined)}>
          <h2>{c.metric_name}</h2>
          {[
            ["业务定义", details.definition || "暂无公开说明"],
            ["来源", ds.name],
            ["状态与版本", badge(c.status) + " " + (details.version ?? "")],
            ["单位", c.unit],
            ["适用维度", details.dimensions.join("、")],
            ["本卡有效条件", data?.conditions.join(" · ")],
          ].map(([label, v]) => (
            <div className="my-5" key={label}>
              <small>{label}</small>
              <p>{v || "—"}</p>
            </div>
          ))}
          {canViewDevTrace && details.compute_mode && (
            <pre>
              {details.compute_mode}　{details.expression_sql}
            </pre>
          )}
        </Modal>
      )}
      {trace && data && canViewDevTrace && (
        <Modal title="SQL / Trace" close={() => setTrace(false)}>
          <pre>
            {data.trace_id} · LLM 0{"\n"}
            {data.cache_hit
              ? "缓存命中，本次未执行 SQL"
              : (data.sql?.join("\n") ?? "模拟聚合")}
          </pre>
        </Modal>
      )}
    </article>
  );
}

export function Summary({
  cards,
  board,
  run,
  states,
  fail,
}: {
  cards: Card[];
  board: Board;
  run: Run;
  states: State;
  fail: (e: unknown) => void;
}) {
  const [ai, setAI] = useState<{ text: string; source_keys: string[] }>(),
    [phase, setPhase] = useState(""),
    controller = useRef<AbortController | null>(null);
  useEffect(() => () => controller.current?.abort(), []);
  const ok = cards.flatMap((c) => {
    const r = states[c.card_key];
    return typeof r === "object" && r.rows.length ? [{ c, r }] : [];
  });
  const first = ok.find(
    (x) => x.c.chart_type === "kpi" && x.r.rows[0][0] != null,
  );
  const group = [...ok]
    .sort(
      (a, b) =>
        Number(a.c.chart_type === "line") - Number(b.c.chart_type === "line"),
    )
    .find(
      (x) =>
        x.c.metric_id === first?.c.metric_id &&
        x.c.dataset_id === first?.c.dataset_id &&
        ["bar", "line"].includes(x.c.chart_type),
    );
  const top = group?.r.rows
    .filter((r) => r[1] != null)
    .sort((a, b) => Number(b[1]) - Number(a[1]))[0];
  const change = first?.r.comparisons?.find((x) => x.change != null);
  const reason =
    board.ai.reason ||
    (!board.ai.enabled ? "当前不可外发" : "") ||
    (!first || ok.length !== cards.length ? "尚缺可用结果" : "");
  async function interpret() {
    const abort = new AbortController();
    controller.current = abort;
    setPhase("loading");
    setAI(undefined);
    try {
      const result = await request<{ text: string; source_keys: string[] }>(
        "/dashboards/" + board.domain.id + "/insights",
        { ...run, result_refs: ok.map((x) => x.r.result_ref) },
        abort.signal,
      );
      setAI(result);
      setPhase("");
    } catch (e) {
      if (!abort.signal.aborted) {
        setPhase("error");
        if (e instanceof ApiError && [401, 403, 409].includes(e.status))
          fail(e);
      }
    }
  }
  return (
    <section className="note full">
      <div className="between">
        <div>
          <b className="text-blue-800">✧　规则摘要</b>　
          {first ? (
            <>
              {first.r.conditions.join(" · ")} {first.c.metric_name}{" "}
              <b>{display(first.r.rows[0][0])}</b> {first.c.unit}
              {change &&
                " ，" +
                  (change.kind === "yoy" ? "同比" : "环比") +
                  delta(change)}
              {top &&
                " ，" +
                  (group?.c.chart_type === "line" ? "峰值" : "最高分组") +
                  " " +
                  display(top[0]) +
                  " · " +
                  display(top[1]) +
                  (first.c.unit ?? "")}
              。
            </>
          ) : (
            "当前暂无完整指标结果"
          )}
          <br />
          <small>
            本地计算 · 0 LLM　覆盖 {ok.length}/{cards.length} 张卡片　
            {ok.filter((x) => x.r.skipped.length).length} 张有未应用条件　
            {cards.filter((c) => c.status === "draft").length} 张草稿
          </small>
        </div>
        {phase === "loading" ? (
          <span>
            正在解读…{" "}
            <button
              onClick={() => {
                controller.current?.abort();
                setPhase("");
              }}
            >
              取消
            </button>
          </span>
        ) : (
          <span tabIndex={0} title={reason}>
            <button
              disabled={!!reason}
              className="text-violet-800"
              onClick={interpret}
            >
              {phase === "error" ? "重新解读" : "✦ AI 深度解读"}
            </button>
            　{reason}
          </span>
        )}
      </div>
      {phase === "error" && <p>解读服务暂不可用，请重试。</p>}
      {ai && (
        <div className="mt-2 border-t border-blue-200 pt-2">
          {ai.text}
          <br />
          <small>
            来源 ·{" "}
            {ai.source_keys
              .map(
                (k, i) =>
                  "K" +
                  (i + 1) +
                  " " +
                  cards.find((c) => c.card_key === k)?.title,
              )
              .join("、")}
            　AI 生成，请核对口径{USE_MOCK ? " · 模拟" : ""}
          </small>
        </div>
      )}
    </section>
  );
}
