// ============================================================================
// Core Mock Datasets (Domains, Track 1/2, Datasources, Explorer, Agent Traces)
// ============================================================================
import type {
  DatasourceItem,
  DomainConfig,
  DomainKey,
  EvalFeedbackItem,
  ExcelSchemaColumn,
  ExplorerTable,
  Track1DimKey,
  Track1ExcludeKey,
  Track1RangeKey,
  Track2Row,
  UserProfile,
} from "@/types/contracts";

export const DEFAULT_MOCK_TENANT_ID = "00000000-0000-0000-0000-000000000001";

export const DEMO_USER: UserProfile = {
  id: "u-1024-wangming",
  tenant_id: DEFAULT_MOCK_TENANT_ID,
  tenant_code: "default",
  tenant_name: "默认租户",
  tenant_status: "active",
  is_super_admin: false,
  email: "wangming@company.internal",
  username: "wangming",
  display_name: "王明",
  is_active: true,
  roles: ["regional_manager", "analyst"],
  attributes_json: {
    region_code: "EAST_CN",
    region_name: "华东大区",
    title: "华东大区经理",
    entity_ids: ["CN01", "CN02"],
  },
  last_login_at: "2025-12-25T14:15:00+08:00",
};

export const DEMO_DEV_USER: UserProfile = {
  id: "u-9001-lindev",
  tenant_id: DEFAULT_MOCK_TENANT_ID,
  tenant_code: "default",
  tenant_name: "默认租户",
  tenant_status: "active",
  is_super_admin: true,
  email: "lin@company.internal",
  username: "lin_dev",
  display_name: "林工",
  is_active: true,
  roles: ["super_admin", "developer", "admin"],
  attributes_json: {
    region_code: "ALL",
    region_name: "全集团",
    title: "平台超管 / 研发",
    entity_ids: ["CN01", "CN02"],
  },
  last_login_at: "2025-12-25T14:20:00+08:00",
};

export const DOMAINS: Record<DomainKey, DomainConfig> = {
  sales: {
    key: "sales",
    name: "销售分析域",
    shortStatus: "已认证",
    shortStatusVariant: "emerald",
    meta: "PostgreSQL 16 · RLS: 华东大区",
    coverageBadge: "Track 1 语义覆盖 84%",
    coverageVariant: "emerald",
    rlsBadge: "RLS 已生效：region = '华东大区'",
    rlsVariant: "indigo",
    summaryPolicyBadge: "默认本地规则模板摘要",
    summaryPolicyVariant: "slate",
    prompts: [
      "上月华东营收表现如何？",
      "对比华东各城市 11 月毛利率与目标达成率",
      "近 6 周华东净销售额走势如何？",
    ],
  },
  finance: {
    key: "finance",
    name: "财务域",
    shortStatus: "高敏域",
    shortStatusVariant: "rose",
    meta: "禁用外部 AI 摘要 · CLS 掩码",
    coverageBadge: "高敏域 · 严格管控",
    coverageVariant: "rose",
    rlsBadge: "RLS + CLS 掩码已启用",
    rlsVariant: "indigo",
    summaryPolicyBadge: "已禁用外部 AI 解读",
    summaryPolicyVariant: "rose",
    prompts: [
      "查询 2025-11 华东法人主体确认收入汇总",
      "统计上月各成本中心预算执行率",
      "核对 Q3 应收账款账龄分布",
    ],
  },
  excel: {
    key: "excel",
    name: "我的 Excel 沙箱",
    shortStatus: "DuckDB",
    shortStatusVariant: "blue",
    meta: "2 张临时表 · 会话级隐私隔离",
    coverageBadge: "DuckDB 沙箱 · 2 张表",
    coverageVariant: "blue",
    rlsBadge: "Track 2 探索性口径",
    rlsVariant: "amber",
    summaryPolicyBadge: "明细不出网 · LIMIT 1000",
    summaryPolicyVariant: "slate",
    prompts: [
      "找出 upload_q4_sales 中折扣率 > 25% 且退单率 > 8% 的门店",
      "按城市汇总 upload_q4_sales 的成交额",
      "统计各产品线平均折扣率排名",
    ],
  },
};

export interface Track1BaseRow {
  name: string;
  net_rev: number;
  gmv: number;
  target: number;
  yoy: number;
  mom: number;
}

export const TRACK1_BASE: Record<Track1DimKey, Track1BaseRow[]> = {
  city: [
    { name: "上海", net_rev: 462.5, gmv: 538.4, target: 440, yoy: 18.4, mom: 9.2 },
    { name: "杭州", net_rev: 360.2, gmv: 416.8, target: 350, yoy: 21.1, mom: 11.4 },
    { name: "南京", net_rev: 238.6, gmv: 279.1, target: 245, yoy: 12.6, mom: 5.8 },
    { name: "苏州", net_rev: 194.8, gmv: 226.3, target: 188, yoy: 15.2, mom: 7.5 },
    { name: "宁波", net_rev: 108.4, gmv: 125.9, target: 110, yoy: 9.8, mom: 4.1 },
    { name: "合肥", net_rev: 64.1, gmv: 74.8, target: 62, yoy: 14.0, mom: 6.3 },
  ],
  category: [
    { name: "智能家电", net_rev: 496.0, gmv: 576.2, target: 470, yoy: 22.3, mom: 10.6 },
    { name: "消费数码", net_rev: 374.5, gmv: 435.8, target: 365, yoy: 15.8, mom: 8.1 },
    { name: "居家日用", net_rev: 288.2, gmv: 334.4, target: 295, yoy: 11.2, mom: 6.4 },
    { name: "美妆个护", net_rev: 175.4, gmv: 204.2, target: 170, yoy: 14.5, mom: 7.9 },
    { name: "清仓特卖品", net_rev: 94.5, gmv: 110.7, target: 95, yoy: 3.1, mom: -2.4 },
  ],
};

export const RANGE_META: Record<
  Track1RangeKey,
  { label: string; mult: number; sqlRange: string; trendLabels: string[] }
> = {
  last_month: {
    label: "2025-11 (上月)",
    mult: 1.0,
    sqlRange: "order_date >= '2025-11-01' AND order_date <= '2025-11-30'",
    trendLabels: ["11/01-07", "11/08-14", "11/15-21", "11/22-28", "11/29-30"],
  },
  last_3m: {
    label: "2025-09 ~ 11 (近3月)",
    mult: 2.92,
    sqlRange: "order_date >= '2025-09-01' AND order_date <= '2025-11-30'",
    trendLabels: ["09月上半", "09月下半", "10月上半", "10月下半", "11月全月"],
  },
  q4_ytd: {
    label: "2025 Q4 累计",
    mult: 1.96,
    sqlRange: "order_date >= '2025-10-01' AND order_date <= '2025-11-30'",
    trendLabels: ["10W1", "10W2", "10W3", "11W1", "11W3"],
  },
};

export const EXCLUDE_META: Record<
  Track1ExcludeKey,
  { label: string; mult: number; sqlClause: string }
> = {
  all: { label: "全品类", mult: 1.0, sqlClause: "" },
  no_clearance: {
    label: "已剔除清仓特卖品",
    mult: 0.934,
    sqlClause: "\n  AND category_code <> 'CLEARANCE'",
  },
  no_sample: {
    label: "已剔除测试样品单",
    mult: 0.982,
    sqlClause: "\n  AND order_type <> 'INTERNAL_SAMPLE'",
  },
};

export const TRACK2_ROWS: Track2Row[] = [
  { store: "苏州工业园旗舰店", city: "苏州", date: "2025-10-18", gmv: 428600, discount: 31.5, ret: 14.8 },
  { store: "南京新街口中心店", city: "南京", date: "2025-10-21", gmv: 512400, discount: 28.4, ret: 13.2 },
  { store: "杭州滨江天街店", city: "杭州", date: "2025-10-14", gmv: 389200, discount: 29.8, ret: 12.6 },
  { store: "上海五角场门店", city: "上海", date: "2025-10-26", gmv: 645100, discount: 27.2, ret: 11.4 },
  { store: "宁波天一广场店", city: "宁波", date: "2025-10-19", gmv: 276800, discount: 30.1, ret: 10.5 },
  { store: "合肥政务区门店", city: "合肥", date: "2025-10-24", gmv: 198500, discount: 26.5, ret: 9.3 },
];

export const INITIAL_DATASOURCES: DatasourceItem[] = [
  {
    id: "ds1",
    name: "核心交易集市 (PG 16)",
    engine: "PostgreSQL 16",
    cat: "oltp",
    phase: "一期",
    status: "在线",
    latency: "18ms",
    host: "10.24.2.15:5432",
    color: "#1D4ED8",
    bg: "#EFF6FF",
    abbr: "PG",
    note: "主语义层底座 · 仅 SELECT 只读账号",
    defaultTable: "dws_sales_order_day",
  },
  {
    id: "ds2",
    name: "CRM 客户主数据 (MySQL)",
    engine: "MySQL 8.0",
    cat: "oltp",
    phase: "一期",
    status: "在线",
    latency: "24ms",
    host: "10.24.2.48:3306",
    color: "#0369A1",
    bg: "#F0F9FF",
    abbr: "MY",
    note: "含敏感客户维度 · CLS 脱敏生效",
    defaultTable: "dim_customer",
  },
  {
    id: "ds3",
    name: "订单宽表引擎 (ClickHouse)",
    engine: "ClickHouse 24.3",
    cat: "olap",
    phase: "一期",
    status: "在线",
    latency: "31ms",
    host: "10.24.5.20:8123",
    color: "#B45309",
    bg: "#FFFBEB",
    abbr: "CH",
    note: "亿级明细聚合 · 分区键强校验",
    defaultTable: "dws_order_clickstream",
  },
  {
    id: "ds4",
    name: "实时经营看板 (StarRocks)",
    engine: "StarRocks / Doris",
    cat: "olap",
    phase: "一期",
    status: "在线",
    latency: "22ms",
    host: "10.24.5.88:9030",
    color: "#047857",
    bg: "#ECFDF5",
    abbr: "SR",
    note: "多维即席分析 · 秒级响应",
    defaultTable: "dws_sales_order_day",
  },
  {
    id: "ds5",
    name: "DuckDB 本地文件沙箱",
    engine: "DuckDB 1.1 (内置)",
    cat: "file",
    phase: "一期",
    status: "运行中",
    latency: "9ms",
    host: "in-process / sandbox",
    color: "#4338CA",
    bg: "#EEF2FF",
    abbr: "DK",
    note: "托管 Excel/CSV 上传 · 明细零出网",
    defaultTable: "upload_q4_sales",
  },
  {
    id: "ds6",
    name: "集团离线数仓 (Hive / MaxCompute)",
    engine: "Hive / MaxCompute",
    cat: "phase2",
    phase: "二期规划",
    status: "异步作业",
    latency: "异步队列",
    host: "odps-internal.corp",
    color: "#475569",
    bg: "#F1F5F9",
    abbr: "HV",
    note: "二期支持提交-轮询异步问数模式",
  },
  {
    id: "ds7",
    name: "海外业务云数仓 (Snowflake)",
    engine: "Snowflake",
    cat: "phase2",
    phase: "二期规划",
    status: "异步作业",
    latency: "异步队列",
    host: "corp-apac.snowflake",
    color: "#475569",
    bg: "#F1F5F9",
    abbr: "SF",
    note: "二期支持大查询异步作业与缓存",
  },
];

export const EXPLORER_TABLES: Record<string, ExplorerTable> = {
  dws_sales_order_day: {
    id: "dws_sales_order_day",
    dsId: "ds1",
    dsName: "核心交易集市 (PG 16)",
    schema: "dw_sales",
    type: "TABLE",
    cnName: "核心销售日汇总宽表",
    rowsEst: "184.2 万行",
    domain: "销售分析域",
    domainKey: "sales",
    certified: true,
    guardrail:
      "只读预览 · LIMIT 50 · 已应用行级权限 RLS：region_code = 'EAST_CN'（华东大区）· 成本列 unit_cost 已按 CLS 隐藏",
    columns: [
      { name: "order_date", cn: "订单日期", type: "DATE", key: "分区键", cls: "normal", semantic: "时间维度 · 默认日期轴" },
      { name: "region_code", cn: "大区编码", type: "VARCHAR(16)", key: "RLS 锚点", cls: "normal", semantic: "维度 · 大区 (强制过滤)" },
      { name: "city_name", cn: "城市名称", type: "VARCHAR(32)", key: "索引", cls: "normal", semantic: "维度 · 城市" },
      { name: "product_line", cn: "产品线", type: "VARCHAR(32)", key: "—", cls: "normal", semantic: "维度 · 产品线" },
      { name: "paid_amt", cn: "支付金额(元)", type: "DECIMAL(18,2)", key: "—", cls: "normal", semantic: "指标 · 含税 GMV" },
      { name: "net_rev_amt", cn: "净销售额(元)", type: "DECIMAL(18,2)", key: "—", cls: "normal", semantic: "指标 · 净销售额" },
      { name: "unit_cost", cn: "采购进价成本", type: "DECIMAL(18,2)", key: "—", cls: "denied", semantic: "高敏字段 · 非财务禁止访问" },
    ],
    rows: [
      { order_date: "2025-11-30", region_code: "EAST_CN", city_name: "上海", product_line: "智能家电", paid_amt: 1842500, net_rev_amt: 1581200, unit_cost: "__DENIED__" },
      { order_date: "2025-11-30", region_code: "EAST_CN", city_name: "杭州", product_line: "消费数码", paid_amt: 1428900, net_rev_amt: 1234600, unit_cost: "__DENIED__" },
      { order_date: "2025-11-29", region_code: "EAST_CN", city_name: "南京", product_line: "居家日用", paid_amt: 964200, net_rev_amt: 829100, unit_cost: "__DENIED__" },
      { order_date: "2025-11-29", region_code: "EAST_CN", city_name: "苏州", product_line: "智能家电", paid_amt: 842100, net_rev_amt: 726500, unit_cost: "__DENIED__" },
      { order_date: "2025-11-28", region_code: "EAST_CN", city_name: "宁波", product_line: "美妆个护", paid_amt: 512800, net_rev_amt: 441900, unit_cost: "__DENIED__" },
      { order_date: "2025-11-28", region_code: "EAST_CN", city_name: "合肥", product_line: "消费数码", paid_amt: 318600, net_rev_amt: 274200, unit_cost: "__DENIED__" },
    ],
    metrics: [
      { code: "net_sales_rev", name: "净销售额 (net_sales_rev)", expr: "SUM(paid_amt - refund_amt - tax_amt) / 10000.0" },
      { code: "gmv_gross", name: "含税 GMV (gmv_gross)", expr: "SUM(paid_amt) / 10000.0" },
      { code: "valid_order_cnt", name: "有效订单数 (valid_order_cnt)", expr: "COUNT(DISTINCT order_id)" },
      { code: "avg_order_value", name: "客单价 (avg_order_value)", expr: "SUM(paid_amt) / NULLIF(COUNT(DISTINCT order_id), 0)" },
      { code: "refund_rate", name: "退款率 (refund_rate)", expr: "SUM(refund_amt) / NULLIF(SUM(paid_amt), 0) * 100.0" },
      { code: "gross_margin_rate", name: "毛利率 (gross_margin_rate)", expr: "(SUM(net_rev_amt) - SUM(cogs_amt)) / NULLIF(SUM(net_rev_amt), 0) * 100.0" },
    ],
    goldenSqls: [
      {
        q: "上月华东各城市净销售额与目标达成率",
        sql: "SELECT city_name, SUM(net_rev_amt)/10000 AS net_rev_wan FROM dw_sales.dws_sales_order_day WHERE order_date BETWEEN '2025-11-01' AND '2025-11-30' AND region_code='EAST_CN' GROUP BY city_name;",
      },
      {
        q: "对比华东各产品线近 3 个月含税 GMV 环比",
        sql: "SELECT product_line, DATE_TRUNC('month', order_date) AS ym, SUM(paid_amt)/10000 AS gmv_wan FROM dw_sales.dws_sales_order_day WHERE region_code='EAST_CN' GROUP BY 1,2;",
      },
    ],
  },
  dim_customer: {
    id: "dim_customer",
    dsId: "ds2",
    dsName: "CRM 客户主数据 (MySQL)",
    schema: "crm_prod",
    type: "TABLE",
    cnName: "企业客户主数据表（含 PII 敏感列）",
    rowsEst: "42.6 万行",
    domain: "CRM 客户域",
    domainKey: "sales",
    certified: true,
    guardrail:
      "只读预览 · LIMIT 50 · 已应用 RLS：region = '华东大区' · 敏感列 customer_name / mobile_phone / id_card_no 已强制 CLS 脱敏",
    columns: [
      { name: "customer_id", cn: "客户主键 ID", type: "BIGINT", key: "PK", cls: "normal", semantic: "实体主键 · 客户" },
      { name: "customer_name", cn: "客户联系人姓名", type: "VARCHAR(64)", key: "—", cls: "masked", semantic: "PII 敏感 · 中位脱敏" },
      { name: "mobile_phone", cn: "联系手机号", type: "VARCHAR(20)", key: "—", cls: "masked", semantic: "PII 敏感 · 中四位脱敏" },
      { name: "id_card_no", cn: "证件号", type: "VARCHAR(32)", key: "—", cls: "masked", semantic: "PII 敏感 · 掩码" },
      { name: "city_name", cn: "所属城市", type: "VARCHAR(32)", key: "索引", cls: "normal", semantic: "维度 · 城市" },
      { name: "vip_tier", cn: "会员等级", type: "VARCHAR(16)", key: "—", cls: "normal", semantic: "维度 · 客户分层" },
      { name: "ltv_amount", cn: "近12月累计消费", type: "DECIMAL(14,2)", key: "—", cls: "normal", semantic: "指标 · 客户生命周期价值" },
    ],
    rows: [
      { customer_id: "C1008421", customer_name: "张*伟", mobile_phone: "138****6210", id_card_no: "310105********4812", city_name: "上海", vip_tier: "黑金 VIP", ltv_amount: 128400 },
      { customer_id: "C1008495", customer_name: "陈*婷", mobile_phone: "139****4082", id_card_no: "330106********2291", city_name: "杭州", vip_tier: "黑金 VIP", ltv_amount: 96500 },
      { customer_id: "C1008512", customer_name: "刘*明", mobile_phone: "158****9134", id_card_no: "320104********7745", city_name: "南京", vip_tier: "铂金会员", ltv_amount: 64200 },
      { customer_id: "C1008589", customer_name: "周*敏", mobile_phone: "186****1127", id_card_no: "320508********3908", city_name: "苏州", vip_tier: "铂金会员", ltv_amount: 58900 },
      { customer_id: "C1008603", customer_name: "吴*峰", mobile_phone: "137****7751", id_card_no: "330203********6104", city_name: "宁波", vip_tier: "黄金会员", ltv_amount: 31400 },
    ],
    metrics: [
      { code: "repurchase_rate_90d", name: "复购率（90天） (repurchase_rate_90d)", expr: "COUNT(DISTINCT CASE WHEN orders_90d >= 2 THEN customer_id END) / NULLIF(COUNT(DISTINCT customer_id), 0) * 100.0" },
      { code: "new_customer_share", name: "新客占比 (new_customer_share)", expr: "COUNT(DISTINCT CASE WHEN is_first_order = 1 THEN customer_id END) / NULLIF(COUNT(DISTINCT customer_id), 0) * 100.0" },
    ],
    goldenSqls: [
      {
        q: "统计华东各城市黑金 VIP 客户数与平均 LTV",
        sql: "SELECT city_name, COUNT(DISTINCT customer_id) AS vip_cnt, ROUND(AVG(ltv_amount),2) AS avg_ltv FROM crm_prod.dim_customer WHERE vip_tier='黑金 VIP' AND region_code='EAST_CN' GROUP BY city_name;",
      },
    ],
  },
  upload_q4_sales: {
    id: "upload_q4_sales",
    dsId: "ds5",
    dsName: "DuckDB 本地文件沙箱",
    schema: "sandbox_u1024",
    type: "TEMP TABLE",
    cnName: "本地上传：Q4 区域促销明细报表",
    rowsEst: "2,348 行",
    domain: "我的 Excel 沙箱",
    domainKey: "excel",
    certified: false,
    guardrail: "只读预览 · LIMIT 50 · DuckDB 会话沙箱隔离（TTL 剩余 22h）· 原始明细 0 出网",
    columns: [
      { name: "store_name", cn: "门店名称", type: "VARCHAR", key: "—", cls: "normal", semantic: "探索性维度（未认证）" },
      { name: "city", cn: "所属城市", type: "VARCHAR", key: "—", cls: "normal", semantic: "探索性维度（未认证）" },
      { name: "promo_date", cn: "促销日期", type: "DATE", key: "—", cls: "normal", semantic: "时间字段" },
      { name: "gmv_amount", cn: "促销成交额(元)", type: "DECIMAL(18,2)", key: "—", cls: "normal", semantic: "探索性指标" },
      { name: "discount_rate_raw", cn: "折扣率(原始文本)", type: "VARCHAR", key: "—", cls: "normal", semantic: "含 % 符号（触发过自修复）" },
      { name: "return_rate", cn: "退单率", type: "DOUBLE", key: "—", cls: "normal", semantic: "探索性指标" },
    ],
    rows: TRACK2_ROWS.map((r) => ({
      store_name: r.store,
      city: r.city,
      promo_date: r.date,
      gmv_amount: r.gmv,
      discount_rate_raw: `${r.discount}%`,
      return_rate: (r.ret / 100).toFixed(3),
    })),
    metrics: [
      { code: "promo_discount_rate", name: "促销折扣率 (promo_discount_rate)", expr: "SUM(discount_amt) / NULLIF(SUM(list_price_amt), 0) * 100.0" },
    ],
    goldenSqls: [
      {
        q: "找出 upload_q4_sales 中折扣率 > 25% 且退单率 > 8% 的门店",
        sql: 'SELECT store_name, city, gmv_amount, discount_rate_raw, return_rate FROM sandbox_u1024."upload_q4_sales" WHERE return_rate > 0.08 LIMIT 1000;',
      },
    ],
  },
  dws_order_clickstream: {
    id: "dws_order_clickstream",
    dsId: "ds3",
    dsName: "订单宽表引擎 (ClickHouse)",
    schema: "olap_retail",
    type: "VIEW",
    cnName: "实时渠道转化与下单宽表视图",
    rowsEst: "1.28 亿行",
    domain: "销售分析域",
    domainKey: "sales",
    certified: true,
    guardrail: "只读预览 · LIMIT 50 · ClickHouse 强制要求分区键 dt 过滤 · RLS：region_code = 'EAST_CN'",
    columns: [
      { name: "dt", cn: "统计日期", type: "Date", key: "分区键", cls: "normal", semantic: "强制分区裁剪键" },
      { name: "channel", cn: "流量渠道", type: "LowCardinality(String)", key: "排序键", cls: "normal", semantic: "维度 · 渠道" },
      { name: "city_name", cn: "城市", type: "String", key: "—", cls: "normal", semantic: "维度 · 城市" },
      { name: "uv_cnt", cn: "访问 UV", type: "UInt64", key: "—", cls: "normal", semantic: "指标 · 访客数" },
      { name: "order_cnt", cn: "支付订单数", type: "UInt64", key: "—", cls: "normal", semantic: "指标 · 支付单量" },
    ],
    rows: [
      { dt: "2025-11-30", channel: "企微私域", city_name: "上海", uv_cnt: 84210, order_cnt: 6120 },
      { dt: "2025-11-30", channel: "天猫旗舰", city_name: "杭州", uv_cnt: 142900, order_cnt: 9840 },
      { dt: "2025-11-30", channel: "京东自营", city_name: "南京", uv_cnt: 91300, order_cnt: 5410 },
      { dt: "2025-11-29", channel: "抖音直播", city_name: "苏州", uv_cnt: 118400, order_cnt: 4890 },
    ],
    metrics: [
      { code: "valid_order_cnt", name: "有效订单数 (valid_order_cnt)", expr: "SUM(order_cnt)" },
      { code: "avg_order_value", name: "客单价 (avg_order_value)", expr: "SUM(paid_amt) / NULLIF(SUM(order_cnt), 0)" },
    ],
    goldenSqls: [
      {
        q: "对比近 7 天华东各渠道支付转化率",
        sql: "SELECT channel, SUM(order_cnt)/SUM(uv_cnt) AS cvr FROM olap_retail.dws_order_clickstream WHERE dt >= today()-7 AND region_code='EAST_CN' GROUP BY channel;",
      },
    ],
  },
};

export { INITIAL_TRACES } from "@/lib/mock-traces";

export const SAMPLE_EXCEL_SCHEMA: ExcelSchemaColumn[] = [
  { raw: "门店名称 (Store)", clean: "store_name", type: "VARCHAR", role: "维度", sample: "苏州工业园旗舰店" },
  { raw: "所属城市", clean: "city", type: "VARCHAR", role: "维度", sample: "苏州" },
  { raw: "促销日期", clean: "promo_date", type: "DATE", role: "时间字段", sample: "2025-10-18" },
  { raw: "促销成交额(¥)", clean: "gmv_amount", type: "DECIMAL(18,2)", role: "指标", sample: "428,600.00" },
  { raw: "折扣率(%)", clean: "discount_rate_raw", type: "VARCHAR", role: "指标", sample: "31.5%" },
  { raw: "退单率", clean: "return_rate", type: "DOUBLE", role: "指标", sample: "0.148" },
];

export const INITIAL_EVAL_FEEDBACKS: EvalFeedbackItem[] = [
  {
    id: "fb-1",
    time: "今天 10:15",
    user: "张伟",
    query: "华北上月复购率对比",
    tags: ["口径有误"],
    note: "复购周期按 90 天而非 30 天口径",
    status: "待复核",
    traceId: "tr_20251225_18e07",
  },
  {
    id: "fb-2",
    time: "昨天 17:40",
    user: "周敏",
    query: "各渠道退款金额占比",
    tags: ["图表不合适"],
    note: "12 个渠道用饼图拥挤，建议默认横向柱状图",
    status: "待复核",
    traceId: "tr_20251225_98a1f",
  },
  {
    id: "fb-3",
    time: "昨天 14:12",
    user: "李婷",
    query: "财务域法人收入核对",
    tags: ["数据权限疑问"],
    note: "核对子公司 CN03 RLS 范围",
    status: "已转权限组",
    traceId: "tr_20251225_39d44",
  },
];

export const EVAL_TREND_DATA = {
  weeks: ["W46", "W47", "W48", "W49", "W50", "W51"],
  accuracy: [81.2, 83.8, 85.4, 87.9, 89.6, 91.8],
  track1Coverage: [69.5, 72.0, 75.4, 78.1, 80.3, 82.4],
  astPass: [94.0, 94.8, 95.5, 96.0, 96.4, 96.8],
};
