"use client";

import * as React from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import * as PopoverPrimitive from "@radix-ui/react-popover";
import {
  AlertTriangle,
  Building2,
  ChevronDown,
  Eye,
  EyeOff,
  KeyRound,
  Layers,
  Loader2,
  Lock,
  LogIn,
  LogOut,
  Shield,
  ShieldAlert,
  ShieldCheck,
  Users,
} from "lucide-react";
import { opName } from "@/components/access/model";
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
import { TrustBadge } from "@/components/shared/trust-badge";
import {
  api,
  ApiError,
  getSessionEpoch,
  isAbortError,
  USE_MOCK,
} from "@/lib/api";
import {
  formatActiveRlsBadge,
  formatSafeErrorForUser,
  isAdminUser,
  isSuperAdminUser,
  isViewerOnlyUser,
  roleDisplayLabel,
} from "@/lib/authz";
import { cn } from "@/lib/utils";
import type { MyPermissionsResponse } from "@/types/contracts";

function formatAttrPairs(attrs: Record<string, unknown> | undefined) {
  return Object.entries(attrs ?? {}).map(([k, v]) => ({
    key: k,
    val: Array.isArray(v) ? v.map(String).join("、") : String(v ?? ""),
  }));
}

function getFriendlyPasswordError(err: unknown, canViewDev: boolean): string {
  if (err instanceof ApiError) {
    if (err.code === "INVALID_CURRENT_PASSWORD") {
      return "当前密码不正确，请重新输入。";
    }
    if (err.code === "PASSWORD_UNCHANGED") {
      return "新密码不能与当前密码相同，请更换。";
    }
    if (err.status === 422) {
      return "新密码需至少 8 位，且同时包含字母与数字或符号。";
    }
    if (err.status === 401) {
      return "会话已失效，请重新登录。";
    }
  }
  return formatSafeErrorForUser(err, canViewDev, "修改密码失败，请稍后重试。");
}

function accessLevelBadge(access: "admin" | "manage" | "read") {
  if (access === "admin") {
    return <TrustBadge variant="indigo">管理员</TrustBadge>;
  }
  if (access === "manage") {
    return <TrustBadge variant="emerald">管理</TrustBadge>;
  }
  return <TrustBadge variant="slate">只读</TrustBadge>;
}

function rowScopeBadge(
  status: "unrestricted" | "filtered" | "restricted_missing_attr"
) {
  if (status === "restricted_missing_attr") {
    return <TrustBadge variant="amber">受限保护（缺属性）</TrustBadge>;
  }
  if (status === "filtered") {
    return <TrustBadge variant="indigo">按本人属性过滤</TrustBadge>;
  }
  return <TrustBadge variant="emerald">全量可见</TrustBadge>;
}

export function UserMenu() {
  const router = useRouter();
  const { user, setUser, canViewDevTrace, activeTenant, logout, toast } =
    useApp();

  const [menuOpen, setMenuOpen] = React.useState(false);

  // "My Data Permissions" Drawer state
  const [permOpen, setPermOpen] = React.useState(false);
  const [permData, setPermData] = React.useState<MyPermissionsResponse | null>(
    null
  );
  const [permLoading, setPermLoading] = React.useState(false);
  const [permError, setPermError] = React.useState<string | null>(null);

  // "Change Password" Dialog state
  const [pwOpen, setPwOpen] = React.useState(false);
  const [currentPassword, setCurrentPassword] = React.useState("");
  const [newPassword, setNewPassword] = React.useState("");
  const [confirmPassword, setConfirmPassword] = React.useState("");
  const [showCurrent, setShowCurrent] = React.useState(false);
  const [showNew, setShowNew] = React.useState(false);
  const [pwSaving, setPwSaving] = React.useState(false);
  const [pwError, setPwError] = React.useState<string | null>(null);

  const isSuperAdmin = isSuperAdminUser(user);
  const isAdmin = isAdminUser(user);
  const isViewerOnly = isViewerOnlyUser(user);
  const displayName = user?.display_name ?? "未登录";
  const primaryRole = isSuperAdmin
    ? "平台超管"
    : user?.roles?.[0]
      ? roleDisplayLabel(user.roles[0])
      : "业务用户";
  const rlsBadge = formatActiveRlsBadge(user);
  const attrPairs = formatAttrPairs({...user?.attributes_json,...user?.properties});

  // Clear and close the drawer whenever active tenant changes to avoid cross-tenant ghosts
  React.useEffect(() => {
    setPermData(null);
    setPermError(null);
    setPermOpen(false);
  }, [activeTenant?.id]);

  // Fetch self permissions when drawer opens
  React.useEffect(() => {
    if (!permOpen) return;
    let cancelled = false;
    const reqEpoch = getSessionEpoch();
    const controller = new AbortController();
    setPermLoading(true);
    setPermError(null);
    api
      .getMyPermissions(controller.signal)
      .then((res) => {
        if (cancelled || reqEpoch !== getSessionEpoch()) return;
        setPermData(res);
      })
      .catch((err) => {
        if (cancelled || reqEpoch !== getSessionEpoch() || isAbortError(err)) {
          return;
        }
        setPermData(null);
        setPermError(
          formatSafeErrorForUser(
            err,
            canViewDevTrace,
            "加载个人数据权限失败，请稍后重试。"
          )
        );
      })
      .finally(() => {
        if (!cancelled && reqEpoch === getSessionEpoch()) setPermLoading(false);
      });
    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [permOpen, canViewDevTrace, user?.id, activeTenant?.id]);

  const openPermissionsDrawer = () => {
    setMenuOpen(false);
    setPermOpen(true);
  };

  const openPasswordDialog = () => {
    setMenuOpen(false);
    setCurrentPassword("");
    setNewPassword("");
    setConfirmPassword("");
    setShowCurrent(false);
    setShowNew(false);
    setPwError(null);
    setPwOpen(true);
  };

  const handleLogoutOrSwitch = async () => {
    setMenuOpen(false);
    if (!USE_MOCK) {
      const shouldRedirect = await logout();
      if (shouldRedirect) {
        router.replace("/login");
      }
    } else {
      router.push("/login");
    }
  };

  const handleChangePassword = async (e: React.FormEvent) => {
    e.preventDefault();
    setPwError(null);

    if (!currentPassword) {
      setPwError("请输入当前密码。");
      return;
    }
    if (newPassword.length < 8) {
      setPwError("新密码长度至少 8 位。");
      return;
    }
    const hasLetter = /[A-Za-z\u4e00-\u9fa5]/.test(newPassword);
    const hasDigitOrSymbol = /[^A-Za-z\u4e00-\u9fa5\s]/.test(newPassword);
    if (!(hasLetter && hasDigitOrSymbol)) {
      setPwError("新密码需同时包含字母与数字或符号。");
      return;
    }
    if (newPassword === currentPassword) {
      setPwError("新密码不能与当前密码相同。");
      return;
    }
    if (newPassword !== confirmPassword) {
      setPwError("两次输入的新密码不一致。");
      return;
    }

    setPwSaving(true);
    try {
      const { response, epoch } = await api.changePassword({
        current_password: currentPassword,
        new_password: newPassword,
      });
      if (epoch === getSessionEpoch()) {
        setUser(response.user);
      }
      setPwOpen(false);
      setCurrentPassword("");
      setNewPassword("");
      setConfirmPassword("");
      toast("密码已修改，当前会话已自动续期，其他旧会话已全部失效");
    } catch (err) {
      if (!isAbortError(err)) {
        setPwError(getFriendlyPasswordError(err, canViewDevTrace));
      }
    } finally {
      setPwSaving(false);
    }
  };

  return (
    <>
      <PopoverPrimitive.Root open={menuOpen} onOpenChange={setMenuOpen}>
        <PopoverPrimitive.Trigger asChild>
          <button
            type="button"
            aria-label="打开当前用户菜单"
            className="flex items-center gap-2 rounded-full border border-cb-border bg-cb-surface py-[3px] pl-1 pr-2.5 text-left text-[12.5px] transition hover:border-cb-border-strong hover:bg-cb-surface-2 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cb-primary/40"
          >
            <span className="grid h-6 w-6 shrink-0 place-items-center rounded-full bg-slate-800 text-[11px] font-semibold text-white">
              {displayName.slice(0, 1).toUpperCase()}
            </span>
            <div className="hidden leading-tight sm:block">
              <div className="flex items-center gap-1.5">
                <span className="max-w-[112px] truncate font-semibold text-cb-text">
                  {displayName}
                </span>
                <span
                  className={cn(
                    "shrink-0 rounded px-1 py-[1px] text-[10px] font-semibold",
                    isAdmin
                      ? "bg-purple-100 text-purple-800"
                      : isViewerOnly
                      ? "bg-amber-100 text-amber-800"
                      : "bg-blue-100 text-blue-800"
                  )}
                >
                  {primaryRole}
                </span>
              </div>
              <div className="max-w-[168px] truncate text-[11px] text-cb-text-3">
                {rlsBadge}
              </div>
            </div>
            <ChevronDown className="h-3.5 w-3.5 shrink-0 text-cb-text-3" />
          </button>
        </PopoverPrimitive.Trigger>

        <PopoverPrimitive.Portal>
          <PopoverPrimitive.Content
            align="end"
            sideOffset={8}
            className="z-50 w-[300px] overflow-hidden rounded-xl border border-cb-border bg-cb-surface shadow-cb-lg outline-none"
          >
            {/* Identity Header Card */}
            <div className="border-b border-cb-border bg-cb-bg/70 p-3.5">
              <div className="flex items-start gap-2.5">
                <span className="grid h-9 w-9 shrink-0 place-items-center rounded-full bg-slate-800 text-[13px] font-bold text-white">
                  {displayName.slice(0, 1).toUpperCase()}
                </span>
                <div className="min-w-0 flex-1">
                  <div className="truncate text-[13.5px] font-bold text-cb-text">
                    {displayName}
                  </div>
                  <div className="truncate font-mono text-[11px] text-cb-text-3">
                    {user?.username ?? ""}
                  </div>
                  {user?.email && (
                    <div className="truncate text-[11px] text-cb-text-4">
                      {user.email}
                    </div>
                  )}
                  {user?.tenant_name && (
                    <div className="mt-1 inline-flex items-center gap-1 rounded border border-cb-border bg-cb-surface px-1.5 py-[1px] text-[10.5px] text-cb-text-2">
                      <Building2 className="h-3 w-3 shrink-0 text-cb-text-3" />
                      <span className="truncate">{user.tenant_name}</span>
                      {user.tenant_code && (
                        <span className="font-mono text-[10px] text-cb-text-4">
                          ({user.tenant_code})
                        </span>
                      )}
                    </div>
                  )}
                </div>
              </div>

              <div className="mt-2.5 flex flex-wrap gap-1">
                {(user?.roles ?? []).map((r) => (
                  <span
                    key={r}
                    className={cn(
                      "rounded px-1.5 py-[1px] font-mono text-[10.5px] font-semibold",
                      r.toLowerCase() === "super_admin" || r.toLowerCase() === "admin"
                        ? "bg-purple-100 text-purple-800"
                        : r.toLowerCase() === "viewer"
                        ? "bg-amber-100 text-amber-800"
                        : "bg-blue-100 text-blue-800"
                    )}
                  >
                    {roleDisplayLabel(r)} ({r})
                  </span>
                ))}
              </div>

              {attrPairs.length > 0 && (
                <div className="mt-1.5 flex flex-wrap gap-1">
                  {attrPairs.map(({ key, val }) => (
                    <span
                      key={key}
                      className="rounded border border-cb-indigo-border bg-cb-indigo-bg px-1.5 py-[1px] font-mono text-[10.5px] text-cb-indigo"
                    >
                      {key}={val}
                    </span>
                  ))}
                </div>
              )}
            </div>

            {/* Menu Actions */}
            <div className="p-1.5">
              <button
                type="button"
                onClick={openPermissionsDrawer}
                className="flex w-full items-center gap-2.5 rounded-lg px-2.5 py-2 text-left text-[12.5px] font-medium text-cb-text transition hover:bg-cb-surface-2"
              >
                <ShieldCheck className="h-4 w-4 shrink-0 text-cb-indigo" />
                <span>我的数据权限</span>
              </button>
              <button
                type="button"
                onClick={openPasswordDialog}
                className="flex w-full items-center gap-2.5 rounded-lg px-2.5 py-2 text-left text-[12.5px] font-medium text-cb-text transition hover:bg-cb-surface-2"
              >
                <KeyRound className="h-4 w-4 shrink-0 text-cb-text-2" />
                <span>修改密码</span>
              </button>

              {isAdmin && (
                <>
                  <div className="my-1 border-t border-cb-border" />
                  <div className="px-2.5 pb-0.5 pt-1 text-[10.5px] font-semibold text-cb-text-4">
                    管理员快捷入口
                  </div>
                  <Link
                    href="/users"
                    onClick={() => setMenuOpen(false)}
                    className="flex w-full items-center gap-2.5 rounded-lg px-2.5 py-2 text-[12.5px] font-medium text-cb-text transition hover:bg-cb-surface-2"
                  >
                    <Users className="h-4 w-4 shrink-0 text-cb-primary" />
                    <span>用户与权限</span>
                  </Link>
                  <Link
                    href="/governance"
                    onClick={() => setMenuOpen(false)}
                    className="flex w-full items-center gap-2.5 rounded-lg px-2.5 py-2 text-[12.5px] font-medium text-cb-text transition hover:bg-cb-surface-2"
                  >
                    <Lock className="h-4 w-4 shrink-0 text-cb-indigo" />
                    <span>权限与审计</span>
                  </Link>
                  {isSuperAdmin && (
                    <Link
                      href="/tenants"
                      onClick={() => setMenuOpen(false)}
                      className="flex w-full items-center gap-2.5 rounded-lg px-2.5 py-2 text-[12.5px] font-medium text-cb-text transition hover:bg-cb-surface-2"
                    >
                      <Building2 className="h-4 w-4 shrink-0 text-purple-700" />
                      <span>平台租户管理</span>
                    </Link>
                  )}
                </>
              )}

              <div className="my-1 border-t border-cb-border" />
              <button
                type="button"
                onClick={handleLogoutOrSwitch}
                className="flex w-full items-center gap-2.5 rounded-lg px-2.5 py-2 text-left text-[12.5px] font-medium text-rose-700 transition hover:bg-rose-50"
              >
                {USE_MOCK ? (
                  <LogIn className="h-4 w-4 shrink-0" />
                ) : (
                  <LogOut className="h-4 w-4 shrink-0" />
                )}
                <span>{USE_MOCK ? "切换账号 / 登录页" : "退出登录 / 切换账号"}</span>
              </button>
            </div>
          </PopoverPrimitive.Content>
        </PopoverPrimitive.Portal>
      </PopoverPrimitive.Root>

      {/* My Data Permissions Drawer */}
      <Sheet open={permOpen} onOpenChange={setPermOpen}>
        <SheetContent widthClass="w-[540px]">
          <SheetHeader>
            <ShieldCheck className="h-4 w-4 shrink-0 text-cb-indigo" />
            <SheetTitle className="text-[15px] font-bold text-cb-text">
              我的数据权限
            </SheetTitle>
            <TrustBadge variant="slate">只读视图</TrustBadge>
          </SheetHeader>

          <div className="flex-1 space-y-4 overflow-y-auto p-5">
            {permLoading ? (
              <div className="flex items-center justify-center gap-2 py-16 text-[13px] text-cb-text-3">
                <Loader2 className="h-4 w-4 animate-spin text-cb-primary" />
                正在读取当前账号的数据权限摘要...
              </div>
            ) : permError ? (
              <div className="rounded-xl border border-cb-rose-border bg-cb-rose-bg p-4 text-[12.5px] text-rose-900">
                {permError}
              </div>
            ) : permData ? (
              <>
                {/* Account & ABAC Attributes Card */}
                <div className="rounded-xl border border-cb-border bg-cb-bg/60 p-4">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div>
                      <div className="text-[14px] font-bold text-cb-text">
                        {permData.display_name}
                      </div>
                      <div className="font-mono text-[11.5px] text-cb-text-3">
                        {permData.username} · {permData.email}
                      </div>
                    </div>
                    <div className="flex flex-wrap gap-1">
                      {permData.roles.map((r) => (
                        <TrustBadge
                          key={r}
                          variant={r === "admin" ? "indigo" : "slate"}
                        >
                          {roleDisplayLabel(r)} ({r})
                        </TrustBadge>
                      ))}
                    </div>
                  </div>
                  <div className="mt-3 border-t border-cb-border pt-2.5">
                    <div className="mb-1.5 text-[11.5px] font-semibold text-cb-text-3">
                      <p>主组织　{permData.organizations?.[0]??"未分配"}　兼职　{permData.organizations?.slice(1).join("、")||"无"}</p>
                      <p>可用操作　{permData.capabilities.map(opName).join("、")||"无"}</p>
                      <p className="mt-2">本人属性</p>
                    </div>
                    {Object.keys({...permData.attributes_json,...permData.properties}).length === 0 ? (
                      <div className="text-[12px] text-amber-700">
                        尚未设置属性。
                      </div>
                    ) : (
                      <div className="flex flex-wrap gap-1.5">
                        {formatAttrPairs({...permData.attributes_json,...permData.properties}).map(
                          ({ key, val }) => (
                            <span
                              key={key}
                              className="rounded border border-cb-indigo-border bg-cb-indigo-bg px-2 py-[2px] font-mono text-[11.5px] text-cb-indigo"
                            >
                              {key} = {val}
                            </span>
                          )
                        )}
                      </div>
                    )}
                  </div>
                </div>

                {/* Warnings */}
                {permData.summary_warnings.length > 0 && (
                  <div className="space-y-1.5 rounded-xl border border-amber-200 bg-amber-50 p-3.5">
                    {permData.summary_warnings.map((w, idx) => (
                      <div
                        key={idx}
                        className="flex items-start gap-2 text-[12.5px] text-amber-900"
                      >
                        <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-600" />
                        <span>{w}</span>
                      </div>
                    ))}
                  </div>
                )}

                {/* Authorized Domains & Datasets */}
                <div className="space-y-3">
                  <div className="flex items-center gap-1.5 text-[13px] font-bold text-cb-text">
                    <Layers className="h-4 w-4 text-cb-primary" />
                    已授权主题域与数据范围（{permData.domains.length} 个域）
                  </div>

                  {permData.domains.length === 0 ? (
                    <div className="rounded-xl border border-dashed border-cb-border-strong bg-cb-surface p-6 text-center text-[12.5px] text-cb-text-3">
                      暂未获授权任何主题域，请联系系统管理员开通访问权限。
                    </div>
                  ) : (
                    permData.domains.map((dom) => (
                      <div
                        key={dom.id}
                        className="overflow-hidden rounded-xl border border-cb-border bg-cb-surface"
                      >
                        <div className="flex items-center justify-between gap-2 border-b border-cb-border bg-cb-bg/50 px-3.5 py-2.5">
                          <div className="min-w-0">
                            <span className="text-[13px] font-semibold text-cb-text">
                              {dom.name}
                            </span>
                            <span className="ml-2 font-mono text-[11px] text-cb-text-4">
                              {dom.code}
                            </span>
                          </div>
                          {accessLevelBadge(dom.access)}
                        </div>

                        {dom.datasets.length === 0 ? (
                          <div className="px-3.5 py-3 text-[12px] text-cb-text-4">
                            该主题域下暂无已激活数据集
                          </div>
                        ) : (
                          <div className="divide-y divide-slate-100">
                            {dom.datasets.map((ds) => (
                              <div
                                key={ds.dataset_code}
                                className="space-y-2 px-3.5 py-3"
                              >
                                <div className="flex flex-wrap items-center justify-between gap-2">
                                  <div className="min-w-0">
                                    <span className="text-[12.5px] font-semibold text-cb-text">
                                      {ds.dataset_name}
                                    </span>
                                    <span className="ml-1.5 font-mono text-[11px] text-cb-text-4">
                                      {ds.dataset_code}
                                    </span>
                                  </div>
                                  {rowScopeBadge(ds.row_scope_status)}
                                </div>

                                <ul className="space-y-1">
                                  {ds.row_scope_summaries.map((line, i) => (
                                    <li
                                      key={i}
                                      className={cn(
                                        "flex items-start gap-1.5 text-[12px]",
                                        ds.has_missing_rls_attr
                                          ? "text-amber-800"
                                          : "text-cb-text-2"
                                      )}
                                    >
                                      {ds.has_missing_rls_attr ? (
                                        <ShieldAlert className="mt-0.5 h-3.5 w-3.5 shrink-0 text-amber-600" />
                                      ) : (
                                        <Shield className="mt-0.5 h-3.5 w-3.5 shrink-0 text-cb-indigo" />
                                      )}
                                      <span>{line}</span>
                                    </li>
                                  ))}
                                </ul>

                                {ds.masked_columns.length > 0 && (
                                  <div className="flex flex-wrap items-center gap-1.5 pt-1">
                                    <span className="text-[11px] font-medium text-cb-text-3">
                                      敏感列保护：
                                    </span>
                                    {ds.masked_columns.map((col) => (
                                      <span
                                        key={col.column_name}
                                        className={cn(
                                          "inline-flex items-center gap-1 rounded border px-1.5 py-[1px] font-mono text-[11px]",
                                          col.action === "deny"
                                            ? "border-rose-200 bg-rose-50 text-rose-800"
                                            : "border-amber-200 bg-amber-50 text-amber-800"
                                        )}
                                      >
                                        <Lock className="h-3 w-3 shrink-0" />
                                        {col.column_name} · {col.label}
                                      </span>
                                    ))}
                                  </div>
                                )}
                              </div>
                            ))}
                          </div>
                        )}
                      </div>
                    ))
                  )}
                </div>

                <p className="text-[11.5px] leading-relaxed text-cb-text-4">
                  说明：本视图仅展示当前登录账号本人已生效的数据范围与脱敏摘要，不包含其他账号策略或内部 SQL 模板。
                </p>
              </>
            ) : null}
          </div>
        </SheetContent>
      </Sheet>

      {/* Change Password Dialog */}
      <Dialog open={pwOpen} onOpenChange={setPwOpen}>
        <DialogContent widthClass="w-[430px]">
          <DialogHeader>
            <KeyRound className="h-4 w-4 shrink-0 text-cb-primary" />
            <DialogTitle className="text-[15px] font-bold text-cb-text">
              修改登录密码
            </DialogTitle>
          </DialogHeader>

          <form onSubmit={handleChangePassword} className="space-y-4 p-5">
            <p className="text-[12px] leading-relaxed text-cb-text-3">
              修改成功后，当前设备将自动保持登录，其他设备上的全部旧会话将立即失效。
            </p>

            <div>
              <label
                htmlFor="cp-current"
                className="mb-1 block text-[12px] font-semibold text-cb-text-2"
              >
                当前密码
              </label>
              <div className="relative">
                <input
                  id="cp-current"
                  type={showCurrent ? "text" : "password"}
                  autoComplete="current-password"
                  required
                  value={currentPassword}
                  onChange={(e) => setCurrentPassword(e.target.value)}
                  placeholder="请输入当前登录密码"
                  className="w-full rounded-lg border border-cb-border-strong py-2 pl-3 pr-9 text-[12.5px] outline-none focus:border-cb-primary"
                />
                <button
                  type="button"
                  onClick={() => setShowCurrent((v) => !v)}
                  className="absolute right-2.5 top-2.5 text-cb-text-4 hover:text-cb-text-2"
                  aria-label={showCurrent ? "隐藏当前密码" : "显示当前密码"}
                >
                  {showCurrent ? (
                    <EyeOff className="h-4 w-4" />
                  ) : (
                    <Eye className="h-4 w-4" />
                  )}
                </button>
              </div>
            </div>

            <div>
              <label
                htmlFor="cp-new"
                className="mb-1 block text-[12px] font-semibold text-cb-text-2"
              >
                新密码（至少 8 位，含字母与数字/符号）
              </label>
              <div className="relative">
                <input
                  id="cp-new"
                  type={showNew ? "text" : "password"}
                  autoComplete="new-password"
                  required
                  minLength={8}
                  value={newPassword}
                  onChange={(e) => setNewPassword(e.target.value)}
                  placeholder="请输入新密码"
                  className="w-full rounded-lg border border-cb-border-strong py-2 pl-3 pr-9 text-[12.5px] outline-none focus:border-cb-primary"
                />
                <button
                  type="button"
                  onClick={() => setShowNew((v) => !v)}
                  className="absolute right-2.5 top-2.5 text-cb-text-4 hover:text-cb-text-2"
                  aria-label={showNew ? "隐藏新密码" : "显示新密码"}
                >
                  {showNew ? (
                    <EyeOff className="h-4 w-4" />
                  ) : (
                    <Eye className="h-4 w-4" />
                  )}
                </button>
              </div>
            </div>

            <div>
              <label
                htmlFor="cp-confirm"
                className="mb-1 block text-[12px] font-semibold text-cb-text-2"
              >
                确认新密码
              </label>
              <input
                id="cp-confirm"
                type="password"
                autoComplete="new-password"
                required
                minLength={8}
                value={confirmPassword}
                onChange={(e) => setConfirmPassword(e.target.value)}
                placeholder="再次输入新密码"
                className="w-full rounded-lg border border-cb-border-strong px-3 py-2 text-[12.5px] outline-none focus:border-cb-primary"
              />
            </div>

            {pwError && (
              <div className="rounded-lg border border-cb-rose-border bg-cb-rose-bg px-3 py-2 text-[12px] text-rose-800">
                {pwError}
              </div>
            )}

            <div className="flex justify-end gap-2 pt-1">
              <Button
                type="button"
                variant="outline"
                onClick={() => setPwOpen(false)}
              >
                取消
              </Button>
              <Button type="submit" disabled={pwSaving}>
                {pwSaving ? "提交中..." : "确认修改"}
              </Button>
            </div>
          </form>
        </DialogContent>
      </Dialog>
    </>
  );
}
