"""Compute verified statistical baselines from the live read-only `chatbi_case_situation_biz` DB."""

from __future__ import annotations

import asyncio
import json
import os
from typing import Any

import asyncpg

from app.scripts.case_situation.constants import (
    AS_OF_DATE,
    DEFAULT_BIZ_DB,
    DEFAULT_RO_ROLE,
    SEED,
    START_DATE,
)
from app.scripts.case_situation.schema import ANALYTICAL_VIEWS, TABLE_LOAD_ORDER


async def compute_baseline(
    *,
    host: str,
    port: int,
    database: str = DEFAULT_BIZ_DB,
    user: str = DEFAULT_RO_ROLE,
    password: str,
) -> dict[str, Any]:
    """Query all baseline KPIs strictly via the read-only role."""
    conn = await asyncpg.connect(
        host=host,
        port=port,
        database=database,
        user=user,
        password=password,
        server_settings={"default_transaction_read_only": "on"},
    )
    try:
        table_counts = {
            t: int(await conn.fetchval(f'SELECT COUNT(*) FROM public."{t}"'))  # noqa: S608
            for t in TABLE_LOAD_ORDER
        }
        view_counts = {
            v: int(await conn.fetchval(f'SELECT COUNT(*) FROM public."{v}"'))  # noqa: S608
            for v in ANALYTICAL_VIEWS
        }

        async def q_rows(sql: str) -> list[dict[str, Any]]:
            rows = await conn.fetch(sql)
            out: list[dict[str, Any]] = []
            for r in rows:
                item: dict[str, Any] = {}
                for k, v in dict(r).items():
                    if hasattr(v, "isoformat"):
                        item[k] = v.isoformat()
                    elif v is None or isinstance(v, (bool, int, float, str)):
                        item[k] = v
                    else:
                        item[k] = float(v)
                out.append(item)
            return out

        core_rel_tables = [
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

        summary = {
            "seed": SEED,
            "start_date": START_DATE.isoformat(),
            "as_of_date": AS_OF_DATE.isoformat(),
            "database": database,
            "ro_role": user,
            "scale_groups": {
                "cases_incl_theft": table_counts["entity_case"],
                "theft_cases_subset": table_counts["entity_theft_case"],
                "clue_intel_task_total": (
                    table_counts["entity_clue"]
                    + table_counts["entity_intelligence"]
                    + table_counts["entity_task"]
                ),
                "person_and_gang_total": (
                    table_counts["entity_person"] + table_counts["entity_organization"]
                ),
                "mobile_account_group_total": (
                    table_counts["entity_mobile"]
                    + table_counts["entity_account"]
                    + table_counts["entity_group"]
                ),
                "travel_hotel_shopping_total": (
                    table_counts["beh_travel_order"]
                    + table_counts["beh_hotel_order"]
                    + table_counts["beh_shopping_order"]
                ),
                "item_case_item_material_total": (
                    table_counts["entity_item"]
                    + table_counts["entity_case_item"]
                    + table_counts["entity_material"]
                ),
                "core_relations_11_total": sum(table_counts[t] for t in core_rel_tables),
                "supplementary_contact_multi": table_counts["rel_contact_multi"],
            },
            "table_counts": table_counts,
            "view_counts": view_counts,
            "overall_case_kpis": (
                await q_rows(
                    """
                    SELECT
                      MIN(case_time) AS min_case_time,
                      MAX(case_time) AS max_case_time,
                      COUNT(DISTINCT case_number) AS case_cnt,
                      COUNT(DISTINCT CASE WHEN is_solved THEN case_number END) AS solved_case_cnt,
                      COUNT(DISTINCT CASE WHEN NOT is_solved THEN case_number END)
                        AS investigating_case_cnt,
                      COUNT(DISTINCT CASE WHEN is_theft_case THEN case_number END)
                        AS theft_case_cnt,
                      ROUND(
                        COUNT(DISTINCT CASE WHEN is_solved THEN case_number END)::numeric
                        / NULLIF(COUNT(DISTINCT case_number), 0) * 100,
                        2
                      ) AS dedup_clearance_rate_pct,
                      ROUND(
                        AVG(CASE WHEN is_solved THEN case_duration_days END)::numeric,
                        2
                      ) AS avg_solve_days,
                      ROUND(
                        (
                          PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY case_duration_days)
                          FILTER (WHERE is_solved)
                        )::numeric,
                        2
                      ) AS median_solve_days,
                      ROUND(
                        (
                          PERCENTILE_CONT(0.9) WITHIN GROUP (ORDER BY case_duration_days)
                          FILTER (WHERE is_solved)
                        )::numeric,
                        2
                      ) AS p90_solve_days,
                      COUNT(
                        DISTINCT CASE WHEN is_solved AND case_duration_days = 0
                        THEN case_number END
                      ) AS same_day_solved_cnt,
                      COUNT(
                        DISTINCT CASE WHEN NOT is_solved
                        AND ('2026-12-26'::date - case_time) > 180
                        THEN case_number END
                      ) AS backlog_over_180d_cnt,
                      COUNT(DISTINCT CASE WHEN has_linked_clue THEN case_number END)
                        AS clue_linked_case_cnt,
                      COUNT(DISTINCT CASE WHEN is_anomaly_flag THEN case_number END)
                        AS anomaly_case_cnt,
                      ROUND(SUM(theft_loss_amount), 2) AS theft_loss_sum,
                      ROUND(SUM(theft_recovered_amount), 2) AS theft_recovered_sum,
                      ROUND(
                        SUM(theft_recovered_amount) / NULLIF(SUM(theft_loss_amount), 0) * 100,
                        2
                      ) AS theft_recovery_rate_pct
                    FROM public.vw_case_situation_wide
                    """
                )
            )[0],
            "by_year": await q_rows(
                """
                SELECT
                  EXTRACT(YEAR FROM case_time)::int AS case_year,
                  COUNT(DISTINCT case_number) AS case_cnt,
                  COUNT(DISTINCT CASE WHEN is_theft_case THEN case_number END) AS theft_case_cnt,
                  COUNT(DISTINCT CASE WHEN is_solved THEN case_number END) AS solved_case_cnt,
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
                GROUP BY 1 ORDER BY 1
                """
            ),
            "by_city": await q_rows(
                """
                SELECT
                  belong_city,
                  COUNT(DISTINCT case_number) AS case_cnt,
                  COUNT(DISTINCT CASE WHEN is_theft_case THEN case_number END) AS theft_case_cnt,
                  COUNT(DISTINCT CASE WHEN is_solved THEN case_number END) AS solved_case_cnt,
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
                GROUP BY 1 ORDER BY case_cnt DESC
                """
            ),
            "by_source": await q_rows(
                """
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
                GROUP BY 1 ORDER BY case_cnt DESC
                """
            ),
            "clue_dedup_comparison": (
                await q_rows(
                    """
                    SELECT
                      COUNT(*) FILTER (WHERE is_linked_to_case) AS link_rows,
                      COUNT(DISTINCT case_number) FILTER (WHERE is_linked_to_case)
                        AS dedup_linked_cases,
                      COUNT(DISTINCT clue_id) AS total_clues,
                      COUNT(DISTINCT clue_id) FILTER (WHERE is_linked_to_case) AS linked_clues,
                      COUNT(DISTINCT clue_id) FILTER (WHERE NOT is_linked_to_case)
                        AS orphan_clues,
                      ROUND(
                        COUNT(DISTINCT clue_id) FILTER (WHERE is_linked_to_case)::numeric
                        / NULLIF(COUNT(DISTINCT clue_id), 0) * 100,
                        2
                      ) AS clue_link_rate_pct,
                      ROUND(
                        COUNT(DISTINCT case_number)
                          FILTER (WHERE is_linked_to_case AND is_solved)::numeric
                        / NULLIF(
                          COUNT(DISTINCT case_number) FILTER (WHERE is_linked_to_case),
                          0
                        ) * 100,
                        2
                      ) AS dedup_clearance_pct,
                      ROUND(
                        COUNT(*) FILTER (WHERE is_linked_to_case AND is_solved)::numeric
                        / NULLIF(COUNT(*) FILTER (WHERE is_linked_to_case), 0) * 100,
                        2
                      ) AS naive_row_clearance_pct
                    FROM public.vw_case_clue_link_wide
                    """
                )
            )[0],
            "cit_kpis": (
                await q_rows(
                    """
                    SELECT
                      COUNT(*) FILTER (WHERE record_category = '情报') AS intel_cnt,
                      ROUND(
                        COUNT(*)
                          FILTER (WHERE record_category = '情报' AND transfer_case_flag = '1')
                          ::numeric
                        / NULLIF(COUNT(*) FILTER (WHERE record_category = '情报'), 0) * 100,
                        2
                      ) AS intel_transfer_rate_pct,
                      COUNT(*) FILTER (WHERE record_category = '任务') AS task_cnt,
                      ROUND(
                        COUNT(*)
                          FILTER (WHERE record_category = '任务' AND overdue_flag = '1')::numeric
                        / NULLIF(COUNT(*) FILTER (WHERE record_category = '任务'), 0) * 100,
                        2
                      ) AS task_overdue_rate_pct,
                      ROUND(
                        COUNT(*)
                          FILTER (WHERE record_category = '任务' AND reply_flag = '1')::numeric
                        / NULLIF(COUNT(*) FILTER (WHERE record_category = '任务'), 0) * 100,
                        2
                      ) AS task_reply_rate_pct,
                      ROUND(
                        COUNT(*)
                          FILTER (WHERE record_category = '任务' AND case_filed_flag = '1')
                          ::numeric
                        / NULLIF(COUNT(*) FILTER (WHERE record_category = '任务'), 0) * 100,
                        2
                      ) AS task_case_filed_rate_pct,
                      COUNT(*) FILTER (WHERE record_category = '线索' AND is_model_clue)
                        AS model_clue_cnt,
                      ROUND(
                        COUNT(*)
                          FILTER (
                            WHERE record_category = '线索' AND is_model_clue
                            AND feedback_flag = '1'
                          )::numeric
                        / NULLIF(
                          COUNT(*) FILTER (WHERE record_category = '线索' AND is_model_clue),
                          0
                        ) * 100,
                        2
                      ) AS model_feedback_rate_pct
                    FROM public.vw_clue_intel_task_wide
                    """
                )
            )[0],
            "person_kpis": (
                await q_rows(
                    """
                    SELECT
                      COUNT(*) AS total_persons,
                      COUNT(*) FILTER (WHERE is_suspect) AS suspect_cnt,
                      COUNT(*) FILTER (WHERE is_serial_suspect) AS serial_suspect_cnt,
                      COUNT(*) FILTER (WHERE gang_cnt > 0) AS gang_member_cnt,
                      COUNT(*) FILTER (WHERE is_criminal_record) AS criminal_record_cnt,
                      COUNT(*) FILTER (WHERE is_key_person) AS key_person_cnt,
                      COUNT(*) FILTER (WHERE is_knife_buyer) AS knife_buyer_cnt
                    FROM public.vw_person_gang_profile_wide
                    """
                )
            )[0],
            "order_kpis": await q_rows(
                """
                SELECT
                  order_category,
                  COUNT(*) AS order_cnt,
                  ROUND(SUM(payment_amount), 2) AS total_amount,
                  COUNT(*) FILTER (WHERE is_suspect_person) AS suspect_order_cnt,
                  COUNT(*) FILTER (WHERE is_knife_related) AS knife_order_cnt,
                  COUNT(*) FILTER (WHERE payment_amount = 0) AS zero_amount_cnt
                FROM public.vw_behavior_order_wide
                GROUP BY order_category ORDER BY order_cnt DESC
                """
            ),
            "anomaly_months_top": await q_rows(
                """
                SELECT
                  case_month,
                  COUNT(DISTINCT case_number) AS case_cnt,
                  COUNT(DISTINCT CASE WHEN is_anomaly_flag THEN case_number END)
                    AS anomaly_case_cnt,
                  ROUND(
                    COUNT(DISTINCT CASE WHEN is_solved THEN case_number END)::numeric
                    / NULLIF(COUNT(DISTINCT case_number), 0) * 100,
                    2
                  ) AS dedup_clearance_rate_pct
                FROM public.vw_case_situation_wide
                GROUP BY case_month
                ORDER BY case_cnt DESC
                LIMIT 6
                """
            ),
            "top_5_serial_gangs": await q_rows(
                """
                SELECT
                  primary_gang_name,
                  COUNT(DISTINCT case_number) AS case_cnt,
                  COUNT(DISTINCT CASE WHEN is_solved THEN case_number END) AS solved_cnt
                FROM public.vw_case_situation_wide
                WHERE primary_gang_name <> '无关联团伙'
                GROUP BY primary_gang_name
                ORDER BY case_cnt DESC
                LIMIT 5
                """
            ),
            "temporal_violations": (
                await q_rows(
                    """
                    SELECT
                      (
                        SELECT COUNT(*) FROM public.entity_case
                        WHERE case_end_time IS NOT NULL AND case_end_time < case_start_time
                      ) AS case_end_before_start,
                      (
                        SELECT COUNT(*) FROM public.entity_case
                        WHERE is_solved
                        AND (solved_time < case_time OR solved_time > '2026-12-26'::date)
                      ) AS bad_solved_time,
                      (
                        SELECT COUNT(*) FROM public.entity_case
                        WHERE is_solved AND case_duration_days <> (solved_time - case_time)
                      ) AS bad_duration_days,
                      (
                        SELECT COUNT(*) FROM public.beh_travel_order
                        WHERE arrival_time <= departure_time
                      ) AS bad_travel_time,
                      (
                        SELECT COUNT(*) FROM public.beh_hotel_order
                        WHERE check_out_time <= check_in_time
                      ) AS bad_hotel_time,
                      (
                        SELECT COUNT(*) FROM public.rel_group_account
                        WHERE leave_time IS NOT NULL AND leave_time < join_time
                      ) AS bad_group_time
                    """
                )
            )[0],
        }
        return summary
    finally:
        await conn.close()


async def _cli_main() -> None:
    summary = await compute_baseline(
        host=os.environ.get("PG_HOST", "127.0.0.1"),
        port=int(os.environ.get("PG_PORT", "5432")),
        database=os.environ.get("CASE_BIZ_DB", DEFAULT_BIZ_DB),
        user=os.environ.get("CASE_RO_ROLE", DEFAULT_RO_ROLE),
        password=os.environ["CASE_RO_PASSWORD"],
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    asyncio.run(_cli_main())
