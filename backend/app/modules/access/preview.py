"""Run the production SQL guard against isolated, synthetic rows only."""

from __future__ import annotations

from typing import Any

import duckdb
from sqlglot import exp

from app.modules.access.engine import fields
from app.modules.nl2sql.policy_loader import ResolvedDatasetBundle
from app.modules.query_guard.contracts import UserSecurityContext
from app.modules.query_guard.guardrail import SqlGlotQueryGuardrail


def simulate(ctx: UserSecurityContext, bundle: ResolvedDatasetBundle) -> dict[str, Any]:
    scope = (ctx.scopes or {})[bundle.dataset.id]
    names = fields(bundle.dataset)
    marker = "__sample_row"
    while marker.casefold() in {c.casefold() for c in names}:
        marker += "_"
    denied = {c.column_name.casefold() for c in bundle.cls_rules if c.action == "deny"}
    visible = [n for n in names if n.casefold() not in denied][:16]
    grants = scope.get("grants", [])
    groups = scope.get("groups", [])
    row_mode = scope.get("row_mode", "empty")

    def sample(i: int) -> dict[str, str]:
        return {n: f"示例{i + 1:02d}000000" for n in names}

    def fill(row: dict[str, str], group: list[dict[str, Any]]) -> None:
        for term in group:
            row[term["column"]] = str(term["values"][0])

    rows: list[dict[str, str]] = []
    if row_mode == "filtered":
        for group in groups:
            row = sample(len(rows))
            fill(row, group)
            rows.append(row)
            if len(rows) >= 8:
                break
        rows.append(sample(len(rows)))
    elif row_mode == "all_rows":
        for _ in range(3):
            rows.append(sample(len(rows)))
    else:
        rows.append(sample(0))
        rows.append(sample(1))

    def matches(row: dict[str, str], terms: list[dict[str, Any]]) -> bool:
        return all(row[t["column"]] in t["values"] for t in terms)

    def ident(n: str) -> str:
        return exp.to_identifier(n, quoted=True).sql(dialect="duckdb")

    if not visible:
        return {"columns": [], "rows": [], "warning": "该表所有列均被隐藏，无可读列。"}

    cfg = bundle.build_guard_config()
    cfg.dialect = "duckdb"
    cfg.allowed_tables = ["access_sample"]
    cfg.allowed_columns = [ident(n) for n in [marker, *names]]
    cfg.cls_rules = [
        c.model_copy(update={"column_name": ident(c.column_name)}) if c.column_name in names else c
        for c in bundle.cls_rules
    ]
    cfg.max_rows = max(len(rows), 1)
    sql = (
        exp.select(*(exp.column(n, quoted=True) for n in [marker, *visible]))
        .from_("access_sample")
        .sql(dialect="duckdb")
    )
    query = SqlGlotQueryGuardrail().validate_and_rewrite(sql, user_ctx=ctx, dataset_cfg=cfg)
    with duckdb.connect(
        ":memory:", config={"enable_external_access": "false", "threads": "1"}
    ) as db:
        schema = ", ".join([ident(marker) + " INTEGER", *(ident(n) + " VARCHAR" for n in names)])
        db.execute("CREATE TABLE access_sample (" + schema + ")")  # noqa: S608
        db.executemany(
            "INSERT INTO access_sample VALUES ("  # noqa: S608 - fixed table, placeholders only
            + ",".join("?" for _ in range(len(names) + 1))
            + ")",
            [[i, *[r[n] for n in names]] for i, r in enumerate(rows)],
        )
        result = {r[0]: r[1:] for r in db.execute(query.guarded_sql).fetchall()}

    details = []
    for i, r in enumerate(rows):
        hit = [
            g.get("group_name") or g["role"]
            for g in grants
            if g["mode"] == "all_rows" or (g["mode"] == "by_attributes" and matches(r, g["terms"]))
        ]
        status = "ok" if i in result else "out"
        details.append(
            {"index": i + 1, "state": status, "hit": hit, "blocked": [], "values": result.get(i)}
        )
    return {"columns": visible, "rows": details, "guarded_sql": query.guarded_sql}
