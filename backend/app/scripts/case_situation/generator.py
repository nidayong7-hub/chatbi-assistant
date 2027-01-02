"""Deterministic, fixed-seed synthetic data generator for the 56-ontology police case DB.

Generates exact row counts defined in `constants.TARGET_COUNTS` with:
- 100% referential integrity across all 44 tables
- Strict temporal ordering within [2025-01-01, 2026-12-26]
- Intentional trends, 2026-07 / 2026-10 anomalies, serial gang clusters, and edge cases
- Zero real PII (fake citizen prefix `99`, fake phone prefix `120`, synthetic names)
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any

from app.scripts.case_situation.constants import (
    ACCOUNT_CATEGORIES,
    ACCOUNT_STATUSES,
    ANOMALY_CITIES,
    ANOMALY_MONTHS,
    APP_NAMES,
    APP_TYPES,
    AS_OF_DATE,
    BUSINESS_DOMAINS,
    CASE_CATEGORIES_NON_THEFT,
    CASE_CATEGORIES_THEFT,
    CASE_CLASSIFIES,
    CASE_MEANS_OTHER,
    CASE_MEANS_THEFT,
    CASE_SOURCE_SYSTEMS,
    CASE_SOURCES,
    CASE_STATUSES_SOLVED,
    CASE_STATUSES_UNSOLVED,
    CITIES,
    CITY_AREA_CODES,
    CITY_DISTRICTS,
    CITY_WEIGHTS,
    CLUE_LEVELS,
    CLUE_STATUSES,
    CLUE_TYPES,
    CLUE_VALUE_TYPES,
    CRIMINAL_TYPES,
    DATA_SOURCES,
    DISPOSAL_MEASURES,
    GANG_STATUSES,
    GROUP_MEMBER_STATUSES,
    GROUP_ROLES,
    GROUP_TYPES,
    INTEL_TYPES,
    ISP_NAMES,
    ISP_TYPES,
    ITEM_NAMES_BY_TYPE,
    ITEM_TYPES,
    MODEL_NAMES,
    OFFICER_NAMES,
    ORDER_STATUSES,
    ORG_TYPES,
    PERSON_KEY_TYPES,
    RISK_LEVELS,
    SCOUT_STATUSES_SOLVED,
    SCOUT_STATUSES_UNSOLVED,
    SEED,
    SHOPPING_PRODUCTS,
    START_DATE,
    SURNAMES,
    SUSPECT_SOURCES,
    TARGET_COUNTS,
    TASK_STATUSES,
    TASK_TYPES,
    THEFT_LOCATION_TYPES,
    TRAVEL_TYPE_NAMES,
    TRAVEL_TYPES,
)

UTC = UTC


def _to_dt(d: date, hour: int = 10, minute: int = 0) -> datetime:
    return datetime(d.year, d.month, d.day, hour, minute, 0, tzinfo=UTC)


def _clamp_date(d: date) -> date:
    if d < START_DATE:
        return START_DATE
    if d > AS_OF_DATE:
        return AS_OF_DATE
    return d


def _pick_city(rng: random.Random) -> str:
    return rng.choices(CITIES, weights=CITY_WEIGHTS, k=1)[0]


def _pick_district(rng: random.Random, city: str) -> str:
    return rng.choice(CITY_DISTRICTS[city][0])


def _synthetic_geohash(rng: random.Random, city_idx: int, salt: int) -> str:
    alphabet = "0123456789bcdefghjkmnpqrstuvwxyz"
    base = f"ws{alphabet[city_idx % len(alphabet)]}"
    return base + "".join(rng.choice(alphabet) for _ in range(4)) + alphabet[salt % 32]


def _month_date_pool() -> list[tuple[date, float]]:
    """Build daily date pool with realistic seasonality + 2026-07 / 2026-10 anomaly spikes."""
    days: list[tuple[date, float]] = []
    cur = START_DATE
    while cur <= AS_OF_DATE:
        w = 1.0
        # Slight upward trend in 2025 H2, dip in spring 2026, spikes in 2026-07 and 2026-10
        if (cur.year, cur.month) in {(2025, 11), (2025, 12)}:
            w = 1.25
        elif (cur.year, cur.month) in {(2026, 2), (2026, 3)}:
            w = 0.78
        elif (cur.year, cur.month) == (2026, 7):
            w = 1.85
        elif (cur.year, cur.month) == (2026, 10):
            w = 1.70
        elif cur.weekday() >= 5:
            w *= 1.12
        days.append((cur, w))
        cur += timedelta(days=1)
    return days


@dataclass
class GeneratedDataset:
    """In-memory batch of table rows ready for COPY loading or invariant testing."""

    columns: dict[str, list[str]] = field(default_factory=dict)
    rows: dict[str, list[tuple[Any, ...]]] = field(default_factory=dict)

    def add_table(self, name: str, cols: list[str], data: list[tuple[Any, ...]]) -> None:
        self.columns[name] = cols
        self.rows[name] = data


def generate_all(
    seed: int = SEED,
    counts: dict[str, int] | None = None,
) -> GeneratedDataset:
    """Generate the complete 44-table synthetic case situation dataset deterministically."""
    rng = random.Random(seed)  # noqa: S311
    cfg = dict(TARGET_COUNTS)
    if counts:
        cfg.update(counts)

    ds = GeneratedDataset()
    day_pool = _month_date_pool()
    all_dates = [d for d, _ in day_pool]
    all_weights = [w for _, w in day_pool]
    total_days = (AS_OF_DATE - START_DATE).days

    def rand_date() -> date:
        return rng.choices(all_dates, weights=all_weights, k=1)[0]

    def rand_date_uniform() -> date:
        return START_DATE + timedelta(days=rng.randint(0, total_days))

    # ------------------------------------------------------------
    # 1. entity_key_location & entity_keyword
    # ------------------------------------------------------------
    n_loc = cfg["entity_key_location"]
    key_locs: list[tuple[Any, ...]] = []
    loc_types = ["商圈网格", "交通枢纽", "城中村重点区", "工业园区", "夜经济聚集区"]
    for i in range(n_loc):
        city = _pick_city(rng)
        city_idx = CITIES.index(city)
        dist = _pick_district(rng, city)
        lon, lat = CITY_DISTRICTS[city][2]
        key_locs.append(
            (
                f"LOC-{i + 1:05d}",
                _synthetic_geohash(rng, city_idx, i),
                f"{city}{dist}重点网格{i + 1:03d}",
                rng.choice(loc_types),
                city,
                dist,
                round(lat + rng.uniform(-0.18, 0.18), 6),
                round(lon + rng.uniform(-0.18, 0.18), 6),
                2,  # GCJ-02 simulated
                rng.choice(DATA_SOURCES),
                f"RES-LOC-{i % 12:02d}",
                f"ORIG-LOC-{i + 1:06d}",
            )
        )
    ds.add_table(
        "entity_key_location",
        [
            "id",
            "geo_hash",
            "location_name",
            "location_type",
            "belong_city",
            "belong_district",
            "center_latitude",
            "center_longitude",
            "coordinate_type",
            "data_source_code",
            "resource_id",
            "original_data_id",
        ],
        key_locs,
    )

    n_kw = cfg["entity_keyword"]
    kw_seeds = [
        "开锁",
        "转账",
        "跑分",
        "引流",
        "返利",
        "赌球",
        "两卡",
        "代收",
        "暗语",
        "回收",
        "接码",
        "变现",
        "换卡",
        "踩点",
        "望风",
        "夜行",
        "刀具",
        "冷钱包",
        "中转",
        "虚拟号",
    ]
    kw_rows: list[tuple[Any, ...]] = []
    for i in range(n_kw):
        kw = f"{kw_seeds[i % len(kw_seeds)]}_词{i + 1:03d}"
        kw_rows.append(
            (
                f"KW-{i + 1:05d}",
                kw,
                rng.choice(BUSINESS_DOMAINS),
                rng.choice(["线索", "网络账号", "输入法行为", "购物订单"]),
                rng.choice(RISK_LEVELS),
                rng.choice(DATA_SOURCES),
                f"RES-KW-{i % 8:02d}",
                f"ORIG-KW-{i + 1:05d}",
            )
        )
    ds.add_table(
        "entity_keyword",
        [
            "id",
            "keyword",
            "business_domain",
            "target_entity",
            "risk_level",
            "data_source_code",
            "resource_id",
            "original_data_id",
        ],
        kw_rows,
    )

    # ------------------------------------------------------------
    # 2. entity_organization (gangs/orgs)
    # ------------------------------------------------------------
    n_org = cfg["entity_organization"]
    org_rows: list[tuple[Any, ...]] = []
    gang_ids: list[str] = []
    gang_cities: dict[str, str] = {}
    gang_types: dict[str, str] = {}
    gang_active_from: dict[str, date] = {}
    for i in range(n_org):
        gid = f"GANG-{i + 1:04d}"
        # First 10 gangs are prominent high-risk serial gangs concentrated in key cities
        if i < 10:
            city = ["深圳市", "广州市", "佛山市", "东莞市"][i % 4]
            otype = "盗抢团伙" if i < 6 else "电诈洗钱团伙"
            rlevel = "高危"
            status = "活跃" if i < 6 else "打掉收网"
            gname = f"{city[:2]}重点{otype[:2]}团伙{i + 1:02d}"
            act_from = date(2025, 1 + (i % 6), 1 + (i % 15))
        else:
            city = _pick_city(rng)
            otype = rng.choice(ORG_TYPES)
            rlevel = rng.choices(RISK_LEVELS, weights=[0.25, 0.45, 0.30], k=1)[0]
            status = rng.choices(GANG_STATUSES, weights=[0.45, 0.35, 0.20], k=1)[0]
            gname = f"{city[:2]}{otype[:2]}虚构团伙{i + 1:04d}"
            act_from = rand_date_uniform()
        disbanded = (
            _clamp_date(act_from + timedelta(days=rng.randint(30, 320)))
            if status == "打掉收网"
            else None
        )
        dist = _pick_district(rng, city)
        gang_ids.append(gid)
        gang_cities[gid] = city
        gang_types[gid] = otype
        gang_active_from[gid] = act_from
        org_rows.append(
            (
                f"ORG-{i + 1:05d}",
                gid,
                gname,
                otype,
                rlevel,
                city,
                dist,
                "刑侦侵财" if otype == "盗抢团伙" else "网安侦查",
                status,
                act_from,
                disbanded,
                f"全虚构演练团伙档案（类型：{otype}，所属：{city}{dist}）",
                True,
            )
        )
    ds.add_table(
        "entity_organization",
        [
            "id",
            "gang_id",
            "gang_name",
            "org_type",
            "risk_level",
            "belong_city",
            "belong_district",
            "business_domain",
            "gang_status",
            "active_from",
            "disbanded_at",
            "summary",
            "is_synthetic",
        ],
        org_rows,
    )

    # ------------------------------------------------------------
    # 3. entity_mobile (20,000, unallocated prefix 120)
    # ------------------------------------------------------------
    n_mob = cfg["entity_mobile"]
    mob_rows: list[tuple[Any, ...]] = []
    mobiles: list[str] = []
    mob_city: dict[str, str] = {}
    for i in range(n_mob):
        m = f"120{i + 1:08d}"
        isp = rng.choice(ISP_TYPES)
        city = _pick_city(rng)
        mobiles.append(m)
        mob_city[m] = city
        dt = _to_dt(rand_date_uniform(), rng.randint(0, 23), rng.randint(0, 59))
        mob_rows.append(
            (
                f"MOB-{i + 1:06d}",
                m,
                f"+86{m}",
                isp,
                ISP_NAMES[isp],
                460000000000000 + isp * 100000000000 + i + 1,
                CITY_AREA_CODES[city],
                city,
                rng.choice(DATA_SOURCES),
                f"RES-MOB-{i % 20:02d}",
                f"ORIG-MOB-{i + 1:07d}",
                dt,
            )
        )
    ds.add_table(
        "entity_mobile",
        [
            "id",
            "mobile",
            "original_mobile",
            "isp_type",
            "isp_name",
            "imsi",
            "mobile_attribution_area_code",
            "belong_city",
            "data_source_code",
            "resource_id",
            "original_data_id",
            "data_time",
        ],
        mob_rows,
    )

    # ------------------------------------------------------------
    # 4. entity_person (19,200, fake ID prefix 99)
    # ------------------------------------------------------------
    n_person = cfg["entity_person"]
    occupations = [
        "自由职业",
        "物流配送",
        "餐饮服务",
        "建筑务工",
        "个体商户",
        "技术运维",
        "无业",
        "网约车司机",
    ]
    labels = ["高危涉财", "跨城流动", "异常通联", "常驻关注", "常规人员", None]
    person_rows: list[tuple[Any, ...]] = []
    cert_numbers: list[str] = []
    person_city: dict[str, str] = {}
    person_name: dict[str, str] = {}
    for i in range(n_person):
        birth_year = rng.randint(1965, 2005)
        birth_month = rng.randint(1, 12)
        birth_day = rng.randint(1, 28)
        bday = date(birth_year, birth_month, birth_day)
        cert = f"990101{birth_year:04d}{birth_month:02d}{birth_day:02d}{i + 1:04d}"
        if i >= 9999:
            cert = f"990102{birth_year:04d}{birth_month:02d}{birth_day:02d}{i - 9998:04d}"
        city = _pick_city(rng)
        dist = _pick_district(rng, city)
        rname = f"{SURNAMES[i % len(SURNAMES)]}演{i + 1:05d}"
        m_ref = mobiles[i] if i < n_mob else None
        first_dt = _to_dt(rand_date_uniform(), rng.randint(0, 23), rng.randint(0, 59))
        last_dt = _to_dt(_clamp_date(first_dt.date() + timedelta(days=rng.randint(0, 240))), 18, 0)
        cert_numbers.append(cert)
        person_city[cert] = city
        person_name[cert] = rname
        person_rows.append(
            (
                f"PER-{i + 1:06d}",
                "111",
                cert,
                rname,
                f"绰{i + 1:04d}" if i % 5 == 0 else None,
                1 if rng.random() < 0.72 else 2,
                bday,
                str(CITY_AREA_CODES[city]),
                city,
                dist,
                f"{city}{dist}虚构路{rng.randint(1, 299)}号",
                "汉族",
                rng.choice([10, 20, 30, 40, 60]),
                rng.choice([10, 20, 30]),
                rng.choice(occupations),
                rng.choices(labels, weights=[0.12, 0.14, 0.10, 0.16, 0.28, 0.20], k=1)[0],
                rng.choices(["高", "中", "低"], weights=[0.15, 0.35, 0.50], k=1)[0],
                m_ref,
                m_ref,
                mobiles[(i + 7) % n_mob] if i % 3 == 0 else m_ref,
                "全虚构人员档案",
                rng.choice(DATA_SOURCES),
                f"RES-PER-{i % 25:02d}",
                f"ORIG-PER-{i + 1:07d}",
                first_dt,
                last_dt,
            )
        )
    ds.add_table(
        "entity_person",
        [
            "id",
            "cert_type",
            "cert_number",
            "realname",
            "sobriquet",
            "sex",
            "birthday",
            "native_place",
            "belong_city",
            "belong_district",
            "home_address",
            "nation",
            "edu_code",
            "marry_status",
            "occupation",
            "person_label",
            "person_level",
            "phone",
            "registered_mobile",
            "used_mobile",
            "source_info",
            "data_source_code",
            "resource_id",
            "original_data_id",
            "data_time",
            "last_data_time",
        ],
        person_rows,
    )

    # ------------------------------------------------------------
    # 5. Person subtype tables (realistic overlaps)
    # ------------------------------------------------------------
    suspect_certs = cert_numbers[: cfg["entity_suspect"]]
    suspect_set = set(suspect_certs)
    ds.add_table(
        "entity_suspect",
        ["id", "cert_number", "risk_score", "create_time"],
        [
            (f"SUS-{i + 1:06d}", c, rng.randint(45, 99), rand_date_uniform())
            for i, c in enumerate(suspect_certs)
        ],
    )

    key_certs = cert_numbers[: cfg["entity_key_person"]]
    ds.add_table(
        "entity_key_person",
        ["id", "cert_number", "key_person_type", "data_time"],
        [
            (
                f"KEY-{i + 1:06d}",
                c,
                rng.choice(PERSON_KEY_TYPES),
                _to_dt(rand_date_uniform(), 9, 0),
            )
            for i, c in enumerate(key_certs)
        ],
    )

    crim_start = 400 if n_person > 3500 else 0
    crim_certs = cert_numbers[crim_start : crim_start + cfg["entity_criminal_record_person"]]
    ds.add_table(
        "entity_criminal_record_person",
        ["id", "cert_number", "criminal_type", "criminal_record", "data_time"],
        [
            (
                f"CRM-{i + 1:06d}",
                c,
                rng.choice(CRIMINAL_TYPES),
                f"模拟前科记录{rng.randint(1, 3)}次（已执行完毕）",
                _to_dt(rand_date_uniform(), 10, 0),
            )
            for i, c in enumerate(crim_certs)
        ],
    )

    res_start = max(0, n_person - cfg["entity_permanent_resident"])
    res_certs = cert_numbers[res_start : res_start + cfg["entity_permanent_resident"]]
    ds.add_table(
        "entity_permanent_resident",
        ["id", "cert_number", "belong_city", "data_time"],
        [
            (f"RES-{i + 1:06d}", c, person_city[c], _to_dt(rand_date_uniform(), 8, 0))
            for i, c in enumerate(res_certs)
        ],
    )

    md_start = 1000 if n_person > 2000 else 0
    md_certs = cert_numbers[md_start : md_start + cfg["entity_mental_disorder_person"]]
    ds.add_table(
        "entity_mental_disorder_person",
        ["id", "cert_number", "condition_desc", "data_time"],
        [
            (
                f"MDP-{i + 1:06d}",
                c,
                rng.choice(["轻度模拟记录", "中度关注记录", "稳定期随访"]),
                _to_dt(rand_date_uniform(), 11, 0),
            )
            for i, c in enumerate(md_certs)
        ],
    )

    kb_certs = cert_numbers[: cfg["entity_knife_buyer"]]
    knife_buyer_set = set(kb_certs)
    ds.add_table(
        "entity_knife_buyer",
        ["id", "cert_number", "purchase_count", "last_purchase_date", "data_time"],
        [
            (
                f"KNB-{i + 1:06d}",
                c,
                rng.randint(1, 5),
                rand_date_uniform(),
                _to_dt(rand_date_uniform(), 14, 0),
            )
            for i, c in enumerate(kb_certs)
        ],
    )

    gw_start = 2500 if n_person > 5000 else 0
    gw_certs = cert_numbers[gw_start : gw_start + cfg["entity_gig_worker"]]
    ds.add_table(
        "entity_gig_worker",
        ["id", "cert_number", "platform_role", "data_time"],
        [
            (
                f"GIG-{i + 1:06d}",
                c,
                rng.choice(
                    ["外卖骑手(模拟)", "网约车司机(模拟)", "同城闪送(模拟)", "灵工配送(模拟)"]
                ),
                _to_dt(rand_date_uniform(), 15, 0),
            )
            for i, c in enumerate(gw_certs)
        ],
    )

    # Mobile subtypes
    sus_mobs = mobiles[: cfg["entity_suspect_mobile"]]
    ds.add_table(
        "entity_suspect_mobile",
        ["id", "mobile", "mark_date"],
        [(f"SMOB-{i + 1:06d}", m, rand_date_uniform()) for i, m in enumerate(sus_mobs)],
    )
    acc_mob_start = min(n_mob - cfg["entity_accomplice_mobile"], 3000)
    acc_mobs = mobiles[acc_mob_start : acc_mob_start + cfg["entity_accomplice_mobile"]]
    ds.add_table(
        "entity_accomplice_mobile",
        ["id", "mobile", "mark_date"],
        [(f"AMOB-{i + 1:06d}", m, rand_date_uniform()) for i, m in enumerate(acc_mobs)],
    )

    # ------------------------------------------------------------
    # 6. entity_account (25,000, NO passwords stored) & entity_group (5,000)
    # ------------------------------------------------------------
    n_acc = cfg["entity_account"]
    acc_rows: list[tuple[Any, ...]] = []
    account_ids: list[str] = []
    account_app: dict[str, int] = {}
    account_uname: dict[str, str] = {}
    for i in range(n_acc):
        uid = f"ACC-{i + 1:06d}"
        uname = f"sim_user_{i + 1:06d}"
        app_t = rng.choice(APP_TYPES)
        account_ids.append(uid)
        account_app[uid] = app_t
        account_uname[uid] = uname
        reg_dt = _to_dt(
            rand_date_uniform() - timedelta(days=rng.randint(0, 365)), rng.randint(0, 23), 0
        )
        bind_m = mobiles[i % n_mob] if i % 4 != 0 else None
        acc_rows.append(
            (
                f"ACCR-{i + 1:06d}",
                app_t,
                APP_NAMES[app_t],
                f"sim-{app_t}.example.test",
                uid,
                uname,
                f"PUID-{i + 1:06d}",
                bind_m,
                f"{uname}@example.test" if i % 3 == 0 else None,
                f"模拟昵称{i + 1:05d}",
                person_name[cert_numbers[i % n_person]] if i % 2 == 0 else None,
                reg_dt,
                rng.choices(ACCOUNT_CATEGORIES, weights=[0.40, 0.22, 0.14, 0.12, 0.12], k=1)[0],
                1 if i % 20 == 0 else 0,
                rng.randint(0, 1200),
                rng.randint(0, 5000),
                rng.randint(5, 600),
                rng.choices(ACCOUNT_STATUSES, weights=[0.74, 0.12, 0.06, 0.08], k=1)[0],
                bind_m,
                rng.choice(DATA_SOURCES),
                f"RES-ACC-{i % 20:02d}",
                f"ORIG-ACC-{i + 1:07d}",
                _to_dt(rand_date_uniform(), 12, 0),
            )
        )
    ds.add_table(
        "entity_account",
        [
            "id",
            "app_type",
            "app_name",
            "domain",
            "userid",
            "username",
            "private_userid",
            "bind_mobile",
            "bind_email",
            "nickname",
            "realname",
            "registration_time",
            "account_category",
            "foreign_flag",
            "following_count",
            "followers_count",
            "friend_count",
            "account_status",
            "internet_mobile",
            "data_source_code",
            "resource_id",
            "original_data_id",
            "data_time",
        ],
        acc_rows,
    )

    n_grp = cfg["entity_group"]
    grp_rows: list[tuple[Any, ...]] = []
    group_ids: list[str] = []
    group_app: dict[str, int] = {}
    for i in range(n_grp):
        gid = f"GRP-{i + 1:05d}"
        app_t = rng.choice([1001, 1002, 1003])
        group_ids.append(gid)
        group_app[gid] = app_t
        grp_rows.append(
            (
                f"GRPR-{i + 1:05d}",
                app_t,
                APP_NAMES[app_t],
                gid,
                f"PGRP-{i + 1:05d}",
                f"模拟群组{i + 1:05d}",
                f"全虚构社交群组记录（编号{i + 1:05d}）",
                rng.choice(GROUP_TYPES),
                rng.choice(["民间自建", "商业运营", "隐蔽联络", "同城社区"]),
                rng.randint(8, 500),
                _to_dt(rand_date_uniform(), 10, 0),
            )
        )
    ds.add_table(
        "entity_group",
        [
            "id",
            "app_type",
            "app_name",
            "group_id",
            "private_group_id",
            "group_name",
            "group_desc",
            "group_type",
            "group_classif_type",
            "member_count",
            "create_time",
        ],
        grp_rows,
    )

    # ------------------------------------------------------------
    # 7. entity_item (6,000)
    # ------------------------------------------------------------
    n_item = cfg["entity_item"]
    item_rows: list[tuple[Any, ...]] = []
    item_numbers: list[str] = []
    item_meta: dict[str, tuple[str, str]] = {}
    for i in range(n_item):
        inum = f"ITM-{i + 1:06d}"
        itype = rng.choice(ITEM_TYPES)
        iname = f"{rng.choice(ITEM_NAMES_BY_TYPE[itype])}_{i % 100:02d}"
        item_numbers.append(inum)
        item_meta[inum] = (iname, itype)
        item_rows.append(
            (
                f"ITMR-{i + 1:06d}",
                inum,
                iname,
                itype,
                rng.choice(DATA_SOURCES),
                f"RES-ITM-{i % 10:02d}",
                f"ORIG-ITM-{i + 1:06d}",
                _to_dt(rand_date_uniform(), 16, 0),
            )
        )
    ds.add_table(
        "entity_item",
        [
            "id",
            "item_number",
            "item_name",
            "item_type",
            "data_source_code",
            "resource_id",
            "original_data_id",
            "data_time",
        ],
        item_rows,
    )

    # ------------------------------------------------------------
    # 8. entity_case (10,000) & entity_theft_case (3,500)
    # ------------------------------------------------------------
    n_case = cfg["entity_case"]
    n_theft = cfg["entity_theft_case"]
    case_rows: list[tuple[Any, ...]] = []
    theft_rows: list[tuple[Any, ...]] = []
    case_numbers: list[str] = []
    case_info: dict[str, tuple[date, bool, str, str]] = {}  # case_time, is_solved, city, cat

    # First n_theft indices are theft cases (deterministic clean subset)
    for i in range(n_case):
        is_theft = i < n_theft
        # Guarantee boundary dates on first two and last two records
        if i == 0:
            c_time = START_DATE
        elif i == 1:
            c_time = AS_OF_DATE
        elif i == 2:
            c_time = date(2026, 7, 15)  # anomaly month anchor
        elif i == 3:
            c_time = date(2026, 10, 12)  # anomaly month anchor
        else:
            c_time = rand_date()

        is_anomaly = (c_time.year, c_time.month) in ANOMALY_MONTHS
        if is_anomaly and rng.random() < 0.62:
            city = rng.choice(sorted(ANOMALY_CITIES))
        else:
            city = _pick_city(rng)
        dist = _pick_district(rng, city)

        if is_theft:
            ctype = "刑事案件" if rng.random() < 0.78 else "行政案件"
            ccat = rng.choices(
                CASE_CATEGORIES_THEFT, weights=[0.22, 0.16, 0.28, 0.18, 0.08, 0.08], k=1
            )[0]
            ccls = "侵财类"
            bdomain = "刑侦侵财"
            means = rng.choice(CASE_MEANS_THEFT)
            est_loss = round(rng.uniform(400, 68000), 2)
        else:
            ctype = "刑事案件" if rng.random() < 0.68 else "行政案件"
            ccat = rng.choices(
                CASE_CATEGORIES_NON_THEFT, weights=[0.42, 0.20, 0.14, 0.12, 0.12], k=1
            )[0]
            ccls = rng.choice(CASE_CLASSIFIES)
            bdomain = "网安侦查" if ccat != "寻衅滋事" else "治安防控"
            means = rng.choice(CASE_MEANS_OTHER)
            est_loss = round(rng.uniform(0, 180000), 2)

        # Solve probability varies realistically by city, category, and filing age
        days_since_file = (AS_OF_DATE - c_time).days
        base_p = 0.64 if is_theft else 0.56
        if city in {"深圳市", "广州市"}:
            base_p += 0.05
        if is_anomaly:
            base_p -= 0.09  # surge months temporarily depress clearance rate
        if days_since_file < 14:
            base_p *= 0.35
        elif days_since_file < 45:
            base_p *= 0.72
        if i == 0:
            is_solved = True
        elif i == 1:
            is_solved = False  # recent boundary unsolved
        else:
            is_solved = rng.random() < base_p

        # Temporal order: case_start <= case_end <= case_time <= solved_time <= close_time
        start_offset = rng.randint(0, 14)
        case_start_d = _clamp_date(c_time - timedelta(days=start_offset))
        case_end_d = _clamp_date(
            case_start_d + timedelta(days=rng.randint(0, max(0, (c_time - case_start_d).days)))
        )
        case_start_dt = _to_dt(case_start_d, rng.randint(0, 22), rng.randint(0, 59))
        case_end_dt = _to_dt(case_end_d, 23, 30) if i % 11 != 0 else None  # some NULL end times

        if is_solved:
            if i == 0:
                dur = 0  # edge case: same-day solved
            elif i % 29 == 0:
                dur = 0
            elif i % 43 == 0:
                dur = min(days_since_file, rng.randint(150, 320))
            else:
                dur = min(days_since_file, int(rng.expovariate(1 / 32.0)) + 1)
            dur = max(0, dur)
            solved_d = _clamp_date(c_time + timedelta(days=dur))
            close_d = _clamp_date(solved_d + timedelta(days=rng.randint(0, 21)))
            c_status = rng.choices(CASE_STATUSES_SOLVED, weights=[0.50, 0.35, 0.15], k=1)[0]
            s_status = rng.choice(SCOUT_STATUSES_SOLVED)
        else:
            dur = None
            solved_d = None
            close_d = None
            c_status = rng.choices(CASE_STATUSES_UNSOLVED, weights=[0.58, 0.30, 0.12], k=1)[0]
            s_status = rng.choice(SCOUT_STATUSES_UNSOLVED)

        cnum = f"A{c_time.year}{CITY_AREA_CODES[city] // 100:04d}{i + 1:05d}"
        case_numbers.append(cnum)
        case_info[cnum] = (c_time, is_solved, city, ccat)
        source = rng.choices(CASE_SOURCES, weights=[0.30, 0.24, 0.16, 0.12, 0.10, 0.08], k=1)[0]
        major_idx = i % len(OFFICER_NAMES)
        minor_idx = (i + 3) % len(OFFICER_NAMES)

        case_rows.append(
            (
                f"CASE-{i + 1:06d}",
                cnum,
                f"{city[:2]}{dist}{ccat}案({cnum[-5:]})",
                ctype,
                ccat,
                ccls,
                source,
                rng.choice(CASE_SOURCE_SYSTEMS),
                case_start_dt,
                case_end_dt,
                c_time,
                solved_d,
                close_d,
                is_solved,
                is_theft,
                dur,
                f"{city}{dist}虚构街{rng.randint(1, 180)}号",
                f"全虚构{ccat}案件摘要，手段：{means}，来源：{source}。",
                c_status,
                s_status,
                means,
                _to_dt(c_time, rng.randint(8, 20), rng.randint(0, 59)),
                f"POL-{major_idx + 1:03d}",
                OFFICER_NAMES[major_idx],
                f"POL-{minor_idx + 1:03d}",
                OFFICER_NAMES[minor_idx],
                city,
                dist,
                bdomain,
                est_loss,
                bool(is_anomaly and city in ANOMALY_CITIES),
            )
        )

        if is_theft:
            rec_ratio = rng.uniform(0.25, 0.95) if is_solved else rng.uniform(0.0, 0.15)
            theft_rows.append(
                (
                    f"THF-{i + 1:06d}",
                    cnum,
                    ccat,
                    rng.choice(THEFT_LOCATION_TYPES),
                    est_loss,
                    round(est_loss * rec_ratio, 2),
                    bool(i < 400 or (is_anomaly and city in ANOMALY_CITIES)),
                )
            )

    ds.add_table(
        "entity_case",
        [
            "id",
            "case_number",
            "case_name",
            "case_type",
            "case_category",
            "case_classify",
            "case_source",
            "case_source_system",
            "case_start_time",
            "case_end_time",
            "case_time",
            "solved_time",
            "close_time",
            "is_solved",
            "is_theft_case",
            "case_duration_days",
            "case_address",
            "case_summary",
            "case_status",
            "scout_status",
            "case_means",
            "create_time",
            "major_person_id",
            "major_name",
            "minor_person_id",
            "minor_name",
            "belong_city",
            "belong_district",
            "business_domain",
            "estimated_loss_amount",
            "is_anomaly_flag",
        ],
        case_rows,
    )
    ds.add_table(
        "entity_theft_case",
        [
            "id",
            "case_number",
            "theft_subtype",
            "case_location_type",
            "loss_amount",
            "recovered_amount",
            "is_serial_candidate",
        ],
        theft_rows,
    )

    # ------------------------------------------------------------
    # 9. entity_clue (18,000), entity_model_clue (4,500),
    #    entity_intelligence (5,000), entity_task (7,000)
    # ------------------------------------------------------------
    n_clue = cfg["entity_clue"]
    n_mclue = cfg["entity_model_clue"]
    clue_rows: list[tuple[Any, ...]] = []
    mclue_rows: list[tuple[Any, ...]] = []
    clue_ids: list[str] = []
    clue_dates: dict[str, date] = {}
    for i in range(n_clue):
        cid = f"CLU-{i + 1:06d}"
        is_mc = i < n_mclue
        cd = rand_date()
        if i == 0:
            cd = START_DATE
        elif i == 1:
            cd = AS_OF_DATE
        city = _pick_city(rng)
        dist = _pick_district(rng, city)
        vtype = rng.choice(CLUE_VALUE_TYPES)
        if vtype == "手机号":
            cval = mobiles[i % n_mob]
        elif vtype == "网络账号":
            cval = account_ids[i % n_acc]
        elif vtype == "群组号":
            cval = group_ids[i % n_grp]
        else:
            cval = f"SIM-{vtype}-{i + 1:06d}"
        ctype = "建模线索" if is_mc else rng.choice(CLUE_TYPES[:3])
        cstatus = rng.choices(CLUE_STATUSES, weights=[0.12, 0.18, 0.30, 0.16, 0.16, 0.08], k=1)[0]
        clue_ids.append(cid)
        clue_dates[cid] = cd
        clue_rows.append(
            (
                f"CLUR-{i + 1:06d}",
                cid,
                vtype,
                cval,
                cstatus,
                cd,
                city,
                dist,
                rng.choices(CLUE_LEVELS, weights=[0.18, 0.44, 0.38], k=1)[0],
                ctype,
                is_mc,
            )
        )
        if is_mc:
            mclue_rows.append(
                (
                    f"MCLU-{i + 1:06d}",
                    cid,
                    rng.choice(BUSINESS_DOMAINS),
                    "1" if rng.random() < 0.72 else "0",
                    rng.choice(MODEL_NAMES),
                )
            )
    ds.add_table(
        "entity_clue",
        [
            "id",
            "clue_id",
            "clue_value_type",
            "clue_value",
            "clue_status",
            "create_time",
            "belong_city",
            "belong_district",
            "clue_level",
            "clue_type",
            "is_model_clue",
        ],
        clue_rows,
    )
    ds.add_table(
        "entity_model_clue",
        ["id", "clue_id", "business_domain", "feedback_flag", "model_name"],
        mclue_rows,
    )

    n_intel = cfg["entity_intelligence"]
    intel_rows: list[tuple[Any, ...]] = []
    issue_nos: list[str] = []
    intel_dates: dict[str, date] = {}
    for i in range(n_intel):
        d = rand_date()
        ino = f"INT-{d.year}-{i + 1:05d}"
        city = _pick_city(rng)
        dist = _pick_district(rng, city)
        pub = "1" if rng.random() < 0.68 else "0"
        clu = "1" if (pub == "1" and rng.random() < 0.32) else "0"
        apr = "1" if (pub == "1" and rng.random() < 0.45) else "0"
        trf = "1" if rng.random() < 0.36 else "0"
        issue_nos.append(ino)
        intel_dates[ino] = d
        intel_rows.append(
            (
                f"INTR-{i + 1:06d}",
                ino,
                pub,
                clu,
                apr,
                trf,
                d,
                city,
                dist,
                rng.choice(BUSINESS_DOMAINS),
                rng.choice(INTEL_TYPES),
            )
        )
    ds.add_table(
        "entity_intelligence",
        [
            "id",
            "issue_no",
            "published_flag",
            "cluster_initiated_flag",
            "leadership_approve_flag",
            "transfer_case_flag",
            "create_time",
            "belong_city",
            "belong_district",
            "business_domain",
            "intel_type",
        ],
        intel_rows,
    )

    n_task = cfg["entity_task"]
    task_rows: list[tuple[Any, ...]] = []
    task_numbers: list[str] = []
    task_dates: dict[str, date] = {}
    for i in range(n_task):
        d = rand_date()
        tnum = f"TSK-{d.year}-{i + 1:05d}"
        city = _pick_city(rng)
        dist = _pick_district(rng, city)
        overdue = "1" if rng.random() < 0.16 else "0"
        replied = "1" if rng.random() < (0.86 if overdue == "0" else 0.58) else "0"
        filed = "1" if (replied == "1" and rng.random() < 0.28) else "0"
        tstatus = (
            "已超期办结"
            if (overdue == "1" and replied == "1")
            else rng.choices(TASK_STATUSES, weights=[0.08, 0.18, 0.10, 0.48, 0.08, 0.08], k=1)[0]
        )
        turn_d = _clamp_date(d + timedelta(days=rng.randint(0, 5)))
        creator = OFFICER_NAMES[i % len(OFFICER_NAMES)]
        task_numbers.append(tnum)
        task_dates[tnum] = d
        task_rows.append(
            (
                f"TSKR-{i + 1:06d}",
                tnum,
                rng.choice(TASK_TYPES),
                f"{city[:2]}{rng.choice(TASK_TYPES)}任务{i + 1:05d}",
                f"全虚构演练协查任务，归属{city}{dist}。",
                tstatus,
                replied,
                overdue,
                filed,
                d,
                turn_d,
                city,
                dist,
                f"POL-{(i % len(OFFICER_NAMES)) + 1:03d}",
                creator,
                f"POL-{((i + 5) % len(OFFICER_NAMES)) + 1:03d}",
                f"DEPT-{CITY_AREA_CODES[city] // 100}",
            )
        )
    ds.add_table(
        "entity_task",
        [
            "id",
            "task_number",
            "task_type",
            "task_title",
            "task_detail",
            "task_status",
            "reply_flag",
            "overdue_flag",
            "case_filed_flag",
            "create_time",
            "turn_time",
            "belong_city",
            "belong_district",
            "create_user_id",
            "create_user_name",
            "handler_user_id",
            "handler_dept_id",
        ],
        task_rows,
    )

    # ------------------------------------------------------------
    # 10. entity_case_item (7,000) & entity_material (7,000)
    # ------------------------------------------------------------
    ci_rows: list[tuple[Any, ...]] = []
    for i in range(cfg["entity_case_item"]):
        cnum = case_numbers[i] if i < n_case else rng.choice(case_numbers)
        inum = item_numbers[i % n_item]
        iname, itype = item_meta[inum]
        ci_rows.append(
            (
                f"CITM-{i + 1:06d}",
                cnum,
                inum,
                iname,
                itype,
                rng.choice(["作案工具", "涉案财物", "电子证物"]),
                rng.choice(DATA_SOURCES),
                f"RES-CITM-{i % 10:02d}",
                f"ORIG-CITM-{i + 1:06d}",
                _to_dt(case_info[cnum][0], 14, 0),
            )
        )
    ds.add_table(
        "entity_case_item",
        [
            "id",
            "case_number",
            "item_number",
            "item_name",
            "item_type",
            "item_role",
            "data_source_code",
            "resource_id",
            "original_data_id",
            "data_time",
        ],
        ci_rows,
    )

    mat_rows: list[tuple[Any, ...]] = []
    for i in range(cfg["entity_material"]):
        # ~95% linked to a case, ~5% NULL case_number edge case
        mat_cnum: str | None
        if i % 20 == 0:
            mat_cnum = None
            city = _pick_city(rng)
            md = rand_date()
        else:
            mat_cnum = case_numbers[i % n_case]
            city = case_info[mat_cnum][2]
            md = _clamp_date(case_info[mat_cnum][0] + timedelta(days=rng.randint(0, 15)))
        dist = _pick_district(rng, city)
        mat_rows.append(
            (
                f"MAT-{i + 1:06d}",
                mat_cnum,
                city,
                dist,
                rng.choice(BUSINESS_DOMAINS),
                "1" if rng.random() < 0.78 else "0",
                rng.randint(1, 18),
                md,
            )
        )
    ds.add_table(
        "entity_material",
        [
            "id",
            "case_number",
            "belong_city",
            "belong_district",
            "business_domain",
            "complete_flag",
            "upload_material_count",
            "create_time",
        ],
        mat_rows,
    )

    # ------------------------------------------------------------
    # 11. 11 Core Relations (exact sum = 100,000) + rel_contact_multi (3,000)
    # ------------------------------------------------------------
    # 11.1 rel_clue_case (18,000) — includes intentional duplicate clue-case pairs
    #      AND ~20% orphan clues with NO case link for realistic 线索关联率 / 去重破案率
    n_rcc = cfg["rel_clue_case"]
    rcc_rows: list[tuple[Any, ...]] = []
    linkable_clues = clue_ids[: int(n_clue * 0.80)]  # leave 20% orphan clues
    for i in range(n_rcc):
        if i < len(linkable_clues) * 0.72:
            cid = linkable_clues[i % len(linkable_clues)]
            cnum = case_numbers[i % n_case]
        elif i < n_rcc - min(1800, n_rcc // 8):
            cid = rng.choice(linkable_clues)
            cnum = rng.choice(case_numbers)
        else:
            # Intentional repeat/multi-clue link to make DISTINCT vs COUNT(*) diverge clearly
            prev = rcc_rows[i % max(1, len(rcc_rows) // 2)]
            cid = prev[1]
            cnum = prev[2]
        ld = _clamp_date(max(clue_dates[cid], case_info[cnum][0]))
        rcc_rows.append(
            (
                f"RCC-{i + 1:06d}",
                cid,
                cnum,
                rng.choice(["研判关联", "建模推送", "民警手工串并", "系统自动匹配"]),
                ld,
            )
        )
    ds.add_table(
        "rel_clue_case",
        ["id", "clue_id", "case_number", "link_source", "create_time"],
        rcc_rows,
    )

    # 11.2 rel_clue_intelligence (6,000)
    rci_rows: list[tuple[Any, ...]] = []
    for i in range(cfg["rel_clue_intelligence"]):
        cid = rng.choice(clue_ids)
        ino = issue_nos[i % n_intel]
        ld = _clamp_date(max(clue_dates[cid], intel_dates[ino]))
        rci_rows.append((f"RCI-{i + 1:06d}", cid, ino, ld))
    ds.add_table(
        "rel_clue_intelligence",
        ["id", "clue_id", "issue_no", "create_time"],
        rci_rows,
    )

    # 11.3 rel_clue_task (10,000)
    rct_rows: list[tuple[Any, ...]] = []
    for i in range(cfg["rel_clue_task"]):
        cid = rng.choice(clue_ids)
        tnum = task_numbers[i % n_task]
        ld = _clamp_date(max(clue_dates[cid], task_dates[tnum]))
        rct_rows.append((f"RCT-{i + 1:06d}", cid, tnum, ld))
    ds.add_table(
        "rel_clue_task",
        ["id", "clue_id", "task_number", "create_time"],
        rct_rows,
    )

    # 11.4 rel_gang_person (5,000) — seed major serial gangs first
    rgp_rows: list[tuple[Any, ...]] = []
    gang_members: dict[str, list[str]] = {g: [] for g in gang_ids}
    n_rgp = cfg["rel_gang_person"]
    for i in range(n_rgp):
        if i < min(200, n_rgp):
            gid = gang_ids[i % min(10, n_org)]
            cert = suspect_certs[i % len(suspect_certs)]
        else:
            gid = rng.choice(gang_ids)
            cert = rng.choice(suspect_certs)
        role = (
            "骨干头目"
            if len(gang_members[gid]) == 0
            else rng.choices(["核心成员", "一般成员", "外围协助"], weights=[0.20, 0.55, 0.25], k=1)[
                0
            ]
        )
        gang_members[gid].append(cert)
        jdate = _clamp_date(gang_active_from[gid] + timedelta(days=rng.randint(0, 90)))
        rgp_rows.append((f"RGP-{i + 1:06d}", gid, "111", cert, role, jdate))
    ds.add_table(
        "rel_gang_person",
        ["id", "gang_id", "cert_type", "cert_number", "member_role", "join_date"],
        rgp_rows,
    )

    # 11.5 rel_suspectperson_case (15,000) — serial gangs + multi-suspect cases
    rsc_rows: list[tuple[Any, ...]] = []
    n_rsc = cfg["rel_suspectperson_case"]
    for i in range(n_rsc):
        if i < min(300, n_rsc):
            # Serial cluster: first 10 gangs dominate first 300 cases
            gid = gang_ids[i % min(10, n_org)]
            members = gang_members[gid] or suspect_certs[:10]
            cert = rng.choice(members)
            cnum = case_numbers[i % min(300, n_case)]
        elif i < n_rsc - min(800, n_rsc // 10):
            cert = rng.choice(suspect_certs)
            cnum = case_numbers[i % n_case]
        else:
            # Intentional multi-suspect & repeat link rows
            prev = rsc_rows[i % max(1, len(rsc_rows) // 3)]
            cert = rng.choice(suspect_certs[: min(500, len(suspect_certs))])
            cnum = prev[3]
        ct = case_info[cnum][0]
        is_sol = case_info[cnum][1]
        disp = (
            rng.choices(DISPOSAL_MEASURES[:5], weights=[0.36, 0.28, 0.16, 0.12, 0.08], k=1)[0]
            if is_sol
            else rng.choice(["待处置", "上网追逃", "教育训诫"])
        )
        rsc_rows.append(
            (
                f"RSC-{i + 1:06d}",
                "111",
                cert,
                cnum,
                disp,
                rng.choice(SUSPECT_SOURCES),
                _clamp_date(ct + timedelta(days=rng.randint(0, 10))),
            )
        )
    ds.add_table(
        "rel_suspectperson_case",
        [
            "id",
            "cert_type",
            "cert_number",
            "case_number",
            "disposal_measure",
            "suspect_source",
            "create_time",
        ],
        rsc_rows,
    )

    # 11.6 rel_person_mobile (12,000)
    rpm_rows: list[tuple[Any, ...]] = []
    for i in range(cfg["rel_person_mobile"]):
        cert = cert_numbers[i % n_person]
        mob = mobiles[i % n_mob] if i < n_mob else rng.choice(mobiles)
        fd = rand_date_uniform()
        ld = _clamp_date(fd + timedelta(days=rng.randint(1, 200)))
        rpm_rows.append(
            (
                f"RPM-{i + 1:06d}",
                "111",
                cert,
                mob,
                rng.choices(["实名办理", "长期使用", "疑似借用"], weights=[0.68, 0.24, 0.08], k=1)[
                    0
                ],
                fd,
                ld,
                rng.randint(1, 180),
                max(1, (ld - fd).days),
                rng.choice(DATA_SOURCES),
                rng.choices(["高", "中", "低"], weights=[0.65, 0.25, 0.10], k=1)[0],
                rng.choice(["运营商实名", "多源交叉验证", "轨迹伴随推断"]),
            )
        )
    ds.add_table(
        "rel_person_mobile",
        [
            "id",
            "cert_type",
            "cert_number",
            "mobile",
            "relationship_type",
            "first_data_time",
            "last_data_time",
            "cumulative_count",
            "cumulative_days",
            "source_info",
            "confidence",
            "inferred_reason",
        ],
        rpm_rows,
    )

    # 11.7 rel_person_account (10,000)
    rpa_rows: list[tuple[Any, ...]] = []
    for i in range(cfg["rel_person_account"]):
        cert = cert_numbers[i % n_person]
        uid = account_ids[i % n_acc]
        fd = rand_date_uniform()
        ld = _clamp_date(fd + timedelta(days=rng.randint(1, 220)))
        rpa_rows.append(
            (
                f"RPA-{i + 1:06d}",
                "111",
                cert,
                account_app[uid],
                uid,
                account_uname[uid],
                rng.choices(["实名注册", "常用登录", "疑似代管"], weights=[0.62, 0.28, 0.10], k=1)[
                    0
                ],
                fd,
                ld,
                rng.randint(2, 240),
                max(1, (ld - fd).days),
                rng.choice(DATA_SOURCES),
                rng.choices(["高", "中", "低"], weights=[0.60, 0.30, 0.10], k=1)[0],
                rng.choice(["手机号一致", "设备同源", "实名接口核验"]),
            )
        )
    ds.add_table(
        "rel_person_account",
        [
            "id",
            "cert_type",
            "cert_number",
            "app_type",
            "userid",
            "username",
            "relationship_type",
            "first_data_time",
            "last_data_time",
            "cumulative_count",
            "cumulative_days",
            "source_info",
            "confidence",
            "inferred_reason",
        ],
        rpa_rows,
    )

    # 11.8 rel_mobile_account (8,000)
    rma_rows: list[tuple[Any, ...]] = []
    for i in range(cfg["rel_mobile_account"]):
        mob = mobiles[i % n_mob]
        uid = account_ids[(i * 3) % n_acc]
        fd = rand_date_uniform()
        ld = _clamp_date(fd + timedelta(days=rng.randint(1, 180)))
        rma_rows.append(
            (
                f"RMA-{i + 1:06d}",
                mob,
                account_app[uid],
                uid,
                account_uname[uid],
                rng.choice(["注册绑定", "登录验证", "换绑历史"]),
                fd,
                ld,
                rng.randint(1, 120),
                max(1, (ld - fd).days),
                rng.choices(["高", "中", "低"], weights=[0.70, 0.22, 0.08], k=1)[0],
                rng.choice(["短信验证绑定", "认证流量关联"]),
                rng.choice(DATA_SOURCES),
            )
        )
    ds.add_table(
        "rel_mobile_account",
        [
            "id",
            "mobile",
            "app_type",
            "userid",
            "username",
            "relationship_type",
            "first_data_time",
            "last_data_time",
            "cumulative_count",
            "cumulative_days",
            "confidence",
            "inferred_reason",
            "source_info",
        ],
        rma_rows,
    )

    # 11.9 rel_group_account (8,000)
    rga_rows: list[tuple[Any, ...]] = []
    for i in range(cfg["rel_group_account"]):
        gid = group_ids[i % n_grp]
        uid = account_ids[(i * 2) % n_acc]
        jt = _to_dt(rand_date_uniform(), rng.randint(0, 22), 0)
        mstatus = rng.choices(GROUP_MEMBER_STATUSES, weights=[0.78, 0.16, 0.06], k=1)[0]
        lt = (
            _to_dt(_clamp_date(jt.date() + timedelta(days=rng.randint(1, 180))), 20, 0)
            if mstatus != "在群"
            else None
        )
        last_dt = lt or _to_dt(_clamp_date(jt.date() + timedelta(days=rng.randint(0, 120))), 22, 0)
        rga_rows.append(
            (
                f"RGA-{i + 1:06d}",
                group_app[gid],
                gid,
                uid,
                account_uname[uid],
                (
                    "群主"
                    if i < n_grp and i % 10 == 0
                    else rng.choices(GROUP_ROLES[1:], weights=[0.18, 0.82], k=1)[0]
                ),
                f"群昵称{i % 999:03d}",
                jt,
                lt,
                mstatus,
                "群成员接口(模拟)",
                rng.choice(DATA_SOURCES),
                f"RES-RGA-{i % 10:02d}",
                f"ORIG-RGA-{i + 1:06d}",
                last_dt,
            )
        )
    ds.add_table(
        "rel_group_account",
        [
            "id",
            "app_type",
            "group_id",
            "userid",
            "username",
            "group_member_role",
            "group_member_nickname",
            "join_time",
            "leave_time",
            "group_member_status",
            "source_info",
            "data_source_code",
            "resource_id",
            "original_data_id",
            "last_data_time",
        ],
        rga_rows,
    )

    # 11.10 rel_mobile_companion (4,000)
    rmc_rows: list[tuple[Any, ...]] = []
    for i in range(cfg["rel_mobile_companion"]):
        m1 = sus_mobs[i % len(sus_mobs)] if i < len(sus_mobs) else mobiles[i % n_mob]
        m2 = acc_mobs[i % len(acc_mobs)] if i < len(acc_mobs) else mobiles[(i + 13) % n_mob]
        if m1 == m2:
            m2 = mobiles[(i + 17) % n_mob]
        fd = rand_date_uniform()
        ld = _clamp_date(fd + timedelta(days=rng.randint(1, 90)))
        rmc_rows.append(
            (
                f"RMC-{i + 1:06d}",
                m1,
                m2,
                fd,
                ld,
                rng.randint(3, 150),
                max(1, (ld - fd).days),
                rng.choices(["高", "中", "低"], weights=[0.40, 0.42, 0.18], k=1)[0],
            )
        )
    ds.add_table(
        "rel_mobile_companion",
        [
            "id",
            "mobile",
            "companion_mobile",
            "first_data_time",
            "last_data_time",
            "cumulative_count",
            "cumulative_days",
            "confidence",
        ],
        rmc_rows,
    )

    # 11.11 rel_mobile_active_location (4,000)
    rmal_rows: list[tuple[Any, ...]] = []
    for i in range(cfg["rel_mobile_active_location"]):
        mob = mobiles[i % n_mob]
        city = mob_city[mob]
        cidx = CITIES.index(city)
        lon, lat = CITY_DISTRICTS[city][2]
        fd = rand_date_uniform()
        ld = _clamp_date(fd + timedelta(days=rng.randint(7, 240)))
        rmal_rows.append(
            (
                f"RMAL-{i + 1:06d}",
                mob,
                _synthetic_geohash(rng, cidx, i),
                city,
                round(lat + rng.uniform(-0.15, 0.15), 6),
                round(lon + rng.uniform(-0.15, 0.15), 6),
                2,
                fd,
                ld,
                rng.randint(10, 800),
                max(1, (ld - fd).days),
                rng.randint(120, 20000),
            )
        )
    ds.add_table(
        "rel_mobile_active_location",
        [
            "id",
            "mobile",
            "geo_hash",
            "belong_city",
            "center_latitude",
            "center_longitude",
            "coordinate_type",
            "first_data_time",
            "last_data_time",
            "cumulative_count",
            "cumulative_days",
            "cumulative_minutes",
        ],
        rmal_rows,
    )

    # Supplementary: rel_contact_multi (3,000)
    rcm_rows: list[tuple[Any, ...]] = []
    for i in range(cfg["rel_contact_multi"]):
        cert = cert_numbers[i % n_person]
        mob = mobiles[i % n_mob]
        uid = account_ids[i % n_acc]
        city = person_city[cert]
        rcm_rows.append(
            (
                f"RCM-{i + 1:06d}",
                person_name[cert],
                "111",
                cert,
                mob,
                city,
                f"{city}{_pick_district(rng, city)}虚构联络地址{i % 120 + 1}号",
                rng.choice(["常住地", "工作地", "临时住宿"]),
                account_app[uid],
                uid,
                account_uname[uid],
                f"SIM_WIFI_{i % 50:02d}",
                f"02:00:00:{(i >> 8) & 255:02x}:{i & 255:02x}:01",
                _to_dt(rand_date_uniform(), 13, 0),
                rng.choice(DATA_SOURCES),
                f"RES-RCM-{i % 10:02d}",
                f"ORIG-RCM-{i + 1:06d}",
            )
        )
    ds.add_table(
        "rel_contact_multi",
        [
            "id",
            "realname",
            "cert_type",
            "cert_number",
            "mobile",
            "belong_city",
            "address",
            "address_type",
            "app_type",
            "userid",
            "username",
            "ssid",
            "terminal_mac",
            "data_time",
            "data_source_code",
            "resource_id",
            "original_data_id",
        ],
        rcm_rows,
    )

    # ------------------------------------------------------------
    # 12. Behavior orders (travel 35k + hotel 30k + shopping 35k = 100k exact)
    # ------------------------------------------------------------
    travel_rows: list[tuple[Any, ...]] = []
    for i in range(cfg["beh_travel_order"]):
        od = rand_date()
        cert = suspect_certs[i % len(suspect_certs)] if i % 2 == 0 else rng.choice(cert_numbers)
        c1 = person_city[cert]
        c2 = rng.choice([c for c in CITIES if c != c1])
        tt = rng.choices(TRAVEL_TYPES, weights=[0.62, 0.24, 0.14], k=1)[0]
        dep_d = _clamp_date(od + timedelta(days=rng.randint(0, 10)))
        dep_dt = _to_dt(dep_d, rng.randint(6, 20), rng.choice([0, 15, 30, 45]))
        arr_dt = dep_dt + timedelta(hours=rng.randint(1, 6), minutes=rng.randint(0, 50))
        amt = round(rng.uniform(45, 1680) if tt != 2 else rng.uniform(320, 2800), 2)
        travel_rows.append(
            (
                f"TRV-{i + 1:06d}",
                f"ORD-TRV-{i + 1:07d}",
                od,
                rng.choices(ORDER_STATUSES, weights=[0.78, 0.10, 0.06, 0.06], k=1)[0],
                c1,
                c2,
                f"{c1[:2]}模拟站",
                f"{c2[:2]}模拟站",
                dep_dt,
                arr_dt,
                tt,
                TRAVEL_TYPE_NAMES[tt],
                f"{'G' if tt == 1 else 'CA' if tt == 2 else 'BUS'}{rng.randint(100, 9899)}",
                "111",
                cert,
                mobiles[i % n_mob],
                1005,
                account_ids[i % n_acc] if i % 3 != 0 else None,
                amt,
                "SRC_CX_SIM",
                f"RES-TRV-{i % 10:02d}",
                f"ORIG-TRV-{i + 1:07d}",
            )
        )
    ds.add_table(
        "beh_travel_order",
        [
            "id",
            "order_id",
            "order_time",
            "order_status",
            "departure_city_name",
            "arrival_city_name",
            "departure_station_name",
            "arrival_station_name",
            "departure_time",
            "arrival_time",
            "travel_type",
            "travel_type_name",
            "shift_number",
            "passenger_cert_type",
            "passenger_cert_number",
            "passenger_mobile",
            "app_type",
            "buyer_userid",
            "payment_amount",
            "data_source_code",
            "resource_id",
            "original_data_id",
        ],
        travel_rows,
    )

    hotel_rows: list[tuple[Any, ...]] = []
    hotel_prefixes = ["演练商务", "模拟优选", "虚构驿站", "示范精品", "快捷宾馆"]
    for i in range(cfg["beh_hotel_order"]):
        od = rand_date()
        cert = suspect_certs[i % len(suspect_certs)] if i % 2 == 0 else rng.choice(cert_numbers)
        hcity = _pick_city(rng) if i % 3 == 0 else person_city[cert]
        ci_d = _clamp_date(od + timedelta(days=rng.randint(0, 7)))
        ci_dt = _to_dt(ci_d, rng.randint(14, 22), 0)
        nights = rng.randint(1, 5)
        co_dt = ci_dt + timedelta(days=nights) - timedelta(hours=2)
        amt = round(nights * rng.uniform(120, 680), 2)
        hotel_rows.append(
            (
                f"HTL-{i + 1:06d}",
                f"ORD-HTL-{i + 1:07d}",
                od,
                rng.choices(ORDER_STATUSES[:3], weights=[0.82, 0.11, 0.07], k=1)[0],
                ci_dt,
                co_dt,
                "111",
                cert,
                person_name[cert],
                mobiles[i % n_mob],
                hcity,
                f"{rng.choice(hotel_prefixes)}酒店({hcity[:2]}{i % 20 + 1}店)",
                f"{hcity}{_pick_district(rng, hcity)}虚构大道{rng.randint(1, 99)}号",
                f"{rng.randint(2, 18)}{rng.randint(1, 22):02d}",
                account_ids[i % n_acc] if i % 4 != 0 else None,
                amt,
                "SRC_ZS_SIM",
                f"RES-HTL-{i % 10:02d}",
                f"ORIG-HTL-{i + 1:07d}",
            )
        )
    ds.add_table(
        "beh_hotel_order",
        [
            "id",
            "order_id",
            "order_time",
            "order_status",
            "check_in_time",
            "check_out_time",
            "guest_cert_type",
            "guest_cert_number",
            "guest_realname",
            "guest_mobile",
            "hotel_city",
            "hotel_name",
            "hotel_address",
            "room_id",
            "booker_userid",
            "payment_amount",
            "data_source_code",
            "resource_id",
            "original_data_id",
        ],
        hotel_rows,
    )

    shop_rows: list[tuple[Any, ...]] = []
    for i in range(cfg["beh_shopping_order"]):
        od = rand_date()
        if i < len(kb_certs):
            cert = kb_certs[i]
            pname, pprice = "户外折叠刀具", 168.0
            qty = rng.randint(1, 3)
            is_knife = True
        else:
            cert = rng.choice(cert_numbers)
            pname, pprice = rng.choice(SHOPPING_PRODUCTS)
            qty = rng.randint(1, 4)
            is_knife = ("刀" in pname) or (cert in knife_buyer_set and rng.random() < 0.05)

        ostatus = rng.choices(
            ["已完成", "已取消", "已退款", "配送中"], weights=[0.79, 0.08, 0.07, 0.06], k=1
        )[0]
        if i % 3500 == 0 and ostatus == "已退款":
            amt = 0.0  # boundary zero-amount edge case
        elif i % 1400 == 0:
            amt = round(pprice * qty * 8.5, 2)  # high-value outlier
        else:
            amt = round(pprice * qty, 2)
        del_dt = (
            _to_dt(_clamp_date(od + timedelta(days=rng.randint(1, 7))), 16, 0)
            if ostatus == "已完成"
            else None
        )
        dcity = person_city[cert]
        shop_rows.append(
            (
                f"SHP-{i + 1:06d}",
                f"ORD-SHP-{i + 1:07d}",
                od,
                ostatus,
                pname,
                qty,
                pprice,
                amt,
                1004,
                cert,
                account_ids[i % n_acc] if i % 2 == 0 else None,
                person_name[cert],
                mobiles[i % n_mob],
                dcity,
                f"{dcity}{_pick_district(rng, dcity)}虚构收货点{rng.randint(1, 180)}号",
                f"SF{i + 1:010d}" if del_dt else None,
                del_dt,
                is_knife,
                "SRC_DS_SIM",
                f"RES-SHP-{i % 10:02d}",
                f"ORIG-SHP-{i + 1:07d}",
            )
        )
    ds.add_table(
        "beh_shopping_order",
        [
            "id",
            "order_id",
            "order_time",
            "order_status",
            "product_name",
            "product_quantity",
            "product_price",
            "payment_amount",
            "app_type",
            "buyer_cert_number",
            "buyer_userid",
            "consignee_name",
            "consignee_mobile",
            "delivery_city",
            "delivery_address",
            "tracking_number",
            "delivery_time",
            "is_knife_related",
            "data_source_code",
            "resource_id",
            "original_data_id",
        ],
        shop_rows,
    )

    # ------------------------------------------------------------
    # 13. Supporting logs: account activity, mobile location, input method
    # ------------------------------------------------------------
    act_rows: list[tuple[Any, ...]] = []
    for i in range(cfg["beh_account_activity"]):
        uid = account_ids[i % n_acc]
        city = _pick_city(rng)
        lon, lat = CITY_DISTRICTS[city][2]
        isp = rng.choice(ISP_TYPES)
        act_rows.append(
            (
                f"ACT-{i + 1:06d}",
                account_app[uid],
                uid,
                account_uname[uid],
                _to_dt(rand_date(), rng.randint(0, 23), rng.randint(0, 59)),
                rng.choice([1, 2, 3, 4]),
                rng.choice([1, 2, 3]),
                str(CITY_AREA_CODES[city]),
                city,
                round(lat + rng.uniform(-0.15, 0.15), 6),
                round(lon + rng.uniform(-0.15, 0.15), 6),
                f"198.51.100.{(i % 250) + 1}",  # TEST-NET-2 RFC 5737 safe IP
                isp,
                rng.choice(["安卓终端", "iOS终端", "PC桌面"]),
                rng.choice([1, 2, 3]),
                rng.choice(DATA_SOURCES),
                f"RES-ACT-{i % 10:02d}",
                f"ORIG-ACT-{i + 1:06d}",
            )
        )
    ds.add_table(
        "beh_account_activity",
        [
            "id",
            "app_type",
            "userid",
            "username",
            "capture_time",
            "action_type",
            "entity_type",
            "area_code",
            "belong_city",
            "latitude",
            "longitude",
            "ip_address",
            "isp_type",
            "terminal_type",
            "os_type",
            "data_source_code",
            "resource_id",
            "original_data_id",
        ],
        act_rows,
    )

    mloc_rows: list[tuple[Any, ...]] = []
    for i in range(cfg["beh_mobile_location"]):
        mob = mobiles[i % n_mob]
        city = mob_city[mob]
        lon, lat = CITY_DISTRICTS[city][2]
        mloc_rows.append(
            (
                f"MLOC-{i + 1:06d}",
                mob,
                city,
                f"{city}{_pick_district(rng, city)}虚构基站覆盖区{i % 40 + 1}",
                round(lon + rng.uniform(-0.15, 0.15), 6),
                round(lat + rng.uniform(-0.15, 0.15), 6),
                2,
                rng.choice(["基站定位", "WIFI指纹", "GPS上报"]),
                _to_dt(rand_date(), rng.randint(0, 23), rng.randint(0, 59)),
                "SRC_TX_SIM",
                f"RES-MLOC-{i % 10:02d}",
                f"ORIG-MLOC-{i + 1:06d}",
            )
        )
    ds.add_table(
        "beh_mobile_location",
        [
            "id",
            "mobile",
            "belong_city",
            "address",
            "longitude",
            "latitude",
            "coordinate_type",
            "location_source_type",
            "location_time",
            "data_source_code",
            "resource_id",
            "original_data_id",
        ],
        mloc_rows,
    )

    ime_contents = [
        "模拟检索词_开锁工具",
        "模拟检索词_附近宾馆",
        "模拟检索词_高铁票",
        "模拟检索词_二手手机",
        "模拟检索词_夜间维修",
        "模拟检索词_同城配送",
    ]
    ds.add_table(
        "beh_input_method",
        [
            "id",
            "userid",
            "input_app_type",
            "keyboard_type",
            "app_type",
            "content",
            "capture_time",
            "data_source_code",
            "resource_id",
            "original_data_id",
        ],
        [
            (
                f"IME-{i + 1:06d}",
                account_ids[i % n_acc] if i % 5 != 0 else None,
                1009,
                rng.choice([1, 2, 3]),
                rng.choice(APP_TYPES),
                rng.choice(ime_contents),
                _to_dt(rand_date(), rng.randint(0, 23), rng.randint(0, 59)),
                "SRC_WA_SIM",
                f"RES-IME-{i % 6:02d}",
                f"ORIG-IME-{i + 1:06d}",
            )
            for i in range(cfg["beh_input_method"])
        ],
    )

    ds.add_table(
        "beh_mobile_input_method",
        [
            "id",
            "mobile",
            "input_app_type",
            "keyboard_type",
            "app_type",
            "content",
            "capture_time",
            "data_source_code",
            "resource_id",
            "original_data_id",
        ],
        [
            (
                f"MIME-{i + 1:06d}",
                mobiles[i % n_mob],
                1009,
                rng.choice([1, 2, 3]),
                rng.choice(APP_TYPES),
                rng.choice(ime_contents),
                _to_dt(rand_date(), rng.randint(0, 23), rng.randint(0, 59)),
                "SRC_WA_SIM",
                f"RES-MIME-{i % 6:02d}",
                f"ORIG-MIME-{i + 1:06d}",
            )
            for i in range(cfg["beh_mobile_input_method"])
        ],
    )

    # Sanity flag: ensure no accidental leak of suspect_set unused warnings
    assert len(suspect_set) == cfg["entity_suspect"]
    return ds
