export const operations: Record<string, string> = {
  "chat:ask": "对话问数",
  "explorer:read_registered": "数据浏览",
  "dashboard:read": "数据看板",
  "results:export": "导出结果",
  "semantic:read": "语义层",
  "trace:read": "执行链路",
  "trace:view_dev": "研发链路",
  "files:upload": "文件上传",
};
export const opName = (s: string) =>
  operations[s] ??
  (
    {
      "platform:manage_tenants": "租户管理",
      "governance:manage": "系统管理",
      "datasources:manage": "数据源管理",
      "semantic:manage": "语义管理",
      "semantic:edit_authorized": "授权域编辑",
      "explorer:browse_raw": "原始表浏览",
      "chat:unmodeled_query": "冷启动问数",
    } as Record<string, string>
  )[s] ??
  s;
export const roleName = (r: string) =>
  r === "super_admin" ? "平台超管" : r === "admin" ? "租户管理员" : r;
export const levels = { allow: "明文", mask_partial: "脱敏", deny: "隐藏" };
export type Level = keyof typeof levels;
export const sources = {
  org: "主兼职组织",
  primary: "主组织",
  tree: "所属及下级组织",
  attribute: "用户属性",
  constant: "固定值",
};
export type Condition = {
  column: string;
  source: keyof typeof sources;
  key?: string | null;
};
export type Groups = Condition[][];
export type Rule = {
  role: string;
  all_rows: boolean;
  allow: Groups;
  deny: Groups;
  columns: Record<string, Level>;
};
export type Policy = Rule & { dataset: string };
export type Draft = Rule & { resource: string };
export type Account = {
  id?: string;
  display_name: string;
  username: string;
  email: string;
  active: boolean;
  roles: string[];
  orgs: string[];
  values: Record<string, string>;
  legacy?: boolean;
};
export type Role = { name: string; operations: string[]; custom?: boolean };
type Organization = { name: string; code: string|null; parent?: string | null };
export type Template = {
  version: 2;
  organizations: Organization[];
  attributes: { name: string; options: string[] }[];
  roles: Role[];
  drafts: Draft[];
};
export type State = Omit<Template, "version"> & {
  revision: number;
  users: Account[];
  policies: Policy[];
  datasets: { id: string; domain: string; name: string; fields: string[] }[];
  changes: {
    at: string;
    revision: number;
    action: string;
    target: string;
    actor: string;
  }[];
};
type Source = {
  role: string;
  groups: { column: string; values: string[] }[][];
  columns?: Record<string, Level>;
};
export type Preview = {
  operations: Record<string, string[]>;
  grants?: Source[];
  bans?: Source[];
  reason?: string;
  warning?: string;
  policies?: string[];
  protection?: { column: string; action: Level | "mask_hash" }[];
  columns?: string[];
  rows: {
    index: number;
    state: "ok" | "deny" | "out";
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
  orgs: [],
  values: {},
  active: true,
};
export const changeList = (a: string[], s: string) =>
  a.includes(s) ? a.filter((x) => x !== s) : [...a, s];
export const labels = (a: string[]) => a.map(roleName).join("、") || "未分配";
