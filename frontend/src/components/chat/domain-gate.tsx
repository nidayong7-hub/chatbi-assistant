import type { ReactNode } from "react";
import { USE_MOCK } from "@/lib/api";
import type { SemanticDomainItem } from "@/types/contracts";

// Keep the composer, URL auto-send and dashboard handoff unmounted until
// the tenant's authorized domains have loaded.
export function DomainGate({
  domains, loading, error, superAdmin, onRetry, children,
}: {
  domains: SemanticDomainItem[];
  loading: boolean;
  error: boolean;
  superAdmin: boolean;
  onRetry: () => void;
  children: ReactNode;
}) {
  if (USE_MOCK || domains.length > 0) return children;
  return (
    <div role="status" className="m-auto p-6 text-center text-sm text-cb-text-3">
      {loading ? "正在加载主题域…" : error ? (
        <>
          <p>主题域加载失败，请稍后重试。</p>
          <button type="button" className="mt-3 text-cb-primary hover:underline" onClick={onRetry}>
            重试
          </button>
        </>
      ) : (
        <>
          <p>当前租户暂无可用主题域</p>
          <p className="mt-2">{superAdmin
            ? "当前账号暂无业务域问数权限，请使用已授权的业务租户账号登录。"
            : "请联系管理员申请访问权限。"}</p>
        </>
      )}
    </div>
  );
}
