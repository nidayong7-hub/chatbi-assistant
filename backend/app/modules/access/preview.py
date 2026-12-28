"""Run the production SQL guard against isolated, synthetic rows only."""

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
    grants, bans = scope["grants"], scope["bans"]

    def sample(i: int) -> dict[str, str]:
        return {n: f"示例{i + 1:02d}000000" for n in names}

    def fill(row: dict[str, str], group: list[dict[str, Any]]) -> None:
        for term in group:
            row[term["column"]] = str(term["values"][0])

    rows: list[dict[str, str]] = []
    for grant in grants:
        for group in grant["groups"] or [[]]:
            row = sample(len(rows))
            fill(row, group)
            rows.append(row)
            if bans:
                blocked = row.copy()
                fill(blocked, bans[0]["groups"][0])
                rows.append(blocked)
            if len(rows) >= 10:
                break
        if len(rows) >= 10:
            break
    rows.append(sample(len(rows)))

    def matches(row: dict[str, str], entry: dict[str, Any]) -> bool:
        return not entry["groups"] or any(
            all(row[t["column"]] in t["values"] for t in group) for group in entry["groups"]
        )

    # Use quoted identifiers for schema metadata, bound values for generated records.
    def ident(n: str) -> str:
        return exp.to_identifier(n, quoted=True).sql(dialect="duckdb")

    cfg = bundle.build_guard_config()
    cfg.dialect = "duckdb"
    cfg.allowed_tables = ["access_sample"]
    cfg.allowed_columns = [ident(n) for n in [marker, *names]]
    cfg.cls_rules = [
        c.model_copy(update={"column_name": ident(c.column_name)}) if c.column_name in names else c
        for c in bundle.cls_rules
    ]
    cfg.max_rows = len(rows)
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
        hit = [g["role"] for g in grants if matches(r, g)]
        blocked_by = [g["role"] for g in bans if matches(r, g)]
        status = "ok" if i in result else "deny" if blocked_by and hit else "out"
        details.append(
            dict(index=i + 1, state=status, hit=hit, blocked=blocked_by, values=result.get(i))
        )
    return dict(columns=visible, rows=details)
