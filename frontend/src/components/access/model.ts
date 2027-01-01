import { caseFold } from "unicode-case-folding";

export type Tier = "viewer" | "analyst" | "admin";
export type Level = "allow" | "mask_partial" | "deny";
export type RowMode = "all_rows" | "by_attributes";

export const TIER_OPTIONS: { value: Tier; label: string; desc: string }[] = [
  {
    value: "viewer",
    label: "业务用户",
    desc: "问数、看板、已授权数据集浏览、上传本人文件、本人链路摘要",
  },
  {
    value: "analyst",
    label: "分析师",
    desc: "含业务用户全部能力 + 语义层读写与编辑 + 研发链路追踪",
  },
  {
    value: "admin",
    label: "企业管理员",
    desc: "本租户全部功能（默认看全量业务数据、原始表浏览、未建模问数，受 CLS 与 DLP 约束）",
  },
];

export const TIER_LABELS: Record<Tier, string> = {
  viewer: "业务用户",
  analyst: "分析师",
  admin: "企业管理员",
};

export const opName = (s: string) =>
  (
    {
      "platform:manage_tenants": "租户管理",
      "governance:manage": "系统管理",
      "datasources:manage": "数据源管理",
      "semantic:manage": "语义编辑",
      "semantic:read": "语义查看",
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

const builtInNames = new Map([
  ["super_admin", "平台超管"],
  ...Object.entries(TIER_LABELS),
]);

export const roleName = (code: string) => builtInNames.get(code) ?? code;

export function roleLabel(code: string) {
  return builtInNames.has(code)
    ? `${roleName(code)}（内置 · ${code}）`
    : `${code}（自定义）`;
}

// Compare compatibility forms (including full-width codes) without altering the submitted name.
const roleKey = (name: string) => caseFold(name.trim().normalize("NFKC"));

export function roleNameError(name: string, roles: RoleItem[]) {
  const trimmed = name.trim();
  if ([...trimmed].length > 64) return "角色名称不能超过 64 个字符。";
  const key = roleKey(trimmed);
  if (builtInNames.has(key)) return "该名称为系统保留角色码，请更换名称。";
  if (roles.some((item) => roleKey(item.name) === key))
    return "该角色名称已存在，请更换名称。";
  return "";
}

export const levels: Record<Level, string> = {
  allow: "可见",
  mask_partial: "部分脱敏",
  deny: "不可见",
};

export type AttributeFilter = {
  column: string;
  attribute: string;
};

export type Policy = {
  role: string;
  dataset: string;
  mode: RowMode;
  filters: AttributeFilter[];
  columns: Record<string, Level>;
  unclassified_columns?: string[];
};

export type Account = {
  id?: string;
  display_name: string;
  username: string;
  email: string;
  active: boolean;
  roles: string[];
  values: Record<string, string[]>;
};

export type RoleItem = {
  name: string;
  scope: string;
  is_system: boolean;
  custom: boolean;
  tier: Tier | null;
  can_export: boolean;
  operations: string[];
};

export type DatasetItem = {
  id: string;
  domain: string;
  name: string;
  fields: string[];
};

export type State = {
  revision: number;
  users: Account[];
  attributes: { name: string; options: string[] }[];
  roles: RoleItem[];
  policies: Policy[];
  datasets: DatasetItem[];
  changes: {
    at: string;
    revision: number;
    action: string;
    target: string;
    actor: string;
  }[];
};

type GrantEntry = {
  role: string;
  mode: "all_rows" | "by_attributes" | "empty";
  terms: { column: string; attribute: string; values: string[] }[];
  missing_attrs: string[];
  default_allow: boolean;
  columns: Record<string, Level>;
};

export type Preview = {
  tier?: Tier | null;
  can_export?: boolean;
  row_mode?: "all_rows" | "filtered" | "empty";
  operations: Record<string, string[]>;
  grants?: GrantEntry[];
  unclassified_columns?: string[];
  missing_attrs?: string[];
  reason?: string;
  warning?: string;
  policies?: string[];
  protection?: { column: string; action: Level }[];
  columns?: string[];
  rows: {
    index: number;
    state: "ok" | "out";
    hit: string[];
    blocked: string[];
    values: (string | null)[] | null;
  }[];
};

export const blank: Account = {
  username: "",
  display_name: "",
  email: "",
  roles: [],
  values: {},
  active: true,
};

export const changeList = (a: string[], s: string) =>
  a.includes(s) ? a.filter((x) => x !== s) : [...a, s];

export const labels = (a: string[]) => a.map(roleLabel).join("、") || "未分配";
