export type Tier = "viewer" | "analyst" | "admin";
export type Level = "allow" | "mask_partial" | "deny";
export type RowMode = "all_rows" | "by_attributes";
export type AbsentColumnPolicy = "allow_all" | "deny_all";
export type OverrideRowMode = "inherit" | "all_rows" | "by_attributes" | "deny_all";

export const TIER_OPTIONS: { value: Tier; label: string; desc: string }[] = [
  {
    value: "viewer",
    label: "普通成员",
    desc: "问数、看板、已授权数据集浏览、文件上传与本人链路摘要；可见数据由数据权限组决定",
  },
  {
    value: "analyst",
    label: "分析师",
    desc: "含普通成员全部能力 + 语义层编辑 + 研发链路追踪；可见数据由数据权限组决定",
  },
  {
    value: "admin",
    label: "租户管理员",
    desc: "本租户全部管理功能，开箱默认可浏览本租户全部已建模数据集并允许导出",
  },
];

export const TIER_LABELS: Record<Tier, string> = {
  viewer: "普通成员",
  analyst: "分析师",
  admin: "租户管理员",
};

export const LEVEL_LABELS: Record<Level, string> = {
  allow: "明文可见",
  mask_partial: "部分脱敏",
  deny: "完全隐藏",
};

export const opName = (s: string) =>
  (
    {
      "platform:manage_tenants": "租户管理",
      "governance:manage": "用户与权限管理",
      "datasources:manage": "数据源管理",
      "semantic:manage": "语义层编辑",
      "semantic:read": "语义层查看",
      "chat:ask": "智能问数",
      "chat:unmodeled_query": "未建模问数",
      "explorer:read_registered": "数据浏览",
      "explorer:browse_raw": "原始表浏览",
      "dashboard:read": "数据看板",
      "results:export": "结果导出",
      "files:upload": "文件上传",
      "trace:read": "链路摘要",
      "trace:view_dev": "研发链路",
    } as Record<string, string>
  )[s] ?? s;

export type AttributeItem = {
  name: string;
  label: string;
  options: string[];
  used_by_groups: string[];
};

export type DomainItem = {
  id: string;
  code: string;
  name: string;
  dataset_count: number;
};

export type DatasetItem = {
  id: string;
  code: string;
  name: string;
  domain_id: string;
  domain: string;
  fields: string[];
  sensitive_columns: string[];
  unreviewed_columns: string[];
  rebound: boolean;
};

export type DomainGrant = {
  domain_id: string;
  include_future: boolean;
  include_datasets: string[];
  exclude_datasets: string[];
};

export type RowCondition = {
  attribute: string;
  match_columns: string[];
};

export type RowRule = {
  mode: RowMode;
  conditions: RowCondition[];
  when_column_absent: AbsentColumnPolicy;
};

export type ColumnRule = {
  sensitive_action: Level;
  match_columns: string[];
};

export type AttributeFilter = {
  column: string;
  attribute: string;
};

export type DatasetOverride = {
  row_mode: OverrideRowMode;
  filters: AttributeFilter[];
  columns: Record<string, Level>;
};

export type GroupCoverage = {
  total_datasets: number;
  matched_row_datasets: number;
  absent_row_datasets: number;
  absent_dataset_names: string[];
  sensitive_hit_count: number;
};

export type DataGroupPayload = {
  id: string;
  name: string;
  description: string;
  can_export: boolean;
  domains: DomainGrant[];
  extra_datasets: string[];
  row_rule: RowRule;
  column_rule: ColumnRule;
  overrides: Record<string, DatasetOverride>;
};

export type DataGroupItem = DataGroupPayload & {
  member_count: number;
  required_attributes: string[];
  coverage: GroupCoverage;
};

export type Account = {
  id?: string;
  username: string;
  display_name: string;
  email: string;
  active: boolean;
  tier: Tier | null;
  is_super_admin: boolean;
  roles?: string[];
  groups: string[];
  values: Record<string, string[]>;
};

export type ChangeItem = {
  revision: number;
  actor: string;
  action: string;
  target: string;
  at: string;
};

export type State = {
  version: number;
  revision: number;
  can_manage_platform_roles: boolean;
  users: Account[];
  attributes: AttributeItem[];
  domains: DomainItem[];
  datasets: DatasetItem[];
  data_groups: DataGroupItem[];
  changes: ChangeItem[];
};

export type GrantEntry = {
  role: string;
  group_id?: string;
  group_name?: string;
  mode: "all_rows" | "by_attributes" | "empty";
  terms: { column: string; attribute: string; values: string[] }[];
  missing_attrs: string[];
  absent_attrs?: string[];
  absent_columns_allowed?: boolean;
  default_allow: boolean;
  columns: Record<string, Level>;
};

export type Preview = {
  tier?: Tier | null;
  can_export?: boolean;
  data_groups?: string[];
  data_group_names?: string[];
  properties?: Record<string, string[]>;
  row_mode?: "all_rows" | "filtered" | "empty";
  operations: Record<string, string[]>;
  grants?: GrantEntry[];
  unreviewed_columns?: string[];
  missing_attrs?: string[];
  absent_columns_allowed?: boolean;
  absent_column_blocked?: boolean;
  reason?: string;
  warning?: string;
  policies?: string[];
  protection?: { column: string; action: Level }[];
  guarded_sql?: string;
  columns?: string[];
  rows: {
    index: number;
    state: "ok" | "out";
    hit: string[];
    blocked: string[];
    values: (string | null)[] | null;
  }[];
};

export const blankAccount: Account = {
  username: "",
  display_name: "",
  email: "",
  tier: "viewer",
  is_super_admin: false,
  groups: [],
  values: {},
  active: true,
};

export function identityLabel(account: Pick<Account, "tier" | "is_super_admin">): string {
  const parts: string[] = [];
  if (account.is_super_admin) parts.push("平台超管");
  if (account.tier) parts.push(TIER_LABELS[account.tier]);
  return parts.join(" · ") || "未分配";
}

export function attrDisplayName(
  name: string,
  attributes: Pick<AttributeItem, "name" | "label">[]
): string {
  const found = attributes.find((a) => a.name === name);
  return found?.label ? `${found.label}（${found.name}）` : name;
}

export function toggleItem<T>(list: T[], item: T): T[] {
  return list.includes(item) ? list.filter((x) => x !== item) : [...list, item];
}

export function stripGroupMeta(g: DataGroupItem): DataGroupPayload {
  return {
    id: g.id,
    name: g.name,
    description: g.description,
    can_export: g.can_export,
    domains: g.domains.map((d) => ({
      domain_id: d.domain_id,
      include_future: d.include_future,
      include_datasets: [...d.include_datasets],
      exclude_datasets: [...d.exclude_datasets],
    })),
    extra_datasets: [...g.extra_datasets],
    row_rule: {
      mode: g.row_rule.mode,
      conditions: g.row_rule.conditions.map((c) => ({
        attribute: c.attribute,
        match_columns: [...c.match_columns],
      })),
      when_column_absent: g.row_rule.when_column_absent,
    },
    column_rule: {
      sensitive_action: g.column_rule.sensitive_action,
      match_columns: [...g.column_rule.match_columns],
    },
    overrides: Object.fromEntries(
      Object.entries(g.overrides).map(([k, ov]) => [
        k,
        {
          row_mode: ov.row_mode,
          filters: ov.filters.map((f) => ({ ...f })),
          columns: { ...ov.columns },
        },
      ])
    ),
  };
}
