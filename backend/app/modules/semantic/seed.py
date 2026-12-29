"""Built-in '销售分析域' (Sales Analytics) demo seed pack via declarative YAML."""

from __future__ import annotations

import asyncio
import logging
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.db.models.datasources import DataSource
from app.db.models.tenant import DEFAULT_TENANT_ID
from app.db.session import dispose_db, get_session_factory, init_db
from app.modules.semantic.repository import SemanticRepository
from app.modules.semantic.schemas import YamlImportSummary
from app.modules.semantic.yaml_io import import_yaml_bundle

logger = logging.getLogger("app.semantic.seed")

SALES_DEMO_YAML = """
version: "1.0"
domain:
  code: sales
  name: 销售分析域
  description: >
    面向区域销售、商品运营与经营分析的核心语义域，涵盖成交金额、净营收、退款率及标准门店维度。
  egress_dlp_level: L1
  no_egress: false
  is_active: true

datasets:
  - code: dws_sales_orders
    name: 销售订单宽表
    description: 汇总线上线下已支付订单的金额、折扣、退款与大区/城市/品类维度，按日分区。
    source_schema: dw_sales
    source_table: dws_sales_orders
    default_time_column: pay_date
    allow_track2_sql: true
    egress_dlp_level: L1
    no_egress: false
    is_active: true
    columns:
      - {name: order_id, type: varchar, role: key, comment: 订单号}
      - {name: pay_date, type: date, role: time, comment: 支付日期}
      - {name: region, type: varchar, role: dimension, comment: 大区}
      - {name: city, type: varchar, role: dimension, comment: 城市}
      - {name: category, type: varchar, role: dimension, comment: 品类}
      - {name: channel, type: varchar, role: dimension, comment: 销售渠道}
      - {name: gmv_amount, type: decimal, role: measure, comment: 成交金额}
      - {name: refund_amount, type: decimal, role: measure, comment: 退款金额}
      - {name: net_revenue, type: decimal, role: measure, comment: 净营收}
      - {name: order_status, type: varchar, role: dimension, comment: 订单状态}
      - {name: is_sample, type: boolean, role: filter, comment: 是否样品单}
      - {name: is_clearance, type: boolean, role: filter, comment: 是否清仓单}
      - {name: customer_phone, type: varchar, role: pii, comment: 客户手机号（高敏脱敏）}
    metrics:
      - code: gmv
        name: GMV成交额
        description: 统计周期内所有有效支付订单的税前商品成交总额（未扣减退款）。
        expression_sql: SUM(gmv_amount)
        agg_type: sum
        unit: 元
        status: certified
        version: v2.1
        no_egress: false
        synonyms: [成交额, 销售额, 流水, Gross Merchandise Volume]
        metadata:
          aliases: [gross_sales, total_gmv]
          time_field: pay_date
          time_desc: 按订单支付完成时间归属
          biz_def: 含退款前已支付订单总额，剔除测试单与未支付取消单。
          formula: SUM(gmv_amount)
          default_filter: order_status NOT IN ('cancelled', 'test')
          dims: [region, city, category, channel, pay_date]
          owner: 张敏
          team: 商业分析组
          change_note: 统一剔除测试订单
          confused_with:
            - targetCode: net_rev
              targetName: 净营收
              diff: 净营收已扣减退款与优惠，GMV 未扣减退款。
      - code: net_rev
        name: 净营收
        description: 扣减退款与折扣返利后的实际确认收入。
        expression_sql: SUM(gmv_amount - refund_amount)
        agg_type: sum
        unit: 元
        status: certified
        version: v2.0
        no_egress: false
        synonyms: [净销售额, 实际营收, net revenue, 到手收入]
        metadata:
          aliases: [net_sales, net_amount]
          time_field: pay_date
          time_desc: 按订单支付日期汇总，关联周期内已审退款
          biz_def: 成交总额扣除已审核退款金额，财务对账主口径。
          formula: SUM(gmv_amount - refund_amount)
          default_filter: order_status = 'paid' AND is_sample = false
          dims: [region, city, category, channel, pay_date]
          owner: 李明
          team: 财务BP组
          change_note: 财务对齐后升版 v2.0
          confused_with:
            - targetCode: gmv
              targetName: GMV成交额
              diff: GMV 不扣减退款金额。
      - code: refund_rate
        name: 退款率
        description: 周期内退款金额占 GMV 成交额的比例。
        expression_sql: >
          CASE WHEN SUM(gmv_amount) = 0 THEN 0
          ELSE SUM(refund_amount) / SUM(gmv_amount) END
        agg_type: ratio
        unit: "%"
        status: certified
        version: v1.2
        no_egress: false
        synonyms: [退货率, 退款占比]
        metadata:
          time_field: pay_date
          biz_def: 已审核退款金额除以同期 GMV。
          dims: [region, city, category, channel, pay_date]
          owner: 王静
          team: 商品运营组
      - code: order_cnt
        name: 有效订单数
        description: 去重后的有效已支付订单数量。
        expression_sql: COUNT(DISTINCT order_id)
        agg_type: count_distinct
        unit: 单
        status: certified
        version: v1.0
        no_egress: false
        synonyms: [单量, 订单量, 成交单数]
        metadata:
          time_field: pay_date
          default_filter: order_status = 'paid'
          dims: [region, city, category, channel, pay_date]
          owner: 张敏
          team: 商业分析组
    dimensions:
      - code: pay_date
        name: 支付日期
        description: 订单支付完成的自然日。
        column_expr: pay_date
        data_type: date
        is_time_dimension: true
        is_sensitive: false
        no_egress: false
        synonyms: [日期, 下单日期, 成交日期, 时间]
        metadata:
          dim_type: time
          hierarchy: [年, 季度, 月, 周, 日]
          pg_trgm_local: false
          linked_metrics: [gmv, net_rev, refund_rate, order_cnt]
      - code: region
        name: 大区
        description: 全国销售管理大区。
        column_expr: region
        data_type: string
        is_time_dimension: false
        is_sensitive: false
        no_egress: false
        enum_values: [华东, 华南, 华北, 西南, 华中]
        synonyms: [区域, 战区, 分区, 地区]
        metadata:
          dim_type: hierarchy
          hierarchy: [大区, 城市]
          pg_trgm_local: true
          trgm_threshold: 0.35
          enum_items:
            - {code: east, label: 华东, alias: 华东区, note: 上海/江浙皖}
            - {code: south, label: 华南, alias: 华南区, note: 广深闽}
            - {code: north, label: 华北, alias: 华北区, note: 京津冀}
          linked_metrics: [gmv, net_rev, refund_rate, order_cnt]
      - code: city
        name: 城市
        description: 订单所属门店或收货城市。
        column_expr: city
        data_type: string
        is_time_dimension: false
        is_sensitive: false
        no_egress: false
        enum_values: [上海, 北京, 深圳, 杭州, 广州, 成都]
        synonyms: [城市名, 所在城市, 站点]
        metadata:
          dim_type: enum
          hierarchy: [大区, 城市]
          pg_trgm_local: true
          trgm_threshold: 0.35
          linked_metrics: [gmv, net_rev, refund_rate, order_cnt]
      - code: category
        name: 品类
        description: 一级商品品类。
        column_expr: category
        data_type: string
        is_time_dimension: false
        is_sensitive: false
        no_egress: false
        enum_values: [数码家电, 服饰鞋包, 美妆个护, 食品生鲜]
        synonyms: [类目, 商品品类, 产品线]
        metadata:
          dim_type: enum
          pg_trgm_local: true
          trgm_threshold: 0.35
          linked_metrics: [gmv, net_rev, refund_rate]
      - code: channel
        name: 销售渠道
        description: 成交渠道（线上直营/门店零售/经销商）。
        column_expr: channel
        data_type: string
        is_time_dimension: false
        is_sensitive: false
        no_egress: false
        enum_values: [线上直营, 门店零售, 经销商]
        synonyms: [渠道, 销售模式]
        metadata:
          dim_type: enum
          linked_metrics: [gmv, net_rev, order_cnt]
    golden_sqls:
      - code: gsql_monthly_net_rev_by_region
        question: 上月各大区的净营收和 GMV 分别是多少？
        dialect: postgres
        sql_text: >
          SELECT region, SUM(gmv_amount - refund_amount) AS net_rev,
          SUM(gmv_amount) AS gmv
          FROM dw_sales.dws_sales_orders
          WHERE order_status = 'paid' AND is_sample = false
          GROUP BY region ORDER BY net_rev DESC LIMIT 100
        tags: [净营收, GMV, 大区]
        variants: [各大区净营收排名, 上个月各战区营收与流水对比]
        metric_codes: [net_rev, gmv]
        source: manual
        status: verified
        is_verified: true
      - code: gsql_top_category_refund_rate
        question: 哪个品类的退款率最高？
        dialect: postgres
        sql_text: >
          SELECT category,
          CASE WHEN SUM(gmv_amount) = 0 THEN 0
          ELSE SUM(refund_amount) / SUM(gmv_amount) END AS refund_rate
          FROM dw_sales.dws_sales_orders
          WHERE order_status = 'paid'
          GROUP BY category ORDER BY refund_rate DESC LIMIT 20
        tags: [退款率, 品类]
        variants: [退款占比最高的类目, 各品类退货率排行]
        metric_codes: [refund_rate]
        source: manual
        status: verified
        is_verified: true

business_rules:
  - code: rule_exclude_sample_and_test
    dataset_code: dws_sales_orders
    title: 默认剔除测试单与样品单
    rule_text: 除用户显式要求包含样品单或测试单外，所有销售统计默认剔除 test 与 sample 订单。
    rule_type: default_filter
    sql_expr: order_status <> 'test' AND is_sample = false
    triggers: [GMV, 净营收, 销售, 订单]
    priority: 10
    is_active: true
  - code: rule_revenue_means_net_rev
    dataset_code: dws_sales_orders
    title: '“营收/收入”默认指净营收'
    rule_text: >
      当用户仅提问“营收”、“收入”或“净卖”时，默认映射至已认证指标净营收（net_rev），而非 GMV。
    rule_type: terminology
    triggers: [营收, 收入, 卖了多少]
    priority: 20
    is_active: true
  - code: rule_exclude_clearance_note
    dataset_code: dws_sales_orders
    title: 清仓单口径提示
    rule_text: 涉及毛利或折扣分析时需明确说明是否包含清仓单（is_clearance = true）。
    rule_type: metric_policy
    sql_expr: is_clearance = false
    triggers: [毛利, 折扣, 清仓]
    priority: 50
    is_active: true
"""


async def ensure_demo_datasource(
    session: AsyncSession, *, tenant_id: uuid.UUID = DEFAULT_TENANT_ID
) -> DataSource:
    """Return existing datasource or create a fail-closed inactive placeholder for demo seed."""
    existing = (
        await session.execute(
            select(DataSource).where(
                DataSource.tenant_id == tenant_id,
                DataSource.name == "演示销售分析库",
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        return existing

    any_ds = (
        await session.execute(
            select(DataSource)
            .where(DataSource.tenant_id == tenant_id)
            .order_by(DataSource.created_at.asc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if any_ds is not None:
        return any_ds

    placeholder = DataSource(
        tenant_id=tenant_id,
        name="演示销售分析库",
        engine_type="postgresql",
        description="语义层演示种子占位数据源（未配置真实连接凭据，禁止直连查询）",
        connection_meta_json={"database": "dw_sales_demo", "seed_placeholder": True},
        credentials_encrypted="seed:not-configured",
        encryption_key_version="v1",
        is_read_only=True,
        is_active=False,
        last_test_status="seed_placeholder",
    )
    session.add(placeholder)
    await session.flush()
    return placeholder


async def seed_sales_demo_pack(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID = DEFAULT_TENANT_ID,
    owner_id: uuid.UUID | None = None,
    datasource_id: uuid.UUID | None = None,
) -> YamlImportSummary:
    """Idempotently seed the built-in '销售分析域' semantic demo pack."""
    if datasource_id is None:
        ds = await ensure_demo_datasource(session, tenant_id=tenant_id)
        datasource_id = ds.id
    repo = SemanticRepository(session)
    return await import_yaml_bundle(
        repo,
        SALES_DEMO_YAML,
        tenant_id=tenant_id,
        owner_id=owner_id,
        default_datasource_id=datasource_id,
        dry_run=False,
    )


async def _cli_main() -> None:
    settings = get_settings()
    init_db(settings)
    try:
        async with get_session_factory()() as session:
            summary = await seed_sales_demo_pack(session)
            logger.info("Seeded sales demo pack: %s", summary.model_dump())
            print(summary.model_dump_json(indent=2))
    finally:
        await dispose_db()


if __name__ == "__main__":
    asyncio.run(_cli_main())
