import { useState } from "react";
import { type Account, type State, roleName, changeList } from "./model";

export function MemberForm({
  state,
  initial,
  cancel,
  save,
}: {
  state: State;
  initial: Account;
  cancel: () => void;
  save: (value: Account & { password?: string }, next: number) => void;
}) {
  const [a, set] = useState(initial);
  const [password, pass] = useState("");
  function submit(next: number) {
    const account = {
      ...a,
      values: Object.fromEntries(
        Object.entries(a.values).filter(([, v]) => v.trim()),
      ),
      password: password || undefined,
    };
    delete account.legacy;
    save(account, next);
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
      {a.legacy && (
        <div className="box amber">
          保存后该成员将切换到新版授权，旧版域授权不再授予数据访问。原有行列保护仍生效，请先核对业务角色。
        </div>
      )}
      <hr />
      <h3>所属组织 · 可多选</h3>
      <div className="choices">
        {state.organizations.map((o) => (
          <label key={o.name}>
            <input
              type="checkbox"
              checked={a.orgs.includes(o.name)}
              onChange={() => set({ ...a, orgs: changeList(a.orgs, o.name) })}
            />
            {o.name}
          </label>
        ))}
      </div>
      {a.orgs.length > 0 ? (
        <div className="row">
          <small>主组织</small>
          <select
            value={a.orgs[0]}
            onChange={(e) =>
              set({
                ...a,
                orgs: [
                  e.target.value,
                  ...a.orgs.filter((x) => x !== e.target.value),
                ],
              })
            }
          >
            {a.orgs.map((n) => (
              <option key={n}>{n}</option>
            ))}
          </select>
          <small>其余为兼职组织</small>
        </div>
      ) : (
        <small>暂无所属组织，稍后可补充。</small>
      )}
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
            {roleName(r.name)}
          </label>
        ))}
      </div>
      <small>操作权限取并集。系统管理员无默认业务数据权限。</small>
      <hr />
      <h3>用户属性</h3>
      <div className="row">
        {state.attributes.map(({ name, options }) => {
          const props = {
            value: a.values[name] ?? "",
            onChange: (
              e: React.ChangeEvent<HTMLInputElement | HTMLSelectElement>,
            ) => set({ ...a, values: { ...a.values, [name]: e.target.value } }),
          };
          return (
            <div className="field" key={name}>
              <small>{name}</small>
              {options.length ? (
                <select {...props}>
                  <option value="">未填写</option>
                  {options.map((n) => (
                    <option key={n}>{n}</option>
                  ))}
                </select>
              ) : (
                <input {...props} />
              )}
            </div>
          );
        })}
        {!state.attributes.length && (
          <small>可在「用户属性」中自定义，无行业必填项。</small>
        )}
      </div>
      <hr />
      <div className="between">
        <button onClick={cancel}>取消</button>
        <div className="row">
          <button disabled={disabled} onClick={() => submit(4)}>
            保存并配置范围
          </button>
          <button
            disabled={disabled}
            className="primary"
            onClick={() => submit(5)}
          >
            保存并预览
          </button>
        </div>
      </div>
    </section>
  );
}
