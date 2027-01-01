import { useState } from "react";
import {
  type AttributeFilter,
  type Level,
  type Policy,
  type RowMode,
  type State,
  levels,
  roleLabel,
} from "./model";

export function PolicyEditor({
  state,
  role,
  dataset,
  adminTier,
  save,
  remove,
}: {
  state: State;
  role: string;
  dataset: string;
  adminTier: boolean;
  save: (p: Policy) => void;
  remove: () => void;
}) {
  const resource = state.datasets.find((x) => x.id === dataset);
  const fields = resource?.fields ?? [];
  const found = state.policies.find(
    (p) => p.role === role && p.dataset === dataset
  );
  const unclassifiedSet = new Set(found?.unclassified_columns ?? []);

  const [mode, setMode] = useState<RowMode>(found?.mode ?? "all_rows");
  const [filters, setFilters] = useState<AttributeFilter[]>(
    found?.filters ?? []
  );
  const [columns, setColumns] = useState<Record<string, Level>>(() =>
    Object.fromEntries(fields.map((n) => [n, found?.columns[n] ?? "deny"]))
  );

  if (!resource || !fields.length) {
    return (
      <div className="empty">
        请先在语义层登记数据集和业务字段后再配置行列规则。
      </div>
    );
  }
  if (role === "super_admin") {
    return (
      <div className="box">
        平台超管专职租户管理，不配置业务数据权限。
      </div>
    );
  }

  const valid =
    mode === "all_rows" ||
    (filters.length > 0 &&
      filters.every((f) => fields.includes(f.column) && !!f.attribute));

  const handleSave = () => {
    save({
      role,
      dataset,
      mode,
      filters: mode === "all_rows" ? [] : filters,
      columns,
    });
  };

  return (
    <div className="space">
      {adminTier && !found && (
        <p className="muted">
          以下是新规则草稿，保存后才会替代管理员默认访问。
        </p>
      )}
      <h3>行级范围（{roleLabel(role)} · {resource.name}）</h3>
      <div className="choices">
        <button
          type="button"
          className={mode === "all_rows" ? "active" : ""}
          onClick={() => {
            setMode("all_rows");
            setFilters([]);
          }}
        >
          全部行（all_rows）
        </button>
        <button
          type="button"
          className={mode === "by_attributes" ? "active" : ""}
          onClick={() => {
            setMode("by_attributes");
            if (!filters.length) {
              setFilters([
                {
                  column: fields[0] ?? "",
                  attribute: state.attributes[0]?.name ?? "",
                },
              ]);
            }
          }}
        >
          按属性过滤（by_attributes）
        </button>
      </div>

      {mode === "by_attributes" && (
        <div className="box space">
          <small>
            多个条件之间统一为 <b>且（AND）</b>；用户缺少任一所需属性或属性值为空时，该角色在此数据集上返回{" "}
            <b>0 行（Fail-Closed）</b>。
          </small>
          {filters.map((f, i) => (
            <div className="row space" key={i}>
              {i > 0 && <b>且</b>}
              <select
                aria-label="业务字段"
                value={f.column}
                onChange={(e) =>
                  setFilters(
                    filters.map((item, idx) =>
                      idx === i ? { ...item, column: e.target.value } : item
                    )
                  )
                }
              >
                <option value="">选择字段</option>
                {fields.map((col) => (
                  <option key={col} value={col}>
                    {col}
                  </option>
                ))}
              </select>
              <span>∈ 用户属性</span>
              <select
                aria-label="用户属性"
                value={f.attribute}
                onChange={(e) =>
                  setFilters(
                    filters.map((item, idx) =>
                      idx === i ? { ...item, attribute: e.target.value } : item
                    )
                  )
                }
              >
                <option value="">选择属性</option>
                {state.attributes.map((a) => (
                  <option key={a.name} value={a.name}>
                    {a.name}
                  </option>
                ))}
              </select>
              <button
                type="button"
                className="link"
                onClick={() =>
                  setFilters(filters.filter((_, idx) => idx !== i))
                }
              >
                移除
              </button>
            </div>
          ))}
          <button
            type="button"
            className="link space"
            onClick={() =>
              setFilters([
                ...filters,
                {
                  column: fields[0] ?? "",
                  attribute: state.attributes[0]?.name ?? "",
                },
              ])
            }
          >
            ＋ 添加且条件
          </button>
        </div>
      )}

      <hr />
      <h3>列级保护（3 档）</h3>
      <small>
        新增或未分类字段自动标记为「待分类」，默认按 <b>不可见</b> 处理，不会令已有列规则失效。
      </small>
      <div className="row space">
        {fields.map((f) => {
          const isUnclassified = found ? unclassifiedSet.has(f) : false;
          return (
            <div className="field" key={f}>
              <small>
                {f}
                {isUnclassified && (
                  <span className="tag amber" style={{ marginLeft: 4 }}>
                    待分类（默认不可见）
                  </span>
                )}
              </small>
              <select
                aria-label={f}
                value={columns[f] ?? "deny"}
                onChange={(e) =>
                  setColumns({
                    ...columns,
                    [f]: e.target.value as Level,
                  })
                }
              >
                {(Object.entries(levels) as [Level, string][]).map(
                  ([k, label]) => (
                    <option key={k} value={k}>
                      {label}
                    </option>
                  )
                )}
              </select>
            </div>
          );
        })}
      </div>

      <hr />
      <div className="between">
        <div>
          {found && (
            <>
              {adminTier && (
                <p className="red">
                  清除后，此角色将恢复访问全部行和已分类列，未分类列仍不可见。
                </p>
              )}
              <button type="button" className="link wrap" style={{ whiteSpace: "normal" }} onClick={remove}>
                {adminTier ? "清除显式限制（恢复管理员默认访问）" : "取消此数据集授权"}
              </button>
            </>
          )}
        </div>
        <button
          type="button"
          className="primary"
          disabled={!valid}
          onClick={handleSave}
        >
          保存数据集规则
        </button>
      </div>
    </div>
  );
}
