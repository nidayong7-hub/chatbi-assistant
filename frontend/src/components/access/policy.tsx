import { useState } from "react";
import {
  type Groups,
  type Policy,
  type State,
  type Draft,
  type Condition,
  levels,
  sources,
  roleName,
} from "./model";

function Conditions({
  state,
  groups,
  columns,
  onChange,
}: {
  state: State;
  groups: Groups;
  columns: string[];
  onChange: (v: Groups) => void;
}) {
  const empty: Condition = { source: "org", column: "" };
  return (
    <>
      {groups.map((group, i) => (
        <div key={i} className="box">
          <h3>
            {i ? "或 · " : ""}条件组 {i + 1}
          </h3>
          {group.map((c, j) => {
            function set(next: Condition) {
              onChange(
                groups.map((g, k) =>
                  i === k ? g.map((x, l) => (j === l ? next : x)) : g,
                ),
              );
            }
            return (
              <div className="row" key={j}>
                {j > 0 && <b>且</b>}
                <select
                  aria-label="条件来源"
                  value={c.source}
                  onChange={(e) =>
                    set({
                      column: c.column,
                      source: e.target.value as Condition["source"],
                    })
                  }
                >
                  {Object.entries(sources).map(([k, v]) => (
                    <option key={k} value={k}>
                      {v}
                    </option>
                  ))}
                </select>
                {c.source === "attribute" && (
                  <select
                    aria-label="匹配属性"
                    value={c.key ?? ""}
                    onChange={(e) => set({ ...c, key: e.target.value })}
                  >
                    <option value="">选择属性</option>
                    {state.attributes.map((a) => (
                      <option key={a.name}>{a.name}</option>
                    ))}
                  </select>
                )}
                {c.source === "constant" && (
                  <input
                    placeholder="填写匹配值"
                    value={c.key ?? ""}
                    onChange={(e) => set({ ...c, key: e.target.value })}
                  />
                )}
                <span>→</span>
                <select
                  aria-label="映射字段"
                  value={c.column}
                  onChange={(e) => set({ ...c, column: e.target.value })}
                >
                  <option value="">选择业务字段</option>
                  {columns.map((n) => (
                    <option key={n}>{n}</option>
                  ))}
                </select>
                <button
                  className="link"
                  onClick={() =>
                    onChange(
                      groups
                        .map((g, k) =>
                          k === i ? g.filter((_, l) => l !== j) : g,
                        )
                        .filter((g) => g.length),
                    )
                  }
                >
                  移除
                </button>
              </div>
            );
          })}
          <button
            className="link"
            onClick={() =>
              onChange(groups.map((g, k) => (k === i ? [...g, empty] : g)))
            }
          >
            ＋ 且
          </button>
        </div>
      ))}
      <button
        className="link space"
        onClick={() => onChange([...groups, [empty]])}
      >
        {groups.length ? "＋ 或 · 新增条件组" : "＋ 添加条件"}
      </button>
    </>
  );
}

export function Editor({
  state,
  role,
  dataset,
  save,
}: {
  state: State;
  role: string;
  dataset: string;
  save: (p: Policy, preview: boolean) => void;
}) {
  const resource = state.datasets.find((x) => x.id === dataset);
  const fields = resource?.fields ?? [];
  const found = state.policies.find(
    (p) => p.role === role && p.dataset === dataset,
  );
  const [policy, setPolicy] = useState<Policy>({
    role,
    dataset,
    all_rows: found?.all_rows ?? false,
    allow: found?.allow ?? [],
    deny: found?.deny ?? [],
    columns: Object.fromEntries(
      fields.map((n) => [n, found?.columns[n] ?? "deny"]),
    ),
  });
  const [draft, setDraft] = useState<Draft>();
  const [mapping, map] = useState<Record<string, string>>({});
  if (!resource || !fields.length)
    return (
      <div className="empty">
        请先在语义层登记数据集和业务字段。未映射的授权不会生效。
      </div>
    );
  if (role === "admin" || role === "super_admin")
    return (
      <div className="box">
        系统管理员仅有管理权限。需要业务数据时，请为成员另行分配业务角色。
      </div>
    );
  const drafts = state.drafts.filter((d) => d.role === role);
  function accept(d: Draft) {
    const convert = (g: Groups) =>
      g.map((group) =>
        group.map((c) => ({
          ...c,
          column: mapping[c.column],
          key: c.source === "constant" ? "" : c.key,
        })),
      );
    setPolicy({
      ...policy,
      all_rows: d.all_rows,
      allow: convert(d.allow),
      deny: convert(d.deny),
      columns: {
        ...Object.fromEntries(fields.map((n) => [n, "deny" as const])),
        ...Object.fromEntries(
          Object.entries(d.columns).map(([k, v]) => [mapping[k], v]),
        ),
      },
    });
    setDraft(undefined);
  }
  const mode = policy.all_rows
    ? "all"
    : policy.allow.length
      ? "filter"
      : "none";
  const valid = [...policy.allow, ...policy.deny]
    .flat()
    .every(
      (c) =>
        fields.includes(c.column) &&
        (!["attribute", "constant"].includes(c.source) || c.key?.trim()),
    );
  return (
    <>
      {drafts.length > 0 && (
        <div className="box">
          <div className="row">
            <b>模板草稿 · 未授权</b>
            {drafts.map((d, i) => (
              <button
                key={i}
                onClick={() => {
                  setDraft(d);
                  map({});
                }}
              >
                映射「{d.resource}」
              </button>
            ))}
          </div>
          {draft && (
            <>
              <p>模板字段逐一绑定后载入编辑器。请检查行列规则并保存。</p>
              {Object.keys(draft.columns).map((k) => (
                <div key={k} className="row">
                  <small>{k} →</small>
                  <select
                    value={mapping[k] ?? ""}
                    onChange={(e) => map({ ...mapping, [k]: e.target.value })}
                  >
                    <option value="">未映射</option>
                    {fields.map((f) => (
                      <option key={f}>{f}</option>
                    ))}
                  </select>
                </div>
              ))}
              <button className="link" onClick={() => setDraft(undefined)}>
                取消
              </button>
              <button
                disabled={
                  !Object.keys(draft.columns).every((k) => mapping[k]) ||
                  new Set(Object.values(mapping)).size !==
                    Object.keys(draft.columns).length
                }
                onClick={() => accept(draft)}
              >
                载入映射
              </button>
            </>
          )}
        </div>
      )}
      <hr />
      <h3>行级范围</h3>
      <div className="choices">
        {[
          ["org", "按所属组织"],
          ["attribute", "按用户属性"],
          ["both", "组织与属性同时满足"],
          ["all", "全部记录"],
          ["none", "不授权"],
        ].map(([k, label]) => (
          <button
            className={mode === k ? "active" : ""}
            key={k}
            onClick={() => {
              const a: Condition = { source: "attribute", column: "" },
                o: Condition = { source: "org", column: "" };
              setPolicy({
                ...policy,
                all_rows: k === "all",
                allow:
                  k === "both"
                    ? [[o, a]]
                    : k === "attribute"
                      ? [[a]]
                      : k === "org"
                        ? [[o]]
                        : [],
              });
            }}
          >
            {label}
          </button>
        ))}
      </div>
      {mode === "filter" && (
        <small>任一组满足即可允许，组内条件需同时满足。</small>
      )}
      {!policy.all_rows && (
        <Conditions
          state={state}
          groups={policy.allow}
          columns={fields}
          onChange={(allow) => setPolicy({ ...policy, allow })}
        />
      )}
      <hr />
      <h3>显式禁止</h3>
      <small>
        命中任意禁止组会覆盖所有角色的允许。缺少规则要求的组织或属性时，拒绝整个数据集。
      </small>
      <Conditions
        state={state}
        groups={policy.deny}
        columns={fields}
        onChange={(deny) => setPolicy({ ...policy, deny })}
      />
      <hr />
      <h3>列级保护</h3>
      <small>新字段默认隐藏。多条规则重叠时，按更严格的设置展示。</small>
      <div className="row space">
        {fields.map((f) => (
          <div className="field" key={f}>
            <small>{f}</small>
            <select
              aria-label={f}
              value={policy.columns[f]}
              onChange={(e) =>
                setPolicy({
                  ...policy,
                  columns: { ...policy.columns, [f]: e.target.value as keyof typeof levels },
                })
              }
            >
              {Object.entries(levels).map(([k, label]) => (
                <option key={k} value={k}>
                  {label}
                </option>
              ))}
            </select>
          </div>
        ))}
      </div>
      <hr />
      <div className="between">
        <small>
          {roleName(role)} ·{" "}
          {mode === "all"
            ? "全部记录"
            : mode === "none"
              ? "不授权"
              : policy.allow.length + " 个允许组"}{" "}
          · {policy.deny.length} 个禁止组
        </small>
        <div className="row">
          <button
            disabled={!valid || !!draft}
            onClick={() => save(policy, false)}
          >
            保存规则
          </button>
          <button
            disabled={!valid || !!draft}
            className="primary"
            onClick={() => save(policy, true)}
          >
            保存并预览
          </button>
        </div>
      </div>
    </>
  );
}
