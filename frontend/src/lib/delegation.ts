import { isSuperAdminUser } from "@/lib/authz";
import type { ActiveTenantContext, UserProfile } from "@/types/contracts";

const key = "chatbi.delegatedTenant";

export function clearDelegation() {
  try {
    sessionStorage.removeItem(key);
  } catch {
    // Storage may be disabled. The API header is managed separately in memory.
  }
}

export function saveDelegation(user: UserProfile, tenant: ActiveTenantContext | null) {
  if (!isSuperAdminUser(user) || !tenant?.isDelegated) return clearDelegation();
  try {
    sessionStorage.setItem(key, JSON.stringify({ userId: user.id, tenant }));
  } catch {
    clearDelegation();
  }
}

// Only read after authenticating in the home tenant. The server must still
// confirm the delegated profile before this becomes the active context.
export function readDelegation(user: UserProfile): ActiveTenantContext | null {
  try {
    const saved = JSON.parse(sessionStorage.getItem(key) ?? "null");
    const tenant = saved?.tenant;
    if (isSuperAdminUser(user) && saved?.userId === user.id &&
        tenant?.isDelegated === true && typeof tenant.id === "string" &&
        tenant.id.trim() && tenant.id !== user.tenant_id &&
        typeof tenant.code === "string" && typeof tenant.name === "string") {
      return tenant;
    }
  } catch {
    // Invalid or unavailable storage must not block sign-in.
  }
  clearDelegation();
  return null;
}
