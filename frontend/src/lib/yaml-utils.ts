// ============================================================================
// Semantic Layer YAML Serializer & Parser (uses `yaml` package)
// ============================================================================
import { parse, stringify } from "yaml";
import type {
  BusinessRule,
  GoldenSqlItem,
  SemanticDimension,TimeGranularity,
  SemanticMetric,
} from "@/types/contracts";

export interface YamlExportScopes {
  metrics: boolean;
  dimensions: boolean;
  rules: boolean;
  goldenSqls: boolean;
}

export function generateSemanticYaml(params: {
  domain: string;
  scopes: YamlExportScopes;
  metrics: SemanticMetric[];
  dimensions: SemanticDimension[];
  rules: BusinessRule[];
  goldenSqls: GoldenSqlItem[];
}): string {
  const matchDom = (d: string) =>
    params.domain === "all" || d === params.domain || d === "全局生效";

  const payload: Record<string, unknown> = {
    version: "1.3",
    domain_filter: params.domain,
    exported_at: new Date().toISOString().slice(0, 10),
  };

  if (params.scopes.metrics) {
    payload.metrics = params.metrics
      .filter((m) => matchDom(m.domain))
      .map((m) => ({
        code: m.code,
        name: m.name,
        domain: m.domain,
        status: m.status,
        version: m.version,
        no_egress: m.noEgress,
        unit: m.unit,
        table: m.table,
        time_field: m.timeField,
        synonyms: m.synonyms,
        biz_def: m.bizDef,
        sql_expr: m.expr,
        default_filter: m.defaultFilter,
        dimensions: m.dims,
        owner: m.owner,
      }));
  }

  if (params.scopes.dimensions) {
    payload.dimensions = params.dimensions
      .filter((d) => matchDom(d.domain))
      .map((d) => ({
        code: d.code,
        name: d.name,
        domain: d.domain,
        type: d.type,
        table: d.table,
        column: d.column,
        synonyms: d.synonyms,
        hierarchy: d.hierarchy,
        value_mode:d.value_mode??(d.type==="time"?"time":"enum"),
        default_time_granularity:d.default_time_granularity,
        allowed_granularities_json:d.allowed_granularities_json,
        multi_match_policy:d.multi_match_policy,
        ambiguity_policy:d.ambiguity_policy,
        disambiguation_priority:d.disambiguation_priority,
        sync_source_table:d.sync_source_table,
        sync_source_column:d.sync_source_column,
        sync_max_values:d.sync_max_values,
        synced_value_count:d.synced_value_count,
        last_synced_at:d.last_synced_at,
        sync_status:d.sync_status,
        sync_error:d.sync_error,
        enum_items:d.value_mode!=="open_entity"&&d.type!=="time"?d.enumValues:undefined,
        description:d.desc,
        pg_trgm_local: d.pgTrgmLocal,
        trgm_threshold: d.trgmThreshold,
        no_egress_entity: d.noEgressEntity,
        allow_group: d.allowGroup,
        allow_filter: d.allowFilter,
      }));
  }

  if (params.scopes.rules) {
    payload.business_rules = params.rules
      .filter((r) => matchDom(r.domain))
      .map((r) => ({
        id: r.id,
        name: r.name,
        type: r.type,
        domain: r.domain,
        priority: r.priority,
        enabled: r.enabled,
        triggers: r.triggers,
        desc: r.desc,
        sql_expr: r.sqlExpr,
      }));
  }

  if (params.scopes.goldenSqls) {
    payload.golden_sqls = params.goldenSqls
      .filter((g) => matchDom(g.domain))
      .map((g) => ({
        id: g.id,
        question: g.question,
        domain: g.domain,
        metric_codes: g.metricCodes,
        source: g.source,
        status: g.status,
        sql: g.sql,
      }));
  }

  return stringify(payload, { lineWidth: 120 });
}

export const SAMPLE_IMPORT_YAML = `version: "1.3"
metrics:
  - code: active_store_cnt
    name: 动销门店数
    domain: 销售分析域
    status: 草稿
    version: v1.0
    no_egress: false
    unit: 家
    table: dw_sales.dws_sales_order_day
    time_field: order_date
    synonyms: [有单门店, 活跃门店]
    biz_def: 统计周期内至少产生 1 笔有效支付订单的营业门店去重总数。
    sql_expr: "COUNT(DISTINCT CASE WHEN paid_amt > 0 THEN store_id END)"
    default_filter: "order_status NOT IN ('test', 'canceled')"
dimensions:
  - code: promo_channel_tag
    name: 活动归因标签
    domain: 销售分析域
    type: enum
    table: dw_sales.dws_sales_order_day
    column: promo_tag
    pg_trgm_local: true
    no_egress_entity: false
    synonyms: [大促标签, 活动节点]
business_rules:
  - id: BR-009
    name: 过滤退货补发零元单
    type: default_filter
    domain: 销售分析域
    priority: P1 高
    enabled: true
    desc: 售后补发产生的 0 元物流单不纳入有效订单数与客单价分母。
    sql_expr: "NOT (paid_amt = 0 AND order_type = 'RESHIP')"
golden_sqls:
  - id: GS-008
    question: 统计上月华东各城市动销门店数
    domain: 销售分析域
    metric_codes: [active_store_cnt]
    status: 待复核
    sql: |
      SELECT city_name, COUNT(DISTINCT store_id) AS active_stores
      FROM dw_sales.dws_sales_order_day
      WHERE order_date BETWEEN '2025-11-01' AND '2025-11-30'
        AND paid_amt > 0 AND region_code = 'EAST_CN'
      GROUP BY city_name ORDER BY active_stores DESC;
`;

export interface ParsedYamlPreview {
  metrics: Partial<SemanticMetric>[];
  dimensions: Partial<SemanticDimension>[];
  rules: Partial<BusinessRule>[];
  goldenSqls: Partial<GoldenSqlItem>[];
  error?: string;
}

export function parseSemanticYaml(raw: string): ParsedYamlPreview {
  try {
    const doc = parse(raw) as Record<string, unknown> | null;
    if (!doc || typeof doc !== "object") {
      return { metrics: [], dimensions: [], rules: [], goldenSqls: [], error: "YAML 内容为空或格式不是对象" };
    }
    const toArr = (v: unknown) => (Array.isArray(v) ? (v as Record<string, unknown>[]) : []);
    return {
      metrics: toArr(doc.metrics).map((m) => ({
        code: String(m.code ?? ""),
        name: String(m.name ?? m.code ?? "未命名指标"),
        domain: m.domain == null ? undefined : String(m.domain),
        status: (m.status === "已认证" || m.status === "已废弃" ? m.status : "草稿"),
        version: String(m.version ?? "v1.0"),
        noEgress: Boolean(m.no_egress ?? m.noEgress),
        unit: String(m.unit ?? "—"),
        table: String(m.table ?? "dw_sales.dws_sales_order_day"),
        timeField: String(m.time_field ?? "order_date"),
        synonyms: Array.isArray(m.synonyms) ? m.synonyms.map(String) : [],
        bizDef: String(m.biz_def ?? m.bizDef ?? ""),
        expr: String(m.sql_expr ?? m.expr ?? "COUNT(1)"),
        defaultFilter: String(m.default_filter ?? ""),
      })),
      dimensions: toArr(doc.dimensions).map((d) => ({
        code: String(d.code ?? ""),
        name: String(d.name ?? d.code ?? "未命名维度"),
        domain: d.domain == null ? undefined : String(d.domain),
        type: d.type === "time" || d.type === "hierarchy" ? d.type : "enum",
        table: String(d.table ?? "dw_sales.dws_sales_order_day"),
        column: String(d.column ?? d.code ?? ""),
        value_mode:d.value_mode==="open_entity"?"open_entity":d.value_mode==="time"||d.type==="time"?"time":"enum",
        default_time_granularity:d.default_time_granularity as TimeGranularity|undefined,
        allowed_granularities_json:Array.isArray(d.allowed_granularities_json)?d.allowed_granularities_json:[],
        multi_match_policy:d.multi_match_policy==="clarify"?"clarify":"contains",
        ambiguity_policy:d.ambiguity_policy==="default_priority"?"default_priority":"force_clarify",
        disambiguation_priority:Number(d.disambiguation_priority??0),
        sync_source_table:String(d.sync_source_table??""),
        sync_source_column:String(d.sync_source_column??""),
        sync_max_values:Number(d.sync_max_values??20000),
        synced_value_count:Number(d.synced_value_count??0),
        last_synced_at:String(d.last_synced_at??""),
        sync_status:String(d.sync_status??"idle"),
        sync_error:String(d.sync_error??""),
        desc:String(d.description??""),
        enumValues:d.value_mode==="open_entity"?[]:toArr(d.enum_items).map(v=>({code:String(v.code??""),label:String(v.label??""),alias:String(v.alias??""),note:String(v.note??"")})),
        pgTrgmLocal: Boolean(d.pg_trgm_local ?? d.pgTrgmLocal),
        noEgressEntity: Boolean(d.no_egress_entity ?? d.noEgressEntity),
        synonyms: Array.isArray(d.synonyms) ? d.synonyms.map(String) : [],
      })),
      rules: toArr(doc.business_rules).map((r) => ({
        id: String(r.id ?? ""),
        name: String(r.name ?? "未命名规则"),
        type:
          r.type === "metric_policy" || r.type === "terminology"
            ? r.type
            : "default_filter",
        domain: r.domain == null ? undefined : String(r.domain),
        priority:
          r.priority === "P0 强制" || r.priority === "P2 中"
            ? r.priority
            : "P1 高",
        enabled: r.enabled !== false,
        desc: String(r.desc ?? ""),
        sqlExpr: String(r.sql_expr ?? ""),
      })),
      goldenSqls: toArr(doc.golden_sqls).map((g) => ({
        id: String(g.id ?? ""),
        question: String(g.question ?? "未命名标准问法"),
        domain: g.domain == null ? undefined : String(g.domain),
        metricCodes: Array.isArray(g.metric_codes) ? g.metric_codes.map(String) : [],
        status: g.status === "已验证" ? "已验证" : "待复核",
        sql: String(g.sql ?? ""),
      })),
    };
  } catch (err) {
    return {
      metrics: [],
      dimensions: [],
      rules: [],
      goldenSqls: [],
      error: err instanceof Error ? err.message : "YAML 解析失败",
    };
  }
}
