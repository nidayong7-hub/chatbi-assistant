import { useEffect, useRef, useState } from "react";
import {
  type RoleItem,
  type State,
  type Tier,
  TIER_LABELS,
  TIER_OPTIONS,
  roleName,
  roleNameError,
} from "./model";
import { PolicyEditor } from "./policy";

type RoleSettings = Pick<RoleItem, "name" | "can_export"> & { tier: Tier };

type Props = {
  state: State;
  selected: string;
  selectRole: (name: string) => void;
  dataset: string;
  selectDataset: (id: string) => void;
  preview: (id: string) => void;
  save: (
    body: object,
    after?: () => void,
    onError?: (message: string) => void,
  ) => void;
  busy: boolean;
  recovery?: React.ReactNode;
};

function allowsExport(role: Pick<RoleItem, "tier" | "can_export">) {
  return role.tier === "admin" || role.can_export;
}

function ExportOption({
  role,
  change,
}: {
  role: Pick<RoleItem, "tier" | "can_export">;
  change?: (value: boolean) => void;
}) {
  return (
    <label>
      <input
        type="checkbox"
        checked={allowsExport(role)}
        disabled={!change || role.tier === "admin"}
        onChange={(e) => change?.(e.target.checked)}
      />
      <span>
        允许导出结果（results:export）
        <small>
          {role.tier === "admin"
            ? "企业管理员默认允许导出，无需单独开启。"
            : "开启后，成员可导出有权查看的查询结果。"}
        </small>
      </span>
    </label>
  );
}

function CreateRoleDialog({
  roles,
  busy,
  recovery,
  save,
  close,
  selectRole,
}: Pick<Props, "busy" | "recovery" | "save" | "selectRole"> & {
  roles: RoleItem[];
  close: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [name, setName] = useState("");
  const [tier, setTier] = useState<Tier>("viewer");
  const [canExport, setCanExport] = useState(false);
  const [error, setError] = useState("");
  const role = { name: name.trim(), tier, can_export: canExport };
  // /access also updates an existing role when its name matches.
  const validationError = roleNameError(role.name, roles);

  useEffect(() => {
    const element = dialog.current!;
    element.showModal();
    return () => element.close();
  }, []);

  return (
    <dialog
      ref={dialog}
      className="role-dialog"
      role="dialog"
      aria-modal="true"
      aria-labelledby="create-role-title"
      onCancel={(e) => {
        e.preventDefault();
        if (!busy) close();
      }}
      onClick={(e) => {
        if (!busy && e.target === e.currentTarget) close();
      }}
    >
      <form
        className="card"
        onSubmit={(e) => {
          e.preventDefault();
          if (busy || recovery || !role.name || validationError) return;
          setError("");
          save(
            { role },
            () => {
              selectRole(role.name);
              close();
            },
            setError,
          );
        }}
      >
        <h2 id="create-role-title">新建角色</h2>
        <fieldset disabled={!!recovery} className="min-w-0">
          <label className="role-field space">
            角色名称（必填）
            <input
              required
              placeholder="如：华东销售"
              value={name}
              onChange={(e) => {
                setName(e.target.value);
                setError("");
              }}
            />
          </label>
          {validationError && (
            <p className="red" role="alert">
              {validationError}
            </p>
          )}
          <fieldset className="space">
            <legend>功能档位</legend>
            {TIER_OPTIONS.map((option) => (
              <label key={option.value}>
                <input
                  type="radio"
                  name="tier"
                  value={option.value}
                  checked={tier === option.value}
                  onChange={() => setTier(option.value)}
                />
                <span>
                  {option.label}
                  <small>{option.desc}</small>
                </span>
              </label>
            ))}
          </fieldset>
          <div className="space">
            <ExportOption role={role} change={setCanExport} />
          </div>
        </fieldset>
        {recovery}
        {error && (
          <div className="notice error space" role="alert">
            {error}
          </div>
        )}
        <div className="row space role-actions">
          <button type="button" onClick={close}>
            取消
          </button>
          <button
            className="primary"
            type="submit"
            disabled={!role.name || !!validationError || !!recovery || busy}
          >
            {recovery ? "已保存" : busy ? "正在创建…" : "创建角色"}
          </button>
        </div>
      </form>
    </dialog>
  );
}

function BasicPermissions({
  role,
  update,
}: {
  role: RoleItem;
  update: (settings: RoleSettings) => void;
}) {
  const tier = role.tier ?? "viewer";
  const option = TIER_OPTIONS.find((item) => item.value === role.tier);
  return (
    <section className="card">
      <div className="between">
        <h2>基础功能权限</h2>
        <small>{role.custom ? "修改后自动保存" : "内置角色只读"}</small>
      </div>
      <div className="role-settings space">
        <div>
          <div className="row">
            <b>功能档位</b>
            {role.custom ? (
              <select
                aria-label="功能档位"
                value={tier}
                onChange={(e) =>
                  update({
                    name: role.name,
                    tier: e.target.value as Tier,
                    can_export: role.can_export,
                  })
                }
              >
                {TIER_OPTIONS.map((item) => (
                  <option key={item.value} value={item.value}>
                    {item.label}
                  </option>
                ))}
              </select>
            ) : (
              <span className="tag">
                {option?.label ?? roleName(role.name)}
              </span>
            )}
          </div>
          <p className="muted">{option?.desc}</p>
        </div>
        <ExportOption
          role={role}
          change={
            role.custom
              ? (can_export) => update({ name: role.name, tier, can_export })
              : undefined
          }
        />
      </div>
    </section>
  );
}

export function RolesPanel({
  state,
  selected,
  selectRole,
  dataset,
  selectDataset,
  preview,
  save,
  busy,
  recovery,
}: Props) {
  const [creating, setCreating] = useState(false);
  const roles = state.roles.filter((item) => item.name !== "super_admin");
  const role =
    roles.find((item) => item.name === selected) ??
    roles.find((item) => item.custom) ??
    roles[0];
  const activeButton = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    activeButton.current?.scrollIntoView({ block: "nearest" });
  }, [role?.name]);

  const members = new Map<string, State["users"]>();
  for (const user of state.users) {
    for (const name of user.roles) {
      if (!members.has(name)) members.set(name, []);
      members.get(name)!.push(user);
    }
  }
  const users = members.get(role?.name) ?? [];
  const firstId = users[0]?.id;
  const policies = state.policies.filter((p) => p.role === role?.name);
  const adminTier = role?.tier === "admin";
  const configured = new Set(policies.map((policy) => policy.dataset));
  const status = (id: string) =>
    configured.has(id)
      ? "✓ 已配置规则"
      : adminTier
        ? "管理员默认访问"
        : "未授权";
  return (
    <>
      <fieldset className="role-panel min-w-0" disabled={!!recovery}>
        <section className="card">
          <div className="between">
            <h2>角色列表</h2>
            <button className="primary" onClick={() => setCreating(true)}>
              ＋ 新建角色
            </button>
          </div>
          <div className="role-list space">
            {roles.map((item) => (
              <button
                key={item.name}
                ref={item === role ? activeButton : undefined}
                aria-pressed={item === role}
                onClick={() => selectRole(item.name)}
              >
                <span className="between">
                  <b>{roleName(item.name)}</b>
                  <span className="tag gray">
                    {item.custom ? "自定义" : "内置"}
                  </span>
                </span>
                <span className="between">
                  <span className="muted">
                    {item.tier ? TIER_LABELS[item.tier] : "未设置档位"} ·{" "}
                    {members.get(item.name)?.length ?? 0} 名成员
                  </span>
                  <span
                    className={allowsExport(item) ? "tag green" : "tag gray"}
                  >
                    {allowsExport(item) ? "允许导出" : "不可导出"}
                  </span>
                </span>
              </button>
            ))}
          </div>
        </section>
        {role ? (
          <div className="wrap">
            <section className="card between">
              <div className="row">
                <h2>{roleName(role.name)}</h2>
                <span className="tag">{role.custom ? "自定义" : "内置"}</span>
                <span className="muted">{users.length} 名成员</span>
              </div>
              <div className="row">
                {firstId && (
                  <button className="link" onClick={() => preview(firstId)}>
                    预览角色成员权限
                  </button>
                )}
                {role.custom && (
                  <button
                    className="red"
                    disabled={users.length > 0}
                    onClick={() =>
                      save({ delete_role: role.name }, () => selectRole(""))
                    }
                  >
                    删除角色
                  </button>
                )}
                {role.custom && users.length > 0 && (
                  <small>请先解除成员绑定再删除</small>
                )}
              </div>
            </section>
            <BasicPermissions
              role={role}
              update={(settings) => save({ role: settings })}
            />
            <section className="card">
              <div className="between">
                <h2>数据集授权与行列规则</h2>
                <span className="tag gray">
                  已配置 {policies.length} 条显式规则
                </span>
              </div>
              {adminTier && (
                <p className="muted">
                  无显式规则的数据集按管理员默认访问生效：可访问全部行和已分类列，未分类列不可见。
                </p>
              )}
              <div className="row space">
                <select
                  aria-label="选择数据集"
                  value={dataset}
                  onChange={(e) => selectDataset(e.target.value)}
                >
                  {!state.datasets.length && (
                    <option value="">暂无已登记数据集</option>
                  )}
                  {state.datasets.map((d) => (
                    <option value={d.id} key={d.id}>
                      {status(d.id)} · {d.domain} / {d.name}
                    </option>
                  ))}
                </select>
                {dataset && <span className="tag">{status(dataset)}</span>}
              </div>
              <PolicyEditor
                adminTier={adminTier}
                key={JSON.stringify([role.name, dataset, state.revision])}
                state={state}
                role={role.name}
                dataset={dataset}
                save={(policy) => save({ policy })}
                remove={() =>
                  save({ delete_policy: { role: role.name, dataset } })
                }
              />
            </section>
          </div>
        ) : (
          <div className="card empty">暂无可配置的业务角色，请先新建角色。</div>
        )}
      </fieldset>
      {creating && (
        <CreateRoleDialog
          roles={state.roles}
          busy={busy}
          recovery={recovery}
          save={save}
          selectRole={selectRole}
          close={() => setCreating(false)}
        />
      )}
    </>
  );
}
