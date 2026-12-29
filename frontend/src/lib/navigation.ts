// ============================================================================
// Role-Based Sidebar Navigation & Route Access Control (Single Source of Truth)
// Note: Frontend hiding/blocking is UX only; backend RBAC remains authoritative.
// ============================================================================
import {
  isSuperAdminUser,
  isTenantAdminUser,
} from "./authz";
import type { UserProfile } from "@/types/contracts";

export type NavIconKey =
  | "chat"
  | "dashboard"
  | "explorer"
  | "datasource"
  | "semantic"
  | "users"
  | "audit"
  | "traces"
  | "evaluation"
  | "tenants";

export interface NavItemConfig {
  href: string;
  label: string;
  icon: NavIconKey;
  groupId: NavGroupId;
}

export type NavGroupId =
  | "analysis"
  | "data"
  | "system"
  | "ops"
  | "platform";

export interface NavGroupConfig {
  id: NavGroupId;
  label: string;
  items: NavItemConfig[];
}

export const NAV_GROUPS: readonly NavGroupConfig[] = [
  {
    id: "analysis",
    label: "分析",
    items: [
      { href: "/", label: "智能问数", icon: "chat", groupId: "analysis" },
      {
        href: "/dashboards",
        label: "数据看板",
        icon: "dashboard",
        groupId: "analysis",
      },
      {
        href: "/explorer",
        label: "数据浏览",
        icon: "explorer",
        groupId: "analysis",
      },
    ],
  },
  {
    id: "data",
    label: "数据管理",
    items: [
      {
        href: "/datasources",
        label: "数据源",
        icon: "datasource",
        groupId: "data",
      },
      {
        href: "/semantic",
        label: "语义层",
        icon: "semantic",
        groupId: "data",
      },
    ],
  },
  {
    id: "system",
    label: "系统管理",
    items: [
      {
        href: "/users",
        label: "用户与权限",
        icon: "users",
        groupId: "system",
      },
      {
        href: "/governance",
        label: "审计日志",
        icon: "audit",
        groupId: "system",
      },
    ],
  },
  {
    id: "ops",
    label: "运维与质量",
    items: [
      {
        href: "/traces",
        label: "智能体链路追踪",
        icon: "traces",
        groupId: "ops",
      },
      {
        href: "/evaluation",
        label: "评测看板",
        icon: "evaluation",
        groupId: "ops",
      },
    ],
  },
  {
    id: "platform",
    label: "平台",
    items: [
      {
        href: "/tenants",
        label: "租户管理",
        icon: "tenants",
        groupId: "platform",
      },
    ],
  },
];

const DEV_ROLES = new Set(["developer", "engineer"]);

function hasCapability(user: UserProfile, op: string): boolean {
  return Array.isArray(user.capabilities) && user.capabilities.includes(op);
}

function hasCapabilitiesList(user: UserProfile): boolean {
  return Array.isArray(user.capabilities);
}

export function isDeveloperUser(user: UserProfile | null): boolean {
  if (!user || !Array.isArray(user.roles)) return false;
  return user.roles.some((r) => DEV_ROLES.has(r.toLowerCase()));
}

export function canManageDbDatasources(user: UserProfile | null): boolean {
  if (!user) return false;
  if (isSuperAdminUser(user) || isTenantAdminUser(user)) return true;
  return hasCapability(user, "datasources:manage");
}

export function canUploadFiles(user: UserProfile | null): boolean {
  if (!user) return false;
  if (hasCapabilitiesList(user)) return hasCapability(user, "files:upload");
  return true;
}

export function normalizePathname(pathname: string): string {
  const clean = pathname.split("?")[0]?.split("#")[0] ?? "/";
  if (!clean || clean === "/") return "/";
  return clean.endsWith("/") ? clean.slice(0, -1) : clean;
}

const KNOWN_ROUTE_PREFIXES = NAV_GROUPS.flatMap((g) =>
  g.items.map((item) => item.href)
).sort((a, b) => b.length - a.length);

/**
 * Determine whether a user can see & directly visit a navigation route.
 * Aligns the 5-group RBAC layout with existing backend capabilities (fail-closed).
 */
export function canAccessNavRoute(
  user: UserProfile | null,
  href: string
): boolean {
  if (!user) return false;

  const isSuper = isSuperAdminUser(user);
  const isTenantAdmin = isTenantAdminUser(user);
  const isDev = isDeveloperUser(user);
  const hasCaps = hasCapabilitiesList(user);

  switch (href) {
    // 分析: visible to all authenticated users holding the corresponding data capability.
    // Note: pure access-v2 `admin` (without developer/analyst) lacks these backend ops.
    case "/":
      return isSuper || !hasCaps || hasCapability(user, "chat:ask");
    case "/dashboards":
      return isSuper || !hasCaps || hasCapability(user, "dashboard:read");
    case "/explorer":
      return (
        isSuper || !hasCaps || hasCapability(user, "explorer:read_registered")
      );

    // 数据管理: 租户管理员、研发 (and super_admin).
    // GET /datasources allows authenticated callers and POST /files/upload uses files:upload,
    // while DB datasource creation remains restricted to admin inside the page/backend.
    case "/datasources":
      return (
        isSuper ||
        isTenantAdmin ||
        isDev ||
        hasCapability(user, "datasources:manage")
      );
    case "/semantic":
      // Pure access-v2 `admin` lacks `semantic:read` in backend engine.py (only MANAGEMENT ops),
      // so require `semantic:read` when backend capabilities are present to avoid dead 403 links.
      return (
        isSuper ||
        ((isTenantAdmin || isDev || hasCapability(user, "semantic:manage")) &&
          (!hasCaps || hasCapability(user, "semantic:read")))
      );

    // 系统管理: 租户管理员 (and super_admin).
    case "/users":
    case "/governance":
      return isSuper || isTenantAdmin || hasCapability(user, "governance:manage");

    // 运维与质量: 研发 (and super_admin) or custom roles explicitly granted dev trace access.
    case "/traces":
      return (
        isSuper ||
        ((isDev || hasCapability(user, "trace:view_dev")) &&
          (!hasCaps ||
            (hasCapability(user, "trace:view_dev") &&
              hasCapability(user, "trace:read"))))
      );
    case "/evaluation":
      return (
        isSuper ||
        ((isDev || hasCapability(user, "trace:view_dev")) &&
          (!hasCaps || hasCapability(user, "trace:view_dev")))
      );

    // 平台: 仅平台超管 (super_admin).
    case "/tenants":
      return isSuper && (!hasCaps || hasCapability(user, "platform:manage_tenants"));

    default:
      return false;
  }
}

export function canAccessRoute(
  user: UserProfile | null,
  pathname: string
): boolean {
  const normalized = normalizePathname(pathname);
  if (normalized === "/login") return true;
  if (!user) return false;

  // Legacy /uploads route redirects to /datasources?tab=files
  if (normalized === "/uploads") {
    return canAccessNavRoute(user, "/datasources");
  }

  for (const prefix of KNOWN_ROUTE_PREFIXES) {
    if (prefix === "/") {
      if (normalized === "/") return canAccessNavRoute(user, "/");
      continue;
    }
    if (normalized === prefix || normalized.startsWith(`${prefix}/`)) {
      return canAccessNavRoute(user, prefix);
    }
  }

  // Let Next.js render its own 404 page for unknown paths.
  return true;
}

export function getVisibleNavGroups(
  user: UserProfile | null
): NavGroupConfig[] {
  if (!user) return [];
  return NAV_GROUPS.map((group) => ({
    ...group,
    items: group.items.filter((item) => canAccessNavRoute(user, item.href)),
  })).filter((group) => group.items.length > 0);
}

export function getAccessibleNavItems(
  user: UserProfile | null
): NavItemConfig[] {
  return getVisibleNavGroups(user).flatMap((group) => group.items);
}
