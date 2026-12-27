"""Declarative semantic YAML bundle for the '公安案件态势域' (`case_situation`) domain.

Covers 6 pre-joined analytical wide VIEWs (single-relation safe for SqlGlotQueryGuardrail):
- vw_case_situation_wide: 案件态势分析宽表 (1 row per unique case_number = 10,000 rows)
- vw_case_clue_link_wide: 案件线索关联分析宽表 (link grain + unlinked clues, dedup benchmark)
- vw_clue_intel_task_wide: 线索情报任务处置宽表 (30,000 unified rows)
- vw_person_gang_profile_wide: 人员团伙画像分析宽表 (19,200 rows)
- vw_behavior_order_wide: 出行住宿购物行为宽表 (100,000 rows)
- vw_entity_relation_wide: 多维关联关系分析宽表 (100,000 core relation rows)
"""

from __future__ import annotations

CASE_SITUATION_YAML = """
version: "1.0"
domain:
  code: case_situation
  name: 公安案件态势域
  description: >
    面向全虚构公安案件态势分析的语义域，覆盖案件（含盗抢）、线索情报任务、人员团伙、
    电话账号群组、出行住宿购物、涉案物品材料与多维关联关系。所有数据均为固定种子生成，
    仅用于本地智能问数与评测演练，不含任何真实身份或内部标识。
  egress_dlp_level: L2
  no_egress: false
  is_active: true

datasets:
  - code: vw_case_situation_wide
    name: 案件态势分析宽表
    description: >
      1行1案（10,000行无放大），预聚合盗抢子表、线索、情报、任务、嫌疑人、团伙、涉案物品与
      材料状态。默认范围覆盖全部案件（立案10,000、破案5,861、破案率58.61%），仅在用户明确
      提及盗抢/盗窃/抢劫/抢夺时才筛选 is_theft_case = true。
    source_schema: public
    source_table: vw_case_situation_wide
    default_time_column: case_time
    allow_track2_sql: true
    egress_dlp_level: L2
    no_egress: false
    is_active: true
    columns:
      - {name: case_number, type: text, role: key, comment: 案件编号}
      - {name: case_name, type: text, role: dimension, comment: 案件名称}
      - {name: case_time, type: date, role: time, comment: 立案日期}
      - {name: case_month, type: text, role: dimension, comment: 立案月份}
      - {name: solved_time, type: date, role: time, comment: 破案日期（模拟扩展）}
      - {name: close_time, type: date, role: time, comment: 结案日期（模拟扩展）}
      - {name: is_solved, type: boolean, role: dimension, comment: 是否破案}
      - {name: is_theft_case, type: boolean, role: dimension, comment: 是否盗抢案件}
      - {name: case_duration_days, type: integer, role: measure, comment: 办案时长(天)}
      - {name: case_type, type: text, role: dimension, comment: 案件类型}
      - {name: case_category, type: text, role: dimension, comment: 涉案类型}
      - {name: case_classify, type: text, role: dimension, comment: 案件种类}
      - {name: case_source, type: text, role: dimension, comment: 案件来源}
      - {name: case_source_system, type: text, role: dimension, comment: 案件来源系统}
      - {name: case_status, type: text, role: dimension, comment: 案件状态}
      - {name: scout_status, type: text, role: dimension, comment: 侦办状态}
      - {name: case_means, type: text, role: dimension, comment: 作案手段}
      - {name: belong_city, type: text, role: dimension, comment: 所属城市}
      - {name: belong_district, type: text, role: dimension, comment: 所属区县}
      - {name: business_domain, type: text, role: dimension, comment: 业务领域}
      - {name: major_name, type: text, role: dimension, comment: 主办民警}
      - {name: minor_name, type: text, role: dimension, comment: 承办民警}
      - {name: estimated_loss_amount, type: numeric, role: measure, comment: 估算涉案金额(元)}
      - {name: is_anomaly_flag, type: boolean, role: dimension, comment: 是否异常波动标记}
      - {name: theft_subtype, type: text, role: dimension, comment: 盗抢细类}
      - {name: case_location_type, type: text, role: dimension, comment: 案发场所类型}
      - {name: theft_loss_amount, type: numeric, role: measure, comment: 盗抢涉案金额(元)}
      - {name: theft_recovered_amount, type: numeric, role: measure, comment: 盗抢挽损金额(元)}
      - {name: is_serial_candidate, type: boolean, role: dimension, comment: 是否串并案候选}
      - {name: clue_link_cnt, type: integer, role: measure, comment: 线索关联记录数(不去重)}
      - {name: clue_cnt, type: integer, role: measure, comment: 关联线索数(去重)}
      - {name: model_clue_cnt, type: integer, role: measure, comment: 关联建模线索数}
      - {name: intel_cnt, type: integer, role: measure, comment: 关联情报数}
      - {name: task_cnt, type: integer, role: measure, comment: 关联任务数}
      - {name: overdue_task_cnt, type: integer, role: measure, comment: 关联超期任务数}
      - {name: has_linked_clue, type: boolean, role: dimension, comment: 是否关联线索}
      - {name: suspect_link_cnt, type: integer, role: measure, comment: 嫌疑人关联记录数(不去重)}
      - {name: suspect_cnt, type: integer, role: measure, comment: 关联嫌疑人数(去重)}
      - {name: gang_cnt, type: integer, role: measure, comment: 涉及团伙数}
      - {name: primary_gang_name, type: text, role: dimension, comment: 主关联团伙名称}
      - {name: primary_gang_type, type: text, role: dimension, comment: 主关联团伙类型}
      - {name: criminal_suspect_cnt, type: integer, role: measure, comment: 涉案前科嫌疑人数}
      - {name: key_person_suspect_cnt, type: integer, role: measure, comment: 涉案重点嫌疑人数}
      - {name: primary_disposal_measure, type: text, role: dimension, comment: 主要处置措施}
      - {name: case_item_cnt, type: integer, role: measure, comment: 涉案物品件数}
      - {name: material_record_cnt, type: integer, role: measure, comment: 材料上报批次数}
      - {name: upload_material_total, type: integer, role: measure, comment: 上报材料份数}
      - {name: has_complete_material, type: boolean, role: dimension, comment: 是否材料完整}
    metrics:
      - code: case_cnt
        name: 立案数
        description: >-
          统计周期内按案件编号去重后的全部立案总数（默认含盗抢与非盗抢，勿默认筛选盗抢）。
        expression_sql: COUNT(DISTINCT case_number)
        agg_type: count_distinct
        unit: 起
        status: certified
        version: v1.0
        synonyms: [案件数, 案件量, 立案量, 总案件数]
        metadata:
          time_field: case_time
          biz_def: 按唯一 case_number 去重统计全量立案数量。
          owner: 案件态势组
          team: 智能问数演练
      - code: solved_case_cnt
        name: 破案数
        description: >-
          统计周期内已完成破案（is_solved = true，覆盖已破案/已结案/移送起诉）的去重案件数，
          默认覆盖全量案件，勿默认筛选盗抢或仅限 case_status = '已破案'。
        expression_sql: COUNT(DISTINCT CASE WHEN is_solved = true THEN case_number END)
        agg_type: count_distinct
        unit: 起
        status: certified
        version: v1.0
        synonyms: [已破案件数, 破案量, 办结破案数]
        metadata:
          time_field: case_time
          biz_def: 模拟扩展字段 is_solved = true 的去重案件数（原始本体无独立破案时间字段）。
      - code: same_day_solved_case_cnt
        name: 当日破案数
        description: >-
          立案当日即破案（is_solved = true 且 case_duration_days = 0，即 solved_time =
          case_time）的去重案件数；“当日破案”指立案同日破案，非查询执行当天日期。
        expression_sql: >
          COUNT(DISTINCT CASE WHEN is_solved = true AND case_duration_days = 0
          THEN case_number END)
        agg_type: count_distinct
        unit: 起
        status: certified
        version: v1.0
        synonyms: [同日破案数, 当天破案数, 0天破案数, 当日侦破数]
        metadata:
          time_field: case_time
          biz_def: 按 case_duration_days = 0 口径统计立案同日破案案件数。
      - code: investigating_case_cnt
        name: 在侦案件数
        description: >-
          当前尚未破案（is_solved = false，覆盖在侦/立案侦查/挂起待核）的去重案件数，
          禁止仅筛选 case_status = '在侦'。
        expression_sql: COUNT(DISTINCT CASE WHEN is_solved = false THEN case_number END)
        agg_type: count_distinct
        unit: 起
        status: certified
        version: v1.0
        synonyms: [未破案件数, 在办案件数]
      - code: backlog_over_180d_case_cnt
        name: 超180天在侦积案数
        description: >-
          截至固定基准日 2026-12-26 立案已严格超过 180 天且仍未破案（is_solved = false）的
          去重案件数。未破案件的 case_duration_days 为 NULL，且含多种状态，必须使用
          (DATE '2026-12-26' - case_time) > 180 计算。
        expression_sql: >
          COUNT(DISTINCT CASE WHEN is_solved = false
          AND (DATE '2026-12-26' - case_time) > 180 THEN case_number END)
        agg_type: count_distinct
        unit: 起
        status: certified
        version: v1.0
        synonyms: [超期积案数, 超180天积案数, 超过180天仍在侦案件数, 长期在侦案件数, 积案数]
        metadata:
          time_field: case_time
          biz_def: 严格大于180天（AS_OF_DATE = 2026-12-26）的未破去重案件数。
      - code: theft_case_cnt
        name: 盗抢案件数
        description: 属于盗抢子类型（is_theft_case = true）的去重案件数。
        expression_sql: COUNT(DISTINCT CASE WHEN is_theft_case = true THEN case_number END)
        agg_type: count_distinct
        unit: 起
        status: certified
        version: v1.0
        synonyms: [盗窃抢劫案数, 盗抢案量]
      - code: theft_case_ratio
        name: 盗抢案件占比
        description: >-
          盗抢案件数占全部立案数的比例；分母必须为全量案件（严禁添加 is_theft_case = true 过滤）。
        expression_sql: >
          CASE WHEN COUNT(DISTINCT case_number) = 0 THEN 0
          ELSE COUNT(DISTINCT CASE WHEN is_theft_case = true THEN case_number END)::numeric
          / COUNT(DISTINCT case_number) END
        agg_type: ratio
        unit: "%"
        status: certified
        version: v1.0
        synonyms: [盗抢占比, 盗抢比例]
      - code: dedup_clearance_rate
        name: 去重破案率
        description: >-
          全量去重破案数除以去重立案数，防止关联线索/嫌疑人导致的扇出放大。
          默认覆盖全量案件（基线 58.61%），勿默认限定盗抢。
        expression_sql: >
          CASE WHEN COUNT(DISTINCT case_number) = 0 THEN 0
          ELSE COUNT(DISTINCT CASE WHEN is_solved = true THEN case_number END)::numeric
          / COUNT(DISTINCT case_number) END
        agg_type: ratio
        unit: "%"
        status: certified
        version: v1.0
        synonyms: [破案率, 侦破率, 去重侦破率]
        metadata:
          time_field: case_time
          biz_def: 分子分母均按 case_number 去重，严禁使用关联记录行数直接相除。
      - code: avg_solve_days
        name: 平均办案时长
        description: 已破案件从立案日期至破案日期的平均天数（含同日破案0天）。
        expression_sql: AVG(CASE WHEN is_solved = true THEN case_duration_days END)
        agg_type: avg
        unit: 天
        status: certified
        version: v1.0
        synonyms: [平均破案时长, 平均办案天数, 侦办周期]
      - code: median_solve_days
        name: 办案时长中位数
        description: 已破案件办案时长（case_duration_days）的50分位数（中位数）。
        expression_sql: >
          PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY case_duration_days)
          FILTER (WHERE is_solved = true AND case_duration_days IS NOT NULL)
        agg_type: custom
        unit: 天
        status: certified
        version: v1.0
        synonyms: [破案时长中位数, 办案天数中位数, P50办案时长]
      - code: p90_solve_days
        name: 办案时长P90
        description: 已破案件办案时长的90分位数（长尾周期监测）。
        expression_sql: >
          PERCENTILE_CONT(0.9) WITHIN GROUP (ORDER BY case_duration_days)
          FILTER (WHERE is_solved = true AND case_duration_days IS NOT NULL)
        agg_type: custom
        unit: 天
        status: certified
        version: v1.0
        synonyms: [P90办案时长, 90分位破案天数]
      - code: anomaly_case_cnt
        name: 异常高峰标记案件数
        description: 标记为异常波动高峰期（is_anomaly_flag = true）的去重案件数。
        expression_sql: COUNT(DISTINCT CASE WHEN is_anomaly_flag = true THEN case_number END)
        agg_type: count_distinct
        unit: 起
        status: certified
        version: v1.0
        synonyms: [异常案件数, 异常波动案件数, 高峰标记案件数]
      - code: clue_linked_case_cnt
        name: 线索关联案件数
        description: 至少关联1条线索的去重案件数。
        expression_sql: COUNT(DISTINCT CASE WHEN has_linked_clue = true THEN case_number END)
        agg_type: count_distinct
        unit: 起
        status: certified
        version: v1.0
        synonyms: [有线索案件数, 线索支撑案件数]
      - code: clue_linked_case_rate
        name: 案件线索支撑率
        description: 至少关联1条线索的案件占全部立案数的比例。
        expression_sql: >
          CASE WHEN COUNT(DISTINCT case_number) = 0 THEN 0
          ELSE COUNT(DISTINCT CASE WHEN has_linked_clue = true THEN case_number END)::numeric
          / COUNT(DISTINCT case_number) END
        agg_type: ratio
        unit: "%"
        status: certified
        version: v1.0
        synonyms: [线索关联案件占比, 线索覆盖率]
      - code: theft_loss_sum
        name: 盗抢涉案总金额
        description: 盗抢案件涉案损失金额合计（元）。
        expression_sql: SUM(theft_loss_amount)
        agg_type: sum
        unit: 元
        status: certified
        version: v1.0
        synonyms: [盗抢损失金额, 盗抢涉案额]
      - code: theft_recovery_rate
        name: 盗抢挽损率
        description: 盗抢案件挽损金额除以盗抢涉案金额。
        expression_sql: >
          CASE WHEN SUM(theft_loss_amount) = 0 THEN 0
          ELSE SUM(theft_recovered_amount) / SUM(theft_loss_amount) END
        agg_type: ratio
        unit: "%"
        status: certified
        version: v1.0
        synonyms: [挽损率, 追赃挽损率]
      - code: total_est_loss
        name: 估算涉案总金额
        description: 全部案件估算涉案金额合计（元）。
        expression_sql: SUM(estimated_loss_amount)
        agg_type: sum
        unit: 元
        status: certified
        version: v1.0
        synonyms: [涉案金额, 总案值, 损失总额]
      - code: material_complete_case_rate
        name: 案件材料完整率
        description: 至少有一批完整上报材料的案件占总立案数的比例。
        expression_sql: >
          CASE WHEN COUNT(DISTINCT case_number) = 0 THEN 0
          ELSE COUNT(DISTINCT CASE WHEN has_complete_material = true THEN case_number END)::numeric
          / COUNT(DISTINCT case_number) END
        agg_type: ratio
        unit: "%"
        status: certified
        version: v1.0
        synonyms: [材料完整率, 卷宗完整率]
      - code: serial_candidate_case_cnt
        name: 串并案候选数
        description: 标记为串并案候选（is_serial_candidate = true）的盗抢案件数。
        expression_sql: COUNT(DISTINCT CASE WHEN is_serial_candidate = true THEN case_number END)
        agg_type: count_distinct
        unit: 起
        status: certified
        version: v1.0
        synonyms: [可串并案件数, 疑似串并数]
    dimensions:
      - code: case_time
        name: 立案日期
        description: 案件立案的自然日期（2025-01-01 至 2026-12-26）。
        column_expr: case_time
        data_type: date
        is_time_dimension: true
        value_mode: time
        default_time_granularity: month
        allowed_granularities_json: [day, week, month, quarter, year]
        synonyms: [日期, 案发月份, 立案时间, 统计周期]
      - code: belong_city
        name: 所属城市
        description: 案件归属地市（全虚构广东10城分布）。
        column_expr: belong_city
        data_type: string
        value_mode: enum
        enum_values:
          - 广州市
          - 深圳市
          - 佛山市
          - 东莞市
          - 珠海市
          - 惠州市
          - 中山市
          - 汕头市
          - 江门市
          - 湛江市
        synonyms: [城市, 地区, 地市, 归属地市]
      - code: belong_district
        name: 所属区县
        description: 案件归属区县或镇街。
        column_expr: belong_district
        data_type: string
        value_mode: open_entity
        sync_source_table: public.vw_case_situation_wide
        sync_source_column: belong_district
        sync_max_values: 200
        synonyms: [区县, 辖区, 分局]
      - code: case_type
        name: 案件类型
        description: 刑事案件或行政案件。
        column_expr: case_type
        data_type: string
        value_mode: enum
        enum_values: [刑事案件, 行政案件]
        synonyms: [案件性质, 刑行类型]
      - code: case_category
        name: 涉案类型
        description: 具体案由分类（入室盗窃、电诈等）。
        column_expr: case_category
        data_type: string
        value_mode: enum
        enum_values:
          - 入室盗窃
          - 扒窃
          - 盗窃电动车
          - 盗窃车内财物
          - 抢夺
          - 抢劫
          - 电信网络诈骗
          - 网络赌博
          - 侵犯公民个人信息
          - 寻衅滋事
          - 帮助信息网络犯罪
        synonyms: [案由, 案件类别, 罪名分类]
      - code: case_source
        name: 案件来源
        description: 案件受理来源渠道。
        column_expr: case_source
        data_type: string
        value_mode: enum
        enum_values:
          - 群众报案
          - 线索核查转案
          - 情报研判转案
          - 巡查发现
          - 上级交办
          - 跨区域移交
        synonyms: [来源, 受理来源, 案源]
      - code: case_status
        name: 案件状态
        description: >-
          当前侦办处置状态（已破：已破案/已结案/移送起诉；未破：在侦/立案侦查/挂起待核）。
        column_expr: case_status
        data_type: string
        value_mode: enum
        enum_values: [已破案, 已结案, 移送起诉, 在侦, 立案侦查, 挂起待核]
        synonyms: [状态, 办案状态]
      - code: business_domain
        name: 业务领域
        description: 案件归属警种业务领域。
        column_expr: business_domain
        data_type: string
        value_mode: enum
        enum_values: [网安侦查, 刑侦侵财, 情报研判, 治安防控, 大数据建模]
        synonyms: [领域, 警种领域]
      - code: is_theft_case
        name: 是否盗抢案件
        description: 布尔标记，是否属于盗抢子类型（仅用户明确询问盗抢时才筛选）。
        column_expr: is_theft_case
        data_type: boolean
        value_mode: enum
        enum_values: ["true", "false"]
        synonyms: [盗抢标记]
      - code: is_solved
        name: 是否破案
        description: 布尔标记，模拟扩展破案口径（true含已破案/已结案/移送起诉）。
        column_expr: is_solved
        data_type: boolean
        value_mode: enum
        enum_values: ["true", "false"]
        synonyms: [破案标记]
      - code: is_anomaly_flag
        name: 是否异常波动标记
        description: 布尔标记，是否处于模拟注入的高发异常波动高峰期。
        column_expr: is_anomaly_flag
        data_type: boolean
        value_mode: enum
        enum_values: ["true", "false"]
        synonyms: [异常标记, 高峰标记]
      - code: has_linked_clue
        name: 是否关联线索
        description: 布尔标记，该案件是否至少关联1条线索。
        column_expr: has_linked_clue
        data_type: boolean
        value_mode: enum
        enum_values: ["true", "false"]
      - code: has_complete_material
        name: 是否材料完整
        description: 布尔标记，该案件是否至少有1份完整上报材料。
        column_expr: has_complete_material
        data_type: boolean
        value_mode: enum
        enum_values: ["true", "false"]
      - code: case_means
        name: 作案手段
        description: 具体作案手法（开放实体，已启用本地 pg_trgm 检索）。
        column_expr: case_means
        data_type: string
        value_mode: open_entity
        sync_source_table: public.vw_case_situation_wide
        sync_source_column: case_means
        sync_max_values: 200
        synonyms: [手段, 手法, 作案方式]
      - code: primary_gang_name
        name: 主关联团伙名称
        description: 案件主关联团伙（开放实体，无关联团伙记为“无关联团伙”）。
        column_expr: primary_gang_name
        data_type: string
        value_mode: open_entity
        sync_source_table: public.vw_case_situation_wide
        sync_source_column: primary_gang_name
        sync_max_values: 1000
        synonyms: [团伙, 涉案团伙]
    golden_sqls:
      - code: gs_case_overall_summary
        question: 全量立案数、破案数、在侦数、去重破案率和平均办案时长是多少？
        dialect: postgres
        sql_text: >
          SELECT
            COUNT(DISTINCT case_number) AS case_cnt,
            COUNT(DISTINCT CASE WHEN is_solved THEN case_number END) AS solved_case_cnt,
            COUNT(DISTINCT CASE WHEN NOT is_solved THEN case_number END) AS investigating_case_cnt,
            ROUND(
              COUNT(DISTINCT CASE WHEN is_solved THEN case_number END)::numeric
              / NULLIF(COUNT(DISTINCT case_number), 0) * 100,
              2
            ) AS dedup_clearance_rate_pct,
            ROUND(
              AVG(CASE WHEN is_solved THEN case_duration_days END)::numeric,
              2
            ) AS avg_solve_days
          FROM public.vw_case_situation_wide
          LIMIT 10
        tags: [总体态势, 立案, 破案, 去重破案率, 办案时长]
        metric_codes:
          - case_cnt
          - solved_case_cnt
          - investigating_case_cnt
          - dedup_clearance_rate
          - avg_solve_days
      - code: gs_case_backlog_and_same_day
        question: 当日破案案件数与截至2026-12-26超180天在侦积案数是多少？
        dialect: postgres
        sql_text: >
          SELECT
            COUNT(
              DISTINCT CASE WHEN is_solved = true AND case_duration_days = 0
              THEN case_number END
            ) AS same_day_solved_case_cnt,
            COUNT(
              DISTINCT CASE WHEN is_solved = false
              AND (DATE '2026-12-26' - case_time) > 180
              THEN case_number END
            ) AS backlog_over_180d_case_cnt
          FROM public.vw_case_situation_wide
          LIMIT 5
        tags: [当日破案, 积案, 边界值]
        metric_codes: [same_day_solved_case_cnt, backlog_over_180d_case_cnt]
      - code: gs_case_monthly_trend
        question: 2025至2026年按月统计立案数、盗抢案件数与去重破案率趋势？
        dialect: postgres
        sql_text: >
          SELECT
            case_month,
            COUNT(DISTINCT case_number) AS case_cnt,
            COUNT(DISTINCT CASE WHEN is_theft_case THEN case_number END) AS theft_case_cnt,
            COUNT(DISTINCT CASE WHEN is_solved THEN case_number END) AS solved_case_cnt,
            ROUND(
              COUNT(DISTINCT CASE WHEN is_solved THEN case_number END)::numeric
              / NULLIF(COUNT(DISTINCT case_number), 0) * 100,
              2
            ) AS dedup_clearance_rate_pct
          FROM public.vw_case_situation_wide
          GROUP BY case_month
          ORDER BY case_month ASC
          LIMIT 36
        tags: [时间趋势, 盗抢, 异常月份]
        metric_codes: [case_cnt, theft_case_cnt, dedup_clearance_rate]
      - code: gs_case_monthly_yoy_mom_template
        question: 按月展示立案数本期、同比基期、同比增长率、环比基期和环比增长率？
        dialect: postgres
        sql_text: >
          WITH monthly AS (
            SELECT
              case_month,
              COUNT(DISTINCT case_number) AS current_cnt
            FROM public.vw_case_situation_wide
            GROUP BY case_month
          )
          SELECT
            case_month,
            current_cnt,
            LAG(current_cnt, 12) OVER (ORDER BY case_month) AS yoy_base_cnt,
            ROUND(
              (current_cnt - LAG(current_cnt, 12) OVER (ORDER BY case_month))::numeric
              / NULLIF(LAG(current_cnt, 12) OVER (ORDER BY case_month), 0) * 100,
              2
            ) AS yoy_pct,
            LAG(current_cnt, 1) OVER (ORDER BY case_month) AS mom_base_cnt,
            ROUND(
              (current_cnt - LAG(current_cnt, 1) OVER (ORDER BY case_month))::numeric
              / NULLIF(LAG(current_cnt, 1) OVER (ORDER BY case_month), 0) * 100,
              2
            ) AS mom_pct
          FROM monthly
          ORDER BY case_month ASC
          LIMIT 36
        tags: [同比, 环比, 基期]
        metric_codes: [case_cnt]
      - code: gs_case_by_city_ranking
        question: 各城市立案数、破案数、去重破案率与盗抢涉案金额排名？
        dialect: postgres
        sql_text: >
          SELECT
            belong_city,
            COUNT(DISTINCT case_number) AS case_cnt,
            COUNT(DISTINCT CASE WHEN is_solved THEN case_number END) AS solved_case_cnt,
            ROUND(
              COUNT(DISTINCT CASE WHEN is_solved THEN case_number END)::numeric
              / NULLIF(COUNT(DISTINCT case_number), 0) * 100,
              2
            ) AS dedup_clearance_rate_pct,
            ROUND(SUM(theft_loss_amount), 2) AS theft_loss_sum
          FROM public.vw_case_situation_wide
          GROUP BY belong_city
          ORDER BY case_cnt DESC
          LIMIT 20
        tags: [地区分布, 排名, 去重破案率]
        metric_codes: [case_cnt, solved_case_cnt, dedup_clearance_rate, theft_loss_sum]
      - code: gs_case_by_source
        question: 不同案件来源的立案数、去重破案率和平均办案时长对比？
        dialect: postgres
        sql_text: >
          SELECT
            case_source,
            COUNT(DISTINCT case_number) AS case_cnt,
            ROUND(
              COUNT(DISTINCT CASE WHEN is_solved THEN case_number END)::numeric
              / NULLIF(COUNT(DISTINCT case_number), 0) * 100,
              2
            ) AS dedup_clearance_rate_pct,
            ROUND(
              AVG(CASE WHEN is_solved THEN case_duration_days END)::numeric,
              2
            ) AS avg_solve_days
          FROM public.vw_case_situation_wide
          GROUP BY case_source
          ORDER BY case_cnt DESC
          LIMIT 20
        tags: [案件来源, 办案时长]
        metric_codes: [case_cnt, dedup_clearance_rate, avg_solve_days]
      - code: gs_case_anomaly_months
        question: 哪些月份和城市出现立案异常高峰（含异常标记统计）？
        dialect: postgres
        sql_text: >
          SELECT
            case_month,
            belong_city,
            COUNT(DISTINCT case_number) AS case_cnt,
            COUNT(DISTINCT CASE WHEN is_anomaly_flag THEN case_number END) AS anomaly_case_cnt,
            ROUND(
              COUNT(DISTINCT CASE WHEN is_solved THEN case_number END)::numeric
              / NULLIF(COUNT(DISTINCT case_number), 0) * 100,
              2
            ) AS dedup_clearance_rate_pct
          FROM public.vw_case_situation_wide
          WHERE is_anomaly_flag = true
          GROUP BY case_month, belong_city
          ORDER BY case_cnt DESC
          LIMIT 20
        tags: [异常检测, 高峰期]
      - code: gs_case_theft_subtype_recovery
        question: 盗抢案件各细类的案件数、涉案金额和挽损率是多少？
        dialect: postgres
        sql_text: >
          SELECT
            theft_subtype,
            COUNT(DISTINCT case_number) AS theft_case_cnt,
            ROUND(SUM(theft_loss_amount), 2) AS loss_amount,
            ROUND(SUM(theft_recovered_amount), 2) AS recovered_amount,
            ROUND(
              SUM(theft_recovered_amount) / NULLIF(SUM(theft_loss_amount), 0) * 100,
              2
            ) AS recovery_rate_pct
          FROM public.vw_case_situation_wide
          WHERE is_theft_case = true
          GROUP BY theft_subtype
          ORDER BY theft_case_cnt DESC
          LIMIT 20
        tags: [盗抢, 挽损率]
        metric_codes: [theft_case_cnt, theft_loss_sum, theft_recovery_rate]
      - code: gs_case_duration_distribution
        question: 已破案件办案时长分布（当日破案、1-7天、8-30天、31-90天、90天以上）？
        dialect: postgres
        sql_text: >
          SELECT
            CASE
              WHEN case_duration_days = 0 THEN '0天(当日破案)'
              WHEN case_duration_days <= 7 THEN '1-7天'
              WHEN case_duration_days <= 30 THEN '8-30天'
              WHEN case_duration_days <= 90 THEN '31-90天'
              ELSE '90天以上'
            END AS duration_bucket,
            COUNT(DISTINCT case_number) AS solved_case_cnt
          FROM public.vw_case_situation_wide
          WHERE is_solved = true
          GROUP BY 1
          ORDER BY solved_case_cnt DESC
          LIMIT 10
        tags: [办案时长, 边界值]
      - code: gs_case_top_serial_gangs
        question: 关联案件数最多的前10个团伙及其破案情况（串并案重点）？
        dialect: postgres
        sql_text: >
          SELECT
            primary_gang_name,
            primary_gang_type,
            COUNT(DISTINCT case_number) AS case_cnt,
            COUNT(DISTINCT CASE WHEN is_solved THEN case_number END) AS solved_cnt,
            COUNT(DISTINCT CASE WHEN NOT is_solved THEN case_number END) AS investigating_cnt
          FROM public.vw_case_situation_wide
          WHERE primary_gang_name <> '无关联团伙'
          GROUP BY primary_gang_name, primary_gang_type
          ORDER BY case_cnt DESC
          LIMIT 10
        tags: [串并案, 团伙分析]
      - code: gs_case_material_completeness
        question: 各业务领域的案件材料完整率和平均涉案物品件数？
        dialect: postgres
        sql_text: >
          SELECT
            business_domain,
            COUNT(DISTINCT case_number) AS case_cnt,
            ROUND(
              COUNT(DISTINCT CASE WHEN has_complete_material THEN case_number END)::numeric
              / NULLIF(COUNT(DISTINCT case_number), 0) * 100,
              2
            ) AS material_complete_rate_pct,
            ROUND(AVG(case_item_cnt)::numeric, 2) AS avg_item_cnt
          FROM public.vw_case_situation_wide
          GROUP BY business_domain
          ORDER BY case_cnt DESC
          LIMIT 20
        tags: [案件材料, 涉案物品]
        metric_codes: [material_complete_case_rate]
      - code: gs_case_yoy_2025_2026
        question: 2025年与2026年立案数、盗抢案数及去重破案率年度对比？
        dialect: postgres
        sql_text: >
          SELECT
            EXTRACT(YEAR FROM case_time)::int AS case_year,
            COUNT(DISTINCT case_number) AS case_cnt,
            COUNT(DISTINCT CASE WHEN is_theft_case THEN case_number END) AS theft_case_cnt,
            ROUND(
              COUNT(DISTINCT CASE WHEN is_solved THEN case_number END)::numeric
              / NULLIF(COUNT(DISTINCT case_number), 0) * 100,
              2
            ) AS dedup_clearance_rate_pct,
            ROUND(
              AVG(CASE WHEN is_solved THEN case_duration_days END)::numeric,
              2
            ) AS avg_solve_days
          FROM public.vw_case_situation_wide
          GROUP BY 1
          ORDER BY 1 ASC
          LIMIT 5
        tags: [年度对比, 同比]

  - code: vw_case_clue_link_wide
    name: 案件线索关联分析宽表
    description: >
      关联明细粒度宽表（包含重复线索-案件链接及未挂接孤立线索），专用于校验去重破案率、
      孤立线索数、关联去重案件数与线索关联率，对比不去重行数与按 case_number/clue_id 去重结果。
    source_schema: public
    source_table: vw_case_clue_link_wide
    default_time_column: link_date
    allow_track2_sql: true
    egress_dlp_level: L2
    no_egress: false
    is_active: true
    columns:
      - {name: link_id, type: text, role: key, comment: 关联记录ID}
      - {name: clue_id, type: text, role: key, comment: 线索ID}
      - {name: case_number, type: text, role: key, comment: 案件编号(孤立线索为空)}
      - {name: link_date, type: date, role: time, comment: 关联日期}
      - {name: link_source, type: text, role: dimension, comment: 关联来源}
      - {name: clue_type, type: text, role: dimension, comment: 线索类型}
      - {name: clue_value_type, type: text, role: dimension, comment: 线索要素类型}
      - {name: clue_status, type: text, role: dimension, comment: 线索状态}
      - {name: clue_level, type: text, role: dimension, comment: 线索层级}
      - {name: is_model_clue, type: boolean, role: dimension, comment: 是否建模线索}
      - {name: clue_create_date, type: date, role: time, comment: 线索创建日期}
      - {name: model_name, type: text, role: dimension, comment: 建模模型名称}
      - {name: model_feedback_flag, type: text, role: dimension, comment: 建模线索是否反馈}
      - {name: case_time, type: date, role: time, comment: 立案日期}
      - {name: solved_time, type: date, role: time, comment: 破案日期}
      - {name: is_solved, type: boolean, role: dimension, comment: 是否破案}
      - {name: is_theft_case, type: boolean, role: dimension, comment: 是否盗抢案件}
      - {name: case_duration_days, type: integer, role: measure, comment: 办案时长(天)}
      - {name: case_type, type: text, role: dimension, comment: 案件类型}
      - {name: case_category, type: text, role: dimension, comment: 涉案类型}
      - {name: case_source, type: text, role: dimension, comment: 案件来源}
      - {name: case_status, type: text, role: dimension, comment: 案件状态}
      - {name: belong_city, type: text, role: dimension, comment: 所属城市}
      - {name: belong_district, type: text, role: dimension, comment: 所属区县}
      - {name: business_domain, type: text, role: dimension, comment: 业务领域}
      - {name: is_linked_to_case, type: boolean, role: dimension, comment: 是否已关联案件}
    metrics:
      - code: orphan_clue_cnt
        name: 孤立线索数
        description: >-
          未关联任何案件（is_linked_to_case = false，case_number 为 NULL）的去重线索数。
          禁止使用 linked_dedup_clue_cnt 叠加反向条件。
        expression_sql: COUNT(DISTINCT CASE WHEN is_linked_to_case = false THEN clue_id END)
        agg_type: count_distinct
        unit: 条
        status: certified
        version: v1.0
        synonyms: [未关联线索数, 未关联任何案件的孤立线索数, 未挂接线索数, 孤立线索]
      - code: total_clue_cnt
        name: 全部线索数
        description: 包含孤立线索与已关联线索在内的全部去重线索总数。
        expression_sql: COUNT(DISTINCT clue_id)
        agg_type: count_distinct
        unit: 条
        status: certified
        version: v1.0
        synonyms: [线索总数, 去重线索总数, 总线索数]
      - code: clue_link_row_cnt
        name: 线索案件关联记录数
        description: >-
          含重复链接在内的线索-案件关联明细行数（已关联部分），不可用于替代去重案件数或线索数。
        expression_sql: COUNT(CASE WHEN is_linked_to_case = true THEN 1 END)
        agg_type: count
        unit: 条
        status: certified
        version: v1.0
      - code: linked_dedup_clue_cnt
        name: 去重关联线索数
        description: >-
          仅统计已关联案件（is_linked_to_case = true）的唯一 clue_id 数量；
          不适用于孤立线索，也不适用于统计去重案件数。
        expression_sql: COUNT(DISTINCT CASE WHEN is_linked_to_case = true THEN clue_id END)
        agg_type: count_distinct
        unit: 条
        status: certified
        version: v1.0
        synonyms: [已关联线索数, 已关联去重线索数]
      - code: linked_dedup_case_cnt
        name: 关联去重案件数
        description: >-
          已关联线索对应的去重案件数（按 case_number 去重，排除孤立线索）。
          统计各线索类型关联案件数时必须使用本指标，不得用去重线索数替代。
        expression_sql: COUNT(DISTINCT CASE WHEN is_linked_to_case = true THEN case_number END)
        agg_type: count_distinct
        unit: 起
        status: certified
        version: v1.0
        synonyms: [关联案件数, 线索关联案件数, 去重关联案件数, 有关联线索的案件数]
      - code: linked_solved_case_cnt
        name: 线索关联已破案件数
        description: >-
          有关联线索且已破案（is_linked_to_case = true AND is_solved = true）的去重案件数
          （按 case_number 去重，严禁计关联行或去重线索数）。
        expression_sql: >
          COUNT(DISTINCT CASE WHEN is_linked_to_case = true AND is_solved = true
          THEN case_number END)
        agg_type: count_distinct
        unit: 起
        status: certified
        version: v1.0
        synonyms: [有关联线索的已破案件数, 关联已破案件数, 已破关联案件数]
      - code: clue_link_rate
        name: 线索关联案件率
        description: 已关联案件的去重线索数占全部去重线索数（含孤立线索）的比例。
        expression_sql: >
          CASE WHEN COUNT(DISTINCT clue_id) = 0 THEN 0
          ELSE COUNT(DISTINCT CASE WHEN is_linked_to_case = true THEN clue_id END)::numeric
          / COUNT(DISTINCT clue_id) END
        agg_type: ratio
        unit: "%"
        status: certified
        version: v1.0
      - code: link_dedup_clearance_rate
        name: 线索关联口径去重破案率
        description: 在线索关联宽表上严格按 case_number 去重计算破案率（禁止按关联行直接算）。
        expression_sql: >
          CASE WHEN COUNT(DISTINCT case_number) = 0 THEN 0
          ELSE COUNT(DISTINCT CASE WHEN is_solved = true THEN case_number END)::numeric
          / COUNT(DISTINCT case_number) END
        agg_type: ratio
        unit: "%"
        status: certified
        version: v1.0
    dimensions:
      - code: link_date
        name: 关联日期
        column_expr: link_date
        data_type: date
        is_time_dimension: true
        value_mode: time
        default_time_granularity: month
        allowed_granularities_json: [day, week, month, quarter, year]
      - code: clue_type
        name: 线索类型
        column_expr: clue_type
        data_type: string
        value_mode: enum
        enum_values: [基础线索, 涉网线索, 串并线索, 建模线索]
      - code: is_linked_to_case
        name: 是否已关联案件
        column_expr: is_linked_to_case
        data_type: boolean
        value_mode: enum
        enum_values: ["true", "false"]
        synonyms: [关联标记, 孤立标记]
      - code: is_solved
        name: 是否破案
        column_expr: is_solved
        data_type: boolean
        value_mode: enum
        enum_values: ["true", "false"]
      - code: is_theft_case
        name: 是否盗抢案件
        column_expr: is_theft_case
        data_type: boolean
        value_mode: enum
        enum_values: ["true", "false"]
      - code: case_status
        name: 案件状态
        column_expr: case_status
        data_type: string
        value_mode: enum
        enum_values: [已破案, 已结案, 移送起诉, 在侦, 立案侦查, 挂起待核]
      - code: case_type
        name: 案件类型
        column_expr: case_type
        data_type: string
        value_mode: enum
        enum_values: [刑事案件, 行政案件]
      - code: business_domain
        name: 业务领域
        column_expr: business_domain
        data_type: string
        value_mode: enum
        enum_values: [网安侦查, 刑侦侵财, 情报研判, 治安防控, 大数据建模]
      - code: model_name
        name: 建模模型名称
        column_expr: model_name
        data_type: string
        value_mode: open_entity
        sync_source_table: public.vw_case_clue_link_wide
        sync_source_column: model_name
        sync_max_values: 100
      - code: belong_city
        name: 所属城市
        column_expr: belong_city
        data_type: string
        value_mode: enum
        enum_values:
          - 广州市
          - 深圳市
          - 佛山市
          - 东莞市
          - 珠海市
          - 惠州市
          - 中山市
          - 汕头市
          - 江门市
          - 湛江市
    golden_sqls:
      - code: gs_clue_case_dedup_compare
        question: 对比线索案件关联表的原始记录数、去重案件数与去重破案率 vs 不去重行破案率差异？
        dialect: postgres
        sql_text: >
          SELECT
            COUNT(*) AS link_rows,
            COUNT(DISTINCT case_number) AS dedup_cases,
            COUNT(DISTINCT CASE WHEN is_solved THEN case_number END) AS dedup_solved_cases,
            ROUND(
              COUNT(DISTINCT CASE WHEN is_solved THEN case_number END)::numeric
              / NULLIF(COUNT(DISTINCT case_number), 0) * 100,
              2
            ) AS dedup_clearance_pct,
            ROUND(
              COUNT(CASE WHEN is_solved THEN 1 END)::numeric
              / NULLIF(COUNT(*), 0) * 100,
              2
            ) AS naive_row_clearance_pct
          FROM public.vw_case_clue_link_wide
          WHERE is_linked_to_case = true
          LIMIT 5
        tags: [去重口径, 线索关联, 破案率]
      - code: gs_model_clue_feedback
        question: 各建模模型产生的线索数量、关联案件数与反馈率？
        dialect: postgres
        sql_text: >
          SELECT
            model_name,
            COUNT(DISTINCT clue_id) AS clue_cnt,
            COUNT(DISTINCT case_number) AS linked_case_cnt,
            ROUND(
              COUNT(DISTINCT CASE WHEN model_feedback_flag = '1' THEN clue_id END)::numeric
              / NULLIF(COUNT(DISTINCT clue_id), 0) * 100,
              2
            ) AS feedback_rate_pct
          FROM public.vw_case_clue_link_wide
          WHERE is_model_clue = true
          GROUP BY model_name
          ORDER BY clue_cnt DESC
          LIMIT 20
        tags: [建模线索, 反馈率]
      - code: gs_orphan_clue_count
        question: 未关联任何案件的孤立线索按城市和类型分布如何？
        dialect: postgres
        sql_text: >
          SELECT
            belong_city,
            clue_type,
            COUNT(DISTINCT clue_id) AS orphan_clue_cnt
          FROM public.vw_case_clue_link_wide
          WHERE is_linked_to_case = false
          GROUP BY belong_city, clue_type
          ORDER BY orphan_clue_cnt DESC
          LIMIT 30
        tags: [孤立线索, 边界值]
        metric_codes: [orphan_clue_cnt]

  - code: vw_clue_intel_task_wide
    name: 线索情报任务处置宽表
    description: 统一汇总线索(18,000)、情报(5,000)、任务(7,000)共30,000条运营记录与跨表关联数量。
    source_schema: public
    source_table: vw_clue_intel_task_wide
    default_time_column: create_time
    allow_track2_sql: true
    egress_dlp_level: L2
    no_egress: false
    is_active: true
    columns:
      - {name: record_category, type: text, role: dimension, comment: 记录大类(线索/情报/任务)}
      - {name: record_id, type: text, role: key, comment: 业务唯一编号}
      - {name: sub_type, type: text, role: dimension, comment: 业务细类}
      - {name: status, type: text, role: dimension, comment: 处置状态}
      - {name: create_time, type: date, role: time, comment: 创建日期}
      - {name: belong_city, type: text, role: dimension, comment: 所属城市}
      - {name: belong_district, type: text, role: dimension, comment: 所属区县}
      - {name: business_domain, type: text, role: dimension, comment: 业务领域}
      - {name: is_model_clue, type: boolean, role: dimension, comment: 是否建模线索}
      - {name: model_name, type: text, role: dimension, comment: 模型名称}
      - {name: feedback_flag, type: text, role: dimension, comment: 是否反馈}
      - {name: transfer_case_flag, type: text, role: dimension, comment: 情报是否转案}
      - {name: published_flag, type: text, role: dimension, comment: 情报是否出刊}
      - {name: cluster_initiated_flag, type: text, role: dimension, comment: 情报是否发集群}
      - {name: leadership_approve_flag, type: text, role: dimension, comment: 是否有领导批示}
      - {name: reply_flag, type: text, role: dimension, comment: 任务是否回复}
      - {name: overdue_flag, type: text, role: dimension, comment: 任务是否超期}
      - {name: case_filed_flag, type: text, role: dimension, comment: 任务/情报是否立案}
      - {name: linked_case_cnt, type: integer, role: measure, comment: 关联案件数(去重)}
      - {name: linked_intel_cnt, type: integer, role: measure, comment: 关联情报数(去重)}
      - {name: linked_task_cnt, type: integer, role: measure, comment: 关联任务数(去重)}
    metrics:
      - code: intel_transfer_case_rate
        name: 情报转案率
        description: 转案标记为1的情报占全部情报的比例。
        expression_sql: >
          CASE WHEN COUNT(CASE WHEN record_category = '情报' THEN 1 END) = 0 THEN 0
          ELSE COUNT(CASE WHEN record_category = '情报'
          AND transfer_case_flag = '1' THEN 1 END)::numeric
          / COUNT(CASE WHEN record_category = '情报' THEN 1 END) END
        agg_type: ratio
        unit: "%"
        status: certified
        version: v1.0
      - code: task_overdue_rate
        name: 任务超期率
        description: 超期标记为1的任务占全部任务的比例。
        expression_sql: >
          CASE WHEN COUNT(CASE WHEN record_category = '任务' THEN 1 END) = 0 THEN 0
          ELSE COUNT(CASE WHEN record_category = '任务'
          AND overdue_flag = '1' THEN 1 END)::numeric
          / COUNT(CASE WHEN record_category = '任务' THEN 1 END) END
        agg_type: ratio
        unit: "%"
        status: certified
        version: v1.0
      - code: task_reply_rate
        name: 任务回复率
        description: 已回复任务占全部任务的比例。
        expression_sql: >
          CASE WHEN COUNT(CASE WHEN record_category = '任务' THEN 1 END) = 0 THEN 0
          ELSE COUNT(CASE WHEN record_category = '任务'
          AND reply_flag = '1' THEN 1 END)::numeric
          / COUNT(CASE WHEN record_category = '任务' THEN 1 END) END
        agg_type: ratio
        unit: "%"
        status: certified
        version: v1.0
    dimensions:
      - code: create_time
        name: 创建日期
        column_expr: create_time
        data_type: date
        is_time_dimension: true
        value_mode: time
        default_time_granularity: month
        allowed_granularities_json: [day, week, month, quarter, year]
      - code: record_category
        name: 记录大类
        column_expr: record_category
        data_type: string
        value_mode: enum
        enum_values: [线索, 情报, 任务]
      - code: belong_city
        name: 所属城市
        column_expr: belong_city
        data_type: string
        value_mode: enum
        enum_values:
          - 广州市
          - 深圳市
          - 佛山市
          - 东莞市
          - 珠海市
          - 惠州市
          - 中山市
          - 汕头市
          - 江门市
          - 湛江市
    golden_sqls:
      - code: gs_cit_category_summary
        question: 线索、情报、任务三大类的数量及跨表关联案件总数？
        dialect: postgres
        sql_text: >
          SELECT
            record_category,
            COUNT(*) AS total_cnt,
            SUM(CASE WHEN linked_case_cnt > 0 THEN 1 ELSE 0 END) AS has_case_cnt,
            ROUND(AVG(linked_case_cnt)::numeric, 2) AS avg_linked_cases
          FROM public.vw_clue_intel_task_wide
          GROUP BY record_category
          ORDER BY total_cnt DESC
          LIMIT 10
        tags: [线索情报任务, 跨表关联]
      - code: gs_task_overdue_by_city
        question: 各城市的任务总数、超期率、回复率与立案率？
        dialect: postgres
        sql_text: >
          SELECT
            belong_city,
            COUNT(*) AS task_cnt,
            ROUND(
              SUM(CASE WHEN overdue_flag = '1' THEN 1 ELSE 0 END)::numeric
              / NULLIF(COUNT(*), 0) * 100,
              2
            ) AS overdue_rate_pct,
            ROUND(
              SUM(CASE WHEN reply_flag = '1' THEN 1 ELSE 0 END)::numeric
              / NULLIF(COUNT(*), 0) * 100,
              2
            ) AS reply_rate_pct,
            ROUND(
              SUM(CASE WHEN case_filed_flag = '1' THEN 1 ELSE 0 END)::numeric
              / NULLIF(COUNT(*), 0) * 100,
              2
            ) AS case_filed_rate_pct
          FROM public.vw_clue_intel_task_wide
          WHERE record_category = '任务'
          GROUP BY belong_city
          ORDER BY overdue_rate_pct DESC
          LIMIT 20
        tags: [任务超期, 地区分布]
        metric_codes: [task_overdue_rate, task_reply_rate]
      - code: gs_intel_transfer_by_type
        question: 各类型情报的出刊数、领导批示数与转案率？
        dialect: postgres
        sql_text: >
          SELECT
            sub_type AS intel_type,
            COUNT(*) AS intel_cnt,
            SUM(CASE WHEN published_flag = '1' THEN 1 ELSE 0 END) AS published_cnt,
            SUM(CASE WHEN leadership_approve_flag = '1' THEN 1 ELSE 0 END) AS approved_cnt,
            ROUND(
              SUM(CASE WHEN transfer_case_flag = '1' THEN 1 ELSE 0 END)::numeric
              / NULLIF(COUNT(*), 0) * 100,
              2
            ) AS transfer_rate_pct
          FROM public.vw_clue_intel_task_wide
          WHERE record_category = '情报'
          GROUP BY sub_type
          ORDER BY intel_cnt DESC
          LIMIT 20
        tags: [情报转案, 研判]
        metric_codes: [intel_transfer_case_rate]

  - code: vw_person_gang_profile_wide
    name: 人员团伙画像分析宽表
    description: >-
      19,200名虚构自然人宽表画像，关联7类人员子类型标签、团伙归属、涉案数、手机号与网络账号数。
    source_schema: public
    source_table: vw_person_gang_profile_wide
    allow_track2_sql: true
    egress_dlp_level: L2
    no_egress: false
    is_active: true
    columns:
      - {name: cert_number, type: text, role: key, comment: 虚构证件号码}
      - {name: realname, type: text, role: dimension, comment: 虚构姓名}
      - {name: sex, type: smallint, role: dimension, comment: 性别代码(1男2女)}
      - {name: birthday, type: date, role: dimension, comment: 出生日期}
      - {name: belong_city, type: text, role: dimension, comment: 所属城市}
      - {name: belong_district, type: text, role: dimension, comment: 所属区县}
      - {name: occupation, type: text, role: dimension, comment: 职业}
      - {name: person_level, type: text, role: dimension, comment: 人员等级}
      - {name: person_label, type: text, role: dimension, comment: 人员标签}
      - {name: is_suspect, type: boolean, role: dimension, comment: 是否嫌疑人}
      - {name: is_key_person, type: boolean, role: dimension, comment: 是否重点人员}
      - {name: key_person_type, type: text, role: dimension, comment: 重点人员类型}
      - {name: is_criminal_record, type: boolean, role: dimension, comment: 是否前科人员}
      - {name: criminal_type, type: text, role: dimension, comment: 前科类型}
      - {name: is_permanent_resident, type: boolean, role: dimension, comment: 是否常驻人员}
      - {name: is_mental_disorder, type: boolean, role: dimension, comment: 是否精障人员}
      - {name: is_knife_buyer, type: boolean, role: dimension, comment: 是否购刀人员}
      - {name: is_gig_worker, type: boolean, role: dimension, comment: 是否新业态人员}
      - {name: gang_cnt, type: integer, role: measure, comment: 加入团伙数}
      - {name: primary_gang_id, type: text, role: dimension, comment: 主团伙编号}
      - {name: primary_gang_name, type: text, role: dimension, comment: 主团伙名称}
      - {name: primary_gang_type, type: text, role: dimension, comment: 主团伙类型}
      - {name: primary_gang_risk_level, type: text, role: dimension, comment: 主团伙风险等级}
      - {name: involved_case_cnt, type: integer, role: measure, comment: 涉案数(去重)}
      - {name: suspect_case_link_cnt, type: integer, role: measure, comment: 涉案关系数(含重复)}
      - {name: primary_disposal_measure, type: text, role: dimension, comment: 主要处置措施}
      - {name: is_serial_suspect, type: boolean, role: dimension, comment: 是否跨案串并嫌疑人}
      - {name: mobile_cnt, type: integer, role: measure, comment: 关联手机号数}
      - {name: account_cnt, type: integer, role: measure, comment: 关联网络账号数}
      - {name: data_source_code, type: text, role: dimension, comment: 数据来源代码}
    metrics:
      - code: person_cnt
        name: 人员总数
        expression_sql: COUNT(DISTINCT cert_number)
        agg_type: count_distinct
        unit: 人
        status: certified
        version: v1.0
      - code: serial_suspect_cnt
        name: 跨案串并嫌疑人数
        description: 涉及2起及以上不同案件的嫌疑人数。
        expression_sql: COUNT(DISTINCT CASE WHEN is_serial_suspect = true THEN cert_number END)
        agg_type: count_distinct
        unit: 人
        status: certified
        version: v1.0
    dimensions:
      - code: belong_city
        name: 所属城市
        column_expr: belong_city
        data_type: string
        value_mode: enum
        enum_values:
          - 广州市
          - 深圳市
          - 佛山市
          - 东莞市
          - 珠海市
          - 惠州市
          - 中山市
          - 汕头市
          - 江门市
          - 湛江市
      - code: primary_gang_type
        name: 主团伙类型
        column_expr: primary_gang_type
        data_type: string
        value_mode: enum
        enum_values: [盗抢团伙, 电诈洗钱团伙, 涉赌推广团伙, 两卡黑产团伙, 窃密盗号团伙, 无关联团伙]
    golden_sqls:
      - code: gs_person_subtype_overlap
        question: 嫌疑人中同时为前科人员、重点人员、购刀人员与跨案串并嫌疑人的各有多少人？
        dialect: postgres
        sql_text: >
          SELECT
            COUNT(DISTINCT cert_number) AS total_persons,
            COUNT(DISTINCT CASE WHEN is_suspect THEN cert_number END) AS suspect_cnt,
            COUNT(
              DISTINCT CASE WHEN is_suspect AND is_criminal_record
              THEN cert_number END
            ) AS criminal_suspect_cnt,
            COUNT(
              DISTINCT CASE WHEN is_suspect AND is_key_person
              THEN cert_number END
            ) AS key_suspect_cnt,
            COUNT(
              DISTINCT CASE WHEN is_suspect AND is_knife_buyer
              THEN cert_number END
            ) AS knife_suspect_cnt,
            COUNT(DISTINCT CASE WHEN is_serial_suspect THEN cert_number END) AS serial_suspect_cnt
          FROM public.vw_person_gang_profile_wide
          LIMIT 5
        tags: [人员画像, 串并案]
      - code: gs_top_serial_suspects
        question: 涉及案件数最多的前10名嫌疑人及其团伙与前科标签？
        dialect: postgres
        sql_text: >
          SELECT
            realname,
            belong_city,
            primary_gang_name,
            is_criminal_record,
            involved_case_cnt,
            mobile_cnt,
            account_cnt
          FROM public.vw_person_gang_profile_wide
          WHERE involved_case_cnt > 0
          ORDER BY involved_case_cnt DESC, suspect_case_link_cnt DESC
          LIMIT 10
        tags: [串并案, 嫌疑人排名]

  - code: vw_behavior_order_wide
    name: 出行住宿购物行为宽表
    description: 统一汇总出行(35,000)、宾馆(30,000)、购物(35,000)共100,000条行为订单并关联人员属性。
    source_schema: public
    source_table: vw_behavior_order_wide
    default_time_column: order_time
    allow_track2_sql: true
    egress_dlp_level: L2
    no_egress: false
    is_active: true
    columns:
      - {name: order_category, type: text, role: dimension, comment: 订单类别}
      - {name: order_id, type: text, role: key, comment: 订单编号}
      - {name: order_time, type: date, role: time, comment: 下单日期}
      - {name: order_status, type: text, role: dimension, comment: 订单状态}
      - {name: person_cert_number, type: text, role: key, comment: 关联人员虚构证件号}
      - {name: person_name, type: text, role: dimension, comment: 关联人员虚构姓名}
      - {name: person_city, type: text, role: dimension, comment: 人员所属城市}
      - {name: target_city, type: text, role: dimension, comment: 目的/入住/收货城市}
      - {name: item_summary, type: text, role: dimension, comment: 出行方式/宾馆/商品摘要}
      - {name: payment_amount, type: numeric, role: measure, comment: 支付金额(元)}
      - {name: is_suspect_person, type: boolean, role: dimension, comment: 是否嫌疑人订单}
      - {name: is_key_person, type: boolean, role: dimension, comment: 是否重点人员订单}
      - {name: is_knife_related, type: boolean, role: dimension, comment: 是否刀具相关购物}
      - {name: data_source_code, type: text, role: dimension, comment: 数据来源代码}
    metrics:
      - code: behavior_order_cnt
        name: 行为订单总数
        expression_sql: COUNT(*)
        agg_type: count
        unit: 笔
        status: certified
        version: v1.0
      - code: behavior_order_amount
        name: 行为订单总金额
        expression_sql: SUM(payment_amount)
        agg_type: sum
        unit: 元
        status: certified
        version: v1.0
    dimensions:
      - code: order_time
        name: 下单日期
        column_expr: order_time
        data_type: date
        is_time_dimension: true
        value_mode: time
        default_time_granularity: month
        allowed_granularities_json: [day, week, month, quarter, year]
      - code: order_category
        name: 订单类别
        column_expr: order_category
        data_type: string
        value_mode: enum
        enum_values: [出行订单, 宾馆订单, 购物订单]
    golden_sqls:
      - code: gs_order_by_category_suspect
        question: 出行、宾馆、购物三类订单总量、总金额及嫌疑人订单占比？
        dialect: postgres
        sql_text: >
          SELECT
            order_category,
            COUNT(*) AS order_cnt,
            ROUND(SUM(payment_amount), 2) AS total_amount,
            SUM(CASE WHEN is_suspect_person THEN 1 ELSE 0 END) AS suspect_order_cnt,
            ROUND(
              SUM(CASE WHEN is_suspect_person THEN 1 ELSE 0 END)::numeric
              / NULLIF(COUNT(*), 0) * 100,
              2
            ) AS suspect_ratio_pct
          FROM public.vw_behavior_order_wide
          GROUP BY order_category
          ORDER BY order_cnt DESC
          LIMIT 10
        tags: [出行住宿购物, 嫌疑人行为]
      - code: gs_knife_shopping_by_city
        question: 涉刀相关购物订单按收货城市分布及重点人员占比？
        dialect: postgres
        sql_text: >
          SELECT
            target_city,
            COUNT(*) AS knife_order_cnt,
            SUM(CASE WHEN is_key_person THEN 1 ELSE 0 END) AS key_person_order_cnt,
            ROUND(SUM(payment_amount), 2) AS total_amount
          FROM public.vw_behavior_order_wide
          WHERE is_knife_related = true
          GROUP BY target_city
          ORDER BY knife_order_cnt DESC
          LIMIT 20
        tags: [购刀人员, 购物订单]

  - code: vw_entity_relation_wide
    name: 多维关联关系分析宽表
    description: 汇总11类核心本体关系表共100,000条关系边，支持关系类型、置信度与时间分布分析。
    source_schema: public
    source_table: vw_entity_relation_wide
    default_time_column: rel_date
    allow_track2_sql: true
    egress_dlp_level: L2
    no_egress: false
    is_active: true
    columns:
      - {name: relation_type, type: text, role: dimension, comment: 关系类型}
      - {name: rel_id, type: text, role: key, comment: 关系记录唯一ID}
      - {name: src_type, type: text, role: dimension, comment: 源实体类型}
      - {name: src_id, type: text, role: dimension, comment: 源实体编号}
      - {name: dst_type, type: text, role: dimension, comment: 目标实体类型}
      - {name: dst_id, type: text, role: dimension, comment: 目标实体编号}
      - {name: detail_tag, type: text, role: dimension, comment: 细分标签/角色/措施}
      - {name: confidence, type: text, role: dimension, comment: 置信度}
      - {name: cumulative_count, type: integer, role: measure, comment: 累计发现次数}
      - {name: rel_date, type: date, role: time, comment: 关系建立/最新发现日期}
    metrics:
      - code: relation_cnt
        name: 关系记录总数
        description: 关系边记录行数（COUNT(*)），不等同于 cumulative_count 累计次数总和。
        expression_sql: COUNT(*)
        agg_type: count
        unit: 条
        status: certified
        version: v1.0
      - code: cumulative_count_sum
        name: 累计发现次数总和
        description: >-
          关系记录累计发现/伴随次数（cumulative_count）的总和。询问“累计伴随次数总和/
          累计次数总和”时必须使用本指标，不得用 relation_cnt（关系行数）代替。
        expression_sql: SUM(cumulative_count)
        agg_type: sum
        unit: 次
        status: certified
        version: v1.0
        synonyms: [累计伴随次数总和, 累计伴随次数, 累计次数总和, 累计发现次数, 总伴随次数, 累计次数]
    dimensions:
      - code: rel_date
        name: 关系日期
        column_expr: rel_date
        data_type: date
        is_time_dimension: true
        value_mode: time
        default_time_granularity: month
        allowed_granularities_json: [day, week, month, quarter, year]
      - code: relation_type
        name: 关系类型
        column_expr: relation_type
        data_type: string
        value_mode: enum
        enum_values:
          - 线索-案件
          - 线索-情报
          - 线索-任务
          - 嫌疑人-案件
          - 团伙-成员
          - 人员-手机号
          - 人员-网络账号
          - 手机号-网络账号
          - 群组-网络账号
          - 手机号伴随
          - 手机号常活跃地
      - code: confidence
        name: 置信度
        column_expr: confidence
        data_type: string
        value_mode: enum
        enum_values: [高, 中, 低]
    golden_sqls:
      - code: gs_relation_type_distribution
        question: 11类核心本体关系记录数与置信度分布？
        dialect: postgres
        sql_text: >
          SELECT
            relation_type,
            COUNT(*) AS rel_cnt,
            SUM(CASE WHEN confidence = '高' THEN 1 ELSE 0 END) AS high_conf_cnt,
            SUM(cumulative_count) AS total_hits
          FROM public.vw_entity_relation_wide
          GROUP BY relation_type
          ORDER BY rel_cnt DESC
          LIMIT 20
        tags: [关系网络, 置信度]
      - code: gs_companion_high_conf
        question: 手机号伴随关系按置信度统计关系对数、累计伴随次数总和与均值？
        dialect: postgres
        sql_text: >
          SELECT
            confidence,
            COUNT(*) AS pair_cnt,
            SUM(cumulative_count) AS cumulative_count_sum,
            ROUND(AVG(cumulative_count)::numeric, 2) AS avg_companion_cnt
          FROM public.vw_entity_relation_wide
          WHERE relation_type = '手机号伴随'
          GROUP BY confidence
          ORDER BY pair_cnt DESC
          LIMIT 10
        tags: [手机号伴随, 关系分析]
        metric_codes: [relation_cnt, cumulative_count_sum]

business_rules:
  - code: br_case_dedup_clearance
    dataset_code: vw_case_situation_wide
    title: 破案率必须按案件编号去重计算
    rule_text: >-
      统计立案数、破案数与破案率时，分子分母均必须按 case_number 去重
      （COUNT(DISTINCT case_number)）；在关联明细视图 vw_case_clue_link_wide 上
      严禁按关联行数直接相除。
    rule_type: metric_policy
    sql_expr: >-
      COUNT(DISTINCT CASE WHEN is_solved = true THEN case_number END)::numeric
      / NULLIF(COUNT(DISTINCT case_number), 0)
    triggers: [破案率, 去重破案率, 侦破率, 立案数, 破案数]
    priority: 10
    is_active: true
  - code: br_case_time_window
    dataset_code: vw_case_situation_wide
    title: 固定数据基准日期与两年时间窗
    rule_text: >-
      全库为固定种子（20261227）生成的近两年模拟数据，覆盖 2025-01-01 至 2026-12-26
      （基准截止日 AS_OF_DATE = 2026-12-26）。分析“最近一个月/本月/截至2026-12-26”
      请以 2026-12-26 为参考截止日，不得误用系统当天日期。
    rule_type: terminology
    triggers: [最近, 本月, 上月, 近两年, 趋势, 同比, 环比, 截至]
    priority: 15
    is_active: true
  - code: br_case_solved_gap
    dataset_code: vw_case_situation_wide
    title: 破案时间、当日破案与超期积案口径说明
    rule_text: >-
      原始案件本体缺少独立破案/结案时间字段，本库扩展了 solved_time、close_time、
      is_solved 与 case_duration_days = (solved_time - case_time) 天。
      （1）“当日破案/同日破案”指立案同日破案（is_solved = true AND case_duration_days = 0），
      不是查询执行当天日期。
      （2）未破案件（is_solved = false，覆盖在侦/立案侦查/挂起待核）的 case_duration_days
      为 NULL，统计超180天在侦积案必须使用 is_solved = false AND
      (DATE '2026-12-26' - case_time) > 180（严格大于180天），严禁用 case_duration_days > 180
      或仅筛选 case_status = '在侦'。
    rule_type: terminology
    triggers: [办案时长, 破案时间, 结案时间, 本体缺口, 当日破案, 同日破案, 积案, 超180天, 超期未破]
    priority: 20
    is_active: true
  - code: br_case_theft_subset
    dataset_code: vw_case_situation_wide
    title: 盗抢案件是案件主表的子集（禁止默认过滤）
    rule_text: >-
      案件主表全量为 10,000 起（已破 5,861 起，去重破案率 58.61%），其中盗抢案件
      （is_theft_case = true）为子集 3,500 起，二者不可重复相加。严禁在未明确要求盗抢时
      添加 is_theft_case = true 过滤条件；仅当用户明确提及盗抢/盗窃/抢劫/抢夺时才筛选。
    rule_type: terminology
    triggers: [盗抢, 盗窃, 抢劫, 抢夺]
    priority: 25
    is_active: true
  - code: br_case_yoy_mom_baseline
    dataset_code: vw_case_situation_wide
    title: 同比与环比需包含本期、基期数量及增长率
    rule_text: >-
      同比/环比分析默认以立案日期 case_time 按月统计。当问题要求给出同比/环比基期数量时，
      结果应同时包含本期值、基期值（同比为去年同月，环比为上月）及增长率（%）；若当前通道
      仅输出增长率列而缺少基期数量列，应说明需基期对照计算，不得省略基期数或编造数值。
    rule_type: metric_policy
    triggers: [同比, 环比, 基期, 增长率, 增幅]
    priority: 28
    is_active: true
  - code: br_case_anomaly_months
    dataset_code: vw_case_situation_wide
    title: 2026-07 与 2026-10 注入了高发异常峰值
    rule_text: >-
      深圳市、广州市、佛山市在 2026-07 与 2026-10 模拟注入了案件高发异常峰值
      （is_anomaly_flag = true），并伴随短期破案率阶段性下降。
    rule_type: terminology
    triggers: [异常, 峰值, 波动, 激增, 飙升]
    priority: 30
    is_active: true
  - code: br_case_clue_orphan
    dataset_code: vw_case_clue_link_wide
    title: 孤立线索、关联线索与去重案件口径区分
    rule_text: >-
      全部 18,000 条线索中有 6,286 条（34.92%）未挂接案件的孤立线索
      （is_linked_to_case = false，case_number 为 NULL）。统计孤立线索用 orphan_clue_cnt，
      已关联去重线索用 linked_dedup_clue_cnt，线索关联率分母须用 COUNT(DISTINCT clue_id)
      保留孤立线索；统计关联去重案件数用 linked_dedup_case_cnt，关联已破案件数用
      linked_solved_case_cnt，严禁用关联记录行数或去重线索数替代去重案件数。
    rule_type: metric_policy
    triggers: [线索关联率, 孤立线索, 未关联线索, 关联案件, 有关联线索, 去重案件]
    priority: 35
    is_active: true
  - code: br_case_serial_similarity
    dataset_code: vw_case_situation_wide
    title: 串并案与相似案件口径说明
    rule_text: >-
      串并案分析基于共同嫌疑人或共同团伙识别在侦案件；相似案件分析基于相同线索/嫌疑人/团伙
      关联已办结案件。可通过 primary_gang_name、is_serial_candidate 与
      vw_person_gang_profile_wide.is_serial_suspect 快速筛查。
    rule_type: terminology
    triggers: [串并案, 相似案件, 团伙, 共同嫌疑人]
    priority: 40
    is_active: true
  - code: br_task_overdue_and_intel_transfer
    dataset_code: vw_clue_intel_task_wide
    title: 情报转案率与任务超期率分母限制
    rule_text: >-
      在 vw_clue_intel_task_wide 统一视图中，情报转案率仅以 record_category = '情报'
      为分母，任务超期率/回复率仅以 record_category = '任务' 为分母。
    rule_type: metric_policy
    triggers: [情报转案率, 任务超期率, 任务回复率]
    priority: 45
    is_active: true
  - code: br_relation_cumulative_count
    dataset_code: vw_entity_relation_wide
    title: 关系累计次数必须对 cumulative_count 求和
    rule_text: >-
      询问手机号伴随等关系的“累计伴随次数总和/累计发现次数总和”时，必须使用
      SUM(cumulative_count)（指标 cumulative_count_sum），严禁以 COUNT(*) 关系行数替代。
    rule_type: metric_policy
    triggers: [累计伴随次数, 累计次数, 累计发现次数, 伴随]
    priority: 48
    is_active: true
  - code: br_synthetic_data_disclaimer
    title: 全虚构数据与零真实隐私声明
    rule_text: >-
      证件号均以 99 开头、手机号均以 120 开头、IP 均为 RFC5737 测试网段（198.51.100.x），
      不存储任何明文密码，全部指标仅供问数功能演示与评测。
    rule_type: terminology
    triggers: [隐私, 证件, 手机号, 真实, 密码]
    priority: 50
    is_active: true
  - code: br_org_material_gap
    title: 组织团伙与案件材料关联补齐说明
    rule_text: >-
      原始组织本体无直接业务属性、案件材料本体缺少案件编号字段。本库已模拟补齐
      gang_id/gang_name/org_type/risk_level 及材料表 case_number（保留约 5% 空值边界）。
    rule_type: terminology
    triggers: [团伙, 组织, 材料, 缺口]
    priority: 60
    is_active: true
  - code: br_case_ambiguity_and_followup
    title: 歧义追问与多轮条件继承说明
    rule_text: >-
      提问缺少明确指标、维度、筛选对象或时间范围（如仅含代词“那个/这个/两边/前几个/那类”
      或笼统请求“看情况/只看异常”）时，应先向用户追问澄清，避免猜测排行或直接返回明细；
      多轮追问（如“其中2025年立案的呢？”）必须完整继承上一轮的过滤条件（如所属城市、
      是否破案 is_solved = true、案件来源、案件类型等）。
    rule_type: terminology
    triggers: [那个, 这个, 两边, 前几个, 只看异常, 对比一下, 帮我看一下, 其中, 这些案件]
    priority: 65
    is_active: true
"""
