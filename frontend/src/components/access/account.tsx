import { useState } from "react";
import {
  type Account,
  type State,
  TIER_LABELS,
  changeList,
  roleLabel,
} from "./model";

export function MemberForm({
  state,
  initial,
  cancel,
  save,
}: {
  state: State;
  initial: Account;
  cancel: () => void;
  save: (value: Account & { password?: string }, previewAfter: boolean) => void;
}) {
  const [a, set] = useState<Account>({
    ...initial,
    values: Object.fromEntries(
      Object.entries(initial.values ?? {}).map(([k, v]) => [
        k,
        Array.isArray(v) ? v : v ? [String(v)] : [],
      ])
    ),
  });
  const [password, pass] = useState("");
  const [textDrafts, setTextDrafts] = useState<Record<string, string>>(() =>
    Object.fromEntries(
      state.attributes
        .filter((attr) => attr.options.length === 0)
        .map((attr) => [attr.name, (initial.values?.[attr.name] ?? []).join("，")])
    )
  );

  function submit(previewAfter: boolean) {
    const nextValues: Record<string, string[]> = {};
    for (const attr of state.attributes) {
      if (attr.options.length > 0) {
        const vals = (a.values[attr.name] ?? []).filter(Boolean);
        if (vals.length) nextValues[attr.name] = vals;
      } else {
        const raw = textDrafts[attr.name] ?? "";
        const vals = raw
          .split(/[,，]/)
          .map((x) => x.trim())
          .filter(Boolean);
        if (vals.length) nextValues[attr.name] = vals;
      }
    }
    save(
      {
        ...a,
        values: nextValues,
        password: password || undefined,
      },
      previewAfter
    );
  }

  const disabled =
    !a.username.trim() || !a.display_name.trim() || (!a.id && !password);

  return (
    <section className="card">
      <div className="row">
        {(["username", "display_name", "email"] as const).map((k, i) => (
          <div className="field" key={k}>
            <small>{["登录账号", "姓名", "邮箱 · 选填"][i]}</small>
            <input
              aria-label={k}
              disabled={k === "username" && !!a.id}
              value={a[k]}
              onChange={(e) => set({ ...a, [k]: e.target.value })}
            />
          </div>
        ))}
        <div className="field">
          <small>{a.id ? "重置密码 · 留空不改" : "初始密码"}</small>
          <input
            type="password"
            autoComplete="new-password"
            value={password}
            onChange={(e) => pass(e.target.value)}
            placeholder="至少 8 位，字母和数字或符号"
          />
        </div>
        <label>
          <input
            type="checkbox"
            checked={a.active}
            onChange={() => set({ ...a, active: !a.active })}
          />
          启用
        </label>
      </div>

      <hr />
      <h3>角色 · 可多选</h3>
      <div className="choices">
        {state.roles.map((r) => (
          <label key={r.name}>
            <input
              type="checkbox"
              checked={a.roles.includes(r.name)}
              onChange={() => set({ ...a, roles: changeList(a.roles, r.name) })}
            />
            {roleLabel(r.name)}
            {r.tier && (
              <span className="tag gray" style={{ marginLeft: 4 }}>
                {TIER_LABELS[r.tier]}
                {r.can_export || r.tier === "admin" ? " · 可导出" : ""}
              </span>
            )}
          </label>
        ))}
      </div>
      <small>
        多角色合并规则：功能档位取最高档，导出取或，可见数据集与行规则取并集，列保护取最严（不可见 &gt; 部分脱敏 &gt; 可见）。
      </small>

      <hr />
      <h3>用户属性 · 支持多值</h3>
      <div className="space" style={{ display: "grid", gap: 12 }}>
        {state.attributes.map(({ name, options }) => (
          <div className="field" key={name}>
            <small>
              <b>{name}</b>
              {options.length ? "（字典多选）" : "（多个值用逗号分隔）"}
            </small>
            {options.length > 0 ? (
              <div className="choices">
                {options.map((opt) => (
                  <label key={opt}>
                    <input
                      type="checkbox"
                      checked={(a.values[name] ?? []).includes(opt)}
                      onChange={() =>
                        set({
                          ...a,
                          values: {
                            ...a.values,
                            [name]: changeList(a.values[name] ?? [], opt),
                          },
                        })
                      }
                    />
                    {opt}
                  </label>
                ))}
              </div>
            ) : (
              <input
                value={textDrafts[name] ?? ""}
                onChange={(e) =>
                  setTextDrafts({ ...textDrafts, [name]: e.target.value })
                }
                placeholder="例如：华东，华南"
              />
            )}
          </div>
        ))}
        {!state.attributes.length && (
          <small>可在「用户属性」标签页中创建行级过滤所需的属性字典。</small>
        )}
      </div>

      <hr />
      <div className="between">
        <button onClick={cancel}>取消</button>
        <div className="row">
          <button disabled={disabled} onClick={() => submit(false)}>
            保存
          </button>
          <button
            disabled={disabled}
            className="primary"
            onClick={() => submit(true)}
          >
            保存并预览权限
          </button>
        </div>
      </div>
    </section>
  );
}
