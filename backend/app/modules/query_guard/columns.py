"""Prove column provenance through local FROM bindings and verified SELECT outputs."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import NoReturn

from sqlglot import exp

from app.modules.query_guard.bindings import (
    alias_ident,
    config_column_key,
    cte_binding,
    name_key,
    object_key,
)
from app.modules.query_guard.errors import QueryGuardError


def _unresolved() -> NoReturn:
    raise QueryGuardError(
        "Column source is ambiguous or outside allowed_columns", reason_code="COLUMN_NOT_ALLOWED"
    )


def _outputs(query: exp.Expression, dialect: str) -> list[str | None]:
    while isinstance(query, (exp.SetOperation, exp.Subquery)):
        if isinstance(query, exp.SetOperation) and query.args.get("by_name"):
            _unresolved()
        query = query.this
    if not isinstance(query, exp.Select):
        _unresolved()
    outputs: list[str | None] = []
    for projection in query.expressions:
        ident = (
            projection.args.get("alias")
            if isinstance(projection, exp.Alias)
            else (projection.this if isinstance(projection, exp.Column) else None)
        )
        outputs.append(name_key(ident, dialect) if isinstance(ident, exp.Identifier) else None)
    return outputs


def _renamed(outputs: list[str | None], source: exp.Expression, dialect: str) -> list[str | None]:
    alias = source.args.get("alias")
    if isinstance(alias, exp.TableAlias) and alias.columns:
        if len(alias.columns) > len(outputs):
            _unresolved()
        outputs = [*(name_key(i, dialect) for i in alias.columns), *outputs[len(alias.columns) :]]
    return outputs


@dataclass
class _Source:
    qualifier: tuple[str, ...]
    # None denotes a physical source, whose columns are governed by the dataset allowlist.
    outputs: Counter[str | None] | None

    def exposes(self, column: str, allowed: set[str]) -> bool:
        return column in allowed if self.outputs is None else self.outputs[column] == 1


def _source(node: exp.Expression, dialect: str) -> _Source:
    if node.args.get("pivots") or node.args.get("joins"):
        _unresolved()
    alias = alias_ident(node)
    qualifier: tuple[str, ...] = (
        (name_key(alias, dialect, relation=True),) if alias is not None else ()
    )
    if isinstance(node, exp.Subquery):
        outputs = _outputs(node.this, dialect)
    elif isinstance(node, exp.Table):
        cte = cte_binding(node, dialect)
        if cte is None:
            if node.alias_column_names:
                _unresolved()  # The physical column positions are unknown.
            if not node.args.get("alias"):
                qualifier = tuple(part.name for part in object_key(node, dialect))
            return _Source(qualifier, None)
        outputs = _renamed(_outputs(cte.this, dialect), cte, dialect)
    else:
        _unresolved()
    return _Source(qualifier, Counter(_renamed(outputs, node, dialect)))


def _one_source(sources: list[_Source], col: str, allowed: set[str]) -> bool:
    # A physical table may contain a forbidden name, even when a derived table
    # exposes a safe output with that name. Never infer its absence from the allowlist.
    candidates = [s for s in sources if s.outputs is None or col in s.outputs]
    return len(candidates) == 1 and candidates[0].exposes(col, allowed)


def _order_output(column: exp.Column, query: exp.Expression) -> bool:
    ordered = column.parent
    return (
        not column.table
        and isinstance(ordered, exp.Ordered)
        and ordered.this is column
        and ordered.parent is query.args.get("order")
    )


def check_allowed_columns(root: exp.Expression, entries: list[str], dialect: str) -> None:
    if not entries:
        return
    allowed = {config_column_key(c, dialect) for c in entries if c.strip()}
    if not allowed:
        raise QueryGuardError("No valid allowed columns", reason_code="INVALID_ALLOWED_COLUMNS")
    for star in root.find_all(exp.Star):
        if not isinstance(star.parent, exp.Count) or any(star.args.values()):
            raise QueryGuardError(
                "Wildcard columns are forbidden", reason_code="COLUMN_WILDCARD_BLOCKED"
            )

    scopes: dict[int, list[_Source]] = {}
    join_sizes: dict[int, int] = {}
    for select in root.find_all(exp.Select):
        sources = []
        from_clause = select.args.get("from_") or select.args.get("from")
        if from_clause is not None:
            sources.append(_source(from_clause.this, dialect))
        if select.args.get("laterals") or select.args.get("pivots"):
            _unresolved()
        for join in select.args.get("joins") or []:
            if join.method == "NATURAL":
                _unresolved()
            right = _source(join.this, dialect)
            for ident in join.args.get("using") or []:
                key = name_key(ident, dialect)
                if not _one_source(sources, key, allowed) or not right.exposes(key, allowed):
                    _unresolved()
            sources.append(right)
            join_sizes[id(join)] = len(sources)
        scopes[id(select)] = sources

    # All projections in every defining query are checked below. References to a
    # derived output are thus safe only through that particular declaration.
    for col in root.find_all(exp.Column):
        if not isinstance(col.this, exp.Identifier):
            _unresolved()
        key = name_key(col.this, dialect)
        prefix = tuple(name_key(i, dialect, relation=True) for i in col.parts[:-1])
        child: exp.Expression = col
        owner = child.parent
        while owner is not None:
            if isinstance(owner, exp.SetOperation):
                if _order_output(col, owner) and _outputs(owner, dialect).count(key) == 1:
                    break
                _unresolved()
            if isinstance(owner, exp.Select):
                if (
                    dialect in {"postgres", "duckdb", "mysql", "sqlite"}
                    and _order_output(col, owner)
                    and _outputs(owner, dialect).count(key) == 1
                ):
                    break
                sources = scopes[id(owner)][: join_sizes.get(id(child))]
                if prefix:
                    # Alias case may depend on MySQL server configuration. A near
                    # match in an inner scope prevents proving an outer binding.
                    if dialect in {"mysql", "starrocks", "doris"} and any(
                        (parts := s.qualifier[-len(prefix) :]) != prefix
                        and tuple(p.casefold() for p in parts)
                        == tuple(p.casefold() for p in prefix)
                        for s in sources
                    ):
                        _unresolved()
                    candidates = [s for s in sources if s.qualifier[-len(prefix) :] == prefix]
                    if candidates:
                        if len(candidates) == 1 and candidates[0].exposes(key, allowed):
                            break
                        _unresolved()
                elif any(s.outputs is None or key in s.outputs for s in sources):
                    if _one_source(sources, key, allowed) and not any(
                        s.qualifier and s.qualifier[-1] == key for s in sources
                    ):
                        break
                    _unresolved()
            if isinstance(owner, (exp.CTE, exp.From, exp.Join)) and isinstance(child, exp.Subquery):
                _unresolved()
            if isinstance(owner, exp.CTE):
                _unresolved()
            child, owner = owner, owner.parent
        else:
            _unresolved()
