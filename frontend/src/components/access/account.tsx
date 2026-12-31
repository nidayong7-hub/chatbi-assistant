import { useEffect, useMemo, useRef, useState } from "react";
import {
  type Account,
  type State,
  type Tier,
  TIER_OPTIONS,
  attrDisplayName,
  toggleItem,
} from "./model";

export function MemberDialog({
  value,
  state,
  busy,
  onSave,
  onClose,
}: {
  value: Account;
  state: State;
  busy: boolean;
  onSave: (payload: object, onError: (msg: string) => void) => void;
  onClose: () => void;
}) {
  const dialogRef = useRef<HTMLDialogElement>(null);
  const [form, setForm] = useState<Account>(() => ({
    ...value,
    groups: [...value.groups],
    values: Object.fromEntries(
      Object.entries(value.values).map(([k, v]) => [k, [...v]])
    ),
  }));
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");

  useEffect(() => {
    const el = dialogRef.current;
    if (!el) return;
    el.showModal();
    return () => el.close();
  }, []);

  // Attributes required by the currently selected data groups
  const requiredAttrSet = useMemo(() => {
    const req = new Set<string>();
    for (const gid of form.groups) {
      const grp = state.data_groups.find((g) => g.id === gid);
      if (!grp) continue;
      for (const a of grp.required_attributes) req.add(a);
    }
    return req;
  }, [form.groups, state.data_groups]);

  const missingRequiredAttrs = useMemo(() => {
    return Array.from(requiredAttrSet).filter(
      (a) => !(form.values[a] && form.values[a].length > 0)
    );
  }, [requiredAttrSet, form.values]);

  // Sort attributes so required ones appear first
  const sortedAttributes = useMemo(() => {
    return [...state.attributes].sort((a, b) => {
      const ra = requiredAttrSet.has(a.name) ? 0 : 1;
      const rb = requiredAttrSet.has(b.name) ? 0 : 1;
      if (ra !== rb) return ra - rb;
      return a.name.localeCompare(b.name);
    });
  }, [state.attributes, requiredAttrSet]);

  const setAttrValues = (name: string, nextVals: string[]) => {
    const cleaned = Array.from(
      new Set(nextVals.map((s) => s.trim()).filter(Boolean))
    );
    const next = { ...form.values };
    if (cleaned.length) next[name] = cleaned;
    else delete next[name];
    setForm({ ...form, values: next });
  };

  const canSubmit =
    !busy &&
    Boolean(form.username.trim()) &&
    Boolean(form.display_name.trim()) &&
    (form.is_super_admin || Boolean(form.tier)) &&
    (Boolean(form.id) || password.length >= 8);

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    setError("");
    const payload: Record<string, unknown> = {
      id: form.id ?? null,
      username: form.username.trim(),
      display_name: form.display_name.trim(),
      email: form.email.trim(),
      tier: form.tier,
      is_super_admin: form.is_super_admin,
      groups: form.groups,
      values: form.values,
      active: form.active,
    };
    if (password.trim()) {
      payload.password = password;
    }
    onSave({ account: payload }, (msg) => setError(msg));
  };

  return (
    <dialog
      ref={dialogRef}
      className="role-dialog member-dialog"
      aria-modal="true"
      aria-labelledby="member-dialog-title"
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
          <div>
            <h2 id="member-dialog-title">
              {form.id ? `编辑成员 · ${form.display_name}` : "新建成员"}
            </h2>
            <small>
              在一个弹窗内完成：选功能身份（单选）→ 勾选数据权限组 → 填写所需数据标签。
            </small>
          </div>
          <button type="button" onClick={onClose} disabled={busy}>
            关闭
          </button>
        </div>

        {error && <div className="box error">{error}</div>}

        {/* 1. Basic account info */}
        <div className="form-grid">
          <div className="field">
            <small>登录账号 *</small>
            <input
              value={form.username}
              disabled={Boolean(form.id) || busy}
              placeholder="如 case_sz_analyst"
              onChange={(e) => setForm({ ...form, username: e.target.value })}
            />
          </div>
          <div className="field">
            <small>姓名 / 显示名称 *</small>
            <input
              value={form.display_name}
              disabled={busy}
              placeholder="如 深圳市局研判员"
              onChange={(e) =>
                setForm({ ...form, display_name: e.target.value })
              }
            />
          </div>
          <div className="field">
            <small>邮箱（留空自动生成）</small>
            <input
              value={form.email}
              disabled={busy}
              placeholder="name@example.com"
              onChange={(e) => setForm({ ...form, email: e.target.value })}
            />
          </div>
          <div className="field">
            <small>{form.id ? "重置密码（留空则不修改）" : "初始密码（至少 8 位）*"}</small>
            <input
              type="password"
              value={password}
              disabled={busy}
              placeholder="需同时包含字母和数字或符号"
              onChange={(e) => setPassword(e.target.value)}
            />
          </div>
        </div>

        <label className="inline-check">
          <input
            type="checkbox"
            checked={form.active}
            disabled={busy}
            onChange={(e) => setForm({ ...form, active: e.target.checked })}
          />
          <span>账号启用状态（停用后立即撤销该成员登录会话）</span>
        </label>

        <hr />

        {/* 2. Single functional identity */}
        <div>
          <h3>1. 功能身份（单选 · 决定菜单与操作能力）</h3>
          <div className="tier-grid">
            {TIER_OPTIONS.map((opt) => (
              <label key={opt.value} className="tier-option">
                <input
                  type="radio"
                  name="member-tier"
                  checked={form.tier === opt.value}
                  disabled={busy}
                  onChange={() =>
                    setForm({ ...form, tier: opt.value as Tier })
                  }
                />
                <span>
                  <b>{opt.label}</b>
                  <small>{opt.desc}</small>
                </span>
              </label>
            ))}
          </div>
          {state.can_manage_platform_roles && (
            <label className="inline-check space">
              <input
                type="checkbox"
                checked={form.is_super_admin}
                disabled={busy}
                onChange={(e) =>
                  setForm({ ...form, is_super_admin: e.target.checked })
                }
              />
              <span>同时授予平台超管身份（仅用于平台租户生命周期管理）</span>
            </label>
          )}
        </div>

        <hr />

        {/* 3. Data permission groups */}
        <div>
          <div className="between">
            <h3>2. 数据权限组（多选 · 决定可见数据集、行过滤、脱敏与导出）</h3>
            {form.tier === "admin" && (
              <span className="tag green">租户管理员默认可看本租户全部已建模表</span>
            )}
          </div>
          {state.data_groups.length === 0 ? (
            <div className="box">
              当前租户尚未创建数据权限组，请先在「数据权限组」页签创建。
            </div>
          ) : (
            <div className="group-check-grid">
              {state.data_groups.map((grp) => {
                const checked = form.groups.includes(grp.id);
                return (
                  <label key={grp.id} className="group-check-item">
                    <input
                      type="checkbox"
                      checked={checked}
                      disabled={busy}
                      onChange={() =>
                        setForm({
                          ...form,
                          groups: toggleItem(form.groups, grp.id),
                        })
                      }
                    />
                    <span>
                      <div className="row">
                        <b>{grp.name}</b>
                        <span className="tag gray">
                          {grp.coverage.total_datasets} 张表
                        </span>
                        {grp.can_export && (
                          <span className="tag green">可导出</span>
                        )}
                      </div>
                      <small>
                        {grp.description ||
                          (grp.row_rule.mode === "all_rows"
                            ? "全部行"
                            : `按 ${grp.required_attributes.join("、")} 过滤`)}
                      </small>
                    </span>
                  </label>
                );
              })}
            </div>
          )}
        </div>

        <hr />

        {/* 4. Data labels (required attributes highlighted on top) */}
        <div>
          <h3>3. 数据标签（用于行级过滤动态取值）</h3>
          {missingRequiredAttrs.length > 0 && form.tier !== "admin" && (
            <div className="box amber">
              <b>注意：</b>所选数据权限组依赖标签{" "}
              <b>
                {missingRequiredAttrs
                  .map((a) => attrDisplayName(a, state.attributes))
                  .join("、")}
              </b>
              。若留空，该成员查询受控表时将按安全兜底返回 <b>0 行</b>。
            </div>
          )}
          {sortedAttributes.length === 0 ? (
            <div className="box">
              当前租户尚未定义标签字典，可在「标签字典与日志」页签新增。
            </div>
          ) : (
            <div className="attr-assign-list space">
              {sortedAttributes.map((attr) => {
                const isReq = requiredAttrSet.has(attr.name);
                const selectedVals = form.values[attr.name] ?? [];
                const missing = isReq && selectedVals.length === 0;
                return (
                  <div
                    key={attr.name}
                    className={
                      "attr-assign-card" +
                      (missing ? " attr-missing" : isReq ? " attr-required" : "")
                    }
                  >
                    <div className="between">
                      <div className="row">
                        <b>{attr.label || attr.name}</b>
                        <code className="code-muted">{attr.name}</code>
                        {isReq && (
                          <span className={"tag " + (missing ? "amber" : "green")}>
                            {missing ? "所选权限组必需（未填）" : "所选权限组必需"}
                          </span>
                        )}
                      </div>
                      {selectedVals.length > 0 && (
                        <button
                          type="button"
                          className="link"
                          disabled={busy}
                          onClick={() => setAttrValues(attr.name, [])}
                        >
                          清空
                        </button>
                      )}
                    </div>

                    {attr.options.length > 0 ? (
                      <div className="option-pills">
                        {attr.options.map((opt) => {
                          const on = selectedVals.includes(opt);
                          return (
                            <button
                              key={opt}
                              type="button"
                              disabled={busy}
                              className={"pill-btn" + (on ? " on" : "")}
                              onClick={() =>
                                setAttrValues(
                                  attr.name,
                                  toggleItem(selectedVals, opt)
                                )
                              }
                            >
                              {opt}
                            </button>
                          );
                        })}
                      </div>
                    ) : (
                      <input
                        className="space"
                        disabled={busy}
                        value={selectedVals.join("，")}
                        placeholder="多个值请用逗号分隔，如：深圳市，珠海市"
                        onChange={(e) =>
                          setAttrValues(
                            attr.name,
                            e.target.value.split(/[,，\s]+/)
                          )
                        }
                      />
                    )}
                  </div>
                );
              })}
            </div>
          )}
        </div>

        <div className="between role-actions">
          <button type="button" onClick={onClose} disabled={busy}>
            取消
          </button>
          <button type="submit" className="primary" disabled={!canSubmit}>
            {busy ? "保存中…" : "保存成员设置"}
          </button>
        </div>
      </form>
    </dialog>
  );
}
