"use client";
import { useState, useEffect, useRef, useCallback, useMemo } from "react";
import Link from "next/link";
import { RefreshCw } from "lucide-react";
import { useApp } from "@/components/providers/app-provider";
import { ApiError, getSessionEpoch, USE_MOCK } from "@/lib/api";
import {
  request,
  defaults,
  type Domain,
  type Filters,
  type Board,
  type Editor,
  type Profile,
  type Result,
  type Card,
} from "./model";
import { Base, Tile, Summary, clock, type State } from "./cards";
import { LayoutEditor } from "./editor";
import "./dashboard.css";

type Choice = { label: string; ref: string };
function Multi({
  label,
  items,
  values,
  apply,
}: {
  label: string;
  items: Choice[];
  values: string[];
  apply: (values: string[]) => void;
}) {
  const ref = useRef<HTMLDetailsElement>(null);
  const [next, setNext] = useState(values);
  useEffect(() => {
    const close = (e: PointerEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node))
        ref.current.open = false;
    };
    document.addEventListener("pointerdown", close);
    return () => document.removeEventListener("pointerdown", close);
  }, []);
  return (
    <details
      ref={ref}
      onToggle={(e) => {
        if (e.currentTarget.open) setNext(values);
      }}
      onBlur={(e) => {
        if (e.relatedTarget && !e.currentTarget.contains(e.relatedTarget))
          e.currentTarget.open = false;
      }}
    >
      <summary>
        {values.length
          ? items
              .filter((x) => values.includes(x.ref))
              .map((x) => x.label)
              .join("、")
          : "全部" + label}
      </summary>
      <div className="pop">
        {items.map((x) => (
          <label key={x.ref}>
            <input
              type="checkbox"
              checked={next.includes(x.ref)}
              onChange={(e) =>
                setNext(
                  e.target.checked
                    ? [...next, x.ref]
                    : next.filter((y) => y !== x.ref),
                )
              }
            />
            {x.label}
          </label>
        ))}
        <button className="flat" onClick={() => setNext([])}>
          清空
        </button>
        <button
          className="flat"
          disabled={next.length > 20}
          onClick={() => {
            apply(next);
            ref.current!.open = false;
          }}
        >
          应用
        </button>
      </div>
    </details>
  );
}

function Controls({
  board,
  f,
  change,
  fail,
}: {
  board: Board;
  f: Filters;
  change: (x: Filters) => void;
  fail: (e: unknown) => void;
}) {
  const [opts, setOpts] = useState<Record<string, Choice[]>>({});
  useEffect(() => {
    const ac = new AbortController();
    for (const dim of board.filters) {
      async function load() {
        const items: Choice[] = [];
        let cursor: number | null = 0;
        do {
          const page: { items: Choice[]; next_cursor: number | null } =
            await request(
              "/dashboards/" + board.domain.id + "/filter-options",
              {
                layout_token: board.layout_token,
                key: dim.key,
                dataset_ids: [],
                cursor,
              },
              ac.signal,
            );
          items.push(...page.items);
          cursor = page.next_cursor;
        } while (cursor);
        setOpts((o) => ({ ...o, [dim.key]: items }));
      }
      load().catch((e) => {
        if (!ac.signal.aborted) fail(e);
      });
    }
    return () => ac.abort();
  }, [board, fail]);
  const cards = board.cards.filter(
    (c) => !f.dataset_ids.length || f.dataset_ids.includes(c.dataset_id),
  );
  return (
    <div className="filters">
      <Multi
        label="数据集"
        values={f.dataset_ids}
        items={board.datasets.map((x) => ({ ref: x.id, label: x.name }))}
        apply={(ids) =>
          change({
            ...f,
            dataset_ids: ids,
            enums: f.enums.filter((x) => {
              const id = board.filters.find((d) => d.key === x.key)?.dataset_id;
              return !ids.length || !id || ids.includes(id);
            }),
          })
        }
      />
      <input
        aria-label="开始日期"
        type="date"
        value={f.start}
        onChange={(e) => change({ ...f, start: e.target.value })}
      />{" "}
      —{" "}
      <input
        aria-label="结束日期"
        type="date"
        value={f.end}
        onChange={(e) => change({ ...f, end: e.target.value })}
      />
      <div className="seg">
        {board.grains.map((g) => (
          <button
            key={g}
            className={g === f.grain ? "on" : ""}
            onClick={() => change({ ...f, grain: g })}
          >
            {g === "day" ? "日" : g === "week" ? "周" : "月"}
          </button>
        ))}
      </div>
      {board.filters.map((d) => {
        const current = f.enums.find((x) => x.key === d.key),
          n = cards.filter((c) =>
            d.applicable_keys.includes(c.card_key),
          ).length;
        return n > 0 && opts[d.key]?.length > 0 ? (
          <div className="row" key={d.key}>
            <Multi
              label={d.label}
              values={current?.refs ?? []}
              items={opts[d.key]}
              apply={(refs) =>
                change({
                  ...f,
                  enums: [
                    ...f.enums.filter((x) => x.key !== d.key),
                    ...(refs.length ? [{ key: d.key, refs }] : []),
                  ],
                })
              }
            />
            {current && (
              <span className="warn">
                {d.label}适用 {n}/{cards.length} 张
              </span>
            )}
          </div>
        ) : null;
      })}
      <button className="flat" onClick={() => change(defaults(board))}>
        重置筛选
      </button>
    </div>
  );
}

function Results({
  board,
  filters,
  fail,
  force,
  onStats,
}: {
  board: Board;
  filters: Filters;
  fail: (e: unknown) => void;
  force: boolean;
  onStats: (s: string) => void;
}) {
  const [states, setStates] = useState<State>({}),
    [p, setProfile] = useState<Profile | string>();
  const [controller, setController] = useState(() => new AbortController()),
    drillLock = useRef(false);
  const cards = useMemo(
    () =>
      board.cards.filter(
        (c) =>
          !filters.dataset_ids.length ||
          filters.dataset_ids.includes(c.dataset_id),
      ),
    [filters, board],
  );
  const path = "/dashboards/" + board.domain.id;
  const run = useMemo(
    () => ({ layout_token: board.layout_token, filters }),
    [board, filters],
  );
  const fetchOne = useCallback(
    async (c: Card, signal: AbortSignal, refresh: boolean) => {
      if (c.pending) return;
      const key = c.card_key;
      setStates((s) => ({ ...s, [key]: undefined }));
      try {
        const data = await request<Result>(
          path + "/cards/" + key + "/query",
          { ...run, force_refresh: refresh },
          signal,
        );
        setStates((s) => ({ ...s, [key]: data }));
      } catch (e) {
        if (signal.aborted) return;
        if (
          e instanceof ApiError &&
          ([401, 409].includes(e.status) ||
            (e.status === 403 && e.code !== "SQL_GUARD_BLOCKED"))
        )
          fail(e);
        const text =
          e instanceof ApiError
            ? (e.code === "SQL_GUARD_BLOCKED"
                ? "当前策略不允许查询"
                : e.status === 422
                  ? "引用失效或口径暂不可用"
                  : e.message) + (e.requestId ? " · 请求号 " + e.requestId : "")
            : "查询失败";
        setStates((s) => ({ ...s, [key]: text }));
      }
    },
    [path, run, fail],
  );
  const profile = useCallback(
    async (signal: AbortSignal) => {
      try {
        setProfile(await request<Profile>(path + "/profile", run, signal));
      } catch (e) {
        if (!signal.aborted) {
          setProfile("底数暂不可用");
          fail(e);
        }
      }
    },
    [run, path, fail],
  );
  useEffect(() => {
    const ac = new AbortController();
    setController(ac);
    void profile(ac.signal);
    const work = [...cards];
    async function next() {
      while (!ac.signal.aborted && work.length)
        await fetchOne(work.shift()!, ac.signal, force);
    }
    for (let i = 0; i < 4; i++) void next();
    return () => ac.abort();
  }, [cards, profile, fetchOne, force]);
  useEffect(() => {
    const ready = Object.values(states)
      .flatMap((v) => (v && typeof v === "object" ? [v.computed_at] : []))
      .sort();
    onStats(
      ready.length +
        "/" +
        cards.length +
        " 张成功　最后更新 " +
        (ready.length ? clock(ready[0]) : "—") +
        (cards.some((c) => !c.pending && !states[c.card_key])
          ? "　刷新中"
          : ""),
    );
  }, [states, cards, onStats]);
  const signature = cards
    .map((c) => {
      const x = states[c.card_key];
      return typeof x === "object" ? x.result_ref : x;
    })
    .join("|");
  const tiles = cards.map((c) => (
    <Tile
      key={c.card_key}
      board={board}
      state={states[c.card_key]}
      c={c}
      run={run}
      signal={controller.signal}
      refresh={() => fetchOne(c, controller.signal, true)}
      fail={fail}
      drillLock={drillLock}
    />
  ));
  const at = cards.findIndex((c) => c.chart_type !== "kpi");
  tiles.splice(
    at < 0 ? cards.length : at,
    0,
    <Summary
      key={signature}
      cards={cards}
      run={run}
      board={board}
      states={states}
      fail={fail}
    />,
  );
  return (
    <>
      <Base p={p} retry={() => profile(controller.signal)} />
      {cards.length ? (
        <div className="db-grid">{tiles}</div>
      ) : (
        <div className="py-12 text-center">
          当前没有可用卡片，请清空快筛或检查数据集权限。
        </div>
      )}
    </>
  );
}

function DomainView({
  id,
  domains,
  switchTo,
}: {
  id: string;
  domains: Domain[];
  switchTo: (id: string) => void;
}) {
  const { user, toast } = useApp();
  const [board, setBoard] = useState<Board>(),
    [editor, setEditor] = useState<Editor>(),
    [filters, setFilters] = useState<Filters>(),
    [batch, setBatch] = useState(0),
    [force, setForce] = useState(false),
    [stats, setStats] = useState(""),
    [error, setError] = useState("");
  const [reload, setReload] = useState(0);
  const path = "/dashboards/" + id;
  const fail = useCallback(
    (e: unknown) => {
      if (
        e instanceof ApiError &&
        (([401, 403, 404].includes(e.status) &&
          !["SQL_GUARD_BLOCKED", "EGRESS_BLOCKED"].includes(e.code ?? "")) ||
          e.code === "LAYOUT_STALE")
      ) {
        setBoard(undefined);
        setEditor(undefined);
        setError("权限或布局已变化，请重新加载。");
        return;
      }
      toast(
        e instanceof ApiError && e.status === 409
          ? "结果或筛选已过期，请刷新或重置筛选。"
          : "操作失败，请重试。",
      );
    },
    [toast],
  );
  function apply(b: Board) {
    setBoard(b);
    setFilters(defaults(b));
    setForce(false);
    setEditor(undefined);
    setStats("");
    setBatch((n) => n + 1);
  }
  useEffect(() => {
    const ac = new AbortController();
    request<Board>(path, undefined, ac.signal)
      .then(apply)
      .catch(() => {
        if (!ac.signal.aborted) setError("看板暂不可用，请检查访问权限。");
      });
    return () => ac.abort();
  }, [path, reload]);
  function reset() {
    setEditor(undefined);
    setBoard(undefined);
    setError("");
    setReload((x) => x + 1);
  }
  function leave() {
    return !editor || confirm("离开将丢弃未保存的布局，继续吗？");
  }
  const loading = stats.endsWith("刷新中");
  const allowed = board?.can_edit && user?.roles.some((r) => r !== "viewer");
  return (
    <>
      <div className="between">
        <div className="row">
          <h1>数据看板</h1>
          <select
            aria-label="业务域"
            value={id}
            onChange={(e) => {
              if (leave()) switchTo(e.target.value);
            }}
          >
            {domains.map((d) => (
              <option value={d.id} key={d.id}>
                {d.name}
              </option>
            ))}
          </select>
          {board && (
            <span className="pill">
              {editor
                ? "编辑共享布局"
                : board.mode === "auto"
                  ? "自动布局"
                  : "已固化"}
            </span>
          )}
          {USE_MOCK && <span className="warn">模拟数据</span>}
        </div>
        {board && !editor && (
          <div className="row">
            <small>{stats}</small>
            <button
              disabled={loading}
              onClick={() => {
                setForce(true);
                setBatch((x) => x + 1);
              }}
            >
              <RefreshCw
                size={14}
                className={"inline mr-2 " + (loading ? "animate-spin" : "")}
              />
              刷新
            </button>
            {allowed && (
              <button
                className="primary"
                onClick={() =>
                  request<Editor>(path + "/editor")
                    .then(setEditor)
                    .catch(fail)
                }
              >
                编辑看板
              </button>
            )}
          </div>
        )}
      </div>
      {error ? (
        <p className="my-6">
          {error}
          <button onClick={reset}>重载</button>
        </p>
      ) : editor ? (
        <LayoutEditor
          initial={editor}
          onClose={() => {
            if (leave()) setEditor(undefined);
          }}
          onSaved={apply}
          reload={reset}
        />
      ) : board && filters ? (
        <>
          <Controls
            board={board}
            f={filters}
            change={(f) => {
              setFilters(f);
              setForce(false);
              setBatch((x) => x + 1);
            }}
            fail={fail}
          />
          {board.tier === "draft" && (
            <p className="warn">暂无认证指标，以下为草稿口径</p>
          )}
          {board.tier === "inventory" && (
            <p className="warn">
              尚未建模，仅统计记录行数。{!allowed && "请联系管理员。"}{" "}
              <Link className="text-blue-700" href="/semantic">
                {allowed ? "前往语义层建模" : "查看语义层 · 只读"}
              </Link>
            </p>
          )}
          {!filters.start ||
          !filters.end ||
          filters.start > filters.end ||
          Date.parse(filters.end) - Date.parse(filters.start) >=
            366 * 86400000 ? (
            <p className="warn">请选择 1 至 366 天的有效区间</p>
          ) : (
            <Results
              key={batch}
              board={board}
              filters={filters}
              force={force}
              fail={fail}
              onStats={setStats}
            />
          )}
        </>
      ) : (
        <div className="skeleton my-4" />
      )}
    </>
  );
}
function Dashboard() {
  const [domains, setDomains] = useState<Domain[]>(),
    [id, setId] = useState(""),
    [error, setError] = useState(false);
  useEffect(() => {
    const ac = new AbortController();
    request<Domain[]>(
      "/semantic/domains?active_only=true",
      undefined,
      ac.signal,
    )
      .then((x) => {
        setDomains(x);
        setId(x[0]?.id ?? "");
      })
      .catch(() => {
        if (!ac.signal.aborted) setError(true);
      });
    return () => ac.abort();
  }, []);
  return (
    <div className="dashboard">
      {error ? (
        <button onClick={() => location.reload()}>
          业务域加载失败，点击重试
        </button>
      ) : !domains ? (
        <div className="skeleton" />
      ) : !id ? (
        "暂无业务域权限，请联系管理员申请访问"
      ) : (
        <DomainView key={id} id={id} domains={domains} switchTo={setId} />
      )}
    </div>
  );
}
export default function Page() {
  const { user } = useApp();
  return <Dashboard key={user?.id + "-" + getSessionEpoch()} />;
}
