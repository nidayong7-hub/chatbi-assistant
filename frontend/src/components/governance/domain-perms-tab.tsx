"use client";

import * as React from "react";
import { Trash2 } from "lucide-react";
import { useApp } from "@/components/providers/app-provider";
import { Button } from "@/components/ui/button";
import { TrustBadge } from "@/components/shared/trust-badge";
import { api, USE_MOCK } from "@/lib/api";
import { formatSafeErrorForUser, roleDisplayLabel } from "@/lib/authz";
import type {
  DomainPermissionItem,
  DomainPermissionLevel,
  GovernanceDomainOption,
  GovernanceRoleItem,
} from "@/types/contracts";

interface DomainPermsTabProps {
  domains: GovernanceDomainOption[];
  roles: GovernanceRoleItem[];
  permissions: DomainPermissionItem[];
  onReload: () => void;
}

export function DomainPermsTab({
  domains,
  roles,
  permissions,
  onReload,
}: DomainPermsTabProps) {
  const { toast, canViewDevTrace } = useApp();
  const [busyKey, setBusyKey] = React.useState<string | null>(null);

  const findRoleGrant = (domainId: string, roleId: string) =>
    permissions.find(
      (p) =>
        p.domain_id === domainId &&
        p.subject_type === "role" &&
        p.subject_id === roleId &&
        p.is_active
    );

  const handleSetLevel = async (
    domainId: string,
    role: GovernanceRoleItem,
    level: "none" | DomainPermissionLevel
  ) => {
    if (role.name === "admin" || role.name === "super_admin") return;
    if (USE_MOCK) {
      toast("演示模式已模拟更新主题域授权");
      return;
    }
    const key = `${domainId}:${role.id}`;
    setBusyKey(key);
    try {
      const existing = findRoleGrant(domainId, role.id);
      if (level === "none") {
        if (existing) {
          await api.deleteDomainPermission(existing.id);
        }
        toast(`已撤销角色 ${role.name} 对该主题域的访问权`);
      } else {
        await api.upsertDomainPermission({
          domain_id: domainId,
          subject_type: "role",
          subject_id: role.id,
          permission: level,
          is_active: true,
        });
        toast(
          `已将角色 ${role.name} 授权为 ${level === "manage" ? "可管理" : "只读查询"}`
        );
      }
      onReload();
    } catch (err) {
      toast(
        formatSafeErrorForUser(err, canViewDevTrace, "更新主题域授权失败。")
      );
    } finally {
      setBusyKey(null);
    }
  };

  const userGrants = permissions.filter((p) => p.subject_type === "user");

  const handleDeleteGrant = async (id: string) => {
    if (USE_MOCK) return;
    try {
      await api.deleteDomainPermission(id);
      toast("已删除授权记录");
      onReload();
    } catch (err) {
      toast(formatSafeErrorForUser(err, canViewDevTrace, "删除失败。"));
    }
  };

  return (
    <div className="space-y-4">
      <div className="rounded-[14px] border border-cb-border bg-cb-surface p-4 shadow-cb-xs">
        <div className="mb-3">
          <div className="text-[14px] font-semibold text-cb-text">
            角色 × 主题域授权矩阵
          </div>
          <p className="mt-0.5 text-[12px] text-cb-text-3">
            实时联动语义域列表、智能问数与数据浏览；未授权主题域将在后端 Fail-Closed 拦截（403）。admin 默认拥有全部主题域管理权限。
          </p>
        </div>

        <div className="overflow-x-auto rounded-lg border border-cb-border">
          <table className="w-full border-collapse text-[12.5px]">
            <thead>
              <tr className="bg-cb-bg text-left text-cb-text-3">
                <th className="px-3.5 py-2.5 font-semibold">主题域</th>
                {roles.map((r) => (
                  <th
                    key={r.id}
                    className="px-3 py-2.5 text-center font-semibold"
                  >
                    <div>{roleDisplayLabel(r.name)}</div>
                    <div className="font-mono text-[10.5px] font-normal text-cb-text-4">
                      {r.name}
                    </div>
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {domains.length === 0 ? (
                <tr>
                  <td
                    colSpan={roles.length + 1}
                    className="px-3 py-8 text-center text-cb-text-3"
                  >
                    暂无主题域
                  </td>
                </tr>
              ) : (
                domains.map((dom) => (
                  <tr
                    key={dom.id}
                    className="border-t border-slate-100 hover:bg-[#F8FAFF]"
                  >
                    <td className="px-3.5 py-2.5">
                      <div className="font-semibold text-cb-text">
                        {dom.name}
                      </div>
                      <div className="font-mono text-[11px] text-cb-text-4">
                        {dom.code} · DLP {dom.egress_dlp_level}
                      </div>
                    </td>
                    {roles.map((r) => {
                      if (r.name === "admin" || r.name === "super_admin") {
                        return (
                          <td key={r.id} className="px-3 py-2.5 text-center">
                            <TrustBadge variant="indigo">内置全权</TrustBadge>
                          </td>
                        );
                      }
                      const grant = findRoleGrant(dom.id, r.id);
                      const current: "none" | DomainPermissionLevel = grant
                        ? grant.permission
                        : "none";
                      const busy = busyKey === `${dom.id}:${r.id}`;
                      return (
                        <td key={r.id} className="px-3 py-2.5 text-center">
                          <select
                            disabled={busy}
                            value={current}
                            onChange={(e) =>
                              handleSetLevel(
                                dom.id,
                                r,
                                e.target.value as "none" | DomainPermissionLevel
                              )
                            }
                            className="rounded-md border border-cb-border-strong bg-cb-surface px-2 py-1 text-[12px] outline-none focus:border-cb-primary disabled:opacity-50"
                          >
                            <option value="none">无权限</option>
                            <option value="read">只读查询 (read)</option>
                            <option value="manage">可管理口径 (manage)</option>
                          </select>
                        </td>
                      );
                    })}
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </div>

      {userGrants.length > 0 && (
        <div className="rounded-[14px] border border-cb-border bg-cb-surface p-4 shadow-cb-xs">
          <div className="mb-2 text-[13.5px] font-semibold text-cb-text">
            个人级额外主题域授权（覆盖角色并集）
          </div>
          <div className="overflow-x-auto rounded-lg border border-cb-border">
            <table className="w-full border-collapse text-[12.5px]">
              <thead>
                <tr className="bg-cb-bg text-left text-cb-text-3">
                  <th className="px-3 py-2 font-semibold">用户</th>
                  <th className="px-3 py-2 font-semibold">主题域</th>
                  <th className="px-3 py-2 font-semibold">权限级别</th>
                  <th className="px-3 py-2 text-right font-semibold">操作</th>
                </tr>
              </thead>
              <tbody>
                {userGrants.map((g) => (
                  <tr key={g.id} className="border-t border-slate-100">
                    <td className="px-3 py-2 font-medium text-cb-text">
                      {g.subject_name}
                    </td>
                    <td className="px-3 py-2 text-cb-text-2">
                      {g.domain_name} ({g.domain_code})
                    </td>
                    <td className="px-3 py-2">
                      <TrustBadge
                        variant={g.permission === "manage" ? "emerald" : "slate"}
                      >
                        {g.permission}
                      </TrustBadge>
                    </td>
                    <td className="px-3 py-2 text-right">
                      <Button
                        variant="outline"
                        size="xs"
                        onClick={() => handleDeleteGrant(g.id)}
                      >
                        <Trash2 className="h-3 w-3" />
                        移除
                      </Button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </div>
  );
}
