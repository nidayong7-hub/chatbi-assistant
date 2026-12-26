import { TrustBadge } from "@/components/shared/trust-badge";
import type { CaliberBadge } from "@/types/contracts";

export function QueryCaliber({ badge }: { badge: CaliberBadge }) {
  switch (badge) {
    case "certified":
      return <TrustBadge variant="emerald">认证口径</TrustBadge>;
    case "metric_backed_exploratory":
      return <TrustBadge variant="indigo">基于认证指标的探索 SQL</TrustBadge>;
    case "unmodeled_sql":
      return (
        <span className="inline-flex flex-wrap items-center gap-1.5 text-xs text-amber-900">
          <TrustBadge variant="amber">未认证裸库 SQL</TrustBadge>
          基于库表结构直接生成，未经语义层认证
        </span>
      );
  }
}
