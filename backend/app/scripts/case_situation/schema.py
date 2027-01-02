"""PostgreSQL 16 DDL, Chinese comments, indexes, and 6 pre-joined analytical wide VIEWs."""

from __future__ import annotations

# Physical tables in FK-safe drop/load order (44 tables total)
TABLE_LOAD_ORDER: list[str] = [
    # Core reference & entity masters
    "entity_key_location",
    "entity_keyword",
    "entity_organization",
    "entity_person",
    "entity_mobile",
    "entity_account",
    "entity_group",
    "entity_item",
    "entity_case",
    "entity_clue",
    "entity_intelligence",
    "entity_task",
    # Subtype extensions
    "entity_theft_case",
    "entity_model_clue",
    "entity_suspect",
    "entity_key_person",
    "entity_criminal_record_person",
    "entity_permanent_resident",
    "entity_mental_disorder_person",
    "entity_knife_buyer",
    "entity_gig_worker",
    "entity_suspect_mobile",
    "entity_accomplice_mobile",
    "entity_case_item",
    "entity_material",
    # 11 core relations (sum = 100,000 exact)
    "rel_clue_case",
    "rel_clue_intelligence",
    "rel_clue_task",
    "rel_suspectperson_case",
    "rel_gang_person",
    "rel_person_mobile",
    "rel_person_account",
    "rel_mobile_account",
    "rel_group_account",
    "rel_mobile_companion",
    "rel_mobile_active_location",
    # Supplementary interface relation
    "rel_contact_multi",
    # Behavior tables (travel+hotel+shopping = 100,000 exact + supporting logs)
    "beh_travel_order",
    "beh_hotel_order",
    "beh_shopping_order",
    "beh_account_activity",
    "beh_mobile_location",
    "beh_input_method",
    "beh_mobile_input_method",
]

ANALYTICAL_VIEWS: list[str] = [
    "vw_case_situation_wide",
    "vw_case_clue_link_wide",
    "vw_clue_intel_task_wide",
    "vw_person_gang_profile_wide",
    "vw_behavior_order_wide",
    "vw_entity_relation_wide",
]

SCHEMA_DDL = """
-- Clean drop views & tables in safe dependency order (only executed on dedicated biz DB)
DROP VIEW IF EXISTS public.vw_entity_relation_wide CASCADE;
DROP VIEW IF EXISTS public.vw_behavior_order_wide CASCADE;
DROP VIEW IF EXISTS public.vw_person_gang_profile_wide CASCADE;
DROP VIEW IF EXISTS public.vw_clue_intel_task_wide CASCADE;
DROP VIEW IF EXISTS public.vw_case_clue_link_wide CASCADE;
DROP VIEW IF EXISTS public.vw_case_situation_wide CASCADE;

-- ============================================================
-- 1. Entities & Reference Tables
-- ============================================================
CREATE TABLE IF NOT EXISTS public.entity_key_location (
    id text PRIMARY KEY,
    geo_hash text NOT NULL,
    location_name text NOT NULL,
    location_type text NOT NULL,
    belong_city text NOT NULL,
    belong_district text NOT NULL,
    center_latitude double precision NOT NULL,
    center_longitude double precision NOT NULL,
    coordinate_type smallint NOT NULL,
    data_source_code text NOT NULL,
    resource_id text NOT NULL,
    original_data_id text NOT NULL
);

CREATE TABLE IF NOT EXISTS public.entity_keyword (
    id text PRIMARY KEY,
    keyword text NOT NULL,
    business_domain text NOT NULL,
    target_entity text NOT NULL,
    risk_level text NOT NULL,
    data_source_code text NOT NULL,
    resource_id text NOT NULL,
    original_data_id text NOT NULL
);

CREATE TABLE IF NOT EXISTS public.entity_organization (
    id text PRIMARY KEY,
    gang_id text NOT NULL UNIQUE,
    gang_name text NOT NULL,
    org_type text NOT NULL,
    risk_level text NOT NULL,
    belong_city text NOT NULL,
    belong_district text NOT NULL,
    business_domain text NOT NULL,
    gang_status text NOT NULL,
    active_from date NOT NULL,
    disbanded_at date,
    summary text NOT NULL,
    is_synthetic boolean NOT NULL DEFAULT true
);

CREATE TABLE IF NOT EXISTS public.entity_person (
    id text PRIMARY KEY,
    cert_type text NOT NULL,
    cert_number text NOT NULL UNIQUE,
    realname text NOT NULL,
    sobriquet text,
    sex smallint NOT NULL,
    birthday date NOT NULL,
    native_place text NOT NULL,
    belong_city text NOT NULL,
    belong_district text NOT NULL,
    home_address text NOT NULL,
    nation text NOT NULL,
    edu_code smallint NOT NULL,
    marry_status smallint NOT NULL,
    occupation text NOT NULL,
    person_label text,
    person_level text NOT NULL,
    phone text,
    registered_mobile text,
    used_mobile text,
    source_info text NOT NULL,
    data_source_code text NOT NULL,
    resource_id text NOT NULL,
    original_data_id text NOT NULL,
    data_time timestamp with time zone NOT NULL,
    last_data_time timestamp with time zone NOT NULL
);

CREATE TABLE IF NOT EXISTS public.entity_mobile (
    id text PRIMARY KEY,
    mobile text NOT NULL UNIQUE,
    original_mobile text NOT NULL,
    isp_type smallint NOT NULL,
    isp_name text NOT NULL,
    imsi bigint NOT NULL,
    mobile_attribution_area_code integer NOT NULL,
    belong_city text NOT NULL,
    data_source_code text NOT NULL,
    resource_id text NOT NULL,
    original_data_id text NOT NULL,
    data_time timestamp with time zone NOT NULL
);

CREATE TABLE IF NOT EXISTS public.entity_account (
    id text PRIMARY KEY,
    app_type integer NOT NULL,
    app_name text NOT NULL,
    domain text NOT NULL,
    userid text NOT NULL UNIQUE,
    username text NOT NULL,
    private_userid text NOT NULL,
    bind_mobile text,
    bind_email text,
    nickname text NOT NULL,
    realname text,
    registration_time timestamp with time zone NOT NULL,
    account_category text NOT NULL,
    foreign_flag smallint NOT NULL,
    following_count integer NOT NULL,
    followers_count integer NOT NULL,
    friend_count integer NOT NULL,
    account_status text NOT NULL,
    internet_mobile text,
    data_source_code text NOT NULL,
    resource_id text NOT NULL,
    original_data_id text NOT NULL,
    data_time timestamp with time zone NOT NULL
);

CREATE TABLE IF NOT EXISTS public.entity_group (
    id text PRIMARY KEY,
    app_type integer NOT NULL,
    app_name text NOT NULL,
    group_id text NOT NULL UNIQUE,
    private_group_id text NOT NULL,
    group_name text NOT NULL,
    group_desc text NOT NULL,
    group_type smallint NOT NULL,
    group_classif_type text NOT NULL,
    member_count integer NOT NULL,
    create_time timestamp with time zone NOT NULL
);

CREATE TABLE IF NOT EXISTS public.entity_item (
    id text PRIMARY KEY,
    item_number text NOT NULL UNIQUE,
    item_name text NOT NULL,
    item_type text NOT NULL,
    data_source_code text NOT NULL,
    resource_id text NOT NULL,
    original_data_id text NOT NULL,
    data_time timestamp with time zone NOT NULL
);

CREATE TABLE IF NOT EXISTS public.entity_case (
    id text PRIMARY KEY,
    case_number text NOT NULL UNIQUE,
    case_name text NOT NULL,
    case_type text NOT NULL,
    case_category text NOT NULL,
    case_classify text NOT NULL,
    case_source text NOT NULL,
    case_source_system text NOT NULL,
    case_start_time timestamp with time zone NOT NULL,
    case_end_time timestamp with time zone,
    case_time date NOT NULL,
    solved_time date,
    close_time date,
    is_solved boolean NOT NULL,
    is_theft_case boolean NOT NULL,
    case_duration_days integer,
    case_address text NOT NULL,
    case_summary text NOT NULL,
    case_status text NOT NULL,
    scout_status text NOT NULL,
    case_means text NOT NULL,
    create_time timestamp with time zone NOT NULL,
    major_person_id text NOT NULL,
    major_name text NOT NULL,
    minor_person_id text NOT NULL,
    minor_name text NOT NULL,
    belong_city text NOT NULL,
    belong_district text NOT NULL,
    business_domain text NOT NULL,
    estimated_loss_amount numeric(14, 2) NOT NULL DEFAULT 0,
    is_anomaly_flag boolean NOT NULL DEFAULT false
);

CREATE TABLE IF NOT EXISTS public.entity_theft_case (
    id text PRIMARY KEY,
    case_number text NOT NULL UNIQUE REFERENCES public.entity_case(case_number),
    theft_subtype text NOT NULL,
    case_location_type text NOT NULL,
    loss_amount numeric(14, 2) NOT NULL,
    recovered_amount numeric(14, 2) NOT NULL,
    is_serial_candidate boolean NOT NULL DEFAULT false
);

CREATE TABLE IF NOT EXISTS public.entity_clue (
    id text PRIMARY KEY,
    clue_id text NOT NULL UNIQUE,
    clue_value_type text NOT NULL,
    clue_value text NOT NULL,
    clue_status text NOT NULL,
    create_time date NOT NULL,
    belong_city text NOT NULL,
    belong_district text NOT NULL,
    clue_level text NOT NULL,
    clue_type text NOT NULL,
    is_model_clue boolean NOT NULL DEFAULT false
);

CREATE TABLE IF NOT EXISTS public.entity_model_clue (
    id text PRIMARY KEY,
    clue_id text NOT NULL UNIQUE REFERENCES public.entity_clue(clue_id),
    business_domain text NOT NULL,
    feedback_flag text NOT NULL,
    model_name text NOT NULL
);

CREATE TABLE IF NOT EXISTS public.entity_intelligence (
    id text PRIMARY KEY,
    issue_no text NOT NULL UNIQUE,
    published_flag text NOT NULL,
    cluster_initiated_flag text NOT NULL,
    leadership_approve_flag text NOT NULL,
    transfer_case_flag text NOT NULL,
    create_time date NOT NULL,
    belong_city text NOT NULL,
    belong_district text NOT NULL,
    business_domain text NOT NULL,
    intel_type text NOT NULL
);

CREATE TABLE IF NOT EXISTS public.entity_task (
    id text PRIMARY KEY,
    task_number text NOT NULL UNIQUE,
    task_type text NOT NULL,
    task_title text NOT NULL,
    task_detail text NOT NULL,
    task_status text NOT NULL,
    reply_flag text NOT NULL,
    overdue_flag text NOT NULL,
    case_filed_flag text NOT NULL,
    create_time date NOT NULL,
    turn_time date,
    belong_city text NOT NULL,
    belong_district text NOT NULL,
    create_user_id text NOT NULL,
    create_user_name text NOT NULL,
    handler_user_id text NOT NULL,
    handler_dept_id text NOT NULL
);

-- ============================================================
-- 2. Subtype Extension Tables
-- ============================================================
CREATE TABLE IF NOT EXISTS public.entity_suspect (
    id text PRIMARY KEY,
    cert_number text NOT NULL UNIQUE REFERENCES public.entity_person(cert_number),
    risk_score integer NOT NULL,
    create_time date NOT NULL
);

CREATE TABLE IF NOT EXISTS public.entity_key_person (
    id text PRIMARY KEY,
    cert_number text NOT NULL UNIQUE REFERENCES public.entity_person(cert_number),
    key_person_type text NOT NULL,
    data_time timestamp with time zone NOT NULL
);

CREATE TABLE IF NOT EXISTS public.entity_criminal_record_person (
    id text PRIMARY KEY,
    cert_number text NOT NULL UNIQUE REFERENCES public.entity_person(cert_number),
    criminal_type text NOT NULL,
    criminal_record text NOT NULL,
    data_time timestamp with time zone NOT NULL
);

CREATE TABLE IF NOT EXISTS public.entity_permanent_resident (
    id text PRIMARY KEY,
    cert_number text NOT NULL UNIQUE REFERENCES public.entity_person(cert_number),
    belong_city text NOT NULL,
    data_time timestamp with time zone NOT NULL
);

CREATE TABLE IF NOT EXISTS public.entity_mental_disorder_person (
    id text PRIMARY KEY,
    cert_number text NOT NULL UNIQUE REFERENCES public.entity_person(cert_number),
    condition_desc text NOT NULL,
    data_time timestamp with time zone NOT NULL
);

CREATE TABLE IF NOT EXISTS public.entity_knife_buyer (
    id text PRIMARY KEY,
    cert_number text NOT NULL UNIQUE REFERENCES public.entity_person(cert_number),
    purchase_count integer NOT NULL,
    last_purchase_date date NOT NULL,
    data_time timestamp with time zone NOT NULL
);

CREATE TABLE IF NOT EXISTS public.entity_gig_worker (
    id text PRIMARY KEY,
    cert_number text NOT NULL UNIQUE REFERENCES public.entity_person(cert_number),
    platform_role text NOT NULL,
    data_time timestamp with time zone NOT NULL
);

CREATE TABLE IF NOT EXISTS public.entity_suspect_mobile (
    id text PRIMARY KEY,
    mobile text NOT NULL UNIQUE REFERENCES public.entity_mobile(mobile),
    mark_date date NOT NULL
);

CREATE TABLE IF NOT EXISTS public.entity_accomplice_mobile (
    id text PRIMARY KEY,
    mobile text NOT NULL UNIQUE REFERENCES public.entity_mobile(mobile),
    mark_date date NOT NULL
);

CREATE TABLE IF NOT EXISTS public.entity_case_item (
    id text PRIMARY KEY,
    case_number text NOT NULL REFERENCES public.entity_case(case_number),
    item_number text NOT NULL REFERENCES public.entity_item(item_number),
    item_name text NOT NULL,
    item_type text NOT NULL,
    item_role text NOT NULL,
    data_source_code text NOT NULL,
    resource_id text NOT NULL,
    original_data_id text NOT NULL,
    data_time timestamp with time zone NOT NULL
);

CREATE TABLE IF NOT EXISTS public.entity_material (
    id text PRIMARY KEY,
    case_number text REFERENCES public.entity_case(case_number),
    belong_city text NOT NULL,
    belong_district text NOT NULL,
    business_domain text NOT NULL,
    complete_flag text NOT NULL,
    upload_material_count integer NOT NULL,
    create_time date NOT NULL
);

-- ============================================================
-- 3. Core Relations (11 tables = 100,000 exact) + Contact Multi
-- ============================================================
CREATE TABLE IF NOT EXISTS public.rel_clue_case (
    id text PRIMARY KEY,
    clue_id text NOT NULL REFERENCES public.entity_clue(clue_id),
    case_number text NOT NULL REFERENCES public.entity_case(case_number),
    link_source text NOT NULL,
    create_time date NOT NULL
);

CREATE TABLE IF NOT EXISTS public.rel_clue_intelligence (
    id text PRIMARY KEY,
    clue_id text NOT NULL REFERENCES public.entity_clue(clue_id),
    issue_no text NOT NULL REFERENCES public.entity_intelligence(issue_no),
    create_time date NOT NULL
);

CREATE TABLE IF NOT EXISTS public.rel_clue_task (
    id text PRIMARY KEY,
    clue_id text NOT NULL REFERENCES public.entity_clue(clue_id),
    task_number text NOT NULL REFERENCES public.entity_task(task_number),
    create_time date NOT NULL
);

CREATE TABLE IF NOT EXISTS public.rel_suspectperson_case (
    id text PRIMARY KEY,
    cert_type text NOT NULL,
    cert_number text NOT NULL REFERENCES public.entity_person(cert_number),
    case_number text NOT NULL REFERENCES public.entity_case(case_number),
    disposal_measure text NOT NULL,
    suspect_source text NOT NULL,
    create_time date NOT NULL
);

CREATE TABLE IF NOT EXISTS public.rel_gang_person (
    id text PRIMARY KEY,
    gang_id text NOT NULL REFERENCES public.entity_organization(gang_id),
    cert_type text NOT NULL,
    cert_number text NOT NULL REFERENCES public.entity_person(cert_number),
    member_role text NOT NULL,
    join_date date NOT NULL
);

CREATE TABLE IF NOT EXISTS public.rel_person_mobile (
    id text PRIMARY KEY,
    cert_type text NOT NULL,
    cert_number text NOT NULL REFERENCES public.entity_person(cert_number),
    mobile text NOT NULL REFERENCES public.entity_mobile(mobile),
    relationship_type text NOT NULL,
    first_data_time date NOT NULL,
    last_data_time date NOT NULL,
    cumulative_count integer NOT NULL,
    cumulative_days integer NOT NULL,
    source_info text NOT NULL,
    confidence text NOT NULL,
    inferred_reason text NOT NULL
);

CREATE TABLE IF NOT EXISTS public.rel_person_account (
    id text PRIMARY KEY,
    cert_type text NOT NULL,
    cert_number text NOT NULL REFERENCES public.entity_person(cert_number),
    app_type integer NOT NULL,
    userid text NOT NULL REFERENCES public.entity_account(userid),
    username text NOT NULL,
    relationship_type text NOT NULL,
    first_data_time date NOT NULL,
    last_data_time date NOT NULL,
    cumulative_count integer NOT NULL,
    cumulative_days integer NOT NULL,
    source_info text NOT NULL,
    confidence text NOT NULL,
    inferred_reason text NOT NULL
);

CREATE TABLE IF NOT EXISTS public.rel_mobile_account (
    id text PRIMARY KEY,
    mobile text NOT NULL REFERENCES public.entity_mobile(mobile),
    app_type integer NOT NULL,
    userid text NOT NULL REFERENCES public.entity_account(userid),
    username text NOT NULL,
    relationship_type text NOT NULL,
    first_data_time date NOT NULL,
    last_data_time date NOT NULL,
    cumulative_count integer NOT NULL,
    cumulative_days integer NOT NULL,
    confidence text NOT NULL,
    inferred_reason text NOT NULL,
    source_info text NOT NULL
);

CREATE TABLE IF NOT EXISTS public.rel_group_account (
    id text PRIMARY KEY,
    app_type integer NOT NULL,
    group_id text NOT NULL REFERENCES public.entity_group(group_id),
    userid text NOT NULL REFERENCES public.entity_account(userid),
    username text NOT NULL,
    group_member_role text NOT NULL,
    group_member_nickname text NOT NULL,
    join_time timestamp with time zone NOT NULL,
    leave_time timestamp with time zone,
    group_member_status text NOT NULL,
    source_info text NOT NULL,
    data_source_code text NOT NULL,
    resource_id text NOT NULL,
    original_data_id text NOT NULL,
    last_data_time timestamp with time zone NOT NULL
);

CREATE TABLE IF NOT EXISTS public.rel_mobile_companion (
    id text PRIMARY KEY,
    mobile text NOT NULL REFERENCES public.entity_mobile(mobile),
    companion_mobile text NOT NULL REFERENCES public.entity_mobile(mobile),
    first_data_time date NOT NULL,
    last_data_time date NOT NULL,
    cumulative_count integer NOT NULL,
    cumulative_days integer NOT NULL,
    confidence text NOT NULL
);

CREATE TABLE IF NOT EXISTS public.rel_mobile_active_location (
    id text PRIMARY KEY,
    mobile text NOT NULL REFERENCES public.entity_mobile(mobile),
    geo_hash text NOT NULL,
    belong_city text NOT NULL,
    center_latitude double precision NOT NULL,
    center_longitude double precision NOT NULL,
    coordinate_type smallint NOT NULL,
    first_data_time date NOT NULL,
    last_data_time date NOT NULL,
    cumulative_count integer NOT NULL,
    cumulative_days integer NOT NULL,
    cumulative_minutes integer NOT NULL
);

CREATE TABLE IF NOT EXISTS public.rel_contact_multi (
    id text PRIMARY KEY,
    realname text NOT NULL,
    cert_type text NOT NULL,
    cert_number text NOT NULL REFERENCES public.entity_person(cert_number),
    mobile text NOT NULL REFERENCES public.entity_mobile(mobile),
    belong_city text NOT NULL,
    address text NOT NULL,
    address_type text NOT NULL,
    app_type integer NOT NULL,
    userid text NOT NULL REFERENCES public.entity_account(userid),
    username text NOT NULL,
    ssid text,
    terminal_mac text,
    data_time timestamp with time zone NOT NULL,
    data_source_code text NOT NULL,
    resource_id text NOT NULL,
    original_data_id text NOT NULL
);

-- ============================================================
-- 4. Behavior Tables (Travel/Hotel/Shopping = 100,000 exact)
-- ============================================================
CREATE TABLE IF NOT EXISTS public.beh_travel_order (
    id text PRIMARY KEY,
    order_id text NOT NULL UNIQUE,
    order_time date NOT NULL,
    order_status text NOT NULL,
    departure_city_name text NOT NULL,
    arrival_city_name text NOT NULL,
    departure_station_name text NOT NULL,
    arrival_station_name text NOT NULL,
    departure_time timestamp with time zone NOT NULL,
    arrival_time timestamp with time zone NOT NULL,
    travel_type smallint NOT NULL,
    travel_type_name text NOT NULL,
    shift_number text NOT NULL,
    passenger_cert_type text NOT NULL,
    passenger_cert_number text NOT NULL REFERENCES public.entity_person(cert_number),
    passenger_mobile text,
    app_type integer NOT NULL,
    buyer_userid text,
    payment_amount numeric(12, 2) NOT NULL,
    data_source_code text NOT NULL,
    resource_id text NOT NULL,
    original_data_id text NOT NULL
);

CREATE TABLE IF NOT EXISTS public.beh_hotel_order (
    id text PRIMARY KEY,
    order_id text NOT NULL UNIQUE,
    order_time date NOT NULL,
    order_status text NOT NULL,
    check_in_time timestamp with time zone NOT NULL,
    check_out_time timestamp with time zone NOT NULL,
    guest_cert_type text NOT NULL,
    guest_cert_number text NOT NULL REFERENCES public.entity_person(cert_number),
    guest_realname text NOT NULL,
    guest_mobile text,
    hotel_city text NOT NULL,
    hotel_name text NOT NULL,
    hotel_address text NOT NULL,
    room_id text NOT NULL,
    booker_userid text,
    payment_amount numeric(12, 2) NOT NULL,
    data_source_code text NOT NULL,
    resource_id text NOT NULL,
    original_data_id text NOT NULL
);

CREATE TABLE IF NOT EXISTS public.beh_shopping_order (
    id text PRIMARY KEY,
    order_id text NOT NULL UNIQUE,
    order_time date NOT NULL,
    order_status text NOT NULL,
    product_name text NOT NULL,
    product_quantity integer NOT NULL,
    product_price numeric(12, 2) NOT NULL,
    payment_amount numeric(12, 2) NOT NULL,
    app_type integer NOT NULL,
    buyer_cert_number text NOT NULL REFERENCES public.entity_person(cert_number),
    buyer_userid text,
    consignee_name text NOT NULL,
    consignee_mobile text,
    delivery_city text NOT NULL,
    delivery_address text NOT NULL,
    tracking_number text,
    delivery_time timestamp with time zone,
    is_knife_related boolean NOT NULL DEFAULT false,
    data_source_code text NOT NULL,
    resource_id text NOT NULL,
    original_data_id text NOT NULL
);

CREATE TABLE IF NOT EXISTS public.beh_account_activity (
    id text PRIMARY KEY,
    app_type integer NOT NULL,
    userid text NOT NULL REFERENCES public.entity_account(userid),
    username text NOT NULL,
    capture_time timestamp with time zone NOT NULL,
    action_type smallint NOT NULL,
    entity_type smallint NOT NULL,
    area_code text NOT NULL,
    belong_city text NOT NULL,
    latitude double precision NOT NULL,
    longitude double precision NOT NULL,
    ip_address text NOT NULL,
    isp_type smallint NOT NULL,
    terminal_type text NOT NULL,
    os_type smallint NOT NULL,
    data_source_code text NOT NULL,
    resource_id text NOT NULL,
    original_data_id text NOT NULL
);

CREATE TABLE IF NOT EXISTS public.beh_mobile_location (
    id text PRIMARY KEY,
    mobile text NOT NULL REFERENCES public.entity_mobile(mobile),
    belong_city text NOT NULL,
    address text NOT NULL,
    longitude double precision NOT NULL,
    latitude double precision NOT NULL,
    coordinate_type smallint NOT NULL,
    location_source_type text NOT NULL,
    location_time timestamp with time zone NOT NULL,
    data_source_code text NOT NULL,
    resource_id text NOT NULL,
    original_data_id text NOT NULL
);

CREATE TABLE IF NOT EXISTS public.beh_input_method (
    id text PRIMARY KEY,
    userid text REFERENCES public.entity_account(userid),
    input_app_type integer NOT NULL,
    keyboard_type smallint NOT NULL,
    app_type integer NOT NULL,
    content text NOT NULL,
    capture_time timestamp with time zone NOT NULL,
    data_source_code text NOT NULL,
    resource_id text NOT NULL,
    original_data_id text NOT NULL
);

CREATE TABLE IF NOT EXISTS public.beh_mobile_input_method (
    id text PRIMARY KEY,
    mobile text NOT NULL REFERENCES public.entity_mobile(mobile),
    input_app_type integer NOT NULL,
    keyboard_type smallint NOT NULL,
    app_type integer NOT NULL,
    content text NOT NULL,
    capture_time timestamp with time zone NOT NULL,
    data_source_code text NOT NULL,
    resource_id text NOT NULL,
    original_data_id text NOT NULL
);

-- ============================================================
-- 5. Indexes for Analytical Performance
-- ============================================================
CREATE INDEX IF NOT EXISTS ix_entity_case_time ON public.entity_case(case_time);
CREATE INDEX IF NOT EXISTS ix_entity_case_city ON public.entity_case(belong_city, belong_district);
CREATE INDEX IF NOT EXISTS ix_entity_case_type_status
    ON public.entity_case(case_type, case_status, is_solved);
CREATE INDEX IF NOT EXISTS ix_entity_clue_time_city
    ON public.entity_clue(create_time, belong_city);
CREATE INDEX IF NOT EXISTS ix_entity_intel_time_city
    ON public.entity_intelligence(create_time, belong_city);
CREATE INDEX IF NOT EXISTS ix_entity_task_time_city ON public.entity_task(create_time, belong_city);
CREATE INDEX IF NOT EXISTS ix_rel_clue_case_case ON public.rel_clue_case(case_number);
CREATE INDEX IF NOT EXISTS ix_rel_clue_case_clue ON public.rel_clue_case(clue_id);
CREATE INDEX IF NOT EXISTS ix_rel_clue_intel_clue ON public.rel_clue_intelligence(clue_id);
CREATE INDEX IF NOT EXISTS ix_rel_clue_task_clue ON public.rel_clue_task(clue_id);
CREATE INDEX IF NOT EXISTS ix_rel_suspect_case_case ON public.rel_suspectperson_case(case_number);
CREATE INDEX IF NOT EXISTS ix_rel_suspect_case_cert ON public.rel_suspectperson_case(cert_number);
CREATE INDEX IF NOT EXISTS ix_rel_gang_person_cert ON public.rel_gang_person(cert_number);
CREATE INDEX IF NOT EXISTS ix_rel_gang_person_gang ON public.rel_gang_person(gang_id);
CREATE INDEX IF NOT EXISTS ix_entity_case_item_case ON public.entity_case_item(case_number);
CREATE INDEX IF NOT EXISTS ix_entity_material_case ON public.entity_material(case_number);
CREATE INDEX IF NOT EXISTS ix_beh_travel_time
    ON public.beh_travel_order(order_time, passenger_cert_number);
CREATE INDEX IF NOT EXISTS ix_beh_hotel_time
    ON public.beh_hotel_order(order_time, guest_cert_number);
CREATE INDEX IF NOT EXISTS ix_beh_shopping_time
    ON public.beh_shopping_order(order_time, buyer_cert_number);

-- ============================================================
-- 6. Pre-Joined Analytical Wide VIEWs (Single-Relation Targets)
-- ============================================================

-- 6.1 案件态势分析宽表 (粒度：1行=1个唯一案件，共10,000行，无放大)
CREATE VIEW public.vw_case_situation_wide AS
WITH clue_agg AS (
    SELECT
        rc.case_number,
        COUNT(*) AS clue_link_cnt,
        COUNT(DISTINCT rc.clue_id) AS clue_cnt,
        COUNT(DISTINCT CASE WHEN cl.is_model_clue THEN rc.clue_id END) AS model_clue_cnt,
        COUNT(DISTINCT rci.issue_no) AS intel_cnt,
        COUNT(DISTINCT rct.task_number) AS task_cnt,
        COUNT(DISTINCT CASE WHEN t.overdue_flag = '1' THEN rct.task_number END) AS overdue_task_cnt
    FROM public.rel_clue_case rc
    LEFT JOIN public.entity_clue cl ON cl.clue_id = rc.clue_id
    LEFT JOIN public.rel_clue_intelligence rci ON rci.clue_id = rc.clue_id
    LEFT JOIN public.rel_clue_task rct ON rct.clue_id = rc.clue_id
    LEFT JOIN public.entity_task t ON t.task_number = rct.task_number
    GROUP BY rc.case_number
),
suspect_agg AS (
    SELECT
        rsc.case_number,
        COUNT(*) AS suspect_link_cnt,
        COUNT(DISTINCT rsc.cert_number) AS suspect_cnt,
        COUNT(DISTINCT rgp.gang_id) AS gang_cnt,
        MIN(org.gang_name) AS primary_gang_name,
        MIN(org.org_type) AS primary_gang_type,
        COUNT(
            DISTINCT CASE WHEN cr.cert_number IS NOT NULL THEN rsc.cert_number END
        ) AS criminal_suspect_cnt,
        COUNT(
            DISTINCT CASE WHEN kp.cert_number IS NOT NULL THEN rsc.cert_number END
        ) AS key_person_suspect_cnt,
        MIN(rsc.disposal_measure) AS primary_disposal_measure
    FROM public.rel_suspectperson_case rsc
    LEFT JOIN public.rel_gang_person rgp ON rgp.cert_number = rsc.cert_number
    LEFT JOIN public.entity_organization org ON org.gang_id = rgp.gang_id
    LEFT JOIN public.entity_criminal_record_person cr ON cr.cert_number = rsc.cert_number
    LEFT JOIN public.entity_key_person kp ON kp.cert_number = rsc.cert_number
    GROUP BY rsc.case_number
),
item_agg AS (
    SELECT
        case_number,
        COUNT(*) AS case_item_cnt
    FROM public.entity_case_item
    GROUP BY case_number
),
mat_agg AS (
    SELECT
        case_number,
        COUNT(*) AS material_record_cnt,
        COALESCE(SUM(upload_material_count), 0) AS upload_material_total,
        BOOL_OR(complete_flag = '1') AS has_complete_material
    FROM public.entity_material
    WHERE case_number IS NOT NULL
    GROUP BY case_number
)
SELECT
    c.case_number,
    c.case_name,
    c.case_time,
    to_char(c.case_time, 'YYYY-MM') AS case_month,
    c.solved_time,
    c.close_time,
    c.is_solved,
    c.is_theft_case,
    c.case_duration_days,
    c.case_type,
    c.case_category,
    c.case_classify,
    c.case_source,
    c.case_source_system,
    c.case_status,
    c.scout_status,
    c.case_means,
    c.belong_city,
    c.belong_district,
    c.business_domain,
    c.major_name,
    c.minor_name,
    c.estimated_loss_amount,
    c.is_anomaly_flag,
    COALESCE(tc.theft_subtype, '非盗抢') AS theft_subtype,
    COALESCE(tc.case_location_type, '不适用') AS case_location_type,
    COALESCE(tc.loss_amount, 0::numeric(14,2)) AS theft_loss_amount,
    COALESCE(tc.recovered_amount, 0::numeric(14,2)) AS theft_recovered_amount,
    COALESCE(tc.is_serial_candidate, false) AS is_serial_candidate,
    COALESCE(ca.clue_link_cnt, 0)::integer AS clue_link_cnt,
    COALESCE(ca.clue_cnt, 0)::integer AS clue_cnt,
    COALESCE(ca.model_clue_cnt, 0)::integer AS model_clue_cnt,
    COALESCE(ca.intel_cnt, 0)::integer AS intel_cnt,
    COALESCE(ca.task_cnt, 0)::integer AS task_cnt,
    COALESCE(ca.overdue_task_cnt, 0)::integer AS overdue_task_cnt,
    (COALESCE(ca.clue_cnt, 0) > 0) AS has_linked_clue,
    COALESCE(sa.suspect_link_cnt, 0)::integer AS suspect_link_cnt,
    COALESCE(sa.suspect_cnt, 0)::integer AS suspect_cnt,
    COALESCE(sa.gang_cnt, 0)::integer AS gang_cnt,
    COALESCE(sa.primary_gang_name, '无关联团伙') AS primary_gang_name,
    COALESCE(sa.primary_gang_type, '无关联团伙') AS primary_gang_type,
    COALESCE(sa.criminal_suspect_cnt, 0)::integer AS criminal_suspect_cnt,
    COALESCE(sa.key_person_suspect_cnt, 0)::integer AS key_person_suspect_cnt,
    COALESCE(sa.primary_disposal_measure, '无嫌疑人') AS primary_disposal_measure,
    COALESCE(ia.case_item_cnt, 0)::integer AS case_item_cnt,
    COALESCE(ma.material_record_cnt, 0)::integer AS material_record_cnt,
    COALESCE(ma.upload_material_total, 0)::integer AS upload_material_total,
    COALESCE(ma.has_complete_material, false) AS has_complete_material
FROM public.entity_case c
LEFT JOIN public.entity_theft_case tc ON tc.case_number = c.case_number
LEFT JOIN clue_agg ca ON ca.case_number = c.case_number
LEFT JOIN suspect_agg sa ON sa.case_number = c.case_number
LEFT JOIN item_agg ia ON ia.case_number = c.case_number
LEFT JOIN mat_agg ma ON ma.case_number = c.case_number;

-- 6.2 案件线索关联分析宽表 (关联明细粒度：含重复链接与未挂接孤立线索，专供去重口径对比)
CREATE VIEW public.vw_case_clue_link_wide AS
SELECT
    rc.id AS link_id,
    rc.clue_id,
    rc.case_number,
    rc.create_time AS link_date,
    rc.link_source,
    cl.clue_type,
    cl.clue_value_type,
    cl.clue_status,
    cl.clue_level,
    cl.is_model_clue,
    cl.create_time AS clue_create_date,
    COALESCE(mc.model_name, '非建模线索') AS model_name,
    COALESCE(mc.feedback_flag, 'N/A') AS model_feedback_flag,
    c.case_time,
    c.solved_time,
    c.is_solved,
    c.is_theft_case,
    c.case_duration_days,
    c.case_type,
    c.case_category,
    c.case_source,
    c.case_status,
    c.belong_city,
    c.belong_district,
    c.business_domain,
    true AS is_linked_to_case
FROM public.rel_clue_case rc
JOIN public.entity_clue cl ON cl.clue_id = rc.clue_id
JOIN public.entity_case c ON c.case_number = rc.case_number
LEFT JOIN public.entity_model_clue mc ON mc.clue_id = cl.clue_id
UNION ALL
SELECT
    'ORPHAN-' || cl.id AS link_id,
    cl.clue_id,
    NULL::text AS case_number,
    cl.create_time AS link_date,
    '未关联案件' AS link_source,
    cl.clue_type,
    cl.clue_value_type,
    cl.clue_status,
    cl.clue_level,
    cl.is_model_clue,
    cl.create_time AS clue_create_date,
    COALESCE(mc.model_name, '非建模线索') AS model_name,
    COALESCE(mc.feedback_flag, 'N/A') AS model_feedback_flag,
    NULL::date AS case_time,
    NULL::date AS solved_time,
    NULL::boolean AS is_solved,
    NULL::boolean AS is_theft_case,
    NULL::integer AS case_duration_days,
    NULL::text AS case_type,
    NULL::text AS case_category,
    NULL::text AS case_source,
    NULL::text AS case_status,
    cl.belong_city,
    cl.belong_district,
    COALESCE(mc.business_domain, '待分配领域') AS business_domain,
    false AS is_linked_to_case
FROM public.entity_clue cl
LEFT JOIN public.entity_model_clue mc ON mc.clue_id = cl.clue_id
WHERE NOT EXISTS (
    SELECT 1 FROM public.rel_clue_case rc WHERE rc.clue_id = cl.clue_id
);

-- 6.3 线索情报任务处置宽表 (粒度：30,000行统一线索+情报+任务运营视图)
CREATE VIEW public.vw_clue_intel_task_wide AS
SELECT
    '线索' AS record_category,
    cl.clue_id AS record_id,
    cl.clue_type AS sub_type,
    cl.clue_status AS status,
    cl.create_time,
    cl.belong_city,
    cl.belong_district,
    COALESCE(mc.business_domain, '网安侦查') AS business_domain,
    cl.is_model_clue,
    COALESCE(mc.model_name, '非建模线索') AS model_name,
    COALESCE(mc.feedback_flag, '0') AS feedback_flag,
    '0'::text AS transfer_case_flag,
    '0'::text AS published_flag,
    '0'::text AS cluster_initiated_flag,
    '0'::text AS leadership_approve_flag,
    '0'::text AS reply_flag,
    '0'::text AS overdue_flag,
    '0'::text AS case_filed_flag,
    (
        SELECT COUNT(DISTINCT rc.case_number)::integer
        FROM public.rel_clue_case rc WHERE rc.clue_id = cl.clue_id
    ) AS linked_case_cnt,
    (
        SELECT COUNT(DISTINCT rci.issue_no)::integer
        FROM public.rel_clue_intelligence rci WHERE rci.clue_id = cl.clue_id
    ) AS linked_intel_cnt,
    (
        SELECT COUNT(DISTINCT rct.task_number)::integer
        FROM public.rel_clue_task rct WHERE rct.clue_id = cl.clue_id
    ) AS linked_task_cnt
FROM public.entity_clue cl
LEFT JOIN public.entity_model_clue mc ON mc.clue_id = cl.clue_id
UNION ALL
SELECT
    '情报' AS record_category,
    i.issue_no AS record_id,
    i.intel_type AS sub_type,
    CASE
        WHEN i.transfer_case_flag = '1' THEN '已转案'
        WHEN i.published_flag = '1' THEN '已出刊'
        ELSE '研判中'
    END AS status,
    i.create_time,
    i.belong_city,
    i.belong_district,
    i.business_domain,
    false AS is_model_clue,
    '不适用' AS model_name,
    '0'::text AS feedback_flag,
    i.transfer_case_flag,
    i.published_flag,
    i.cluster_initiated_flag,
    i.leadership_approve_flag,
    '0'::text AS reply_flag,
    '0'::text AS overdue_flag,
    i.transfer_case_flag AS case_filed_flag,
    (SELECT COUNT(DISTINCT rc.case_number)::integer
     FROM public.rel_clue_intelligence rci
     JOIN public.rel_clue_case rc ON rc.clue_id = rci.clue_id
     WHERE rci.issue_no = i.issue_no) AS linked_case_cnt,
    0 AS linked_intel_cnt,
    (SELECT COUNT(DISTINCT rct.task_number)::integer
     FROM public.rel_clue_intelligence rci
     JOIN public.rel_clue_task rct ON rct.clue_id = rci.clue_id
     WHERE rci.issue_no = i.issue_no) AS linked_task_cnt
FROM public.entity_intelligence i
UNION ALL
SELECT
    '任务' AS record_category,
    t.task_number AS record_id,
    t.task_type AS sub_type,
    t.task_status AS status,
    t.create_time,
    t.belong_city,
    t.belong_district,
    '执法办案' AS business_domain,
    false AS is_model_clue,
    '不适用' AS model_name,
    '0'::text AS feedback_flag,
    '0'::text AS transfer_case_flag,
    '0'::text AS published_flag,
    '0'::text AS cluster_initiated_flag,
    '0'::text AS leadership_approve_flag,
    t.reply_flag,
    t.overdue_flag,
    t.case_filed_flag,
    (SELECT COUNT(DISTINCT rc.case_number)::integer
     FROM public.rel_clue_task rct
     JOIN public.rel_clue_case rc ON rc.clue_id = rct.clue_id
     WHERE rct.task_number = t.task_number) AS linked_case_cnt,
    (SELECT COUNT(DISTINCT rci.issue_no)::integer
     FROM public.rel_clue_task rct
     JOIN public.rel_clue_intelligence rci ON rci.clue_id = rct.clue_id
     WHERE rct.task_number = t.task_number) AS linked_intel_cnt,
    0 AS linked_task_cnt
FROM public.entity_task t;

-- 6.4 人员团伙画像分析宽表 (粒度：19,200行，1人1行)
CREATE VIEW public.vw_person_gang_profile_wide AS
WITH case_agg AS (
    SELECT
        cert_number,
        COUNT(*) AS suspect_case_link_cnt,
        COUNT(DISTINCT case_number) AS involved_case_cnt,
        MIN(disposal_measure) AS primary_disposal_measure
    FROM public.rel_suspectperson_case
    GROUP BY cert_number
),
gang_agg AS (
    SELECT
        rgp.cert_number,
        COUNT(DISTINCT rgp.gang_id) AS gang_cnt,
        MIN(org.gang_id) AS primary_gang_id,
        MIN(org.gang_name) AS primary_gang_name,
        MIN(org.org_type) AS primary_gang_type,
        MIN(org.risk_level) AS primary_gang_risk_level
    FROM public.rel_gang_person rgp
    JOIN public.entity_organization org ON org.gang_id = rgp.gang_id
    GROUP BY rgp.cert_number
),
mob_agg AS (
    SELECT cert_number, COUNT(DISTINCT mobile) AS mobile_cnt
    FROM public.rel_person_mobile
    GROUP BY cert_number
),
acc_agg AS (
    SELECT cert_number, COUNT(DISTINCT userid) AS account_cnt
    FROM public.rel_person_account
    GROUP BY cert_number
)
SELECT
    p.cert_number,
    p.realname,
    p.sex,
    p.birthday,
    p.belong_city,
    p.belong_district,
    p.occupation,
    p.person_level,
    p.person_label,
    (s.cert_number IS NOT NULL) AS is_suspect,
    (kp.cert_number IS NOT NULL) AS is_key_person,
    COALESCE(kp.key_person_type, '非重点人员') AS key_person_type,
    (cr.cert_number IS NOT NULL) AS is_criminal_record,
    COALESCE(cr.criminal_type, '无前科') AS criminal_type,
    (pr.cert_number IS NOT NULL) AS is_permanent_resident,
    (md.cert_number IS NOT NULL) AS is_mental_disorder,
    (kb.cert_number IS NOT NULL) AS is_knife_buyer,
    (gw.cert_number IS NOT NULL) AS is_gig_worker,
    COALESCE(ga.gang_cnt, 0)::integer AS gang_cnt,
    COALESCE(ga.primary_gang_id, 'NONE') AS primary_gang_id,
    COALESCE(ga.primary_gang_name, '无关联团伙') AS primary_gang_name,
    COALESCE(ga.primary_gang_type, '无关联团伙') AS primary_gang_type,
    COALESCE(ga.primary_gang_risk_level, '无') AS primary_gang_risk_level,
    COALESCE(ca.involved_case_cnt, 0)::integer AS involved_case_cnt,
    COALESCE(ca.suspect_case_link_cnt, 0)::integer AS suspect_case_link_cnt,
    COALESCE(ca.primary_disposal_measure, '无涉案') AS primary_disposal_measure,
    (COALESCE(ca.involved_case_cnt, 0) >= 2) AS is_serial_suspect,
    COALESCE(ma.mobile_cnt, 0)::integer AS mobile_cnt,
    COALESCE(aa.account_cnt, 0)::integer AS account_cnt,
    p.data_source_code
FROM public.entity_person p
LEFT JOIN public.entity_suspect s ON s.cert_number = p.cert_number
LEFT JOIN public.entity_key_person kp ON kp.cert_number = p.cert_number
LEFT JOIN public.entity_criminal_record_person cr ON cr.cert_number = p.cert_number
LEFT JOIN public.entity_permanent_resident pr ON pr.cert_number = p.cert_number
LEFT JOIN public.entity_mental_disorder_person md ON md.cert_number = p.cert_number
LEFT JOIN public.entity_knife_buyer kb ON kb.cert_number = p.cert_number
LEFT JOIN public.entity_gig_worker gw ON gw.cert_number = p.cert_number
LEFT JOIN gang_agg ga ON ga.cert_number = p.cert_number
LEFT JOIN case_agg ca ON ca.cert_number = p.cert_number
LEFT JOIN mob_agg ma ON ma.cert_number = p.cert_number
LEFT JOIN acc_agg aa ON aa.cert_number = p.cert_number;

-- 6.5 出行住宿购物行为宽表 (粒度：100,000行统一订单视图)
CREATE VIEW public.vw_behavior_order_wide AS
SELECT
    '出行订单' AS order_category,
    t.order_id,
    t.order_time,
    t.order_status,
    t.passenger_cert_number AS person_cert_number,
    p.realname AS person_name,
    p.belong_city AS person_city,
    t.arrival_city_name AS target_city,
    t.travel_type_name AS item_summary,
    t.payment_amount,
    (s.cert_number IS NOT NULL) AS is_suspect_person,
    (kp.cert_number IS NOT NULL) AS is_key_person,
    false AS is_knife_related,
    t.data_source_code
FROM public.beh_travel_order t
JOIN public.entity_person p ON p.cert_number = t.passenger_cert_number
LEFT JOIN public.entity_suspect s ON s.cert_number = p.cert_number
LEFT JOIN public.entity_key_person kp ON kp.cert_number = p.cert_number
UNION ALL
SELECT
    '宾馆订单' AS order_category,
    h.order_id,
    h.order_time,
    h.order_status,
    h.guest_cert_number AS person_cert_number,
    p.realname AS person_name,
    p.belong_city AS person_city,
    h.hotel_city AS target_city,
    h.hotel_name AS item_summary,
    h.payment_amount,
    (s.cert_number IS NOT NULL) AS is_suspect_person,
    (kp.cert_number IS NOT NULL) AS is_key_person,
    false AS is_knife_related,
    h.data_source_code
FROM public.beh_hotel_order h
JOIN public.entity_person p ON p.cert_number = h.guest_cert_number
LEFT JOIN public.entity_suspect s ON s.cert_number = p.cert_number
LEFT JOIN public.entity_key_person kp ON kp.cert_number = p.cert_number
UNION ALL
SELECT
    '购物订单' AS order_category,
    sh.order_id,
    sh.order_time,
    sh.order_status,
    sh.buyer_cert_number AS person_cert_number,
    p.realname AS person_name,
    p.belong_city AS person_city,
    sh.delivery_city AS target_city,
    sh.product_name AS item_summary,
    sh.payment_amount,
    (s.cert_number IS NOT NULL) AS is_suspect_person,
    (kp.cert_number IS NOT NULL) AS is_key_person,
    sh.is_knife_related,
    sh.data_source_code
FROM public.beh_shopping_order sh
JOIN public.entity_person p ON p.cert_number = sh.buyer_cert_number
LEFT JOIN public.entity_suspect s ON s.cert_number = p.cert_number
LEFT JOIN public.entity_key_person kp ON kp.cert_number = p.cert_number;

-- 6.6 多维关联关系分析宽表 (粒度：100,000行核心关系统一视图)
CREATE VIEW public.vw_entity_relation_wide AS
SELECT
    '线索-案件' AS relation_type,
    id AS rel_id,
    '线索' AS src_type,
    clue_id AS src_id,
    '案件' AS dst_type,
    case_number AS dst_id,
    link_source AS detail_tag,
    '高' AS confidence,
    1 AS cumulative_count,
    create_time AS rel_date
FROM public.rel_clue_case
UNION ALL
SELECT
    '线索-情报', id, '线索', clue_id, '情报', issue_no, '线索研判', '高', 1, create_time
FROM public.rel_clue_intelligence
UNION ALL
SELECT
    '线索-任务', id, '线索', clue_id, '任务', task_number, '任务下发', '高', 1, create_time
FROM public.rel_clue_task
UNION ALL
SELECT
    '嫌疑人-案件', id, '人员', cert_number, '案件', case_number,
    disposal_measure, '高', 1, create_time
FROM public.rel_suspectperson_case
UNION ALL
SELECT
    '团伙-成员', id, '团伙', gang_id, '人员', cert_number, member_role, '中', 1, join_date
FROM public.rel_gang_person
UNION ALL
SELECT
    '人员-手机号', id, '人员', cert_number, '手机号', mobile,
    relationship_type, confidence, cumulative_count, last_data_time
FROM public.rel_person_mobile
UNION ALL
SELECT
    '人员-网络账号', id, '人员', cert_number, '网络账号', userid,
    relationship_type, confidence, cumulative_count, last_data_time
FROM public.rel_person_account
UNION ALL
SELECT
    '手机号-网络账号', id, '手机号', mobile, '网络账号', userid,
    relationship_type, confidence, cumulative_count, last_data_time
FROM public.rel_mobile_account
UNION ALL
SELECT
    '群组-网络账号', id, '群组', group_id, '网络账号', userid,
    group_member_role, '高', 1, last_data_time::date
FROM public.rel_group_account
UNION ALL
SELECT
    '手机号伴随', id, '手机号', mobile, '手机号', companion_mobile,
    '时空伴随', confidence, cumulative_count, last_data_time
FROM public.rel_mobile_companion
UNION ALL
SELECT
    '手机号常活跃地', id, '手机号', mobile, '重点网格', geo_hash,
    belong_city, '中', cumulative_count, last_data_time
FROM public.rel_mobile_active_location;
"""

COMMENTS_DDL = """
-- Table & View Chinese comments
COMMENT ON TABLE public.entity_key_location IS '重点位置（网格点位与坐标）';
COMMENT ON TABLE public.entity_keyword IS '涉案/关注关键词词表';
COMMENT ON TABLE public.entity_organization IS '组织与团伙主表（补齐本体缺口属性）';
COMMENT ON TABLE public.entity_person IS '自然人主表（全虚构证件与身份）';
COMMENT ON TABLE public.entity_mobile IS '手机号主表（虚构号段120）';
COMMENT ON TABLE public.entity_account IS '网络账号主表（不含密码字段）';
COMMENT ON TABLE public.entity_group IS '网络群组主表';
COMMENT ON TABLE public.entity_item IS '物品主表';
COMMENT ON TABLE public.entity_case IS '案件主表（含立案破案模拟扩展口径）';
COMMENT ON TABLE public.entity_theft_case IS '盗抢案件子类型扩展表';
COMMENT ON TABLE public.entity_clue IS '线索主表';
COMMENT ON TABLE public.entity_model_clue IS '建模线索子类型扩展表';
COMMENT ON TABLE public.entity_intelligence IS '情报主表';
COMMENT ON TABLE public.entity_task IS '任务主表';
COMMENT ON TABLE public.entity_suspect IS '嫌疑人子类型表';
COMMENT ON TABLE public.entity_key_person IS '重点人员子类型表';
COMMENT ON TABLE public.entity_criminal_record_person IS '前科人员子类型表';
COMMENT ON TABLE public.entity_permanent_resident IS '常驻人员子类型表';
COMMENT ON TABLE public.entity_mental_disorder_person IS '精障人员子类型表';
COMMENT ON TABLE public.entity_knife_buyer IS '购刀人员子类型表';
COMMENT ON TABLE public.entity_gig_worker IS '新业态人员子类型表';
COMMENT ON TABLE public.entity_suspect_mobile IS '嫌疑手机号子类型表';
COMMENT ON TABLE public.entity_accomplice_mobile IS '同伙手机号子类型表';
COMMENT ON TABLE public.entity_case_item IS '涉案物品表';
COMMENT ON TABLE public.entity_material IS '案件材料表（模拟补充关联案件编号）';
COMMENT ON TABLE public.rel_clue_case IS '线索与案件关系表';
COMMENT ON TABLE public.rel_clue_intelligence IS '线索与情报关系表';
COMMENT ON TABLE public.rel_clue_task IS '线索与任务关系表';
COMMENT ON TABLE public.rel_suspectperson_case IS '嫌疑人与案件关系表';
COMMENT ON TABLE public.rel_gang_person IS '团伙成员关系表';
COMMENT ON TABLE public.rel_person_mobile IS '自然人与手机号关系表';
COMMENT ON TABLE public.rel_person_account IS '自然人与网络账号关系表';
COMMENT ON TABLE public.rel_mobile_account IS '手机号与网络账号关系表';
COMMENT ON TABLE public.rel_group_account IS '网络群组成员关系表';
COMMENT ON TABLE public.rel_mobile_companion IS '手机号伴随关系表';
COMMENT ON TABLE public.rel_mobile_active_location IS '手机号常活跃地表';
COMMENT ON TABLE public.rel_contact_multi IS '通讯联系人多维关系接口表（补充表）';
COMMENT ON TABLE public.beh_travel_order IS '出行订单行为表';
COMMENT ON TABLE public.beh_hotel_order IS '宾馆住宿订单行为表';
COMMENT ON TABLE public.beh_shopping_order IS '购物订单行为表';
COMMENT ON TABLE public.beh_account_activity IS '网络账号活动日志表';
COMMENT ON TABLE public.beh_mobile_location IS '手机号位置轨迹表';
COMMENT ON TABLE public.beh_input_method IS '输入法行为表';
COMMENT ON TABLE public.beh_mobile_input_method IS '手机号输入法行为表';

COMMENT ON VIEW public.vw_case_situation_wide IS '案件态势分析宽表（1行1案，无放大）';
COMMENT ON VIEW public.vw_case_clue_link_wide IS
    '案件线索关联分析宽表（含重复链接与孤立线索，供去重口径测试）';
COMMENT ON VIEW public.vw_clue_intel_task_wide IS '线索情报任务处置宽表（3万统一运营视图）';
COMMENT ON VIEW public.vw_person_gang_profile_wide IS '人员团伙画像分析宽表（1人1行）';
COMMENT ON VIEW public.vw_behavior_order_wide IS '出行住宿购物行为宽表（10万统一订单视图）';
COMMENT ON VIEW public.vw_entity_relation_wide IS '多维关联关系分析宽表（10万核心关系视图）';

-- Key Chinese column comments on entity_case & wide views for Explorer browsing
COMMENT ON COLUMN public.entity_case.case_number IS '案件编号';
COMMENT ON COLUMN public.entity_case.case_name IS '案件名称';
COMMENT ON COLUMN public.entity_case.case_type IS '案件类型';
COMMENT ON COLUMN public.entity_case.case_category IS '涉案类型';
COMMENT ON COLUMN public.entity_case.case_classify IS '案件种类';
COMMENT ON COLUMN public.entity_case.case_source IS '案件来源';
COMMENT ON COLUMN public.entity_case.case_source_system IS '案件来源系统';
COMMENT ON COLUMN public.entity_case.case_start_time IS '案发开始时间';
COMMENT ON COLUMN public.entity_case.case_end_time IS '案发结束时间';
COMMENT ON COLUMN public.entity_case.case_time IS '立案日期';
COMMENT ON COLUMN public.entity_case.solved_time IS '破案日期（模拟扩展字段）';
COMMENT ON COLUMN public.entity_case.close_time IS '结案日期（模拟扩展字段）';
COMMENT ON COLUMN public.entity_case.is_solved IS '是否破案（模拟扩展口径）';
COMMENT ON COLUMN public.entity_case.is_theft_case IS '是否盗抢案件';
COMMENT ON COLUMN public.entity_case.case_duration_days IS '办案时长(天，破案日期-立案日期)';
COMMENT ON COLUMN public.entity_case.case_status IS '案件状态';
COMMENT ON COLUMN public.entity_case.scout_status IS '侦办状态';
COMMENT ON COLUMN public.entity_case.case_means IS '作案手段';
COMMENT ON COLUMN public.entity_case.belong_city IS '所属城市';
COMMENT ON COLUMN public.entity_case.belong_district IS '所属区县';
COMMENT ON COLUMN public.entity_case.business_domain IS '业务领域';
COMMENT ON COLUMN public.entity_case.estimated_loss_amount IS '估算涉案金额(元)';
COMMENT ON COLUMN public.entity_case.is_anomaly_flag IS '是否异常高峰期标记';

COMMENT ON COLUMN public.vw_case_situation_wide.case_number IS '案件编号';
COMMENT ON COLUMN public.vw_case_situation_wide.case_name IS '案件名称';
COMMENT ON COLUMN public.vw_case_situation_wide.case_time IS '立案日期';
COMMENT ON COLUMN public.vw_case_situation_wide.case_month IS '立案月份';
COMMENT ON COLUMN public.vw_case_situation_wide.solved_time IS '破案日期（模拟扩展）';
COMMENT ON COLUMN public.vw_case_situation_wide.close_time IS '结案日期（模拟扩展）';
COMMENT ON COLUMN public.vw_case_situation_wide.is_solved IS '是否破案';
COMMENT ON COLUMN public.vw_case_situation_wide.is_theft_case IS '是否盗抢案件';
COMMENT ON COLUMN public.vw_case_situation_wide.case_duration_days IS '办案时长(天)';
COMMENT ON COLUMN public.vw_case_situation_wide.case_type IS '案件类型';
COMMENT ON COLUMN public.vw_case_situation_wide.case_category IS '涉案类型';
COMMENT ON COLUMN public.vw_case_situation_wide.case_classify IS '案件种类';
COMMENT ON COLUMN public.vw_case_situation_wide.case_source IS '案件来源';
COMMENT ON COLUMN public.vw_case_situation_wide.case_source_system IS '案件来源系统';
COMMENT ON COLUMN public.vw_case_situation_wide.case_status IS '案件状态';
COMMENT ON COLUMN public.vw_case_situation_wide.scout_status IS '侦办状态';
COMMENT ON COLUMN public.vw_case_situation_wide.case_means IS '作案手段';
COMMENT ON COLUMN public.vw_case_situation_wide.belong_city IS '所属城市';
COMMENT ON COLUMN public.vw_case_situation_wide.belong_district IS '所属区县';
COMMENT ON COLUMN public.vw_case_situation_wide.business_domain IS '业务领域';
COMMENT ON COLUMN public.vw_case_situation_wide.major_name IS '主办民警';
COMMENT ON COLUMN public.vw_case_situation_wide.minor_name IS '承办民警';
COMMENT ON COLUMN public.vw_case_situation_wide.estimated_loss_amount IS '估算涉案金额(元)';
COMMENT ON COLUMN public.vw_case_situation_wide.is_anomaly_flag IS '是否异常波动标记';
COMMENT ON COLUMN public.vw_case_situation_wide.theft_subtype IS '盗抢细类';
COMMENT ON COLUMN public.vw_case_situation_wide.case_location_type IS '案发场所类型';
COMMENT ON COLUMN public.vw_case_situation_wide.theft_loss_amount IS '盗抢涉案金额(元)';
COMMENT ON COLUMN public.vw_case_situation_wide.theft_recovered_amount IS '盗抢挽损金额(元)';
COMMENT ON COLUMN public.vw_case_situation_wide.is_serial_candidate IS '是否串并案候选';
COMMENT ON COLUMN public.vw_case_situation_wide.clue_link_cnt IS '线索关联记录数(不去重)';
COMMENT ON COLUMN public.vw_case_situation_wide.clue_cnt IS '关联线索数(去重)';
COMMENT ON COLUMN public.vw_case_situation_wide.model_clue_cnt IS '关联建模线索数';
COMMENT ON COLUMN public.vw_case_situation_wide.intel_cnt IS '关联情报数';
COMMENT ON COLUMN public.vw_case_situation_wide.task_cnt IS '关联任务数';
COMMENT ON COLUMN public.vw_case_situation_wide.overdue_task_cnt IS '关联超期任务数';
COMMENT ON COLUMN public.vw_case_situation_wide.has_linked_clue IS '是否关联线索';
COMMENT ON COLUMN public.vw_case_situation_wide.suspect_link_cnt IS '嫌疑人关联记录数(不去重)';
COMMENT ON COLUMN public.vw_case_situation_wide.suspect_cnt IS '关联嫌疑人数(去重)';
COMMENT ON COLUMN public.vw_case_situation_wide.gang_cnt IS '涉及团伙数';
COMMENT ON COLUMN public.vw_case_situation_wide.primary_gang_name IS '主关联团伙名称';
COMMENT ON COLUMN public.vw_case_situation_wide.primary_gang_type IS '主关联团伙类型';
COMMENT ON COLUMN public.vw_case_situation_wide.criminal_suspect_cnt IS '涉案前科嫌疑人数';
COMMENT ON COLUMN public.vw_case_situation_wide.key_person_suspect_cnt IS '涉案重点嫌疑人数';
COMMENT ON COLUMN public.vw_case_situation_wide.primary_disposal_measure IS '主要处置措施';
COMMENT ON COLUMN public.vw_case_situation_wide.case_item_cnt IS '涉案物品件数';
COMMENT ON COLUMN public.vw_case_situation_wide.material_record_cnt IS '材料上报批次数';
COMMENT ON COLUMN public.vw_case_situation_wide.upload_material_total IS '上报材料份数';
COMMENT ON COLUMN public.vw_case_situation_wide.has_complete_material IS '是否材料完整';

COMMENT ON COLUMN public.vw_case_clue_link_wide.link_id IS '关联记录ID';
COMMENT ON COLUMN public.vw_case_clue_link_wide.clue_id IS '线索ID';
COMMENT ON COLUMN public.vw_case_clue_link_wide.case_number IS '案件编号(孤立线索为空)';
COMMENT ON COLUMN public.vw_case_clue_link_wide.link_date IS '关联日期';
COMMENT ON COLUMN public.vw_case_clue_link_wide.link_source IS '关联来源';
COMMENT ON COLUMN public.vw_case_clue_link_wide.clue_type IS '线索类型';
COMMENT ON COLUMN public.vw_case_clue_link_wide.clue_value_type IS '线索要素类型';
COMMENT ON COLUMN public.vw_case_clue_link_wide.clue_status IS '线索状态';
COMMENT ON COLUMN public.vw_case_clue_link_wide.clue_level IS '线索层级';
COMMENT ON COLUMN public.vw_case_clue_link_wide.is_model_clue IS '是否建模线索';
COMMENT ON COLUMN public.vw_case_clue_link_wide.clue_create_date IS '线索创建日期';
COMMENT ON COLUMN public.vw_case_clue_link_wide.model_name IS '建模模型名称';
COMMENT ON COLUMN public.vw_case_clue_link_wide.model_feedback_flag IS '建模线索是否反馈';
COMMENT ON COLUMN public.vw_case_clue_link_wide.case_time IS '立案日期';
COMMENT ON COLUMN public.vw_case_clue_link_wide.solved_time IS '破案日期';
COMMENT ON COLUMN public.vw_case_clue_link_wide.is_solved IS '是否破案';
COMMENT ON COLUMN public.vw_case_clue_link_wide.is_theft_case IS '是否盗抢案件';
COMMENT ON COLUMN public.vw_case_clue_link_wide.case_duration_days IS '办案时长(天)';
COMMENT ON COLUMN public.vw_case_clue_link_wide.case_type IS '案件类型';
COMMENT ON COLUMN public.vw_case_clue_link_wide.case_category IS '涉案类型';
COMMENT ON COLUMN public.vw_case_clue_link_wide.case_source IS '案件来源';
COMMENT ON COLUMN public.vw_case_clue_link_wide.case_status IS '案件状态';
COMMENT ON COLUMN public.vw_case_clue_link_wide.belong_city IS '所属城市';
COMMENT ON COLUMN public.vw_case_clue_link_wide.belong_district IS '所属区县';
COMMENT ON COLUMN public.vw_case_clue_link_wide.business_domain IS '业务领域';
COMMENT ON COLUMN public.vw_case_clue_link_wide.is_linked_to_case IS '是否已关联案件';

COMMENT ON COLUMN public.vw_clue_intel_task_wide.record_category IS '记录大类(线索/情报/任务)';
COMMENT ON COLUMN public.vw_clue_intel_task_wide.record_id IS '业务唯一编号';
COMMENT ON COLUMN public.vw_clue_intel_task_wide.sub_type IS '业务细类';
COMMENT ON COLUMN public.vw_clue_intel_task_wide.status IS '处置状态';
COMMENT ON COLUMN public.vw_clue_intel_task_wide.create_time IS '创建日期';
COMMENT ON COLUMN public.vw_clue_intel_task_wide.belong_city IS '所属城市';
COMMENT ON COLUMN public.vw_clue_intel_task_wide.belong_district IS '所属区县';
COMMENT ON COLUMN public.vw_clue_intel_task_wide.business_domain IS '业务领域';
COMMENT ON COLUMN public.vw_clue_intel_task_wide.is_model_clue IS '是否建模线索';
COMMENT ON COLUMN public.vw_clue_intel_task_wide.model_name IS '模型名称';
COMMENT ON COLUMN public.vw_clue_intel_task_wide.feedback_flag IS '是否反馈(1是0否)';
COMMENT ON COLUMN public.vw_clue_intel_task_wide.transfer_case_flag IS '情报是否转案(1是0否)';
COMMENT ON COLUMN public.vw_clue_intel_task_wide.published_flag IS '情报是否出刊(1是0否)';
COMMENT ON COLUMN public.vw_clue_intel_task_wide.cluster_initiated_flag IS '情报是否发集群(1是0否)';
COMMENT ON COLUMN public.vw_clue_intel_task_wide.leadership_approve_flag IS
    '是否有领导批示(1是0否)';
COMMENT ON COLUMN public.vw_clue_intel_task_wide.reply_flag IS '任务是否回复(1是0否)';
COMMENT ON COLUMN public.vw_clue_intel_task_wide.overdue_flag IS '任务是否超期(1是0否)';
COMMENT ON COLUMN public.vw_clue_intel_task_wide.case_filed_flag IS '任务/情报是否立案(1是0否)';
COMMENT ON COLUMN public.vw_clue_intel_task_wide.linked_case_cnt IS '关联案件数(去重)';
COMMENT ON COLUMN public.vw_clue_intel_task_wide.linked_intel_cnt IS '关联情报数(去重)';
COMMENT ON COLUMN public.vw_clue_intel_task_wide.linked_task_cnt IS '关联任务数(去重)';

COMMENT ON COLUMN public.vw_person_gang_profile_wide.cert_number IS '虚构证件号码';
COMMENT ON COLUMN public.vw_person_gang_profile_wide.realname IS '虚构姓名';
COMMENT ON COLUMN public.vw_person_gang_profile_wide.sex IS '性别代码(1男2女)';
COMMENT ON COLUMN public.vw_person_gang_profile_wide.birthday IS '出生日期';
COMMENT ON COLUMN public.vw_person_gang_profile_wide.belong_city IS '所属城市';
COMMENT ON COLUMN public.vw_person_gang_profile_wide.belong_district IS '所属区县';
COMMENT ON COLUMN public.vw_person_gang_profile_wide.occupation IS '职业';
COMMENT ON COLUMN public.vw_person_gang_profile_wide.person_level IS '人员等级';
COMMENT ON COLUMN public.vw_person_gang_profile_wide.person_label IS '人员标签';
COMMENT ON COLUMN public.vw_person_gang_profile_wide.is_suspect IS '是否嫌疑人';
COMMENT ON COLUMN public.vw_person_gang_profile_wide.is_key_person IS '是否重点人员';
COMMENT ON COLUMN public.vw_person_gang_profile_wide.key_person_type IS '重点人员类型';
COMMENT ON COLUMN public.vw_person_gang_profile_wide.is_criminal_record IS '是否前科人员';
COMMENT ON COLUMN public.vw_person_gang_profile_wide.criminal_type IS '前科类型';
COMMENT ON COLUMN public.vw_person_gang_profile_wide.is_permanent_resident IS '是否常驻人员';
COMMENT ON COLUMN public.vw_person_gang_profile_wide.is_mental_disorder IS '是否精障人员';
COMMENT ON COLUMN public.vw_person_gang_profile_wide.is_knife_buyer IS '是否购刀人员';
COMMENT ON COLUMN public.vw_person_gang_profile_wide.is_gig_worker IS '是否新业态人员';
COMMENT ON COLUMN public.vw_person_gang_profile_wide.gang_cnt IS '加入团伙数';
COMMENT ON COLUMN public.vw_person_gang_profile_wide.primary_gang_id IS '主团伙编号';
COMMENT ON COLUMN public.vw_person_gang_profile_wide.primary_gang_name IS '主团伙名称';
COMMENT ON COLUMN public.vw_person_gang_profile_wide.primary_gang_type IS '主团伙类型';
COMMENT ON COLUMN public.vw_person_gang_profile_wide.primary_gang_risk_level IS '主团伙风险等级';
COMMENT ON COLUMN public.vw_person_gang_profile_wide.involved_case_cnt IS '涉案数(去重)';
COMMENT ON COLUMN public.vw_person_gang_profile_wide.suspect_case_link_cnt IS '涉案关系数(含重复)';
COMMENT ON COLUMN public.vw_person_gang_profile_wide.primary_disposal_measure IS '主要处置措施';
COMMENT ON COLUMN public.vw_person_gang_profile_wide.is_serial_suspect IS '是否跨案串并嫌疑人';
COMMENT ON COLUMN public.vw_person_gang_profile_wide.mobile_cnt IS '关联手机号数';
COMMENT ON COLUMN public.vw_person_gang_profile_wide.account_cnt IS '关联网络账号数';
COMMENT ON COLUMN public.vw_person_gang_profile_wide.data_source_code IS '数据来源代码';

COMMENT ON COLUMN public.vw_behavior_order_wide.order_category IS '订单类别(出行/宾馆/购物)';
COMMENT ON COLUMN public.vw_behavior_order_wide.order_id IS '订单编号';
COMMENT ON COLUMN public.vw_behavior_order_wide.order_time IS '下单日期';
COMMENT ON COLUMN public.vw_behavior_order_wide.order_status IS '订单状态';
COMMENT ON COLUMN public.vw_behavior_order_wide.person_cert_number IS '关联人员虚构证件号';
COMMENT ON COLUMN public.vw_behavior_order_wide.person_name IS '关联人员虚构姓名';
COMMENT ON COLUMN public.vw_behavior_order_wide.person_city IS '人员所属城市';
COMMENT ON COLUMN public.vw_behavior_order_wide.target_city IS '目的/入住/收货城市';
COMMENT ON COLUMN public.vw_behavior_order_wide.item_summary IS '出行方式/宾馆/商品摘要';
COMMENT ON COLUMN public.vw_behavior_order_wide.payment_amount IS '支付金额(元)';
COMMENT ON COLUMN public.vw_behavior_order_wide.is_suspect_person IS '是否嫌疑人订单';
COMMENT ON COLUMN public.vw_behavior_order_wide.is_key_person IS '是否重点人员订单';
COMMENT ON COLUMN public.vw_behavior_order_wide.is_knife_related IS '是否刀具相关购物';
COMMENT ON COLUMN public.vw_behavior_order_wide.data_source_code IS '数据来源代码';

COMMENT ON COLUMN public.vw_entity_relation_wide.relation_type IS '关系类型';
COMMENT ON COLUMN public.vw_entity_relation_wide.rel_id IS '关系记录唯一ID';
COMMENT ON COLUMN public.vw_entity_relation_wide.src_type IS '源实体类型';
COMMENT ON COLUMN public.vw_entity_relation_wide.src_id IS '源实体编号';
COMMENT ON COLUMN public.vw_entity_relation_wide.dst_type IS '目标实体类型';
COMMENT ON COLUMN public.vw_entity_relation_wide.dst_id IS '目标实体编号';
COMMENT ON COLUMN public.vw_entity_relation_wide.detail_tag IS '细分标签/角色/措施';
COMMENT ON COLUMN public.vw_entity_relation_wide.confidence IS '置信度';
COMMENT ON COLUMN public.vw_entity_relation_wide.cumulative_count IS '累计发现次数';
COMMENT ON COLUMN public.vw_entity_relation_wide.rel_date IS '关系建立/最新发现日期';
"""
