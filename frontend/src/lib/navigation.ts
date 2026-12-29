// ============================================================================
// Capability-Based Sidebar Navigation & Route Access Control (Single Source)
// Note: Frontend hiding/blocking is UX only; backend RBAC remains authoritative.
// ============================================================================
import { isSuperAdminUser } from "./authz";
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

function hasCapability(user: UserProfile, op: string): boolean {
  return Array.isArray(user.capabilities) && user.capabilities.includes(op);
}

export function canManageDbDatasources(user: UserProfile | null): boolean {
  if (!user) return false;
  return hasCapability(user, "datasources:manage");
}

export function canUploadFiles(user: UserProfile | null): boolean {
  if (!user) return false;
  return hasCapability(user, "files:upload");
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
 * Determine whether a user can visit a route using backend capabilities strictly.
 */
export function canAccessNavRoute(
  user: UserProfile | null,
  href: string
): boolean {
  if (!user) return false;

  switch (href) {
    case "/":
      return hasCapability(user, "chat:ask");
    case "/dashboards":
      return hasCapability(user, "dashboard:read");
    case "/explorer":
      return hasCapability(user, "explorer:read_registered");
    case "/datasources":
      return (
        hasCapability(user, "datasources:manage") ||
        hasCapability(user, "semantic:manage") ||
        hasCapability(user, "files:upload")
      );
    case "/semantic":
      return hasCapability(user, "semantic:read");
    case "/users":
    case "/governance":
      return hasCapability(user, "governance:manage");
    case "/traces":
      return (
        hasCapability(user, "trace:view_dev") &&
        hasCapability(user, "trace:read")
      );
    case "/evaluation":
      return hasCapability(user, "trace:view_dev");
    case "/tenants":
      // Direct URL remains accessible to super_admin even in single-tenant mode so a 2nd tenant can be created.
      return isSuperAdminUser(user) && hasCapability(user, "platform:manage_tenants");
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

  if (normalized === "/uploads") {
    return canAccessNavRoute(user, "/datasources");
  }
  if (normalized === "/governance") {
    return canAccessNavRoute(user, "/users");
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
  return true;
}

export function getVisibleNavGroups(
  user: UserProfile | null
): NavGroupConfig[] {
  if (!user) return [];
  const multiTenant = user.multi_tenant_enabled === true;
  return NAV_GROUPS.map((group) => ({
    ...group,
    items: group.items.filter((item) => {
      // Auto-hide /tenants menu in single-tenant mode; reappears once tenant_count > 1.
      if (item.href === "/tenants" && !multiTenant) return false;
      return canAccessNavRoute(user, item.href);
    }),
  })).filter((group) => group.items.length > 0);
}

export function getAccessibleNavItems(
  user: UserProfile | null
): NavItemConfig[] {
  return getVisibleNavGroups(user).flatMap((group) => group.items);
}
