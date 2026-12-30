"use client";

import * as React from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import {
  ArrowLeftRight,
  Building2,
  CheckCircle2,
  Database,
  Layers,
  Loader2,
  PauseCircle,
  Pencil,
  PlayCircle,
  Plus,
  Search,
  ShieldOff,
  Users,
} from "lucide-react";
import { useApp } from "@/components/providers/app-provider";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog-sheet";
import { TrustBadge } from "@/components/shared/trust-badge";
import {
  api,
  ApiError,
  getSessionEpoch,
  isAbortError,
  USE_MOCK,
} from "@/lib/api";
import { formatSafeErrorForUser, isSuperAdminUser } from "@/lib/authz";
import type {
  TenantItem,
  TenantPlan,
  TenantQuota,
} from "@/types/contracts";

function statusBadge(status: string) {
  if (status === "active") {
    return <TrustBadge variant="emerald">运行中</TrustBadge>;
  }
  if (status === "suspended") {
    return <TrustBadge variant="rose">已停用</TrustBadge>;
  }
  return <TrustBadge variant="slate">{status}</TrustBadge>;
}

function planLabel(plan: string): string {
  if (plan === "enterprise") return "企业版";
  if (plan === "custom") return "定制版";
  return "标准版";
}

function parseOptionalPositiveInt(raw: string): number | undefined {
  const s = raw.trim();
  if (!s) return undefined;
  const n = Number(s);
  if (!Number.isInteger(n) || n < 1 || n > 100000) {
    throw new Error("配额上限需为 1~100000 之间的正整数（留空表示不限制）");
  }
  return n;
}

export default function TenantsPage() {
  const router = useRouter();
  const {
    user,
    canViewDevTrace,
    activeTenant,
    switchActiveTenant,
    refreshManagedTenants,
    refreshCurrentUser,
    toast,
  } = useApp();
  const isSuperAdmin = isSuperAdminUser(user);

  const [tenants, setTenants] = React.useState<TenantItem[]>([]);
  const [loading, setLoading] = React.useState(true);
  const [error, setError] = React.useState<string | null>(null);
  const [reloadTick, setReloadTick] = React.useState(0);

  // Filters
  const [keyword, setKeyword] = React.useState("");
  const [statusFilter, setStatusFilter] = React.useState<
    "all" | "active" | "suspended"
  >("all");

  // Create Tenant Dialog state
  const [createOpen, setCreateOpen] = React.useState(false);
  const [code, setCode] = React.useState("");
  const [name, setName] = React.useState("");
  const [plan, setPlan] = React.useState<TenantPlan>("standard");
  const [maxUsers, setMaxUsers] = React.useState("");
  const [maxDatasources, setMaxDatasources] = React.useState("");
  const [maxFiles, setMaxFiles] = React.useState("");
  const [adminUsername, setAdminUsername] = React.useState("");
  const [adminEmail, setAdminEmail] = React.useState("");
  const [adminDisplayName, setAdminDisplayName] = React.useState("");
  const [adminPassword, setAdminPassword] = React.useState("");
  const [createSaving, setCreateSaving] = React.useState(false);
  const [createError, setCreateError] = React.useState<string | null>(null);

  // Edit Tenant Dialog state
  const [editing, setEditing] = React.useState<TenantItem | null>(null);
  const [editName, setEditName] = React.useState("");
  const [editPlan, setEditPlan] = React.useState<TenantPlan>("standard");
  const [editMaxUsers, setEditMaxUsers] = React.useState("");
  const [editMaxDatasources, setEditMaxDatasources] = React.useState("");
  const [editMaxFiles, setEditMaxFiles] = React.useState("");
  const [editSaving, setEditSaving] = React.useState(false);
  const [editError, setEditError] = React.useState<string | null>(null);

  // Suspend Confirmation Dialog state
  const [suspendTarget, setSuspendTarget] = React.useState<TenantItem | null>(
    null
  );
  const [suspendReason, setSuspendReason] = React.useState("");
  const [actionBusyId, setActionBusyId] = React.useState<string | null>(null);

  React.useEffect(() => {
    if (!isSuperAdmin) {
      setLoading(false);
      return;
    }
    let cancelled = false;
    const reqEpoch = getSessionEpoch();
    const controller = new AbortController();
    setLoading(true);
    setError(null);
    api
      .getPlatformTenants({
        keyword: keyword.trim() || undefined,
        status: statusFilter === "all" ? undefined : statusFilter,
        page_size: 100,
        signal: controller.signal,
      })
      .then((resp) => {
        if (cancelled || reqEpoch !== getSessionEpoch()) return;
        setTenants(resp.items);
      })
      .catch((err) => {
        if (
          cancelled ||
          reqEpoch !== getSessionEpoch() ||
          isAbortError(err)
        ) {
          return;
        }
        setError(
          formatSafeErrorForUser(
            err,
            canViewDevTrace,
            "加载租户列表失败，请稍后重试。"
          )
        );
      })
      .finally(() => {
        if (!cancelled && reqEpoch === getSessionEpoch()) setLoading(false);
      });
    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [canViewDevTrace, isSuperAdmin, keyword, reloadTick, statusFilter, user?.id]);

  if (!isSuperAdmin) {
    return (
      <div className="flex flex-1 items-center justify-center p-6">
        <div className="max-w-[460px] rounded-2xl border border-cb-border bg-cb-surface p-8 text-center shadow-cb-sm">
          <div className="mx-auto mb-3 grid h-12 w-12 place-items-center rounded-full bg-amber-50 text-amber-600">
            <ShieldOff className="h-6 w-6" />
          </div>
          <h1 className="text-[17px] font-bold text-cb-text">
            无权限访问平台租户管理
          </h1>
          <p className="mt-2 text-[13px] leading-relaxed text-cb-text-3">
            当前账号（{user?.display_name ?? "未登录"}，角色：
            {(user?.roles ?? []).join(", ") || "无"}）不是平台超级管理员（super_admin）。
            租户开通、配额配置与启停治理仅限平台超管操作。
          </p>
          <div className="mt-5 flex justify-center gap-2">
            <Button asChild size="sm">
              <Link href="/">返回智能问数</Link>
            </Button>
            <Button asChild variant="outline" size="sm">
              <Link href="/login">切换平台超管账号</Link>
            </Button>
          </div>
        </div>
      </div>
    );
  }

  const openCreateDialog = () => {
    setCode("");
    setName("");
    setPlan("standard");
    setMaxUsers("");
    setMaxDatasources("");
    setMaxFiles("");
    setAdminUsername("");
    setAdminEmail("");
    setAdminDisplayName("");
    setAdminPassword("");
    setCreateError(null);
    setCreateOpen(true);
  };

  const openEditDialog = (t: TenantItem) => {
    setEditing(t);
    setEditName(t.name);
    setEditPlan(
      t.plan === "enterprise" || t.plan === "custom" ? t.plan : "standard"
    );
    setEditMaxUsers(
      t.quota_json?.max_users !== undefined ? String(t.quota_json.max_users) : ""
    );
    setEditMaxDatasources(
      t.quota_json?.max_datasources !== undefined
        ? String(t.quota_json.max_datasources)
        : ""
    );
    setEditMaxFiles(
      t.quota_json?.max_files !== undefined ? String(t.quota_json.max_files) : ""
    );
    setEditError(null);
  };

  const handleCreateSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setCreateError(null);
    if (USE_MOCK) {
      toast("当前为演示 Mock 模式，连接 LIVE 后端后可真实开通租户");
      setCreateOpen(false);
      return;
    }

    let quota: TenantQuota = {};
    try {
      const mu = parseOptionalPositiveInt(maxUsers);
      const md = parseOptionalPositiveInt(maxDatasources);
      const mf = parseOptionalPositiveInt(maxFiles);
      quota = {
        ...(mu !== undefined ? { max_users: mu } : {}),
        ...(md !== undefined ? { max_datasources: md } : {}),
        ...(mf !== undefined ? { max_files: mf } : {}),
      };
    } catch (err) {
      setCreateError(err instanceof Error ? err.message : "配额参数无效");
      return;
    }

    setCreateSaving(true);
    try {
      const res = await api.createPlatformTenant({
        code: code.trim().toLowerCase(),
        name: name.trim(),
        plan,
        quota_json: quota,
        initial_admin: {
          username: adminUsername.trim(),
          email: adminEmail.trim().toLowerCase(),
          display_name: adminDisplayName.trim(),
          password: adminPassword,
        },
      });
      setCreateOpen(false);
      setReloadTick((t) => t + 1);
      await Promise.all([refreshManagedTenants(), refreshCurrentUser()]);
      toast(
        `租户「${res.tenant.name}」已开通，初始管理员 ${res.initial_admin_username} 已就绪`
      );
    } catch (err) {
      if (err instanceof ApiError && err.code === "TENANT_CODE_CONFLICT") {
        setCreateError("该租户编码已存在，请更换。");
      } else if (err instanceof ApiError && err.code === "USER_ALREADY_EXISTS") {
        setCreateError("初始管理员用户名或邮箱已在全局被占用，请更换。");
      } else {
        setCreateError(
          formatSafeErrorForUser(err, canViewDevTrace, "创建租户失败，请检查表单。")
        );
      }
    } finally {
      setCreateSaving(false);
    }
  };

  const handleEditSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!editing) return;
    setEditError(null);
    if (USE_MOCK) {
      toast("当前为演示 Mock 模式，未写入服务端");
      setEditing(null);
      return;
    }

    let quota: TenantQuota = {};
    try {
      const mu = parseOptionalPositiveInt(editMaxUsers);
      const md = parseOptionalPositiveInt(editMaxDatasources);
      const mf = parseOptionalPositiveInt(editMaxFiles);
      quota = {
        ...(mu !== undefined ? { max_users: mu } : {}),
        ...(md !== undefined ? { max_datasources: md } : {}),
        ...(mf !== undefined ? { max_files: mf } : {}),
      };
    } catch (err) {
      setEditError(err instanceof Error ? err.message : "配额参数无效");
      return;
    }

    setEditSaving(true);
    try {
      await api.updatePlatformTenant(editing.id, {
        name: editName.trim(),
        plan: editPlan,
        quota_json: quota,
      });
      setEditing(null);
      setReloadTick((t) => t + 1);
      await refreshManagedTenants();
      toast(`已更新租户「${editName.trim()}」配置`);
    } catch (err) {
      setEditError(
        formatSafeErrorForUser(err, canViewDevTrace, "保存租户配置失败。")
      );
    } finally {
      setEditSaving(false);
    }
  };

  const handleConfirmSuspend = async () => {
    if (!suspendTarget) return;
    if (USE_MOCK) {
      toast("当前为演示 Mock 模式");
      setSuspendTarget(null);
      return;
    }
    setActionBusyId(suspendTarget.id);
    try {
      const res = await api.suspendPlatformTenant(
        suspendTarget.id,
        suspendReason.trim() || undefined
      );
      if (activeTenant?.id === suspendTarget.id) {
        await switchActiveTenant(null);
      }
      setSuspendTarget(null);
      setSuspendReason("");
      setReloadTick((t) => t + 1);
      await Promise.all([refreshManagedTenants(), refreshCurrentUser()]);
      toast(
        `租户「${res.tenant.name}」已停用，已即时吊销 ${res.revoked_sessions} 个活跃会话`
      );
    } catch (err) {
      toast(
        formatSafeErrorForUser(err, canViewDevTrace, "停用租户失败，请稍后重试。")
      );
    } finally {
      setActionBusyId(null);
    }
  };

  const handleActivate = async (t: TenantItem) => {
    if (USE_MOCK) {
      toast("当前为演示 Mock 模式");
      return;
    }
    setActionBusyId(t.id);
    try {
      await api.activatePlatformTenant(t.id);
      setReloadTick((tick) => tick + 1);
      await Promise.all([refreshManagedTenants(), refreshCurrentUser()]);
      toast(`租户「${t.name}」已恢复启用`);
    } catch (err) {
      toast(
        formatSafeErrorForUser(err, canViewDevTrace, "恢复租户失败，请稍后重试。")
      );
    } finally {
      setActionBusyId(null);
    }
  };

  const handleEnterTenant = async (t: TenantItem) => {
    try {
      await switchActiveTenant({ id: t.id, code: t.code, name: t.name });
      toast(`已切换至租户「${t.name}」管理视角`);
      router.push("/users");
    } catch (err) {
      toast(
        formatSafeErrorForUser(
          err,
          canViewDevTrace,
          "切换租户视角失败，已恢复原租户状态。"
        )
      );
    }
  };

  return (
    <div className="flex-1 overflow-y-auto px-5 py-5 sm:px-6">
      <div className="mx-auto max-w-[1280px] space-y-4">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <h1 className="flex items-center gap-2 text-[19px] font-bold tracking-tight text-cb-text">
              <Building2 className="h-5 w-5 text-cb-primary" />
              平台租户管理
            </h1>
            <p className="mt-1 text-[13px] text-cb-text-3">
              统一开通与治理多租户 SaaS 空间；各租户的数据源、语义层、用户权限、对话与审计链路均物理/逻辑隔离，停用将即时吊销该租户全部在线会话。
            </p>
          </div>
          <Button size="sm" onClick={openCreateDialog}>
            <Plus className="h-3.5 w-3.5" />
            开通新租户
          </Button>
        </div>

        {/* Filters */}
        <div className="flex flex-wrap items-center gap-2 rounded-xl border border-cb-border bg-cb-surface p-3 shadow-cb-sm">
          <div className="relative min-w-[220px] flex-1">
            <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-cb-text-4" />
            <input
              type="text"
              value={keyword}
              onChange={(e) => setKeyword(e.target.value)}
              placeholder="按租户名称或编码搜索..."
              className="w-full rounded-lg border border-cb-border-strong bg-cb-bg py-1.5 pl-8 pr-3 text-[12.5px] outline-none focus:border-cb-primary"
            />
          </div>
          <div className="flex items-center gap-1 rounded-lg border border-cb-border bg-cb-bg p-0.5 text-[12px]">
            {(
              [
                { value: "all", label: "全部状态" },
                { value: "active", label: "运行中" },
                { value: "suspended", label: "已停用" },
              ] as const
            ).map((opt) => (
              <button
                key={opt.value}
                type="button"
                onClick={() => setStatusFilter(opt.value)}
                className={
                  statusFilter === opt.value
                    ? "rounded-md bg-cb-surface px-2.5 py-1 font-semibold text-cb-primary shadow-sm"
                    : "rounded-md px-2.5 py-1 text-cb-text-3 hover:text-cb-text"
                }
              >
                {opt.label}
              </button>
            ))}
          </div>
        </div>

        {error && (
          <div className="rounded-lg border border-cb-rose-border bg-cb-rose-bg p-4 text-[12.5px] text-rose-900">
            无法加载租户列表：{error}
          </div>
        )}

        {loading ? (
          <div className="flex items-center justify-center gap-2 rounded-xl border border-cb-border bg-cb-surface py-16 text-[13px] text-cb-text-3">
            <Loader2 className="h-4 w-4 animate-spin text-cb-primary" />
            正在加载租户列表...
          </div>
        ) : tenants.length === 0 ? (
          <div className="rounded-xl border border-cb-border bg-cb-surface py-14 text-center text-[13px] text-cb-text-3">
            暂无符合条件的租户记录
          </div>
        ) : (
          <div className="overflow-x-auto rounded-xl border border-cb-border bg-cb-surface shadow-cb-sm">
            <table className="w-full min-w-[820px] border-collapse text-left text-[12.5px]">
              <thead>
                <tr className="border-b border-cb-border bg-cb-bg/70 text-[11.5px] font-semibold text-cb-text-3">
                  <th className="px-4 py-2.5">租户名称 / 编码</th>
                  <th className="px-4 py-2.5">状态 / 套餐</th>
                  <th className="px-4 py-2.5">资源用量（含配额）</th>
                  <th className="px-4 py-2.5">创建时间</th>
                  <th className="px-4 py-2.5 text-right">操作</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-cb-border">
                {tenants.map((t) => {
                  const isCurrent = activeTenant?.id === t.id;
                  const busy = actionBusyId === t.id;
                  return (
                    <tr
                      key={t.id}
                      className="transition hover:bg-cb-bg/60"
                    >
                      <td className="px-4 py-3">
                        <div className="flex items-center gap-2">
                          <span className="font-semibold text-cb-text">
                            {t.name}
                          </span>
                          {t.is_default && (
                            <TrustBadge variant="indigo">默认平台</TrustBadge>
                          )}
                          {isCurrent && (
                            <span className="inline-flex items-center gap-1 rounded bg-emerald-50 px-1.5 py-0.5 text-[10.5px] font-semibold text-emerald-700">
                              <CheckCircle2 className="h-3 w-3" />
                              当前视角
                            </span>
                          )}
                        </div>
                        <div className="mt-0.5 font-mono text-[11px] text-cb-text-4">
                          {t.code} · {t.id}
                        </div>
                      </td>
                      <td className="px-4 py-3">
                        <div className="flex items-center gap-1.5">
                          {statusBadge(t.status)}
                          <TrustBadge variant="slate">
                            {planLabel(t.plan)}
                          </TrustBadge>
                        </div>
                      </td>
                      <td className="px-4 py-3">
                        <div className="flex flex-wrap items-center gap-3 text-[12px] text-cb-text-2">
                          <span className="inline-flex items-center gap-1">
                            <Users className="h-3.5 w-3.5 text-cb-text-4" />
                            用户 {t.user_count}
                            {t.quota_json?.max_users
                              ? ` / ${t.quota_json.max_users}`
                              : ""}
                          </span>
                          <span className="inline-flex items-center gap-1">
                            <Database className="h-3.5 w-3.5 text-cb-text-4" />
                            数据源 {t.datasource_count}
                            {t.quota_json?.max_datasources
                              ? ` / ${t.quota_json.max_datasources}`
                              : ""}
                          </span>
                          <span className="inline-flex items-center gap-1">
                            <Layers className="h-3.5 w-3.5 text-cb-text-4" />
                            主题域 {t.domain_count}
                          </span>
                        </div>
                      </td>
                      <td className="px-4 py-3 font-mono text-[11.5px] text-cb-text-3">
                        {new Date(t.created_at).toLocaleString("zh-CN")}
                      </td>
                      <td className="px-4 py-3 text-right">
                        <div className="inline-flex items-center gap-1.5">
                          <Button
                            variant="outline"
                            size="sm"
                            onClick={() => handleEnterTenant(t)}
                            disabled={t.status !== "active" && !t.is_default}
                            title="以平台超管身份切换至该租户上下文管理用户与资产"
                          >
                            <ArrowLeftRight className="h-3.5 w-3.5" />
                            进入代管
                          </Button>
                          <Button
                            variant="outline"
                            size="sm"
                            onClick={() => openEditDialog(t)}
                          >
                            <Pencil className="h-3.5 w-3.5" />
                            配额
                          </Button>
                          {!t.is_default &&
                            (t.status === "active" ? (
                              <Button
                                variant="outline"
                                size="sm"
                                disabled={busy}
                                onClick={() => {
                                  setSuspendTarget(t);
                                  setSuspendReason("");
                                }}
                                className="border-rose-200 text-rose-700 hover:bg-rose-50"
                              >
                                <PauseCircle className="h-3.5 w-3.5" />
                                停用
                              </Button>
                            ) : (
                              <Button
                                variant="outline"
                                size="sm"
                                disabled={busy}
                                onClick={() => void handleActivate(t)}
                                className="border-emerald-200 text-emerald-700 hover:bg-emerald-50"
                              >
                                <PlayCircle className="h-3.5 w-3.5" />
                                恢复
                              </Button>
                            ))}
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>

      {/* Create Tenant Dialog */}
      <Dialog open={createOpen} onOpenChange={setCreateOpen}>
        <DialogContent widthClass="w-[540px]">
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2 text-[15px] font-bold text-cb-text">
              <Building2 className="h-4 w-4 text-cb-primary" />
              开通新租户（含初始租户管理员）
            </DialogTitle>
          </DialogHeader>
          <form
            onSubmit={handleCreateSubmit}
            className="space-y-3.5 overflow-y-auto p-5 text-[12.5px]"
          >
            {createError && (
              <div className="rounded-lg border border-cb-rose-border bg-cb-rose-bg px-3 py-2 text-rose-900">
                {createError}
              </div>
            )}

            <div className="grid grid-cols-2 gap-3">
              <div>
                <label className="mb-1 block font-semibold text-cb-text-2">
                  租户编码（创建后不可改）
                </label>
                <input
                  required
                  value={code}
                  onChange={(e) => setCode(e.target.value)}
                  placeholder="例如：acme"
                  pattern="[a-z0-9][a-z0-9_\-]{1,63}"
                  className="w-full rounded-lg border border-cb-border-strong px-3 py-1.5 font-mono outline-none focus:border-cb-primary"
                />
              </div>
              <div>
                <label className="mb-1 block font-semibold text-cb-text-2">
                  租户名称
                </label>
                <input
                  required
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  placeholder="例如：Acme 商业分析"
                  className="w-full rounded-lg border border-cb-border-strong px-3 py-1.5 outline-none focus:border-cb-primary"
                />
              </div>
            </div>

            <div className="grid grid-cols-4 gap-2.5">
              <div>
                <label className="mb-1 block font-semibold text-cb-text-2">
                  订阅套餐
                </label>
                <select
                  value={plan}
                  onChange={(e) => setPlan(e.target.value as TenantPlan)}
                  className="w-full rounded-lg border border-cb-border-strong bg-cb-surface px-2.5 py-1.5 outline-none focus:border-cb-primary"
                >
                  <option value="standard">标准版</option>
                  <option value="enterprise">企业版</option>
                  <option value="custom">定制版</option>
                </select>
              </div>
              <div>
                <label className="mb-1 block font-semibold text-cb-text-2">
                  用户上限
                </label>
                <input
                  type="number"
                  min={1}
                  max={100000}
                  value={maxUsers}
                  onChange={(e) => setMaxUsers(e.target.value)}
                  placeholder="不限"
                  className="w-full rounded-lg border border-cb-border-strong px-2.5 py-1.5 outline-none focus:border-cb-primary"
                />
              </div>
              <div>
                <label className="mb-1 block font-semibold text-cb-text-2">
                  数据源上限
                </label>
                <input
                  type="number"
                  min={1}
                  max={100000}
                  value={maxDatasources}
                  onChange={(e) => setMaxDatasources(e.target.value)}
                  placeholder="不限"
                  className="w-full rounded-lg border border-cb-border-strong px-2.5 py-1.5 outline-none focus:border-cb-primary"
                />
              </div>
              <div>
                <label className="mb-1 block font-semibold text-cb-text-2">
                  文件上限
                </label>
                <input
                  type="number"
                  min={1}
                  max={100000}
                  value={maxFiles}
                  onChange={(e) => setMaxFiles(e.target.value)}
                  placeholder="不限"
                  className="w-full rounded-lg border border-cb-border-strong px-2.5 py-1.5 outline-none focus:border-cb-primary"
                />
              </div>
            </div>

            <div className="border-t border-cb-border pt-3">
              <div className="mb-2 text-[12px] font-bold text-cb-text">
                初始租户管理员账号（自动授予 admin 角色，登录无需租户码）
              </div>
              <div className="grid grid-cols-2 gap-3">
                <div>
                  <label className="mb-1 block font-semibold text-cb-text-2">
                    用户名（全局唯一）
                  </label>
                  <input
                    required
                    value={adminUsername}
                    onChange={(e) => setAdminUsername(e.target.value)}
                    placeholder="acme_admin"
                    className="w-full rounded-lg border border-cb-border-strong px-3 py-1.5 font-mono outline-none focus:border-cb-primary"
                  />
                </div>
                <div>
                  <label className="mb-1 block font-semibold text-cb-text-2">
                    显示名称
                  </label>
                  <input
                    required
                    value={adminDisplayName}
                    onChange={(e) => setAdminDisplayName(e.target.value)}
                    placeholder="Acme 管理员"
                    className="w-full rounded-lg border border-cb-border-strong px-3 py-1.5 outline-none focus:border-cb-primary"
                  />
                </div>
                <div>
                  <label className="mb-1 block font-semibold text-cb-text-2">
                    邮箱（全局唯一）
                  </label>
                  <input
                    required
                    type="email"
                    value={adminEmail}
                    onChange={(e) => setAdminEmail(e.target.value)}
                    placeholder="admin@acme.com"
                    className="w-full rounded-lg border border-cb-border-strong px-3 py-1.5 outline-none focus:border-cb-primary"
                  />
                </div>
                <div>
                  <label className="mb-1 block font-semibold text-cb-text-2">
                    初始密码（至少 8 位含字母数字）
                  </label>
                  <input
                    required
                    type="password"
                    minLength={8}
                    value={adminPassword}
                    onChange={(e) => setAdminPassword(e.target.value)}
                    placeholder="至少 8 位密码"
                    className="w-full rounded-lg border border-cb-border-strong px-3 py-1.5 outline-none focus:border-cb-primary"
                  />
                </div>
              </div>
            </div>

            <div className="flex justify-end gap-2 border-t border-cb-border pt-3">
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() => setCreateOpen(false)}
              >
                取消
              </Button>
              <Button type="submit" size="sm" disabled={createSaving}>
                {createSaving && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
                确认开通
              </Button>
            </div>
          </form>
        </DialogContent>
      </Dialog>

      {/* Edit Tenant Dialog */}
      <Dialog
        open={editing !== null}
        onOpenChange={(open) => {
          if (!open) setEditing(null);
        }}
      >
        <DialogContent widthClass="w-[460px]">
          <DialogHeader>
            <DialogTitle className="text-[15px] font-bold text-cb-text">
              编辑租户配额 · {editing?.code}
            </DialogTitle>
          </DialogHeader>
          <form
            onSubmit={handleEditSubmit}
            className="space-y-3.5 p-5 text-[12.5px]"
          >
            {editError && (
              <div className="rounded-lg border border-cb-rose-border bg-cb-rose-bg px-3 py-2 text-rose-900">
                {editError}
              </div>
            )}
            <div>
              <label className="mb-1 block font-semibold text-cb-text-2">
                租户名称
              </label>
              <input
                required
                value={editName}
                onChange={(e) => setEditName(e.target.value)}
                className="w-full rounded-lg border border-cb-border-strong px-3 py-1.5 outline-none focus:border-cb-primary"
              />
            </div>
            <div>
              <label className="mb-1 block font-semibold text-cb-text-2">
                订阅套餐
              </label>
              <select
                value={editPlan}
                onChange={(e) => setEditPlan(e.target.value as TenantPlan)}
                className="w-full rounded-lg border border-cb-border-strong bg-cb-surface px-3 py-1.5 outline-none focus:border-cb-primary"
              >
                <option value="standard">标准版</option>
                <option value="enterprise">企业版</option>
                <option value="custom">定制版</option>
              </select>
            </div>
            <div className="grid grid-cols-3 gap-2.5">
              <div>
                <label className="mb-1 block font-semibold text-cb-text-2">
                  用户上限
                </label>
                <input
                  type="number"
                  min={1}
                  max={100000}
                  value={editMaxUsers}
                  onChange={(e) => setEditMaxUsers(e.target.value)}
                  placeholder="不限"
                  className="w-full rounded-lg border border-cb-border-strong px-2.5 py-1.5 outline-none focus:border-cb-primary"
                />
              </div>
              <div>
                <label className="mb-1 block font-semibold text-cb-text-2">
                  数据源上限
                </label>
                <input
                  type="number"
                  min={1}
                  max={100000}
                  value={editMaxDatasources}
                  onChange={(e) => setEditMaxDatasources(e.target.value)}
                  placeholder="不限"
                  className="w-full rounded-lg border border-cb-border-strong px-2.5 py-1.5 outline-none focus:border-cb-primary"
                />
              </div>
              <div>
                <label className="mb-1 block font-semibold text-cb-text-2">
                  文件上限
                </label>
                <input
                  type="number"
                  min={1}
                  max={100000}
                  value={editMaxFiles}
                  onChange={(e) => setEditMaxFiles(e.target.value)}
                  placeholder="不限"
                  className="w-full rounded-lg border border-cb-border-strong px-2.5 py-1.5 outline-none focus:border-cb-primary"
                />
              </div>
            </div>
            <div className="flex justify-end gap-2 border-t border-cb-border pt-3">
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() => setEditing(null)}
              >
                取消
              </Button>
              <Button type="submit" size="sm" disabled={editSaving}>
                {editSaving && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
                保存配置
              </Button>
            </div>
          </form>
        </DialogContent>
      </Dialog>

      {/* Suspend Confirmation Dialog */}
      <Dialog
        open={suspendTarget !== null}
        onOpenChange={(open) => {
          if (!open) setSuspendTarget(null);
        }}
      >
        <DialogContent widthClass="w-[420px]">
          <DialogHeader>
            <DialogTitle className="text-[15px] font-bold text-rose-800">
              确认停用租户「{suspendTarget?.name}」？
            </DialogTitle>
          </DialogHeader>
          <div className="space-y-3 p-5 text-[12.5px] text-cb-text-2">
            <p className="leading-relaxed">
              停用后，该租户下所有用户的现有 Access Token 与 Refresh Token
              将立即失效，并拒绝新的登录请求（数据完整保留，随时可恢复启用）。
            </p>
            <div>
              <label className="mb-1 block font-semibold text-cb-text-2">
                停用原因（可选）
              </label>
              <input
                value={suspendReason}
                onChange={(e) => setSuspendReason(e.target.value)}
                placeholder="例如：合同到期 / 合规冻结"
                className="w-full rounded-lg border border-cb-border-strong px-3 py-1.5 outline-none focus:border-cb-primary"
              />
            </div>
            <div className="flex justify-end gap-2 pt-2">
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() => setSuspendTarget(null)}
              >
                取消
              </Button>
              <Button
                type="button"
                size="sm"
                disabled={actionBusyId === suspendTarget?.id}
                onClick={() => void handleConfirmSuspend()}
                className="bg-rose-600 text-white hover:bg-rose-700"
              >
                确认停用并吊销会话
              </Button>
            </div>
          </div>
        </DialogContent>
      </Dialog>
    </div>
  );
}
