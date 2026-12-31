import type { SemanticDomainItem } from "@/types/contracts";

export function DomainOptions({
  domains,
  byCode = false,
}: {
  domains: SemanticDomainItem[];
  byCode?: boolean;
}) {
  return domains.map(({ id, name, code }) => (
    <option key={id} value={byCode ? code : name}>
      {byCode ? `${name} (${code})` : name}
    </option>
  ));
}
