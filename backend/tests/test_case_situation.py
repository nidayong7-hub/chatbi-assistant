"""Focused unit tests for the synthetic police case situation dataset & semantic bundle.

Note: This does NOT dispatch or run the 100-question QA evaluation suite.
"""

from __future__ import annotations

import pathlib
import re

from app.modules.semantic.yaml_io import parse_yaml_bundle
from app.scripts.case_situation.constants import (
    AS_OF_DATE,
    ONTOLOGY_MAPPING_INDEX,
    SEED,
    START_DATE,
    TARGET_COUNTS,
)
from app.scripts.case_situation.generator import generate_all
from app.scripts.case_situation.schema import ANALYTICAL_VIEWS, TABLE_LOAD_ORDER
from app.scripts.case_situation.semantic_yaml import CASE_SITUATION_YAML


def test_ontology_mapping_covers_all_56_sequentially() -> None:
    assert len(ONTOLOGY_MAPPING_INDEX) == 56
    indices = [row[0] for row in ONTOLOGY_MAPPING_INDEX]
    assert indices == list(range(1, 57))
    codes = [row[2] for row in ONTOLOGY_MAPPING_INDEX]
    assert len(set(codes)) == 56
    have_table_count = sum(1 for row in ONTOLOGY_MAPPING_INDEX if row[4])
    assert have_table_count == 16


def test_target_counts_match_scale_requirements() -> None:
    assert TARGET_COUNTS["entity_case"] == 10_000
    assert TARGET_COUNTS["entity_theft_case"] == 3_500
    assert (
        TARGET_COUNTS["entity_clue"]
        + TARGET_COUNTS["entity_intelligence"]
        + TARGET_COUNTS["entity_task"]
        == 30_000
    )
    assert TARGET_COUNTS["entity_person"] + TARGET_COUNTS["entity_organization"] == 20_000
    assert (
        TARGET_COUNTS["entity_mobile"]
        + TARGET_COUNTS["entity_account"]
        + TARGET_COUNTS["entity_group"]
        == 50_000
    )
    assert (
        TARGET_COUNTS["beh_travel_order"]
        + TARGET_COUNTS["beh_hotel_order"]
        + TARGET_COUNTS["beh_shopping_order"]
        == 100_000
    )
    assert (
        TARGET_COUNTS["entity_item"]
        + TARGET_COUNTS["entity_case_item"]
        + TARGET_COUNTS["entity_material"]
        == 20_000
    )
    core_rels = [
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
    ]
    assert sum(TARGET_COUNTS[t] for t in core_rels) == 100_000
    assert set(TABLE_LOAD_ORDER) == set(TARGET_COUNTS.keys())
    assert len(ANALYTICAL_VIEWS) == 6


def test_generator_is_deterministic_and_temporally_consistent() -> None:
    small_counts = {
        "entity_case": 200,
        "entity_theft_case": 70,
        "entity_clue": 300,
        "entity_model_clue": 80,
        "entity_intelligence": 80,
        "entity_task": 120,
        "entity_person": 300,
        "entity_organization": 20,
        "entity_suspect": 120,
        "entity_key_person": 40,
        "entity_criminal_record_person": 60,
        "entity_permanent_resident": 150,
        "entity_mental_disorder_person": 15,
        "entity_knife_buyer": 20,
        "entity_gig_worker": 50,
        "entity_mobile": 300,
        "entity_suspect_mobile": 80,
        "entity_accomplice_mobile": 40,
        "entity_account": 350,
        "entity_group": 60,
        "beh_travel_order": 300,
        "beh_hotel_order": 250,
        "beh_shopping_order": 300,
        "beh_account_activity": 100,
        "beh_mobile_location": 80,
        "beh_input_method": 50,
        "beh_mobile_input_method": 40,
        "entity_key_location": 20,
        "entity_keyword": 20,
        "entity_item": 100,
        "entity_case_item": 120,
        "entity_material": 120,
        "rel_clue_case": 260,
        "rel_clue_intelligence": 80,
        "rel_clue_task": 120,
        "rel_suspectperson_case": 220,
        "rel_gang_person": 90,
        "rel_person_mobile": 180,
        "rel_person_account": 150,
        "rel_mobile_account": 120,
        "rel_group_account": 100,
        "rel_mobile_companion": 60,
        "rel_mobile_active_location": 60,
        "rel_contact_multi": 50,
    }
    ds1 = generate_all(seed=SEED, counts=small_counts)
    ds2 = generate_all(seed=SEED, counts=small_counts)
    assert ds1.rows.keys() == ds2.rows.keys()
    for tbl, expected in small_counts.items():
        assert len(ds1.rows[tbl]) == expected
        assert ds1.rows[tbl] == ds2.rows[tbl]

    # Temporal & PII invariants on cases
    case_cols = ds1.columns["entity_case"]
    idx_time = case_cols.index("case_time")
    idx_solved = case_cols.index("is_solved")
    idx_solved_t = case_cols.index("solved_time")
    idx_dur = case_cols.index("case_duration_days")
    idx_start = case_cols.index("case_start_time")
    idx_end = case_cols.index("case_end_time")
    dates_seen = set()
    for r in ds1.rows["entity_case"]:
        ct = r[idx_time]
        dates_seen.add(ct)
        assert START_DATE <= ct <= AS_OF_DATE
        if r[idx_end] is not None:
            assert r[idx_end] >= r[idx_start]
        if r[idx_solved]:
            assert ct <= r[idx_solved_t] <= AS_OF_DATE
            assert r[idx_dur] == (r[idx_solved_t] - ct).days
        else:
            assert r[idx_solved_t] is None
            assert r[idx_dur] is None
    assert START_DATE in dates_seen
    assert AS_OF_DATE in dates_seen

    # Synthetic PII prefixes only
    cert_idx = ds1.columns["entity_person"].index("cert_number")
    assert all(str(r[cert_idx]).startswith("99") for r in ds1.rows["entity_person"])
    mob_idx = ds1.columns["entity_mobile"].index("mobile")
    assert all(str(r[mob_idx]).startswith("120") for r in ds1.rows["entity_mobile"])


def test_semantic_yaml_parses_cleanly() -> None:
    bundle = parse_yaml_bundle(CASE_SITUATION_YAML)
    assert bundle.domain.code == "case_situation"
    assert len(bundle.datasets) == 6
    assert sum(len(d.metrics) for d in bundle.datasets) >= 20
    assert sum(len(d.golden_sqls) for d in bundle.datasets) >= 20
    assert len(bundle.business_rules) >= 10

    # Ensure theft filter is NEVER applied globally as a default_filter
    for rule in bundle.business_rules:
        assert rule.rule_type != "default_filter", f"Unexpected default_filter: {rule.code}"
        if rule.sql_expr:
            assert "is_theft_case" not in rule.sql_expr, f"Global theft sql_expr in {rule.code}"

    ds_map = {d.code: d for d in bundle.datasets}
    case_metrics = {m.code: m for m in ds_map["vw_case_situation_wide"].metrics}
    for code in (
        "same_day_solved_case_cnt",
        "backlog_over_180d_case_cnt",
        "median_solve_days",
        "anomaly_case_cnt",
    ):
        assert code in case_metrics and case_metrics[code].status == "certified"
    assert "积案数" not in case_metrics["investigating_case_cnt"].synonyms

    clue_metrics = {m.code: m for m in ds_map["vw_case_clue_link_wide"].metrics}
    for code in (
        "orphan_clue_cnt",
        "total_clue_cnt",
        "linked_dedup_case_cnt",
        "linked_solved_case_cnt",
    ):
        assert code in clue_metrics and clue_metrics[code].status == "certified"

    rel_metrics = {m.code: m for m in ds_map["vw_entity_relation_wide"].metrics}
    assert "cumulative_count_sum" in rel_metrics
    assert rel_metrics["cumulative_count_sum"].status == "certified"


def test_no_source_internal_ids_leaked_in_repo_files() -> None:
    repo_root = pathlib.Path(__file__).resolve().parents[2]
    targets = list((repo_root / "backend/app/scripts/case_situation").glob("*.py"))
    targets += list((repo_root / "docs").glob("case-situation-*.md"))
    hex32 = re.compile(r"\b[0-9a-f]{32}\b")
    forbidden_markers = ["fec439c0", "6341dddb", "NL20260422", "ab76f473"]
    for p in targets:
        text = p.read_text(encoding="utf-8")
        assert not hex32.search(text), f"Unexpected 32-char hex ID in {p}"
        for marker in forbidden_markers:
            assert marker not in text, f"Forbidden source ID marker '{marker}' in {p}"
