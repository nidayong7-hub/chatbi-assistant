"use client";

import * as React from "react";
import {
  KeyRound,
  Plus,
  Search,
  Trash2,
  UserCog,
  UserPlus,
} from "lucide-react";
import { useApp } from "@/components/providers/app-provider";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
  Sheet,
  SheetContent,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/dialog-sheet";
import { Switch } from "@/components/ui/switch";
import { TrustBadge } from "@/components/shared/trust-badge";
import { api, USE_MOCK } from "@/lib/api";
import { formatSafeErrorForUser, roleDisplayLabel } from "@/lib/authz";
import { cn } from "@/lib/utils";
import type {
  GovernanceRoleItem,
  GovernanceUserItem,
} from "@/types/contracts";

interface AttrRow {
  id: string;
  key: string;
  value: string;
  asList: boolean;
}

function attrsToRows(attrs: Record<string, unknown>): AttrRow[] {
  return Object.entries(attrs ?? {}).map(([k, v], i) => {
    if (Array.isArray(v)) {
      return {
        id: `${k}-${i}`,
        key: k,
        value: v.map(String).join(", "),
        asList: true,
      };
    }
    return {
      id: `${k}-${i}`,
      key: k,
      value: v === null || v === undefined ? "" : String(v),
      asList: false,
    };
  });
}

function rowsToAttrs(rows: AttrRow[]): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const r of rows) {
    const key = r.key.trim();
    if (!key) continue;
    if (r.asList) {
      out[key] = r.value
        .split(/[,，]/)
        .map((s) => s.trim())
        .filter(Boolean);
    } else {
      out[key] = r.value.trim();
    }
  }
  return out;
}

interface UsersTabProps {
  users: GovernanceUserItem[];
  roles: GovernanceRoleItem[];
  keyword: string;
  roleFilter: string;
  statusFilter: "all" | "active" | "inactive";
  onKeywordChange: (val: string) => void;
  onRoleFilterChange: (val: string) => void;
  onStatusFilterChange: (val: "all" | "active" | "inactive") => void;
  onReload: () => void;
  onPreviewUser: (userId: string) => void;
}

export function UsersTab({
  users,
  roles,
  keyword,
  roleFilter,
  statusFilter,
  onKeywordChange,
  onRoleFilterChange,
  onStatusFilterChange,
  onReload,
  onPreviewUser,
}: UsersTabProps) {
  const { toast, canViewDevTrace } = useApp();
  const [drawerOpen, setDrawerOpen] = React.useState(false);
  const [editing, setEditing] = React.useState<GovernanceUserItem | null>(null);
  const [resetTarget, setResetTarget] =
    React.useState<GovernanceUserItem | null>(null);

  // Form state
  const [username, setUsername] = React.useState("");
  const [email, setEmail] = React.useState("");
  const [displayName, setDisplayName] = React.useState("");
  const [password, setPassword] = React.useState("");
  const [isActive, setIsActive] = React.useState(true);
  const [selectedRoles, setSelectedRoles] = React.useState<string[]>([
    "analyst",
  ]);
  const [attrRows, setAttrRows] = React.useState<AttrRow[]>([]);
  const [saving, setSaving] = React.useState(false);
  const [formError, setFormError] = React.useState<string | null>(null);

  // Reset password state
  const [newPassword, setNewPassword] = React.useState("");
  const [resetting, setResetting] = React.useState(false);
  const [resetError, setResetError] = React.useState<string | null>(null);

  const openCreate = () => {
    setEditing(null);
    setUsername("");
    setEmail("");
    setDisplayName("");
    setPassword("");
    setIsActive(true);
    setSelectedRoles(["analyst"]);
    setAttrRows([
      { id: "r1", key: "region", value: "华东", asList: true },
      { id: "r2", key: "dept", value: "sales", asList: false },
    ]);
    setFormError(null);
    setDrawerOpen(true);
  };

  const openEdit = (u: GovernanceUserItem) => {
    setEditing(u);
    setUsername(u.username);
    setEmail(u.email);
    setDisplayName(u.display_name);
    setPassword("");
    setIsActive(u.is_active);
    setSelectedRoles([...u.roles]);
    setAttrRows(attrsToRows(u.attributes_json));
    setFormError(null);
    setDrawerOpen(true);
  };

  const toggleRole = (roleName: string) => {
    setSelectedRoles((prev) =>
      prev.includes(roleName)
        ? prev.filter((r) => r !== roleName)
        : [...prev, roleName]
    );
  };

  const addAttrRow = () => {
    setAttrRows((prev) => [
      ...prev,
      { id: `attr-${Date.now()}-${prev.length}`, key: "", value: "", asList: false },
    ]);
  };

  const updateAttrRow = (
    id: string,
    patch: Partial<Omit<AttrRow, "id">>
  ) => {
    setAttrRows((prev) =>
      prev.map((r) => (r.id === id ? { ...r, ...patch } : r))
    );
  };

  const removeAttrRow = (id: string) => {
    setAttrRows((prev) => prev.filter((r) => r.id !== id));
  };

  const handleSave = async (e: React.FormEvent) => {
    e.preventDefault();
    if (selectedRoles.length === 0) {
      setFormError("请至少分配一个角色。");
      return;
    }
    if (USE_MOCK) {
      toast("演示模式下已模拟保存用户配置");
      setDrawerOpen(false);
      return;
    }
    setSaving(true);
    setFormError(null);
    try {
      const attributes_json = rowsToAttrs(attrRows);
      if (editing) {
        await api.updateGovernanceUser(editing.id, {
          email: email.trim(),
          display_name: displayName.trim(),
          is_active: isActive,
          roles: selectedRoles,
          attributes_json,
        });
        toast(`已更新用户「${displayName.trim()}」，如涉及角色/属性变更旧会话已强制失效`);
      } else {
        await api.createGovernanceUser({
          username: username.trim(),
          email: email.trim(),
          display_name: displayName.trim(),
          password,
          is_active: isActive,
          roles: selectedRoles,
          attributes_json,
        });
        toast(`已创建用户「${displayName.trim()}」`);
      }
      setDrawerOpen(false);
      onReload();
    } catch (err) {
      setFormError(
        formatSafeErrorForUser(err, canViewDevTrace, "保存失败，请检查输入参数。")
      );
    } finally {
      setSaving(false);
    }
  };

  const handleToggleActive = async (u: GovernanceUserItem) => {
    if (USE_MOCK) {
      toast("演示模式已模拟切换启停状态");
      return;
    }
    try {
      await api.updateGovernanceUser(u.id, { is_active: !u.is_active });
      toast(
        !u.is_active
          ? `已启用用户「${u.display_name}」`
          : `已禁用用户「${u.display_name}」并撤销全部活动会话`
      );
      onReload();
    } catch (err) {
      toast(
        formatSafeErrorForUser(err, canViewDevTrace, "无法切换状态（可能触发最后一个管理员保护）。")
      );
    }
  };

  const handleResetPassword = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!resetTarget) return;
    if (newPassword.length < 8) {
      setResetError("新密码长度至少 8 位。");
      return;
    }
    if (USE_MOCK) {
      toast("演示模式已模拟重置密码");
      setResetTarget(null);
      setNewPassword("");
      return;
    }
    setResetting(true);
    setResetError(null);
    try {
      const res = await api.resetGovernanceUserPassword(
        resetTarget.id,
        newPassword
      );
      toast(
        `已重置「${resetTarget.display_name}」密码，撤销 ${res.sessions_revoked} 个旧会话`
      );
      setResetTarget(null);
      setNewPassword("");
      onReload();
    } catch (err) {
      setResetError(
        formatSafeErrorForUser(err, canViewDevTrace, "重置密码失败，请重试。")
      );
    } finally {
      setResetting(false);
    }
  };

  return (
    <div className="space-y-4">
      {/* Role Summary Strip */}
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
        {roles.map((r) => (
          <div
            key={r.id}
            className="rounded-xl border border-cb-border bg-cb-surface px-4 py-3 shadow-cb-xs"
          >
            <div className="flex items-center justify-between gap-2">
              <span className="font-mono text-[12.5px] font-bold text-cb-text">
                {r.name}
              </span>
              <TrustBadge variant={r.name === "admin" ? "indigo" : "slate"}>
                {r.member_count} 人
              </TrustBadge>
            </div>
            <p className="mt-1 line-clamp-2 text-[11.5px] text-cb-text-3">
              {r.description || roleDisplayLabel(r.name)}
            </p>
          </div>
        ))}
      </div>

      {/* Filters & Table */}
      <div className="rounded-[14px] border border-cb-border bg-cb-surface p-4 shadow-cb-xs">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2">
            <div className="relative">
              <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-cb-text-4" />
              <input
                value={keyword}
                onChange={(e) => onKeywordChange(e.target.value)}
                placeholder="搜索用户名 / 姓名 / 邮箱..."
                className="w-[230px] rounded-[7px] border border-cb-border-strong py-1.5 pl-8 pr-2.5 text-[12px] outline-none focus:border-cb-primary"
              />
            </div>
            <select
              value={roleFilter}
              onChange={(e) => onRoleFilterChange(e.target.value)}
              className="rounded-[7px] border border-cb-border-strong bg-cb-surface px-2.5 py-1.5 text-[12px] outline-none focus:border-cb-primary"
            >
              <option value="">全部角色</option>
              {roles.map((r) => (
                <option key={r.id} value={r.name}>
                  {roleDisplayLabel(r.name)} ({r.name})
                </option>
              ))}
            </select>
            <select
              value={statusFilter}
              onChange={(e) =>
                onStatusFilterChange(
                  e.target.value as "all" | "active" | "inactive"
                )
              }
              className="rounded-[7px] border border-cb-border-strong bg-cb-surface px-2.5 py-1.5 text-[12px] outline-none focus:border-cb-primary"
            >
              <option value="all">全部状态</option>
              <option value="active">仅启用</option>
              <option value="inactive">仅禁用</option>
            </select>
          </div>
          <Button size="sm" onClick={openCreate}>
            <UserPlus className="h-3.5 w-3.5" />
            新建用户
          </Button>
        </div>

        <div className="overflow-x-auto rounded-lg border border-cb-border">
          <table className="w-full border-collapse text-[12.5px]">
            <thead>
              <tr className="bg-cb-bg text-left text-cb-text-3">
                <th className="px-3 py-2 font-semibold">用户</th>
                <th className="px-3 py-2 font-semibold">角色</th>
                <th className="px-3 py-2 font-semibold">ABAC 行权属性 (RLS)</th>
                <th className="px-3 py-2 text-center font-semibold">会话</th>
                <th className="px-3 py-2 text-center font-semibold">状态</th>
                <th className="px-3 py-2 text-right font-semibold">操作</th>
              </tr>
            </thead>
            <tbody>
              {users.length === 0 ? (
                <tr>
                  <td
                    colSpan={6}
                    className="px-3 py-8 text-center text-cb-text-3"
                  >
                    暂无匹配用户
                  </td>
                </tr>
              ) : (
                users.map((u) => {
                  const attrs = Object.entries(u.attributes_json ?? {});
                  return (
                    <tr
                      key={u.id}
                      className="border-t border-slate-100 hover:bg-[#F8FAFF]"
                    >
                      <td className="px-3 py-2.5">
                        <div className="font-semibold text-cb-text">
                          {u.display_name}
                        </div>
                        <div className="font-mono text-[11px] text-cb-text-4">
                          {u.username} · {u.email}
                        </div>
                      </td>
                      <td className="px-3 py-2.5">
                        <div className="flex flex-wrap gap-1">
                          {u.roles.map((r) => (
                            <span
                              key={r}
                              className={cn(
                                "rounded px-1.5 py-[2px] font-mono text-[11px] font-semibold",
                                r === "admin"
                                  ? "bg-purple-100 text-purple-800"
                                  : r === "viewer"
                                  ? "bg-amber-100 text-amber-800"
                                  : "bg-blue-100 text-blue-800"
                              )}
                            >
                              {r}
                            </span>
                          ))}
                        </div>
                      </td>
                      <td className="px-3 py-2.5">
                        <div className="flex flex-wrap gap-1">
                          {attrs.length === 0 ? (
                            <span className="text-[11px] text-amber-700">
                              未配置（RLS 将 fail-closed）
                            </span>
                          ) : (
                            attrs.map(([k, v]) => (
                              <span
                                key={k}
                                className="rounded border border-cb-indigo-border bg-cb-indigo-bg px-1.5 py-[1px] font-mono text-[11px] text-cb-indigo"
                              >
                                {k}={Array.isArray(v) ? JSON.stringify(v) : String(v)}
                              </span>
                            ))
                          )}
                        </div>
                      </td>
                      <td className="tabular px-3 py-2.5 text-center text-cb-text-2">
                        {u.active_session_count}
                      </td>
                      <td className="px-3 py-2.5 text-center">
                        <Switch
                          checked={u.is_active}
                          onCheckedChange={() => handleToggleActive(u)}
                          aria-label={`切换 ${u.username} 启停`}
                        />
                      </td>
                      <td className="px-3 py-2.5 text-right">
                        <div className="inline-flex items-center gap-1.5">
                          <Button
                            variant="outline"
                            size="xs"
                            onClick={() => onPreviewUser(u.id)}
                          >
                            仿真
                          </Button>
                          <Button
                            variant="outline"
                            size="xs"
                            onClick={() => openEdit(u)}
                          >
                            <UserCog className="h-3 w-3" />
                            编辑
                          </Button>
                          <Button
                            variant="outline"
                            size="xs"
                            onClick={() => {
                              setResetTarget(u);
                              setNewPassword("");
                              setResetError(null);
                            }}
                          >
                            <KeyRound className="h-3 w-3" />
                            改密
                          </Button>
                        </div>
                      </td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>
      </div>

      {/* Create / Edit User Drawer */}
      <Sheet open={drawerOpen} onOpenChange={setDrawerOpen}>
        <SheetContent widthClass="w-[520px]">
          <SheetHeader>
            <SheetTitle className="text-[15px] font-bold text-cb-text">
              {editing ? `编辑用户：${editing.username}` : "新建系统用户"}
            </SheetTitle>
          </SheetHeader>
          <form
            onSubmit={handleSave}
            className="flex flex-1 flex-col justify-between overflow-y-auto p-5"
          >
            <div className="space-y-4">
              {!editing && (
                <div>
                  <label className="mb-1 block text-[12px] font-semibold text-cb-text-2">
                    登录用户名
                  </label>
                  <input
                    required
                    value={username}
                    onChange={(e) => setUsername(e.target.value)}
                    placeholder="如 sales_north"
                    className="w-full rounded-lg border border-cb-border-strong px-3 py-2 font-mono text-[12.5px] outline-none focus:border-cb-primary"
                  />
                </div>
              )}
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                <div>
                  <label className="mb-1 block text-[12px] font-semibold text-cb-text-2">
                    展示姓名
                  </label>
                  <input
                    required
                    value={displayName}
                    onChange={(e) => setDisplayName(e.target.value)}
                    placeholder="如 华北大区经理"
                    className="w-full rounded-lg border border-cb-border-strong px-3 py-2 text-[12.5px] outline-none focus:border-cb-primary"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-[12px] font-semibold text-cb-text-2">
                    邮箱
                  </label>
                  <input
                    required
                    type="email"
                    value={email}
                    onChange={(e) => setEmail(e.target.value)}
                    placeholder="user@company.internal"
                    className="w-full rounded-lg border border-cb-border-strong px-3 py-2 text-[12.5px] outline-none focus:border-cb-primary"
                  />
                </div>
              </div>

              {!editing && (
                <div>
                  <label className="mb-1 block text-[12px] font-semibold text-cb-text-2">
                    初始密码（Argon2id 哈希存储，至少 8 位）
                  </label>
                  <input
                    required
                    type="password"
                    minLength={8}
                    value={password}
                    onChange={(e) => setPassword(e.target.value)}
                    className="w-full rounded-lg border border-cb-border-strong px-3 py-2 text-[12.5px] outline-none focus:border-cb-primary"
                  />
                </div>
              )}

              <div>
                <div className="mb-1.5 text-[12px] font-semibold text-cb-text-2">
                  分配角色（变更后将立即撤销旧会话）
                </div>
                <div className="flex flex-wrap gap-2">
                  {roles.map((r) => {
                    const checked = selectedRoles.includes(r.name);
                    return (
                      <button
                        key={r.id}
                        type="button"
                        onClick={() => toggleRole(r.name)}
                        className={cn(
                          "rounded-lg border px-2.5 py-1.5 text-[12px] font-medium transition",
                          checked
                            ? "border-cb-primary bg-cb-primary-soft text-cb-primary"
                            : "border-cb-border-strong bg-cb-surface text-cb-text-2 hover:bg-cb-surface-2"
                        )}
                      >
                        {roleDisplayLabel(r.name)} ({r.name})
                      </button>
                    );
                  })}
                </div>
              </div>

              <div className="flex items-center justify-between rounded-lg border border-cb-border bg-cb-bg px-3 py-2.5">
                <div>
                  <div className="text-[12.5px] font-semibold text-cb-text">
                    账号启用状态
                  </div>
                  <div className="text-[11px] text-cb-text-3">
                    禁用将立即撤销该用户全部 Refresh 与 Access 会话
                  </div>
                </div>
                <Switch checked={isActive} onCheckedChange={setIsActive} />
              </div>

              {/* ABAC Attributes Key-Value Editor */}
              <div>
                <div className="mb-2 flex items-center justify-between">
                  <div>
                    <div className="text-[12px] font-semibold text-cb-text-2">
                      ABAC 行权属性（attributes_json）
                    </div>
                    <div className="text-[11px] text-cb-text-4">
                      如 region（数组类型，逗号分隔填 华东, 华南）或 dept（单值）
                    </div>
                  </div>
                  <Button
                    type="button"
                    variant="outline"
                    size="xs"
                    onClick={addAttrRow}
                  >
                    <Plus className="h-3 w-3" />
                    添加属性
                  </Button>
                </div>
                <div className="space-y-2">
                  {attrRows.map((row) => (
                    <div key={row.id} className="flex items-center gap-2">
                      <input
                        value={row.key}
                        onChange={(e) =>
                          updateAttrRow(row.id, { key: e.target.value })
                        }
                        placeholder="属性键 (如 region)"
                        className="w-[125px] rounded-md border border-cb-border-strong px-2 py-1.5 font-mono text-[12px] outline-none focus:border-cb-primary"
                      />
                      <input
                        value={row.value}
                        onChange={(e) =>
                          updateAttrRow(row.id, { value: e.target.value })
                        }
                        placeholder={row.asList ? "逗号分隔多个值" : "单值"}
                        className="min-w-0 flex-1 rounded-md border border-cb-border-strong px-2 py-1.5 text-[12px] outline-none focus:border-cb-primary"
                      />
                      <label className="flex shrink-0 items-center gap-1 text-[11px] text-cb-text-3">
                        <input
                          type="checkbox"
                          checked={row.asList}
                          onChange={(e) =>
                            updateAttrRow(row.id, { asList: e.target.checked })
                          }
                        />
                        数组
                      </label>
                      <button
                        type="button"
                        onClick={() => removeAttrRow(row.id)}
                        className="rounded p-1 text-cb-text-4 hover:bg-rose-50 hover:text-cb-rose"
                        aria-label="删除属性"
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                      </button>
                    </div>
                  ))}
                </div>
              </div>

              {formError && (
                <div className="rounded-lg border border-cb-rose-border bg-cb-rose-bg px-3 py-2 text-[12px] text-cb-rose">
                  {formError}
                </div>
              )}
            </div>

            <div className="mt-6 flex justify-end gap-2 border-t border-cb-border pt-4">
              <Button
                type="button"
                variant="outline"
                onClick={() => setDrawerOpen(false)}
              >
                取消
              </Button>
              <Button type="submit" disabled={saving}>
                {saving ? "保存中..." : editing ? "保存变更" : "创建用户"}
              </Button>
            </div>
          </form>
        </SheetContent>
      </Sheet>

      {/* Reset Password Dialog */}
      <Dialog
        open={Boolean(resetTarget)}
        onOpenChange={(open) => !open && setResetTarget(null)}
      >
        <DialogContent widthClass="w-[420px]">
          <DialogHeader>
            <DialogTitle className="text-[15px] font-bold text-cb-text">
              重置密码：{resetTarget?.display_name}
            </DialogTitle>
          </DialogHeader>
          <form onSubmit={handleResetPassword} className="space-y-4 p-5">
            <p className="text-[12px] text-cb-text-3">
              重置密码后，该用户当前所有活动会话与 Refresh Token 将立即失效，需使用新密码重新登录。
            </p>
            <div>
              <label className="mb-1 block text-[12px] font-semibold text-cb-text-2">
                新密码（至少 8 位）
              </label>
              <input
                required
                type="password"
                minLength={8}
                value={newPassword}
                onChange={(e) => setNewPassword(e.target.value)}
                className="w-full rounded-lg border border-cb-border-strong px-3 py-2 text-[12.5px] outline-none focus:border-cb-primary"
              />
            </div>
            {resetError && (
              <div className="rounded-lg border border-cb-rose-border bg-cb-rose-bg px-3 py-2 text-[12px] text-cb-rose">
                {resetError}
              </div>
            )}
            <div className="flex justify-end gap-2">
              <Button
                type="button"
                variant="outline"
                onClick={() => setResetTarget(null)}
              >
                取消
              </Button>
              <Button type="submit" disabled={resetting}>
                {resetting ? "重置中..." : "确认重置并撤销会话"}
              </Button>
            </div>
          </form>
        </DialogContent>
      </Dialog>
    </div>
  );
}
