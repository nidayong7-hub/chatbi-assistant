"""Resolve SQL identifiers and physical relations in the execution dialect."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp

from app.modules.query_guard.errors import QueryGuardError

# SQL engines such as DuckDB fold ASCII letters even inside quoted identifiers.
_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")
_MYSQL_FAMILY = {"mysql", "starrocks", "doris"}


def name_key(ident: exp.Identifier, dialect: str, *, relation: bool = False) -> str:
    raw = ident.name
    if dialect == "postgres":
        if len(raw.encode()) > 63:
            raise QueryGuardError(
                "Identifier exceeds PostgreSQL limit", reason_code="INVALID_IDENTIFIER"
            )
        return raw if ident.quoted else raw.translate(_ASCII_LOWER)
    if dialect in {"duckdb", "sqlite"}:
        return raw.translate(_ASCII_LOWER)
    if dialect in _MYSQL_FAMILY and not relation:
        return raw.lower()
    # Table/alias case on MySQL depends on the server. Only an exact spelling
    # proves a binding across configurations. ClickHouse names are case-sensitive.
    return raw


def config_column_key(value: str, dialect: str) -> str:
    ident = sqlglot.parse_one(value, into=exp.Identifier, read=dialect)
    return name_key(ident, dialect)


def alias_ident(source: exp.Expression) -> exp.Identifier | None:
    alias = source.args.get("alias")
    if isinstance(alias, exp.TableAlias) and isinstance(alias.this, exp.Identifier):
        return alias.this
    if isinstance(source, exp.Table) and isinstance(source.this, exp.Identifier):
        return source.this
    return None


def visible_ctes(node: exp.Expression) -> Iterator[exp.CTE]:
    """Walk nearest WITH first, respecting declaration order inside its definitions."""
    child = node
    parent = child.parent
    while parent is not None:
        if isinstance(parent, exp.With):
            for cte in parent.expressions:
                if cte is child:
                    break
                if isinstance(cte, exp.CTE):
                    yield cte
        else:
            clause = parent.args.get("with_") or parent.args.get("with")
            if isinstance(clause, exp.With) and child is not clause:
                yield from (cte for cte in clause.expressions if isinstance(cte, exp.CTE))
        child, parent = parent, parent.parent


def cte_binding(table: exp.Table, dialect: str) -> exp.CTE | None:
    if table.db or table.catalog or not isinstance(table.this, exp.Identifier):
        return None
    key = name_key(table.this, dialect, relation=True)
    for cte in visible_ctes(table):
        alias = alias_ident(cte)
        if alias is None:
            continue
        other = name_key(alias, dialect, relation=True)
        if key == other:
            if any(v for k, v in table.args.items() if k not in {"this", "alias"}):
                raise QueryGuardError("Unsupported CTE reference", reason_code="TABLE_NOT_ALLOWED")
            return cte
        if dialect in _MYSQL_FAMILY and key.casefold() == other.casefold():
            raise QueryGuardError(
                "Ambiguous CTE identifier case", reason_code="AMBIGUOUS_TABLE_REF"
            )
    return None


@dataclass(frozen=True)
class IdentifierKey:
    # The normalized name already accounts for quoting in the execution dialect.
    # Retain the original flag without making PG "orders" distinct from orders.
    name: str
    quoted: bool = field(compare=False)


ObjectKey = tuple[IdentifierKey, ...]


def object_key(table: exp.Table, dialect: str) -> ObjectKey:
    if table.catalog and not table.db:
        raise QueryGuardError("Incomplete physical table name", reason_code="TABLE_NOT_ALLOWED")
    parts = []
    for ident in table.parts:
        if not isinstance(ident, exp.Identifier):
            raise QueryGuardError(
                "Invalid physical table identifier", reason_code="TABLE_NOT_ALLOWED"
            )
        key = name_key(ident, dialect, relation=True)
        parts.append(IdentifierKey(key, ident.quoted))
    return tuple(parts)


@dataclass(frozen=True)
class TableBinding:
    name: ObjectKey
    # Stable declaration order lets the emitted AST be compared with the input AST.
    cte_index: int | None = None


class TableAllowlist:
    def __init__(self, entries: list[str], dialect: str) -> None:
        self.dialect = dialect
        self.tables: dict[ObjectKey, exp.Table] = {}
        self.qualified: dict[str, set[ObjectKey]] = defaultdict(set)
        self.names: set[str] = set()
        for raw in entries:
            if not raw.strip():
                continue
            table = sqlglot.parse_one(raw, into=exp.Table, read=dialect)
            if not isinstance(table, exp.Table) or set(table.args) - {"db", "catalog", "this"}:
                raise QueryGuardError(
                    "Invalid table allowlist entry", reason_code="INVALID_ALLOWED_TABLES"
                )
            key = object_key(table, dialect)
            self.tables[key] = table
            name = key[-1].name
            self.names.add(name)
            if len(key) > 1:
                lookup = name.casefold() if dialect in _MYSQL_FAMILY else name
                self.qualified[lookup].add(key)
        if not self.tables:
            raise QueryGuardError(
                "Dataset has no allowed tables configured", reason_code="NO_ALLOWED_TABLES"
            )

    def check_cte_names(self, root: exp.Expression) -> None:
        for cte in root.find_all(exp.CTE):
            alias = alias_ident(cte)
            if alias is None:
                raise QueryGuardError("Missing CTE identifier", reason_code="INVALID_IDENTIFIER")
            key = name_key(alias, self.dialect, relation=True)
            if key in self.names or (
                self.dialect in _MYSQL_FAMILY
                and any(n.casefold() == key.casefold() for n in self.names)
            ):
                raise QueryGuardError(
                    f"CTE alias '{key}' shadows a protected base table and is forbidden",
                    reason_code="CTE_SHADOW_TABLE_BLOCKED",
                )

    def check(self, root: exp.Expression, *, qualify: bool) -> list[TableBinding]:
        """Bind each reference; on readback require the already-qualified identity."""
        refs: list[TableBinding] = []
        ctes = {id(cte): i for i, cte in enumerate(root.find_all(exp.CTE))}
        self.check_cte_names(root)
        for table in root.find_all(exp.Table):
            if not isinstance(table.this, exp.Identifier):
                raise QueryGuardError(
                    "Table-valued functions are forbidden", reason_code="TABLE_FUNCTION_BLOCKED"
                )
            key = object_key(table, self.dialect)
            if (cte := cte_binding(table, self.dialect)) is not None:
                refs.append(TableBinding(key, ctes[id(cte)]))
                continue
            name = key[-1].name
            lookup = name.casefold() if self.dialect in _MYSQL_FAMILY else name
            if len(key) == 1 and (candidates := self.qualified.get(lookup)):
                if len(candidates) != 1:
                    raise QueryGuardError(
                        "Ambiguous unqualified table", reason_code="AMBIGUOUS_TABLE_REF"
                    )
                if not qualify or key not in self.tables:
                    raise QueryGuardError(
                        "Table must be schema-qualified", reason_code="UNQUALIFIED_TABLE_BLOCKED"
                    )
                key = next(iter(candidates))
                if key[-1].name != name:
                    raise QueryGuardError(
                        "Ambiguous table identifier case", reason_code="AMBIGUOUS_TABLE_REF"
                    )
                trusted = self.tables[key]
                for qualifier in ("db", "catalog"):
                    if ident := trusted.args.get(qualifier):
                        table.set(qualifier, ident.copy())
            if key not in self.tables:
                raise QueryGuardError(
                    f"Access to table '{name}' is not allowed", reason_code="TABLE_NOT_ALLOWED"
                )
            refs.append(TableBinding(key))
        return refs
