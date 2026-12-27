"use client";

import * as React from "react";
import Link from "next/link";
import { ArrowRight, Eye, Loader2, ShieldOff, Users } from "lucide-react";
import { useApp } from "@/components/providers/app-provider";
import { Button } from "@/components/ui/button";
import { UsersTab } from "@/components/governance/users-tab";
import { AccessPreviewDrawer } from "@/components/governance/access-preview-drawer";
import { api, getSessionEpoch, isAbortError } from "@/lib/api";
import { formatSafeErrorForUser, isAdminUser } from "@/lib/authz";
import type {
  GovernanceDatasetOption,
  GovernanceRoleItem,
  GovernanceUserItem,
} from "@/types/contracts";

export default function UsersPage() {
  const { user, canViewDevTrace } = useApp();
  const isAdmin = isAdminUser(user);

  const [reloadTick, setReloadTick] = React.useState(0);
  const [govUsers, setGovUsers] = React.useState<GovernanceUserItem[]>([]);
  const [roles, setRoles] = React.useState<GovernanceRoleItem[]>([]);
  const [datasets, setDatasets] = React.useState<GovernanceDatasetOption[]>([]);
  const [loading, setLoading] = React.useState(true);
  const [error, setError] = React.useState<string | null>(null);

  // Filters
  const [userKeyword, setUserKeyword] = React.useState("");
  const [userRoleFilter, setUserRoleFilter] = React.useState("");
  const [userStatusFilter, setUserStatusFilter] = React.useState<
    "all" | "active" | "inactive"
  >("all");

  // Preview drawer
  const [previewOpen, setPreviewOpen] = React.useState(false);
  const [previewUserId, setPreviewUserId] = React.useState<string | undefined>(
    undefined
  );

  React.useEffect(() => {
    if (!isAdmin) {
      setLoading(false);
      return;
    }
    let cancelled = false;
    const reqEpoch = getSessionEpoch();
    const controller = new AbortController();
    setLoading(true);
    setError(null);
    Promise.all([
      api.getGovernanceUsers({
        keyword: userKeyword.trim() || undefined,
        role: userRoleFilter || undefined,
        is_active:
          userStatusFilter === "all"
            ? undefined
            : userStatusFilter === "active",
        page_size: 100,
        signal: controller.signal,
      }),
      api.getGovernanceRoles(controller.signal),
      api.getGovernanceOptions(controller.signal),
    ])
      .then(([uResp, rList, opts]) => {
        if (cancelled || reqEpoch !== getSessionEpoch()) return;
        setGovUsers(uResp.items);
        setRoles(rList);
        setDatasets(opts.datasets);
      })
      .catch((err) => {
        if (cancelled || reqEpoch !== getSessionEpoch() || isAbortError(err)) {
          return;
        }
        setError(
          formatSafeErrorForUser(
            err,
            canViewDevTrace,
            "加载用户管理数据失败，请稍后重试。"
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
  }, [
    canViewDevTrace,
    isAdmin,
    reloadTick,
    userKeyword,
    userRoleFilter,
    userStatusFilter,
    user?.id,
  ]);

  if (!isAdmin) {
    return (
      <div className="flex flex-1 items-center justify-center p-6">
        <div className="max-w-[460px] rounded-2xl border border-cb-border bg-cb-surface p-8 text-center shadow-cb-sm">
          <div className="mx-auto mb-3 grid h-12 w-12 place-items-center rounded-full bg-amber-50 text-amber-600">
            <ShieldOff className="h-6 w-6" />
          </div>
          <h1 className="text-[17px] font-bold text-cb-text">
            无权限访问用户管理
          </h1>
          <p className="mt-2 text-[13px] leading-relaxed text-cb-text-3">
            当前账号（{user?.display_name ?? "未登录"}，角色：
            {(user?.roles ?? []).join(", ") || "无"}）不是系统管理员（admin）。
            账号创建、角色分配、ABAC 属性编辑与重置密码仅限管理员操作。
          </p>
          <div className="mt-5 flex justify-center gap-2">
            <Button asChild size="sm">
              <Link href="/">返回智能问数</Link>
            </Button>
            <Button asChild variant="outline" size="sm">
              <Link href="/login">切换管理员账号</Link>
            </Button>
          </div>
        </div>
      </div>
    );
  }

  const openPreviewFor = (uid?: string) => {
    setPreviewUserId(uid);
    setPreviewOpen(true);
  };

  return (
    <div className="flex-1 overflow-y-auto px-5 py-5 sm:px-6">
      <div className="mx-auto max-w-[1280px] space-y-4">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <h1 className="flex items-center gap-2 text-[19px] font-bold tracking-tight text-cb-text">
              <Users className="h-5 w-5 text-cb-primary" />
              用户管理
            </h1>
            <p className="mt-1 text-[13px] text-cb-text-3">
              统一维护系统账号、角色分配、ABAC 行权属性（region / dept 等）、启停状态与密码重置；变更后自动撤销受影响旧会话。
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <Button
              variant="trace"
              size="sm"
              onClick={() => openPreviewFor(govUsers[0]?.id)}
            >
              <Eye className="h-3.5 w-3.5" />
              权限仿真预览
            </Button>
            <Button asChild variant="outline" size="sm">
              <Link href="/governance">
                权限与审计
                <ArrowRight className="h-3.5 w-3.5" />
              </Link>
            </Button>
          </div>
        </div>

        {error && (
          <div className="rounded-lg border border-cb-rose-border bg-cb-rose-bg p-4 text-[12.5px] text-rose-900">
            无法加载用户列表：{error}
          </div>
        )}

        {loading ? (
          <div className="flex items-center justify-center gap-2 rounded-xl border border-cb-border bg-cb-surface py-16 text-[13px] text-cb-text-3">
            <Loader2 className="h-4 w-4 animate-spin text-cb-primary" />
            正在加载用户与角色列表...
          </div>
        ) : (
          <UsersTab
            users={govUsers}
            roles={roles}
            keyword={userKeyword}
            roleFilter={userRoleFilter}
            statusFilter={userStatusFilter}
            onKeywordChange={setUserKeyword}
            onRoleFilterChange={setUserRoleFilter}
            onStatusFilterChange={setUserStatusFilter}
            onReload={() => setReloadTick((t) => t + 1)}
            onPreviewUser={(uid) => openPreviewFor(uid)}
          />
        )}
      </div>

      <AccessPreviewDrawer
        open={previewOpen}
        onOpenChange={setPreviewOpen}
        users={govUsers}
        datasets={datasets}
        initialUserId={previewUserId}
      />
    </div>
  );
}
