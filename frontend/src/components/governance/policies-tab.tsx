"use client";

import * as React from "react";
import { Plus, Trash2 } from "lucide-react";
import { useApp } from "@/components/providers/app-provider";
import { Button } from "@/components/ui/button";
import {
  Sheet,
  SheetContent,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/dialog-sheet";
import { Switch } from "@/components/ui/switch";
import { TrustBadge } from "@/components/shared/trust-badge";
import { api, USE_MOCK } from "@/lib/api";
import { formatSafeErrorForUser } from "@/lib/authz";
import type {
  CLSAction,
  CLSPolicyItem,
  GovernanceDatasetOption,
  GovernanceRoleItem,
  GovernanceSubjectType,
  GovernanceUserItem,
  RLSOperator,
  RLSPolicyItem,
} from "@/types/contracts";

interface RLSTabProps {
  policies: RLSPolicyItem[];
  datasets: GovernanceDatasetOption[];
  roles: GovernanceRoleItem[];
  users: GovernanceUserItem[];
  onReload: () => void;
}

export function RLSPoliciesTab({
  policies,
  datasets,
  roles,
  users,
  onReload,
}: RLSTabProps) {
  const { toast, canViewDevTrace } = useApp();
  const [open, setOpen] = React.useState(false);
  const [editing, setEditing] = React.useState<RLSPolicyItem | null>(null);
  const [datasetId, setDatasetId] = React.useState("");
  const [name, setName] = React.useState("");
  const [description, setDescription] = React.useState("");
  const [subjectType, setSubjectType] =
    React.useState<GovernanceSubjectType>("all");
  const [subjectId, setSubjectId] = React.useState("");
  const [column, setColumn] = React.useState("region");
  const [op, setOp] = React.useState<RLSOperator>("in");
  const [attrKey, setAttrKey] = React.useState("region");
  const [bypassAdmin, setBypassAdmin] = React.useState(true);
  const [priority, setPriority] = React.useState(10);
  const [saving, setSaving] = React.useState(false);
  const [errMsg, setErrMsg] = React.useState<string | null>(null);

  const selectedDataset = datasets.find((d) => d.id === datasetId);

  const openCreate = () => {
    setEditing(null);
    setDatasetId(datasets[0]?.id ?? "");
    setName("");
    setDescription("");
    setSubjectType("all");
    setSubjectId("");
    setColumn("region");
    setOp("in");
    setAttrKey("region");
    setBypassAdmin(true);
    setPriority(10);
    setErrMsg(null);
    setOpen(true);
  };

  const openEdit = (p: RLSPolicyItem) => {
    const pred = p.predicate_json ?? {};
    setEditing(p);
    setDatasetId(p.dataset_id);
    setName(p.name);
    setDescription(p.description);
    setSubjectType(p.subject_type);
    setSubjectId(p.subject_id ?? "");
    setColumn(String(pred.column ?? "region"));
    setOp((pred.op as RLSOperator) ?? "in");
    setAttrKey(String(pred.attr_key ?? "region"));
    const bypass = Array.isArray(pred.bypass_roles)
      ? pred.bypass_roles.map(String)
      : [];
    setBypassAdmin(bypass.includes("admin"));
    setPriority(p.priority);
    setErrMsg(null);
    setOpen(true);
  };

  const handleSave = async (e: React.FormEvent) => {
    e.preventDefault();
    if (USE_MOCK) {
      toast("演示模式已模拟保存 RLS 策略");
      setOpen(false);
      return;
    }
    setSaving(true);
    setErrMsg(null);
    try {
      const predicate = {
        column: column.trim(),
        op,
        attr_key: attrKey.trim(),
        bypass_roles: bypassAdmin ? ["admin"] : [],
      };
      if (editing) {
        await api.updateRLSPolicy(editing.id, {
          name: name.trim(),
          description: description.trim(),
          subject_type: subjectType,
          subject_id: subjectType === "all" ? null : subjectId,
          predicate,
          priority: Number(priority),
        });
        toast(`已更新 RLS 策略「${name.trim()}」`);
      } else {
        await api.createRLSPolicy({
          dataset_id: datasetId,
          name: name.trim(),
          description: description.trim(),
          subject_type: subjectType,
          subject_id: subjectType === "all" ? null : subjectId,
          predicate,
          priority: Number(priority),
          is_active: true,
        });
        toast(`已创建 RLS 策略「${name.trim()}」`);
      }
      setOpen(false);
      onReload();
    } catch (err) {
      setErrMsg(
        formatSafeErrorForUser(err, canViewDevTrace, "保存 RLS 策略失败，请检查列名与属性键格式。")
      );
    } finally {
      setSaving(false);
    }
  };

  const handleToggle = async (p: RLSPolicyItem) => {
    if (USE_MOCK) return;
    try {
      await api.updateRLSPolicy(p.id, { is_active: !p.is_active });
      toast(p.is_active ? `已停用「${p.name}」` : `已启用「${p.name}」`);
      onReload();
    } catch (err) {
      toast(formatSafeErrorForUser(err, canViewDevTrace, "切换状态失败。"));
    }
  };

  const handleDelete = async (p: RLSPolicyItem) => {
    if (USE_MOCK) return;
    try {
      await api.deleteRLSPolicy(p.id);
      toast(`已删除 RLS 策略「${p.name}」`);
      onReload();
    } catch (err) {
      toast(formatSafeErrorForUser(err, canViewDevTrace, "删除失败。"));
    }
  };

  return (
    <div className="rounded-[14px] border border-cb-border bg-cb-surface p-4 shadow-cb-xs">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <div>
          <div className="text-[14px] font-semibold text-cb-text">
            行级权限策略（RLS · sqlglot AST 强制 WHERE 注入）
          </div>
          <p className="mt-0.5 text-[12px] text-cb-text-3">
            当目标用户缺失绑定的 ABAC 属性时，引擎自动 Fail-Closed 注入 <code className="font-mono">1 = 0</code> 返回 0 行。
          </p>
        </div>
        <Button size="sm" onClick={openCreate}>
          <Plus className="h-3.5 w-3.5" />
          新增 RLS 策略
        </Button>
      </div>

      <div className="overflow-x-auto rounded-lg border border-cb-border">
        <table className="w-full border-collapse text-[12.5px]">
          <thead>
            <tr className="bg-cb-bg text-left text-cb-text-3">
              <th className="px-3 py-2 font-semibold">策略名称</th>
              <th className="px-3 py-2 font-semibold">数据集</th>
              <th className="px-3 py-2 font-semibold">作用对象</th>
              <th className="px-3 py-2 font-semibold">AST 过滤谓词</th>
              <th className="px-3 py-2 text-center font-semibold">优先级</th>
              <th className="px-3 py-2 text-center font-semibold">启用</th>
              <th className="px-3 py-2 text-right font-semibold">操作</th>
            </tr>
          </thead>
          <tbody>
            {policies.length === 0 ? (
              <tr>
                <td colSpan={7} className="px-3 py-8 text-center text-cb-text-3">
                  暂无 RLS 策略
                </td>
              </tr>
            ) : (
              policies.map((p) => {
                const pred = p.predicate_json ?? {};
                const bypass = Array.isArray(pred.bypass_roles)
                  ? pred.bypass_roles.join(",")
                  : "";
                return (
                  <tr key={p.id} className="border-t border-slate-100 hover:bg-[#F8FAFF]">
                    <td className="px-3 py-2.5">
                      <div className="font-semibold text-cb-text">{p.name}</div>
                      {p.description && (
                        <div className="max-w-[220px] truncate text-[11px] text-cb-text-4">
                          {p.description}
                        </div>
                      )}
                    </td>
                    <td className="px-3 py-2.5">
                      <div className="text-cb-text-2">{p.dataset_name}</div>
                      <div className="font-mono text-[11px] text-cb-text-4">
                        {p.dataset_code}
                      </div>
                    </td>
                    <td className="px-3 py-2.5">
                      <TrustBadge variant="slate">
                        {p.subject_type}: {p.subject_name}
                      </TrustBadge>
                    </td>
                    <td className="px-3 py-2.5 font-mono text-[11.5px] text-cb-indigo">
                      {String(pred.column ?? "")} {String(pred.op ?? "")} @
                      {String(pred.attr_key ?? pred.value ?? pred.values ?? "")}
                      {bypass ? (
                        <span className="ml-1.5 rounded bg-slate-100 px-1 py-[1px] text-[10px] text-slate-600">
                          豁免:{bypass}
                        </span>
                      ) : null}
                    </td>
                    <td className="tabular px-3 py-2.5 text-center">{p.priority}</td>
                    <td className="px-3 py-2.5 text-center">
                      <Switch
                        checked={p.is_active}
                        onCheckedChange={() => handleToggle(p)}
                        aria-label={`切换 ${p.name}`}
                      />
                    </td>
                    <td className="px-3 py-2.5 text-right">
                      <div className="inline-flex gap-1.5">
                        <Button variant="outline" size="xs" onClick={() => openEdit(p)}>
                          编辑
                        </Button>
                        <Button variant="outline" size="xs" onClick={() => handleDelete(p)}>
                          <Trash2 className="h-3 w-3" />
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

      <Sheet open={open} onOpenChange={setOpen}>
        <SheetContent widthClass="w-[460px]">
          <SheetHeader>
            <SheetTitle className="text-[15px] font-bold text-cb-text">
              {editing ? `编辑 RLS：${editing.name}` : "新增行级权限 (RLS)"}
            </SheetTitle>
          </SheetHeader>
          <form onSubmit={handleSave} className="space-y-4 overflow-y-auto p-5">
            <div>
              <label className="mb-1 block text-[12px] font-semibold text-cb-text-2">
                目标数据集
              </label>
              <select
                required
                disabled={Boolean(editing)}
                value={datasetId}
                onChange={(e) => setDatasetId(e.target.value)}
                className="w-full rounded-lg border border-cb-border-strong bg-cb-surface px-3 py-2 text-[12.5px] outline-none disabled:bg-cb-bg"
              >
                {datasets.map((d) => (
                  <option key={d.id} value={d.id}>
                    {d.name} ({d.source_table})
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label className="mb-1 block text-[12px] font-semibold text-cb-text-2">
                策略名称
              </label>
              <input
                required
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder="如 销售大区行级隔离"
                className="w-full rounded-lg border border-cb-border-strong px-3 py-2 text-[12.5px] outline-none"
              />
            </div>
            <div className="grid grid-cols-2 gap-3">
              <div>
                <label className="mb-1 block text-[12px] font-semibold text-cb-text-2">
                  过滤列名 (严格白名单)
                </label>
                <input
                  required
                  list="rls-col-options"
                  value={column}
                  onChange={(e) => setColumn(e.target.value)}
                  className="w-full rounded-lg border border-cb-border-strong px-3 py-2 font-mono text-[12px] outline-none"
                />
                <datalist id="rls-col-options">
                  {(selectedDataset?.columns ?? []).map((c) => (
                    <option key={c} value={c} />
                  ))}
                </datalist>
              </div>
              <div>
                <label className="mb-1 block text-[12px] font-semibold text-cb-text-2">
                  操作符
                </label>
                <select
                  value={op}
                  onChange={(e) => setOp(e.target.value as RLSOperator)}
                  className="w-full rounded-lg border border-cb-border-strong bg-cb-surface px-3 py-2 font-mono text-[12px] outline-none"
                >
                  <option value="in">in</option>
                  <option value="eq">eq</option>
                  <option value="not_in">not_in</option>
                  <option value="neq">neq</option>
                  <option value="gt">gt</option>
                  <option value="gte">gte</option>
                  <option value="lt">lt</option>
                  <option value="lte">lte</option>
                </select>
              </div>
            </div>
            <div className="grid grid-cols-2 gap-3">
              <div>
                <label className="mb-1 block text-[12px] font-semibold text-cb-text-2">
                  绑定用户属性键 (attr_key)
                </label>
                <input
                  required
                  value={attrKey}
                  onChange={(e) => setAttrKey(e.target.value)}
                  placeholder="region"
                  className="w-full rounded-lg border border-cb-border-strong px-3 py-2 font-mono text-[12px] outline-none"
                />
              </div>
              <div>
                <label className="mb-1 block text-[12px] font-semibold text-cb-text-2">
                  优先级
                </label>
                <input
                  type="number"
                  min={1}
                  max={10000}
                  value={priority}
                  onChange={(e) => setPriority(Number(e.target.value))}
                  className="w-full rounded-lg border border-cb-border-strong px-3 py-2 text-[12px] outline-none"
                />
              </div>
            </div>
            <div className="grid grid-cols-2 gap-3">
              <div>
                <label className="mb-1 block text-[12px] font-semibold text-cb-text-2">
                  作用范围
                </label>
                <select
                  value={subjectType}
                  onChange={(e) => {
                    const next = e.target.value as GovernanceSubjectType;
                    setSubjectType(next);
                    if (next === "all") setSubjectId("");
                    else if (next === "role") setSubjectId(roles[0]?.id ?? "");
                    else setSubjectId(users[0]?.id ?? "");
                  }}
                  className="w-full rounded-lg border border-cb-border-strong bg-cb-surface px-3 py-2 text-[12px] outline-none"
                >
                  <option value="all">全部用户 (all)</option>
                  <option value="role">指定角色 (role)</option>
                  <option value="user">指定用户 (user)</option>
                </select>
              </div>
              {subjectType !== "all" && (
                <div>
                  <label className="mb-1 block text-[12px] font-semibold text-cb-text-2">
                    选择对象
                  </label>
                  <select
                    required
                    value={subjectId}
                    onChange={(e) => setSubjectId(e.target.value)}
                    className="w-full rounded-lg border border-cb-border-strong bg-cb-surface px-3 py-2 text-[12px] outline-none"
                  >
                    {(subjectType === "role"
                      ? roles.map((r) => ({ id: r.id, label: r.name }))
                      : users.map((u) => ({
                          id: u.id,
                          label: `${u.display_name} (${u.username})`,
                        }))
                    ).map((opt) => (
                      <option key={opt.id} value={opt.id}>
                        {opt.label}
                      </option>
                    ))}
                  </select>
                </div>
              )}
            </div>
            <label className="flex items-center gap-2 text-[12px] text-cb-text-2">
              <input
                type="checkbox"
                checked={bypassAdmin}
                onChange={(e) => setBypassAdmin(e.target.checked)}
              />
              管理员角色（admin）豁免此行级过滤
            </label>
            <div>
              <label className="mb-1 block text-[12px] font-semibold text-cb-text-2">
                说明
              </label>
              <textarea
                rows={2}
                value={description}
                onChange={(e) => setDescription(e.target.value)}
                className="w-full rounded-lg border border-cb-border-strong px-3 py-2 text-[12px] outline-none"
              />
            </div>
            {errMsg && (
              <div className="rounded-lg border border-cb-rose-border bg-cb-rose-bg px-3 py-2 text-[12px] text-cb-rose">
                {errMsg}
              </div>
            )}
            <div className="flex justify-end gap-2 border-t border-cb-border pt-4">
              <Button type="button" variant="outline" onClick={() => setOpen(false)}>
                取消
              </Button>
              <Button type="submit" disabled={saving}>
                {saving ? "保存中..." : "保存策略"}
              </Button>
            </div>
          </form>
        </SheetContent>
      </Sheet>
    </div>
  );
}

interface CLSTabProps {
  policies: CLSPolicyItem[];
  datasets: GovernanceDatasetOption[];
  roles: GovernanceRoleItem[];
  users: GovernanceUserItem[];
  onReload: () => void;
}

export function CLSPoliciesTab({
  policies,
  datasets,
  roles,
  users,
  onReload,
}: CLSTabProps) {
  const { toast, canViewDevTrace } = useApp();
  const [open, setOpen] = React.useState(false);
  const [editing, setEditing] = React.useState<CLSPolicyItem | null>(null);
  const [datasetId, setDatasetId] = React.useState("");
  const [columnName, setColumnName] = React.useState("customer_phone");
  const [subjectType, setSubjectType] =
    React.useState<GovernanceSubjectType>("role");
  const [subjectId, setSubjectId] = React.useState("");
  const [action, setAction] = React.useState<CLSAction>("mask_partial");
  const [prefix, setPrefix] = React.useState(3);
  const [suffix, setSuffix] = React.useState(4);
  const [maskToken, setMaskToken] = React.useState("****");
  const [saving, setSaving] = React.useState(false);
  const [errMsg, setErrMsg] = React.useState<string | null>(null);

  const selectedDataset = datasets.find((d) => d.id === datasetId);

  const openCreate = () => {
    setEditing(null);
    setDatasetId(datasets[0]?.id ?? "");
    setColumnName("customer_phone");
    setSubjectType("role");
    setSubjectId(roles.find((r) => r.name === "analyst")?.id ?? roles[0]?.id ?? "");
    setAction("mask_partial");
    setPrefix(3);
    setSuffix(4);
    setMaskToken("****");
    setErrMsg(null);
    setOpen(true);
  };

  const openEdit = (p: CLSPolicyItem) => {
    const cfg = p.mask_config_json ?? {};
    setEditing(p);
    setDatasetId(p.dataset_id);
    setColumnName(p.column_name);
    setSubjectType(p.subject_type);
    setSubjectId(p.subject_id ?? "");
    setAction(p.action);
    setPrefix(Number(cfg.prefix ?? 3));
    setSuffix(Number(cfg.suffix ?? 4));
    setMaskToken(String(cfg.mask ?? "****"));
    setErrMsg(null);
    setOpen(true);
  };

  const handleSave = async (e: React.FormEvent) => {
    e.preventDefault();
    if (USE_MOCK) {
      toast("演示模式已模拟保存 CLS 策略");
      setOpen(false);
      return;
    }
    setSaving(true);
    setErrMsg(null);
    try {
      const mask_config = {
        prefix: Number(prefix),
        suffix: Number(suffix),
        mask: maskToken || "****",
      };
      if (editing) {
        await api.updateCLSPolicy(editing.id, {
          column_name: columnName.trim(),
          subject_type: subjectType,
          subject_id: subjectType === "all" ? null : subjectId,
          action,
          mask_config,
        });
        toast(`已更新列级策略「${columnName.trim()}」`);
      } else {
        await api.createCLSPolicy({
          dataset_id: datasetId,
          column_name: columnName.trim(),
          subject_type: subjectType,
          subject_id: subjectType === "all" ? null : subjectId,
          action,
          mask_config,
          is_active: true,
        });
        toast(`已创建列级策略「${columnName.trim()}」`);
      }
      setOpen(false);
      onReload();
    } catch (err) {
      setErrMsg(
        formatSafeErrorForUser(err, canViewDevTrace, "保存 CLS 策略失败，请检查列名格式。")
      );
    } finally {
      setSaving(false);
    }
  };

  const handleToggle = async (p: CLSPolicyItem) => {
    if (USE_MOCK) return;
    try {
      await api.updateCLSPolicy(p.id, { is_active: !p.is_active });
      toast(p.is_active ? "已停用 CLS 策略" : "已启用 CLS 策略");
      onReload();
    } catch (err) {
      toast(formatSafeErrorForUser(err, canViewDevTrace, "切换状态失败。"));
    }
  };

  const handleDelete = async (p: CLSPolicyItem) => {
    if (USE_MOCK) return;
    try {
      await api.deleteCLSPolicy(p.id);
      toast("已删除 CLS 策略");
      onReload();
    } catch (err) {
      toast(formatSafeErrorForUser(err, canViewDevTrace, "删除失败。"));
    }
  };

  const actionBadge = (act: CLSAction) => {
    if (act === "deny") return <TrustBadge variant="rose">禁访 (deny)</TrustBadge>;
    if (act === "mask_hash")
      return <TrustBadge variant="amber">哈希 (mask_hash)</TrustBadge>;
    if (act === "mask_partial")
      return <TrustBadge variant="indigo">掩码 (mask_partial)</TrustBadge>;
    return <TrustBadge variant="emerald">明文 (allow)</TrustBadge>;
  };

  return (
    <div className="rounded-[14px] border border-cb-border bg-cb-surface p-4 shadow-cb-xs">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <div>
          <div className="text-[14px] font-semibold text-cb-text">
            列级权限策略（CLS · 掩码 / 哈希 / 禁访）
          </div>
          <p className="mt-0.5 text-[12px] text-cb-text-3">
            多条规则命中同一列时按最严级别生效（Fail-Closed：<code className="font-mono">deny &gt; mask_hash &gt; mask_partial &gt; allow</code>）。
          </p>
        </div>
        <Button size="sm" onClick={openCreate}>
          <Plus className="h-3.5 w-3.5" />
          新增 CLS 策略
        </Button>
      </div>

      <div className="overflow-x-auto rounded-lg border border-cb-border">
        <table className="w-full border-collapse text-[12.5px]">
          <thead>
            <tr className="bg-cb-bg text-left text-cb-text-3">
              <th className="px-3 py-2 font-semibold">数据集</th>
              <th className="px-3 py-2 font-semibold">列名</th>
              <th className="px-3 py-2 font-semibold">作用对象</th>
              <th className="px-3 py-2 font-semibold">策略动作</th>
              <th className="px-3 py-2 text-center font-semibold">启用</th>
              <th className="px-3 py-2 text-right font-semibold">操作</th>
            </tr>
          </thead>
          <tbody>
            {policies.length === 0 ? (
              <tr>
                <td colSpan={6} className="px-3 py-8 text-center text-cb-text-3">
                  暂无 CLS 策略
                </td>
              </tr>
            ) : (
              policies.map((p) => (
                <tr key={p.id} className="border-t border-slate-100 hover:bg-[#F8FAFF]">
                  <td className="px-3 py-2.5">
                    <div className="text-cb-text-2">{p.dataset_name}</div>
                    <div className="font-mono text-[11px] text-cb-text-4">
                      {p.dataset_code}
                    </div>
                  </td>
                  <td className="px-3 py-2.5 font-mono text-[12px] font-semibold text-cb-text">
                    {p.column_name}
                  </td>
                  <td className="px-3 py-2.5">
                    <TrustBadge variant="slate">
                      {p.subject_type}: {p.subject_name}
                    </TrustBadge>
                  </td>
                  <td className="px-3 py-2.5">{actionBadge(p.action)}</td>
                  <td className="px-3 py-2.5 text-center">
                    <Switch
                      checked={p.is_active}
                      onCheckedChange={() => handleToggle(p)}
                      aria-label={`切换 ${p.column_name}`}
                    />
                  </td>
                  <td className="px-3 py-2.5 text-right">
                    <div className="inline-flex gap-1.5">
                      <Button variant="outline" size="xs" onClick={() => openEdit(p)}>
                        编辑
                      </Button>
                      <Button variant="outline" size="xs" onClick={() => handleDelete(p)}>
                        <Trash2 className="h-3 w-3" />
                      </Button>
                    </div>
                  </td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>

      <Sheet open={open} onOpenChange={setOpen}>
        <SheetContent widthClass="w-[440px]">
          <SheetHeader>
            <SheetTitle className="text-[15px] font-bold text-cb-text">
              {editing ? `编辑 CLS：${editing.column_name}` : "新增列级权限 (CLS)"}
            </SheetTitle>
          </SheetHeader>
          <form onSubmit={handleSave} className="space-y-4 overflow-y-auto p-5">
            <div>
              <label className="mb-1 block text-[12px] font-semibold text-cb-text-2">
                目标数据集
              </label>
              <select
                required
                disabled={Boolean(editing)}
                value={datasetId}
                onChange={(e) => setDatasetId(e.target.value)}
                className="w-full rounded-lg border border-cb-border-strong bg-cb-surface px-3 py-2 text-[12.5px] outline-none disabled:bg-cb-bg"
              >
                {datasets.map((d) => (
                  <option key={d.id} value={d.id}>
                    {d.name} ({d.source_table})
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label className="mb-1 block text-[12px] font-semibold text-cb-text-2">
                列名 (严格 SQL 标识符)
              </label>
              <input
                required
                list="cls-col-options"
                value={columnName}
                onChange={(e) => setColumnName(e.target.value)}
                className="w-full rounded-lg border border-cb-border-strong px-3 py-2 font-mono text-[12px] outline-none"
              />
              <datalist id="cls-col-options">
                {(selectedDataset?.columns ?? []).map((c) => (
                  <option key={c} value={c} />
                ))}
              </datalist>
            </div>
            <div className="grid grid-cols-2 gap-3">
              <div>
                <label className="mb-1 block text-[12px] font-semibold text-cb-text-2">
                  作用范围
                </label>
                <select
                  value={subjectType}
                  onChange={(e) => {
                    const next = e.target.value as GovernanceSubjectType;
                    setSubjectType(next);
                    if (next === "all") setSubjectId("");
                    else if (next === "role") setSubjectId(roles[0]?.id ?? "");
                    else setSubjectId(users[0]?.id ?? "");
                  }}
                  className="w-full rounded-lg border border-cb-border-strong bg-cb-surface px-3 py-2 text-[12px] outline-none"
                >
                  <option value="role">指定角色 (role)</option>
                  <option value="user">指定用户 (user)</option>
                  <option value="all">全部用户 (all)</option>
                </select>
              </div>
              {subjectType !== "all" && (
                <div>
                  <label className="mb-1 block text-[12px] font-semibold text-cb-text-2">
                    选择对象
                  </label>
                  <select
                    required
                    value={subjectId}
                    onChange={(e) => setSubjectId(e.target.value)}
                    className="w-full rounded-lg border border-cb-border-strong bg-cb-surface px-3 py-2 text-[12px] outline-none"
                  >
                    {(subjectType === "role"
                      ? roles.map((r) => ({ id: r.id, label: r.name }))
                      : users.map((u) => ({
                          id: u.id,
                          label: `${u.display_name} (${u.username})`,
                        }))
                    ).map((opt) => (
                      <option key={opt.id} value={opt.id}>
                        {opt.label}
                      </option>
                    ))}
                  </select>
                </div>
              )}
            </div>
            <div>
              <label className="mb-1 block text-[12px] font-semibold text-cb-text-2">
                脱敏 / 管控动作
              </label>
              <select
                value={action}
                onChange={(e) => setAction(e.target.value as CLSAction)}
                className="w-full rounded-lg border border-cb-border-strong bg-cb-surface px-3 py-2 text-[12.5px] outline-none"
              >
                <option value="mask_partial">部分掩码 (mask_partial)</option>
                <option value="mask_hash">MD5 哈希 (mask_hash)</option>
                <option value="deny">禁访拦截 (deny)</option>
                <option value="allow">明文允许 (allow)</option>
              </select>
            </div>
            {action === "mask_partial" && (
              <div className="grid grid-cols-3 gap-2">
                <div>
                  <label className="mb-1 block text-[11px] font-semibold text-cb-text-2">
                    前缀保留
                  </label>
                  <input
                    type="number"
                    min={0}
                    max={8}
                    value={prefix}
                    onChange={(e) => setPrefix(Number(e.target.value))}
                    className="w-full rounded-lg border border-cb-border-strong px-2 py-1.5 text-[12px]"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-[11px] font-semibold text-cb-text-2">
                    后缀保留
                  </label>
                  <input
                    type="number"
                    min={0}
                    max={8}
                    value={suffix}
                    onChange={(e) => setSuffix(Number(e.target.value))}
                    className="w-full rounded-lg border border-cb-border-strong px-2 py-1.5 text-[12px]"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-[11px] font-semibold text-cb-text-2">
                    掩码符
                  </label>
                  <input
                    value={maskToken}
                    onChange={(e) => setMaskToken(e.target.value)}
                    maxLength={12}
                    className="w-full rounded-lg border border-cb-border-strong px-2 py-1.5 font-mono text-[12px]"
                  />
                </div>
              </div>
            )}
            {errMsg && (
              <div className="rounded-lg border border-cb-rose-border bg-cb-rose-bg px-3 py-2 text-[12px] text-cb-rose">
                {errMsg}
              </div>
            )}
            <div className="flex justify-end gap-2 border-t border-cb-border pt-4">
              <Button type="button" variant="outline" onClick={() => setOpen(false)}>
                取消
              </Button>
              <Button type="submit" disabled={saving}>
                {saving ? "保存中..." : "保存策略"}
              </Button>
            </div>
          </form>
        </SheetContent>
      </Sheet>
    </div>
  );
}
