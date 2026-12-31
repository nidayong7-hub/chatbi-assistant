import { useEffect, useMemo, useRef, useState } from "react";
import {
  type AbsentColumnPolicy,
  type DataGroupItem,
  type DataGroupPayload,
  type DatasetItem,
  type DatasetOverride,
  type Level,
  type OverrideRowMode,
  type State,
  LEVEL_LABELS,
  attrDisplayName,
  stripGroupMeta,
  toggleItem,
} from "./model";

const SENSITIVE_PRESET_PATTERNS = [
  "*mobile",
  "*phone",
  "phone",
  "*email",
  "address",
  "*_address",
  "*id_card*",
  "*bank*",
];

function slugifyId(name: string, existingIds: Set<string>): string {
  const ascii = name
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9_-]+/g, "_")
    .replace(/^_+|_+$/g, "");
  const base = ascii.length >= 2 ? ascii.slice(0, 44) : `grp_${Date.now().toString(36)}`;
  let id = base;
  let i = 2;
  while (existingIds.has(id.toLowerCase())) {
    id = `${base}_${i}`;
    i += 1;
  }
  return id;
}

function CreateGroupDialog({
  state,
  busy,
  onSave,
  onClose,
}: {
  state: State;
  busy: boolean;
  onSave: (body: object, selectId: string, onError: (msg: string) => void) => void;
  onClose: () => void;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [copyFrom, setCopyFrom] = useState("");
  const [canExport, setCanExport] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    el.showModal();
    return () => el.close();
  }, []);

  const existingIds = useMemo(
    () => new Set(state.data_groups.map((g) => g.id.toLowerCase())),
    [state.data_groups]
  );

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    const trimmed = name.trim();
    if (!trimmed) return;
    setError("");
    const newId = slugifyId(trimmed, existingIds);
    if (copyFrom) {
      onSave(
        { copy_group: { source_id: copyFrom, id: newId, name: trimmed } },
        newId,
        (msg) => setError(msg)
      );
      return;
    }
    const payload: DataGroupPayload = {
      id: newId,
      name: trimmed,
      description: description.trim(),
      can_export: canExport,
      domains: [],
      extra_datasets: [],
      row_rule: {
        mode: "all_rows",
        conditions: [],
        when_column_absent: "allow_all",
      },
      column_rule: {
        sensitive_action: "mask_partial",
        match_columns: ["*mobile", "*phone", "phone", "*email"],
      },
      overrides: {},
    };
    onSave({ group: payload }, newId, (msg) => setError(msg));
  };

  return (
    <dialog
      ref={ref}
      className="role-dialog"
      aria-modal="true"
      aria-labelledby="create-group-title"
      onCancel={(e) => {
        e.preventDefault();
        if (!busy) onClose();
      }}
      onClick={(e) => {
        if (!busy && e.target === e.currentTarget) onClose();
      }}
    >
      <form className="card space" onSubmit={handleSubmit}>
        <div className="between">
          <h2 id="create-group-title">新建数据权限组</h2>
          <button type="button" onClick={onClose} disabled={busy}>
            关闭
          </button>
        </div>
        {error && <div className="box error">{error}</div>}
        <div className="field">
          <small>权限组名称 *</small>
          <input
            value={name}
            disabled={busy}
            placeholder="如 市局本市研判组"
            onChange={(e) => setName(e.target.value)}
          />
        </div>
        {state.data_groups.length > 0 && (
          <div className="field">
            <small>从现有权限组复制（可选）</small>
            <select
              value={copyFrom}
              disabled={busy}
              onChange={(e) => setCopyFrom(e.target.value)}
            >
              <option value="">从空白开始配置</option>
              {state.data_groups.map((g) => (
                <option key={g.id} value={g.id}>
                  复制：{g.name}（{g.coverage.total_datasets} 张表）
                </option>
              ))}
            </select>
          </div>
        )}
        {!copyFrom && (
          <>
            <div className="field">
              <small>用途说明</small>
              <input
                value={description}
                disabled={busy}
                placeholder="简要说明适用对象、行范围与脱敏规则"
                onChange={(e) => setDescription(e.target.value)}
              />
            </div>
            <label className="inline-check">
              <input
                type="checkbox"
                checked={canExport}
                disabled={busy}
                onChange={(e) => setCanExport(e.target.checked)}
              />
              <span>允许该组成员导出查询结果</span>
            </label>
          </>
        )}
        <div className="between role-actions">
          <button type="button" onClick={onClose} disabled={busy}>
            取消
          </button>
          <button
            type="submit"
            className="primary"
            disabled={busy || !name.trim()}
          >
            {busy ? "创建中…" : "确认创建"}
          </button>
        </div>
      </form>
    </dialog>
  );
}

function GroupDetailEditor({
  group,
  state,
  busy,
  onSave,
  onDelete,
  onOpenPreview,
}: {
  group: DataGroupItem;
  state: State;
  busy: boolean;
  onSave: (payload: DataGroupPayload) => void;
  onDelete: (id: string) => void;
  onOpenPreview: () => void;
}) {
  const [draft, setDraft] = useState<DataGroupPayload>(() => stripGroupMeta(group));
  const [expandedDomains, setExpandedDomains] = useState<string[]>([]);
  const [overrideExpanded, setOverrideExpanded] = useState(false);
  const [overrideDatasetId, setOverrideDatasetId] = useState("");
  const [patternInput, setPatternInput] = useState(() =>
    group.column_rule.match_columns.join(", ")
  );
  const [condColsText, setCondColsText] = useState<Record<number, string>>(() =>
    Object.fromEntries(
      group.row_rule.conditions.map((c, idx) => [idx, c.match_columns.join(", ")])
    )
  );

  // Compute live coverage preview on client from draft
  const datasetsByDomain = useMemo(() => {
    const map = new Map<string, DatasetItem[]>();
    for (const d of state.datasets) {
      const list = map.get(d.domain_id) ?? [];
      list.push(d);
      map.set(d.domain_id, list);
    }
    return map;
  }, [state.datasets]);

  const coveredDatasets = useMemo(() => {
    const out: DatasetItem[] = [];
    const seen = new Set<string>();
    for (const ds of state.datasets) {
      let ok = draft.extra_datasets.includes(ds.id);
      if (!ok) {
        for (const dg of draft.domains) {
          if (dg.domain_id !== ds.domain_id) continue;
          if (dg.include_future) {
            if (!dg.exclude_datasets.includes(ds.id)) ok = true;
          } else if (
            dg.include_datasets.includes(ds.id) &&
            !dg.exclude_datasets.includes(ds.id)
          ) {
            ok = true;
          }
        }
      }
      if (ok && !seen.has(ds.id)) {
        seen.add(ds.id);
        out.push(ds);
      }
    }
    return out;
  }, [state.datasets, draft.domains, draft.extra_datasets]);

  const liveRowStats = useMemo(() => {
    if (draft.row_rule.mode === "all_rows") {
      return { matched: coveredDatasets.length, absentNames: [] as string[] };
    }
    let matched = 0;
    const absentNames: string[] = [];
    for (const ds of coveredDatasets) {
      const ov = draft.overrides[ds.id];
      if (ov && ov.row_mode !== "inherit") {
        matched += 1;
        continue;
      }
      const fieldSet = new Set(ds.fields.map((f) => f.toLowerCase()));
      let hasHit = false;
      let hasMiss = false;
      for (const cond of draft.row_rule.conditions) {
        const hit = cond.match_columns.some((mc) =>
          fieldSet.has(mc.trim().toLowerCase())
        );
        if (hit) hasHit = true;
        else hasMiss = true;
      }
      if (hasHit) matched += 1;
      if (hasMiss) absentNames.push(ds.name);
    }
    return { matched, absentNames };
  }, [coveredDatasets, draft.row_rule, draft.overrides]);

  const toggleDomain = (domainId: string) => {
    const exists = draft.domains.some((d) => d.domain_id === domainId);
    if (exists) {
      setDraft({
        ...draft,
        domains: draft.domains.filter((d) => d.domain_id !== domainId),
      });
    } else {
      setDraft({
        ...draft,
        domains: [
          ...draft.domains,
          {
            domain_id: domainId,
            include_future: true,
            include_datasets: [],
            exclude_datasets: [],
          },
        ],
      });
    }
  };

  const toggleExcludeDataset = (domainId: string, datasetId: string) => {
    setDraft({
      ...draft,
      domains: draft.domains.map((dg) => {
        if (dg.domain_id !== domainId) return dg;
        return {
          ...dg,
          exclude_datasets: toggleItem(dg.exclude_datasets, datasetId),
        };
      }),
    });
  };

  const addCondition = () => {
    const firstAttr = state.attributes[0]?.name ?? "";
    const nextIdx = draft.row_rule.conditions.length;
    setCondColsText({ ...condColsText, [nextIdx]: firstAttr });
    setDraft({
      ...draft,
      row_rule: {
        ...draft.row_rule,
        conditions: [
          ...draft.row_rule.conditions,
          { attribute: firstAttr, match_columns: firstAttr ? [firstAttr] : [] },
        ],
      },
    });
  };

  const updateCondition = (
    idx: number,
    patch: Partial<{ attribute: string; match_columns: string[] }>
  ) => {
    const nextConds = draft.row_rule.conditions.map((c, i) =>
      i === idx ? { ...c, ...patch } : c
    );
    setDraft({
      ...draft,
      row_rule: { ...draft.row_rule, conditions: nextConds },
    });
  };

  const removeCondition = (idx: number) => {
    const nextConds = draft.row_rule.conditions.filter((_, i) => i !== idx);
    const nextMap: Record<number, string> = {};
    nextConds.forEach((c, i) => {
      nextMap[i] = c.match_columns.join(", ");
    });
    setCondColsText(nextMap);
    setDraft({
      ...draft,
      row_rule: { ...draft.row_rule, conditions: nextConds },
    });
  };

  const updatePatterns = (raw: string) => {
    setPatternInput(raw);
    const items = Array.from(
      new Set(
        raw
          .split(/[,，\n\s]+/)
          .map((s) => s.trim())
          .filter(Boolean)
      )
    );
    setDraft({
      ...draft,
      column_rule: { ...draft.column_rule, match_columns: items },
    });
  };

  const activeOverrideDs = coveredDatasets.find(
    (d) => d.id === overrideDatasetId
  );
  const currentOverride: DatasetOverride = activeOverrideDs
    ? draft.overrides[activeOverrideDs.id] ?? {
        row_mode: "inherit",
        filters: [],
        columns: {},
      }
    : { row_mode: "inherit", filters: [], columns: {} };

  const setDatasetOverride = (dsId: string, nextOv: DatasetOverride | null) => {
    const nextOverrides = { ...draft.overrides };
    if (
      !nextOv ||
      (nextOv.row_mode === "inherit" &&
        nextOv.filters.length === 0 &&
        Object.keys(nextOv.columns).length === 0)
    ) {
      delete nextOverrides[dsId];
    } else {
      nextOverrides[dsId] = nextOv;
    }
    setDraft({ ...draft, overrides: nextOverrides });
  };

  const rowRuleValid =
    draft.row_rule.mode === "all_rows" ||
    (draft.row_rule.conditions.length > 0 &&
      draft.row_rule.conditions.every(
        (c) => Boolean(c.attribute) && c.match_columns.length > 0
      ));

  const dirty =
    JSON.stringify(draft) !== JSON.stringify(stripGroupMeta(group));

  return (
    <div className="space">
      {/* Top action bar */}
      <div className="card">
        <div className="between">
          <div>
            <h2>{group.name}</h2>
            <small>
              标识 <code>{group.id}</code> · 当前成员{" "}
              <b>{group.member_count}</b> 人 · 覆盖{" "}
              <b>{coveredDatasets.length}</b> 张表
            </small>
          </div>
          <div className="row">
            <button type="button" onClick={onOpenPreview} disabled={busy}>
              模拟成员视角
            </button>
            <button
              type="button"
              className="danger-btn"
              disabled={busy || group.member_count > 0}
              title={
                group.member_count > 0
                  ? "请先在成员管理中移出该组下的成员后再删除"
                  : "删除此数据权限组"
              }
              onClick={() => onDelete(group.id)}
            >
              删除组
            </button>
            <button
              type="button"
              className="primary"
              disabled={busy || !dirty || !draft.name.trim() || !rowRuleValid}
              onClick={() => onSave(draft)}
            >
              {busy ? "保存中…" : dirty ? "保存权限组" : "已保存"}
            </button>
          </div>
        </div>
      </div>

      {/* Card 1: Basic Info & Export */}
      <section className="card space">
        <h3>卡片 1 · 基本信息与导出开关</h3>
        <div className="form-grid">
          <div className="field">
            <small>权限组名称</small>
            <input
              value={draft.name}
              disabled={busy}
              onChange={(e) => setDraft({ ...draft, name: e.target.value })}
            />
          </div>
          <div className="field">
            <small>用途说明</small>
            <input
              value={draft.description}
              disabled={busy}
              placeholder="如：本市研判员，按所属地市隔离，敏感列脱敏"
              onChange={(e) =>
                setDraft({ ...draft, description: e.target.value })
              }
            />
          </div>
        </div>
        <label className="inline-check">
          <input
            type="checkbox"
            checked={draft.can_export}
            disabled={busy}
            onChange={(e) =>
              setDraft({ ...draft, can_export: e.target.checked })
            }
          />
          <span>
            <b>允许导出查询结果</b>
            <small>开启后，该组成员可导出有权查看的数据结果（租户管理员默认允许）。</small>
          </span>
        </label>
      </section>

      {/* Card 2: Data Scope & Row Filtering */}
      <section className="card space">
        <div className="between">
          <div>
            <h3>卡片 2 · 数据范围与行级过滤</h3>
            <small>先按主题域一键批量勾选，再统一配一次标签过滤规则，系统自动匹配所有含对应字段的表。</small>
          </div>
          <span className="tag">
            已授权 {coveredDatasets.length} / {state.datasets.length} 张表
          </span>
        </div>

        {/* Domain checkboxes */}
        <div className="domain-grant-list">
          {state.domains.map((dom) => {
            const dg = draft.domains.find((x) => x.domain_id === dom.id);
            const checked = Boolean(dg);
            const domDatasets = datasetsByDomain.get(dom.id) ?? [];
            const excludedCount = dg?.exclude_datasets.length ?? 0;
            const isExpanded = expandedDomains.includes(dom.id);
            return (
              <div
                key={dom.id}
                className={"domain-grant-card" + (checked ? " active" : "")}
              >
                <div className="between">
                  <label className="inline-check plain-label">
                    <input
                      type="checkbox"
                      checked={checked}
                      disabled={busy}
                      onChange={() => toggleDomain(dom.id)}
                    />
                    <span>
                      <b>{dom.name}</b>{" "}
                      <span className="tag gray">
                        {checked
                          ? `已含 ${domDatasets.length - excludedCount}/${domDatasets.length} 张表`
                          : `${domDatasets.length} 张表`}
                      </span>
                    </span>
                  </label>
                  {checked && domDatasets.length > 0 && (
                    <button
                      type="button"
                      className="link"
                      onClick={() =>
                        setExpandedDomains(toggleItem(expandedDomains, dom.id))
                      }
                    >
                      {isExpanded ? "收起排除列表" : `排除个别表 (${excludedCount})`}
                    </button>
                  )}
                </div>

                {checked && isExpanded && (
                  <div className="exclude-grid space">
                    {domDatasets.map((ds) => {
                      const included = !dg!.exclude_datasets.includes(ds.id);
                      return (
                        <label key={ds.id} className="mini-check">
                          <input
                            type="checkbox"
                            checked={included}
                            disabled={busy}
                            onChange={() => toggleExcludeDataset(dom.id, ds.id)}
                          />
                          <span>{ds.name}</span>
                        </label>
                      );
                    })}
                  </div>
                )}
              </div>
            );
          })}
          {state.domains.length === 0 && (
            <div className="box">当前租户尚未在语义层创建启用的主题域。</div>
          )}
        </div>

        <hr />

        {/* Row Rule */}
        <div>
          <h3>行级范围</h3>
          <div className="choices">
            <button
              type="button"
              className={draft.row_rule.mode === "all_rows" ? "primary" : ""}
              disabled={busy}
              onClick={() =>
                setDraft({
                  ...draft,
                  row_rule: {
                    mode: "all_rows",
                    conditions: [],
                    when_column_absent: draft.row_rule.when_column_absent,
                  },
                })
              }
            >
              全部行（不限行范围）
            </button>
            <button
              type="button"
              className={draft.row_rule.mode === "by_attributes" ? "primary" : ""}
              disabled={busy || state.attributes.length === 0}
              onClick={() => {
                const firstAttr = state.attributes[0]?.name ?? "";
                const nextConds = draft.row_rule.conditions.length
                  ? draft.row_rule.conditions
                  : [
                      {
                        attribute: firstAttr,
                        match_columns: firstAttr ? [firstAttr] : [],
                      },
                    ];
                setCondColsText(
                  Object.fromEntries(
                    nextConds.map((c, i) => [i, c.match_columns.join(", ")])
                  )
                );
                setDraft({
                  ...draft,
                  row_rule: {
                    ...draft.row_rule,
                    mode: "by_attributes",
                    conditions: nextConds,
                  },
                });
              }}
            >
              按成员标签自动过滤
            </button>
          </div>

          {draft.row_rule.mode === "by_attributes" && (
            <div className="box space">
              <div className="between">
                <small>
                  多个条件之间为 <b>且（AND）</b>；成员缺少所需标签时，受控表按安全兜底返回 <b>0 行</b>。
                </small>
                <button
                  type="button"
                  onClick={addCondition}
                  disabled={busy || state.attributes.length === 0}
                >
                  + 添加过滤条件
                </button>
              </div>

              {draft.row_rule.conditions.map((cond, idx) => (
                <div key={idx} className="cond-row">
                  <div className="field">
                    <small>成员数据标签</small>
                    <select
                      value={cond.attribute}
                      disabled={busy}
                      onChange={(e) =>
                        updateCondition(idx, { attribute: e.target.value })
                      }
                    >
                      {state.attributes.map((a) => (
                        <option key={a.name} value={a.name}>
                          {attrDisplayName(a.name, state.attributes)}
                        </option>
                      ))}
                    </select>
                  </div>
                  <div className="field cond-cols">
                    <small>匹配的物理列名（逗号分隔，按顺序命中首列）</small>
                    <input
                      value={condColsText[idx] ?? cond.match_columns.join(", ")}
                      disabled={busy}
                      placeholder="如 belong_city, hotel_city, delivery_city"
                      onChange={(e) => {
                        const raw = e.target.value;
                        setCondColsText({ ...condColsText, [idx]: raw });
                        const parsed = Array.from(
                          new Set(
                            raw
                              .split(/[,，\s]+/)
                              .map((s) => s.trim())
                              .filter(Boolean)
                          )
                        );
                        updateCondition(idx, { match_columns: parsed });
                      }}
                    />
                  </div>
                  <button
                    type="button"
                    disabled={busy || draft.row_rule.conditions.length <= 1}
                    onClick={() => removeCondition(idx)}
                  >
                    移除
                  </button>
                </div>
              ))}

              {/* Absent column policy */}
              <div className="absent-policy-bar">
                <div>
                  <b>不含上述过滤字段的表（如公共字典表 / 关联表）怎么处理？</b>
                  <small>
                    当前已命中 <b>{liveRowStats.matched}</b> / {coveredDatasets.length} 张表
                    {liveRowStats.absentNames.length > 0 &&
                      `，有 ${liveRowStats.absentNames.length} 张表不含过滤列（如：${liveRowStats.absentNames
                        .slice(0, 4)
                        .join("、")}${liveRowStats.absentNames.length > 4 ? " 等" : ""}）`}
                  </small>
                </div>
                <select
                  value={draft.row_rule.when_column_absent}
                  disabled={busy}
                  onChange={(e) =>
                    setDraft({
                      ...draft,
                      row_rule: {
                        ...draft.row_rule,
                        when_column_absent: e.target.value as AbsentColumnPolicy,
                      },
                    })
                  }
                >
                  <option value="allow_all">默认放行全行（推荐，可在下方单表设例外）</option>
                  <option value="deny_all">严格拒绝返回 0 行</option>
                </select>
              </div>
            </div>
          )}
        </div>
      </section>

      {/* Card 3: Sensitive Column Protection + Optional Single-Table Overrides */}
      <section className="card space">
        <div className="between">
          <div>
            <h3>卡片 3 · 敏感列统一保护</h3>
            <small>
              普通业务列默认明文可见；仅对语义层标为敏感/禁出网的列及下方通配命中的列统一生效。
            </small>
          </div>
          <span className="tag amber">
            已命中 {group.coverage.sensitive_hit_count} 个敏感列实例
          </span>
        </div>

        <div className="choices">
          {(["allow", "mask_partial", "deny"] as Level[]).map((lv) => (
            <button
              key={lv}
              type="button"
              disabled={busy}
              className={
                draft.column_rule.sensitive_action === lv ? "primary" : ""
              }
              onClick={() =>
                setDraft({
                  ...draft,
                  column_rule: { ...draft.column_rule, sensitive_action: lv },
                })
              }
            >
              敏感列统一：{LEVEL_LABELS[lv]}
            </button>
          ))}
        </div>

        {draft.column_rule.sensitive_action !== "allow" && (
          <div className="field">
            <div className="between">
              <small>敏感列名通配规则（支持 * 通配，逗号分隔，如 *mobile, *phone, *_address）</small>
              <button
                type="button"
                className="link"
                disabled={busy}
                onClick={() =>
                  updatePatterns(SENSITIVE_PRESET_PATTERNS.join(", "))
                }
              >
                填入常用敏感列模板
              </button>
            </div>
            <input
              value={patternInput}
              disabled={busy}
              placeholder="*mobile, *phone, phone, *email, address, *_address"
              onChange={(e) => updatePatterns(e.target.value)}
            />
          </div>
        )}

        <hr />

        {/* Collapsible per-dataset overrides */}
        <div>
          <div className="between">
            <div>
              <b>按单表微调 / 例外覆盖（可选）</b>
              <small>
                当前已配置 {Object.keys(draft.overrides).length} 张单表例外；绝大多数表无需单独配置。
              </small>
            </div>
            <button
              type="button"
              onClick={() => {
                if (!overrideExpanded && !overrideDatasetId && coveredDatasets[0]) {
                  setOverrideDatasetId(coveredDatasets[0].id);
                }
                setOverrideExpanded(!overrideExpanded);
              }}
            >
              {overrideExpanded ? "收起单表例外" : "展开单表例外"}
            </button>
          </div>

          {overrideExpanded && (
            <div className="box space">
              {coveredDatasets.length === 0 ? (
                <small>请先在卡片 2 勾选至少一个主题域。</small>
              ) : (
                <>
                  <div className="row">
                    <select
                      value={overrideDatasetId}
                      onChange={(e) => setOverrideDatasetId(e.target.value)}
                    >
                      {coveredDatasets.map((ds) => (
                        <option key={ds.id} value={ds.id}>
                          {ds.domain} · {ds.name}
                          {draft.overrides[ds.id] ? "（已设例外）" : ""}
                        </option>
                      ))}
                    </select>
                    {activeOverrideDs && draft.overrides[activeOverrideDs.id] && (
                      <button
                        type="button"
                        className="link"
                        disabled={busy}
                        onClick={() => setDatasetOverride(activeOverrideDs.id, null)}
                      >
                        清除此表例外（恢复继承组规则）
                      </button>
                    )}
                  </div>

                  {activeOverrideDs && (
                    <div className="space">
                      <div className="field">
                        <small>该表行级范围覆盖</small>
                        <select
                          value={currentOverride.row_mode}
                          disabled={busy}
                          onChange={(e) => {
                            const nextMode = e.target.value as OverrideRowMode;
                            setDatasetOverride(activeOverrideDs.id, {
                              ...currentOverride,
                              row_mode: nextMode,
                              filters:
                                nextMode === "by_attributes"
                                  ? currentOverride.filters.length
                                    ? currentOverride.filters
                                    : [
                                        {
                                          column: activeOverrideDs.fields[0] ?? "",
                                          attribute: state.attributes[0]?.name ?? "",
                                        },
                                      ]
                                  : [],
                            });
                          }}
                        >
                          <option value="inherit">继承权限组默认行规则</option>
                          <option value="all_rows">此表例外：全部行可见</option>
                          <option value="deny_all">此表例外：禁止查看任何行（0 行）</option>
                          {state.attributes.length > 0 && (
                            <option value="by_attributes">此表例外：自定义属性过滤</option>
                          )}
                        </select>
                      </div>

                      {currentOverride.row_mode === "by_attributes" && (
                        <div className="space">
                          {currentOverride.filters.map((flt, fi) => (
                            <div key={fi} className="row">
                              <select
                                value={flt.column}
                                disabled={busy}
                                onChange={(e) => {
                                  const nextF = currentOverride.filters.map((x, j) =>
                                    j === fi ? { ...x, column: e.target.value } : x
                                  );
                                  setDatasetOverride(activeOverrideDs.id, {
                                    ...currentOverride,
                                    filters: nextF,
                                  });
                                }}
                              >
                                {activeOverrideDs.fields.map((col) => (
                                  <option key={col} value={col}>
                                    {col}
                                  </option>
                                ))}
                              </select>
                              <span>∈</span>
                              <select
                                value={flt.attribute}
                                disabled={busy}
                                onChange={(e) => {
                                  const nextF = currentOverride.filters.map((x, j) =>
                                    j === fi ? { ...x, attribute: e.target.value } : x
                                  );
                                  setDatasetOverride(activeOverrideDs.id, {
                                    ...currentOverride,
                                    filters: nextF,
                                  });
                                }}
                              >
                                {state.attributes.map((a) => (
                                  <option key={a.name} value={a.name}>
                                    {attrDisplayName(a.name, state.attributes)}
                                  </option>
                                ))}
                              </select>
                            </div>
                          ))}
                        </div>
                      )}

                      <div>
                        <small>该表字段例外覆盖（未选中的字段沿用上方组级敏感列规则）</small>
                        <div className="override-col-grid space">
                          {activeOverrideDs.fields.map((col) => {
                            const val = currentOverride.columns[col] ?? "";
                            return (
                              <div key={col} className="override-col-row">
                                <code>{col}</code>
                                <select
                                  value={val}
                                  disabled={busy}
                                  onChange={(e) => {
                                    const nextCols = { ...currentOverride.columns };
                                    if (!e.target.value) delete nextCols[col];
                                    else nextCols[col] = e.target.value as Level;
                                    setDatasetOverride(activeOverrideDs.id, {
                                      ...currentOverride,
                                      columns: nextCols,
                                    });
                                  }}
                                >
                                  <option value="">继承组规则</option>
                                  <option value="allow">明文可见</option>
                                  <option value="mask_partial">部分脱敏</option>
                                  <option value="deny">完全隐藏</option>
                                </select>
                              </div>
                            );
                          })}
                        </div>
                      </div>
                    </div>
                  )}
                </>
              )}
            </div>
          )}
        </div>
      </section>
    </div>
  );
}

export function DataGroupsPanel({
  state,
  selectedId,
  onSelect,
  busy,
  onSave,
  onOpenPreview,
}: {
  state: State;
  selectedId: string;
  onSelect: (id: string) => void;
  busy: boolean;
  onSave: (
    body: object,
    after?: (next: State) => void,
    onError?: (msg: string) => void
  ) => void;
  onOpenPreview: () => void;
}) {
  const [creating, setCreating] = useState(false);

  const activeGroup =
    state.data_groups.find((g) => g.id === selectedId) ??
    state.data_groups[0] ??
    null;

  return (
    <div className="role-panel space">
      {/* Left list of data permission groups */}
      <aside className="card group-sidebar">
        <div className="between">
          <div>
            <h2>数据权限组</h2>
            <small>共 {state.data_groups.length} 组</small>
          </div>
          <button
            type="button"
            className="primary"
            disabled={busy}
            onClick={() => setCreating(true)}
          >
            + 新建组
          </button>
        </div>

        <div className="role-list space">
          {state.data_groups.map((grp) => {
            const selected = activeGroup?.id === grp.id;
            return (
              <button
                key={grp.id}
                type="button"
                aria-pressed={selected}
                onClick={() => onSelect(grp.id)}
              >
                <div className="between">
                  <b>{grp.name}</b>
                  <span className="tag gray">{grp.member_count} 人</span>
                </div>
                <div className="between">
                  <small>
                    {grp.coverage.total_datasets} 张表 ·{" "}
                    {grp.row_rule.mode === "all_rows"
                      ? "全部行"
                      : `按 ${grp.required_attributes.join("/")} 过滤`}
                  </small>
                  {grp.can_export && <span className="tag green">可导出</span>}
                </div>
              </button>
            );
          })}
          {state.data_groups.length === 0 && (
            <div className="box">
              还没有数据权限组，点击右上角「+ 新建组」快速按主题域批量授权。
            </div>
          )}
        </div>
      </aside>

      {/* Right 3-card group editor */}
      <div>
        {activeGroup ? (
          <GroupDetailEditor
            key={`${activeGroup.id}-${state.revision}`}
            group={activeGroup}
            state={state}
            busy={busy}
            onSave={(payload) => onSave({ group: payload })}
            onDelete={(id) =>
              onSave({ delete_group: id }, (next) => {
                onSelect(next.data_groups[0]?.id ?? "");
              })
            }
            onOpenPreview={onOpenPreview}
          />
        ) : (
          <div className="card">
            <div className="box">
              请选择左侧的数据权限组，或新建一个组来统一配置主题域、行级过滤与敏感列脱敏。
            </div>
          </div>
        )}
      </div>

      {creating && (
        <CreateGroupDialog
          state={state}
          busy={busy}
          onClose={() => setCreating(false)}
          onSave={(body, newId, onErr) => {
            onSave(
              body,
              () => {
                setCreating(false);
                onSelect(newId);
              },
              onErr
            );
          }}
        />
      )}
    </div>
  );
}
