"""sqlglot AST-based QueryGuardrail enforcing read-only, RLS, CLS, and LIMIT."""

from __future__ import annotations

import logging
from typing import Any

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError, TokenError

from app.modules.query_guard.contracts import (
    CLSAction,
    CLSRule,
    DatasetGuardConfig,
    GuardedQueryResult,
    QueryGuardrail,
    RLSPredicateRule,
    UserSecurityContext,
)
from app.modules.query_guard.errors import QueryGuardError
from app.modules.query_guard.rules import (
    BLOCKED_SYSTEM_SCHEMAS,
    CONDITIONAL_COMMENT_RE,
    CONTROL_CHAR_RE,
    DANGEROUS_AST_CLASSES,
    DANGEROUS_FUNCTIONS,
    HARD_MAX_OFFSET,
    HARD_MAX_ROWS,
    HINT_FORBIDDEN_KEYWORDS_RE,
    IDENTIFIER_RE,
    MAX_AST_DEPTH,
    MAX_AST_NODES,
    MAX_SQL_LENGTH,
    normalize_dialect,
)

logger = logging.getLogger("app.query_guard")

# Precedence when multiple CLS rules match the same column (fail-closed)
_CLS_SEVERITY: dict[CLSAction, int] = {
    "allow": 0,
    "mask_partial": 1,
    "mask_hash": 2,
    "deny": 3,
}

_FORBIDDEN_NODE_NAMES: tuple[str, ...] = (
    "Insert",
    "Update",
    "Delete",
    "Merge",
    "Create",
    "Drop",
    "Alter",
    "AlterColumn",
    "AlterRename",
    "AlterSet",
    "TruncateTable",
    "Command",
    "Grant",
    "Revoke",
    "Transaction",
    "Commit",
    "Rollback",
    "Set",
    "Use",
    "Copy",
    "Pragma",
    "Attach",
    "Detach",
    "LoadData",
    "Into",
    "Lock",
    "Describe",
    "Show",
    "Kill",
    "Refresh",
    "Analyze",
    "Clone",
    "DropPartition",
    "Replace",
    "Export",
    "Import",
    "Summarize",
    "Explain",
    "File",
    "Columns",
)

_FORBIDDEN_EXPR_TYPES: tuple[type[exp.Expression], ...] = tuple(
    cls for name in _FORBIDDEN_NODE_NAMES if isinstance((cls := getattr(exp, name, None)), type)
)


def _strip_quotes(name: str) -> str:
    return name.strip().strip('"`[]').lower()


def _ident_key(ident: exp.Identifier | str | None) -> str:
    """Preserve exact case for quoted identifiers; fold unquoted identifiers to lowercase."""
    if ident is None:
        return ""
    if isinstance(ident, exp.Identifier):
        raw = str(ident.this)
        return raw if ident.quoted else raw.lower()
    s = ident.strip()
    if len(s) >= 2 and (
        (s[0] == '"' and s[-1] == '"')
        or (s[0] == "`" and s[-1] == "`")
        or (s[0] == "[" and s[-1] == "]")
    ):
        return s[1:-1]
    return s.lower()


def _has_unclosed_comment(sql: str) -> bool:
    """Detect unclosed /* block comments outside string literals."""
    i = 0
    n = len(sql)
    in_single = False
    in_double = False
    in_backtick = False
    while i < n:
        ch = sql[i]
        nxt = sql[i + 1] if i + 1 < n else ""
        if in_single:
            if ch == "'" and nxt == "'":
                i += 2
                continue
            if ch == "\\" and nxt:
                i += 2
                continue
            if ch == "'":
                in_single = False
            i += 1
            continue
        if in_double:
            if ch == '"' and nxt == '"':
                i += 2
                continue
            if ch == "\\" and nxt:
                i += 2
                continue
            if ch == '"':
                in_double = False
            i += 1
            continue
        if in_backtick:
            if ch == "`":
                in_backtick = False
            i += 1
            continue
        if ch == "'":
            in_single = True
        elif ch == '"':
            in_double = True
        elif ch == "`":
            in_backtick = True
        elif ch == "-" and nxt == "-":
            end = sql.find("\n", i + 2)
            i = n if end == -1 else end + 1
            continue
        elif ch == "/" and nxt == "*":
            end = sql.find("*/", i + 2)
            if end == -1:
                return True
            i = end + 2
            continue
        i += 1
    return False


def _has_embedded_semicolon(sql: str) -> bool:
    """Detect non-trailing semicolons outside string literals and comments."""
    i = 0
    n = len(sql)
    in_single = False
    in_double = False
    in_backtick = False
    semi_positions: list[int] = []
    last_non_ws_after_semi = False

    while i < n:
        ch = sql[i]
        nxt = sql[i + 1] if i + 1 < n else ""
        if in_single:
            if ch == "'" and nxt == "'":
                i += 2
                continue
            if ch == "\\" and nxt:
                i += 2
                continue
            if ch == "'":
                in_single = False
            i += 1
            continue
        if in_double:
            if ch == '"' and nxt == '"':
                i += 2
                continue
            if ch == "\\" and nxt:
                i += 2
                continue
            if ch == '"':
                in_double = False
            i += 1
            continue
        if in_backtick:
            if ch == "`":
                in_backtick = False
            i += 1
            continue

        if ch == "'":
            in_single = True
        elif ch == '"':
            in_double = True
        elif ch == "`":
            in_backtick = True
        elif ch == "-" and nxt == "-":
            end = sql.find("\n", i + 2)
            i = n if end == -1 else end + 1
            continue
        elif ch == "/" and nxt == "*":
            end = sql.find("*/", i + 2)
            if end == -1:
                return True
            i = end + 2
            continue
        elif ch == ";":
            semi_positions.append(i)
            i += 1
            continue
        elif not ch.isspace() and semi_positions:
            last_non_ws_after_semi = True
        i += 1

    if len(semi_positions) > 1:
        return True
    return len(semi_positions) == 1 and last_non_ws_after_semi


def _parse_allowed_tables(
    allowed_tables: list[str],
) -> tuple[set[str], set[str], dict[str, set[str]]]:
    """Return (full_qualified_set, unqualified_only_set, schema_by_table_map)."""
    full_set: set[str] = set()
    bare_allowed: set[str] = set()
    schemas_by_table: dict[str, set[str]] = {}
    for raw in allowed_tables:
        cleaned = raw.strip()
        if not cleaned:
            continue
        parts = [_ident_key(p) for p in cleaned.split(".") if p.strip()]
        if not parts:
            continue
        full = ".".join(parts)
        full_set.add(full)
        table_name = parts[-1]
        if len(parts) == 1:
            bare_allowed.add(table_name)
        else:
            schemas_by_table.setdefault(table_name, set()).add(".".join(parts[:-1]))
    return full_set, bare_allowed, schemas_by_table


def _is_table_allowed(
    table: exp.Table,
    full_set: set[str],
    bare_allowed: set[str],
    schemas_by_table: dict[str, set[str]],
    *,
    qualify_in_place: bool = False,
) -> tuple[bool, str]:
    """Check whether an exp.Table node matches the dataset allowlist uniquely.

    Checks ambiguity across schemas BEFORE permitting any bare table name, preserves
    quoted-identifier case, and qualifies uniquely mapped bare names when requested.
    """
    t_ident = table.this if isinstance(table.this, exp.Identifier) else None
    t_name = _ident_key(t_ident if t_ident is not None else table.name)
    db_ident = table.args.get("db")
    db_name = _ident_key(db_ident if isinstance(db_ident, exp.Identifier) else table.db)
    cat_ident = table.args.get("catalog")
    cat_name = _ident_key(cat_ident if isinstance(cat_ident, exp.Identifier) else table.catalog)

    if not t_name:
        return False, "<empty>"

    parts = [p for p in (cat_name, db_name, t_name) if p]
    qualified = ".".join(parts)

    if qualified in full_set:
        if not db_name and not cat_name:
            # Even if bare name is listed, reject ambiguity across multiple schemas FIRST
            schemas = schemas_by_table.get(t_name, set())
            if len(schemas) > 1:
                raise QueryGuardError(
                    f"Ambiguous unqualified table reference '{t_name}'; specify schema explicitly",
                    reason_code="AMBIGUOUS_TABLE_REF",
                )
            if qualify_in_place and len(schemas) == 1:
                only_schema = next(iter(schemas))
                schema_parts = only_schema.split(".")
                table.set("db", exp.to_identifier(schema_parts[-1]))
                if len(schema_parts) > 1:
                    table.set("catalog", exp.to_identifier(".".join(schema_parts[:-1])))
                return True, f"{only_schema}.{t_name}"
        return True, qualified

    # Reject explicit system schemas unless explicitly whitelisted above
    if db_name in BLOCKED_SYSTEM_SCHEMAS or cat_name in BLOCKED_SYSTEM_SCHEMAS:
        return False, qualified

    # If the SQL explicitly specifies schema/catalog, require exact full match
    if db_name or cat_name:
        return False, qualified

    # Unqualified table reference: reject ambiguous multi-schema names (search_path bypass)
    schemas = schemas_by_table.get(t_name, set())
    if len(schemas) > 1:
        raise QueryGuardError(
            f"Ambiguous unqualified table reference '{t_name}'; specify schema explicitly",
            reason_code="AMBIGUOUS_TABLE_REF",
        )
    if schemas:
        raise QueryGuardError(
            f"Unqualified table reference '{t_name}' must be schema-qualified",
            reason_code="UNQUALIFIED_TABLE_BLOCKED",
        )
    return False, t_name


def _literal_expr(value: Any) -> exp.Expression:
    """Safely convert a Python scalar into a sqlglot AST Literal (never raw SQL)."""
    if isinstance(value, bool):
        return exp.Boolean(this=value)
    if isinstance(value, (int, float)):
        return exp.Literal.number(value)
    return exp.Literal.string(str(value))


def _build_rls_predicate_ast(
    rule: RLSPredicateRule,
    *,
    table_qualifier: str | None,
    user_ctx: UserSecurityContext,
    warnings: list[str],
) -> exp.Expression | None:
    """Construct a parameterized AST boolean predicate for a single RLS rule."""
    pred = rule.predicate_json or {}
    bypass_roles = pred.get("bypass_roles")
    if isinstance(bypass_roles, list) and user_ctx.has_any_role([str(r) for r in bypass_roles]):
        return None

    column = str(pred.get("column", "")).strip()
    if not column or not IDENTIFIER_RE.match(column):
        raise QueryGuardError(
            f"Invalid RLS predicate column configuration in policy {rule.policy_name!r}",
            reason_code="RLS_INVALID_CONFIG",
        )

    op = str(pred.get("op", "eq")).strip().lower()
    col_expr: exp.Expression = exp.column(column, table=table_qualifier)

    def _fail_closed(msg: str) -> exp.Expression:
        warnings.append(msg)
        return exp.EQ(this=exp.Literal.number(1), expression=exp.Literal.number(0))

    # Resolve value from user attribute or static rule definition
    has_attr = "attr_key" in pred
    raw_value: Any
    if has_attr:
        attr_key = str(pred["attr_key"]).strip()
        if not attr_key or attr_key not in user_ctx.attributes_json:
            return _fail_closed(
                f"RLS policy '{rule.policy_name}': missing attribute '{attr_key}', "
                "fail-closed 1=0 applied"
            )
        raw_value = user_ctx.attributes_json[attr_key]
    elif "values" in pred:
        raw_value = pred["values"]
    elif "value" in pred:
        raw_value = pred["value"]
    else:
        return _fail_closed(
            f"RLS policy '{rule.policy_name}': no value or attr_key configured, "
            "fail-closed 1=0 applied"
        )

    if raw_value is None:
        return _fail_closed(
            f"RLS policy '{rule.policy_name}': attribute value is null, fail-closed 1=0 applied"
        )

    # Support explicit wildcard list (e.g. ["all"] / ["*"]) only when opt-in allow_wildcard=True
    if pred.get("allow_wildcard") is True and (
        raw_value == "*"
        or (isinstance(raw_value, list) and ("*" in raw_value or "all" in raw_value))
    ):
        return None

    if op in ("in", "not_in"):
        values = raw_value if isinstance(raw_value, (list, tuple, set)) else [raw_value]
        cleaned = [v for v in values if v is not None]
        if not cleaned:
            return _fail_closed(
                f"RLS policy '{rule.policy_name}': empty value list, fail-closed 1=0 applied"
            )
        in_expr = exp.In(this=col_expr, expressions=[_literal_expr(v) for v in cleaned])
        return exp.Not(this=in_expr) if op == "not_in" else in_expr

    if isinstance(raw_value, (list, tuple, set)):
        # Scalar op given a list -> coerce eq/neq safely or fail-closed
        cleaned = [v for v in raw_value if v is not None]
        if not cleaned:
            return _fail_closed(
                f"RLS policy '{rule.policy_name}': empty value list, fail-closed 1=0 applied"
            )
        if op == "eq":
            return exp.In(this=col_expr, expressions=[_literal_expr(v) for v in cleaned])
        if op == "neq":
            return exp.Not(
                this=exp.In(this=col_expr, expressions=[_literal_expr(v) for v in cleaned])
            )
        raise QueryGuardError(
            f"RLS policy '{rule.policy_name}': list value incompatible with op '{op}'",
            reason_code="RLS_INVALID_CONFIG",
        )

    lit = _literal_expr(raw_value)
    if op == "eq":
        return exp.EQ(this=col_expr, expression=lit)
    if op == "neq":
        return exp.NEQ(this=col_expr, expression=lit)
    if op == "gt":
        return exp.GT(this=col_expr, expression=lit)
    if op == "gte":
        return exp.GTE(this=col_expr, expression=lit)
    if op == "lt":
        return exp.LT(this=col_expr, expression=lit)
    if op == "lte":
        return exp.LTE(this=col_expr, expression=lit)

    raise QueryGuardError(
        f"Unsupported RLS operator '{op}' in policy {rule.policy_name!r}",
        reason_code="RLS_INVALID_CONFIG",
    )


def _build_mask_expr(
    col_expr: exp.Column,
    rule: CLSRule,
    dialect: str,
) -> exp.Expression:
    """Build a dialect-portable AST masking expression for a CLS masked column."""
    as_text = exp.cast(col_expr.copy(), "VARCHAR")
    if rule.action == "mask_hash":
        return exp.MD5(this=as_text)

    # mask_partial: keep prefix/suffix chars, mask middle with asterisks
    cfg = rule.mask_config_json or {}
    prefix = max(0, min(int(cfg.get("prefix", 3)), 8))
    suffix = max(0, min(int(cfg.get("suffix", 4)), 8))
    mask_token = str(cfg.get("mask", "****"))[:12]

    if prefix == 0 and suffix == 0:
        masked_body: exp.Expression = exp.Literal.string(mask_token)
    else:
        parts: list[exp.Expression] = []
        if prefix > 0:
            parts.append(
                exp.Substring(
                    this=as_text.copy(),
                    start=exp.Literal.number(1),
                    length=exp.Literal.number(prefix),
                )
            )
        parts.append(exp.Literal.string(mask_token))
        if suffix > 0:
            # SUBSTR(s, LENGTH(s) - suffix + 1, suffix) works across PG/MySQL/CH/DuckDB/SQLite
            start_pos = exp.Add(
                this=exp.Sub(
                    this=exp.Length(this=as_text.copy()),
                    expression=exp.Literal.number(suffix),
                ),
                expression=exp.Literal.number(1),
            )
            parts.append(
                exp.Substring(
                    this=as_text.copy(),
                    start=start_pos,
                    length=exp.Literal.number(suffix),
                )
            )
        masked_body = exp.Concat(expressions=parts, safe=False)

    min_len = prefix + suffix + 1
    cond: exp.Expression
    if dialect == "clickhouse":
        cond = exp.GT(
            this=exp.Length(this=as_text.copy()),
            expression=exp.Literal.number(min_len - 1),
        )
    else:
        cond = exp.GTE(
            this=exp.Length(this=as_text.copy()),
            expression=exp.Literal.number(min_len),
        )

    return exp.Case(
        ifs=[
            exp.If(
                this=exp.Is(this=col_expr.copy(), expression=exp.Null()),
                true=exp.Null(),
            ),
            exp.If(this=cond, true=masked_body),
        ],
        default=exp.Literal.string(mask_token),
    )


def _resolve_effective_cls(cls_rules: list[CLSRule]) -> dict[str, CLSRule]:
    """Deduplicate CLS rules per column using fail-closed highest severity."""
    effective: dict[str, CLSRule] = {}
    for rule in cls_rules:
        col_key = _ident_key(rule.column_name)
        if not col_key:
            continue
        existing = effective.get(col_key)
        if existing is None or _CLS_SEVERITY[rule.action] >= _CLS_SEVERITY[existing.action]:
            effective[col_key] = rule
    return effective


def _collect_cte_names_in_scope(node: exp.Expression) -> set[str]:
    """Collect CTE alias names visible to `node`, respecting WITH declaration order."""
    names: set[str] = set()
    prev: exp.Expression | None = node
    curr: exp.Expression | None = node.parent
    while curr is not None:
        if isinstance(curr, exp.With) and prev is not None:
            # Inside a WITH clause: only CTEs declared STRICTLY BEFORE `prev` are visible
            for cte in curr.expressions:
                if cte is prev:
                    break
                if isinstance(cte, exp.CTE) and cte.alias_or_name:
                    names.add(_ident_key(cte.alias_or_name))
        else:
            with_clause = curr.args.get("with_") or curr.args.get("with")
            if isinstance(with_clause, exp.With) and prev is not with_clause:
                for cte in with_clause.expressions:
                    if isinstance(cte, exp.CTE) and cte.alias_or_name:
                        names.add(_ident_key(cte.alias_or_name))
        prev = curr
        curr = curr.parent
    return names


def _is_in_scope_cte_ref(table: exp.Table) -> bool:
    """Return True only when an unqualified table refers to a previously declared CTE."""
    if table.db or table.catalog:
        return False
    t_ident = table.this if isinstance(table.this, exp.Identifier) else None
    t_key = _ident_key(t_ident if t_ident is not None else table.name)
    return t_key in _collect_cte_names_in_scope(table)


def _check_ast_complexity(root: exp.Expression) -> None:
    """Iteratively enforce AST depth and total node limits without risking RecursionError."""
    stack: list[tuple[exp.Expression, int]] = [(root, 0)]
    node_count = 0
    while stack:
        node, depth = stack.pop()
        node_count += 1
        if depth > MAX_AST_DEPTH:
            raise QueryGuardError(
                f"SQL AST nesting depth exceeds limit ({MAX_AST_DEPTH})",
                reason_code="SQL_COMPLEXITY_LIMIT",
            )
        if node_count > MAX_AST_NODES:
            raise QueryGuardError(
                f"SQL AST node count exceeds limit ({MAX_AST_NODES})",
                reason_code="SQL_COMPLEXITY_LIMIT",
            )
        for child in node.iter_expressions():
            stack.append((child, depth + 1))


def _check_cte_shadowing(root: exp.Expression, allowed_bare_names: set[str]) -> None:
    """Fail-closed: forbid CTE aliases that shadow any allowed base table name."""
    for cte in root.find_all(exp.CTE):
        alias = _ident_key(cte.alias_or_name) if cte.alias_or_name else ""
        if alias and alias in allowed_bare_names:
            raise QueryGuardError(
                f"CTE alias '{alias}' shadows a protected base table and is forbidden",
                reason_code="CTE_SHADOW_TABLE_BLOCKED",
            )


class SqlGlotQueryGuardrail(QueryGuardrail):
    """Production sqlglot AST security gateway implementing QueryGuardrail protocol."""

    def validate_and_rewrite(
        self,
        sql: str,
        *,
        user_ctx: UserSecurityContext,
        dataset_cfg: DatasetGuardConfig,
        source_dialect: str | None = None,
    ) -> GuardedQueryResult:
        if not isinstance(sql, str) or not sql.strip():
            raise QueryGuardError("SQL query must not be empty", reason_code="EMPTY_SQL")

        if len(sql) > MAX_SQL_LENGTH:
            raise QueryGuardError(
                f"SQL query exceeds maximum allowed length ({MAX_SQL_LENGTH} chars)",
                reason_code="SQL_TOO_LONG",
            )

        if CONTROL_CHAR_RE.search(sql):
            raise QueryGuardError(
                "SQL contains forbidden control or null characters",
                reason_code="CONTROL_CHAR_BLOCKED",
            )

        if CONDITIONAL_COMMENT_RE.search(sql):
            raise QueryGuardError(
                "Conditional SQL comments (/*!) are forbidden",
                reason_code="CONDITIONAL_COMMENT_BLOCKED",
            )

        if _has_unclosed_comment(sql):
            raise QueryGuardError(
                "Unclosed SQL block comment detected",
                reason_code="UNCLOSED_COMMENT_BLOCKED",
            )

        if _has_embedded_semicolon(sql):
            raise QueryGuardError(
                "Multiple SQL statements are forbidden",
                reason_code="MULTI_STATEMENT_BLOCKED",
            )

        read_dialect = normalize_dialect(source_dialect or dataset_cfg.dialect)
        target_dialect = normalize_dialect(dataset_cfg.dialect)

        try:
            statements = sqlglot.parse(sql, read=read_dialect, error_level=sqlglot.ErrorLevel.RAISE)
        except RecursionError as exc:
            raise QueryGuardError(
                "SQL nesting depth exceeds parser limit",
                reason_code="SQL_COMPLEXITY_LIMIT",
            ) from exc
        except (ParseError, TokenError, ValueError) as exc:
            logger.debug("SQL parse failure under dialect=%s: %s", read_dialect, type(exc).__name__)
            raise QueryGuardError(
                f"SQL failed AST syntax validation under dialect '{read_dialect}'",
                reason_code="SQL_PARSE_ERROR",
            ) from exc

        non_empty = [stmt for stmt in statements if stmt is not None]
        if len(non_empty) == 0:
            raise QueryGuardError(
                "SQL query contains no executable statement", reason_code="EMPTY_SQL"
            )
        if len(non_empty) > 1:
            raise QueryGuardError(
                "Multiple SQL statements are forbidden",
                reason_code="MULTI_STATEMENT_BLOCKED",
            )

        root = non_empty[0]

        try:
            # 0. Iterative complexity / depth limit before recursive AST walks
            _check_ast_complexity(root)

            # 1. Root statement allowlist (strict read-only SELECT / SetOperation / Subquery)
            allowed_roots = (exp.Select, exp.SetOperation, exp.Subquery)
            if not isinstance(root, allowed_roots):
                raise QueryGuardError(
                    f"Only read-only SELECT statements are allowed, got '{type(root).__name__}'",
                    reason_code="NON_SELECT_STATEMENT",
                )

            warnings: list[str] = []

            # 2. Full AST walk: forbid DDL/DML/DCL/TCL, locks, recursive CTEs, COLUMNS(), funcs
            self._check_forbidden_nodes_and_functions(root)

            # 3. Table / schema allowlist validation (CTE-aware, no shadowing)
            full_allowed, bare_allowed, schemas_by_table = _parse_allowed_tables(
                dataset_cfg.allowed_tables
            )
            if not full_allowed:
                raise QueryGuardError(
                    "Dataset has no allowed tables configured (fail-closed)",
                    reason_code="NO_ALLOWED_TABLES",
                )
            all_allowed_bare = bare_allowed | set(schemas_by_table.keys())
            _check_cte_shadowing(root, all_allowed_bare)

            referenced_tables = self._check_tables_and_schemas(
                root, full_allowed, bare_allowed, schemas_by_table
            )

            # 3b. Enforce allowed_columns allowlist when configured
            self._check_allowed_columns(root, dataset_cfg.allowed_columns)

            # 4. CLS column governance (deny / wildcard block / masking rewrite)
            effective_cls = _resolve_effective_cls(dataset_cfg.cls_rules)
            applied_cls_columns = self._apply_cls_governance(root, effective_cls, target_dialect)

            # 5. RLS row-level predicate injection (every SELECT referencing base tables)
            applied_rls_policies = self._apply_rls_predicates(
                root,
                rls_rules=dataset_cfg.rls_rules,
                user_ctx=user_ctx,
                full_allowed=full_allowed,
                bare_allowed=bare_allowed,
                schemas_by_table=schemas_by_table,
                warnings=warnings,
            )

            # 6. LIMIT & OFFSET guardrails
            enforced_limit = self._enforce_limit_and_offset(
                root,
                max_rows=min(dataset_cfg.max_rows, HARD_MAX_ROWS),
                warnings=warnings,
            )

            guarded_sql = root.sql(dialect=target_dialect, pretty=False)
        except QueryGuardError:
            raise
        except RecursionError as exc:
            raise QueryGuardError(
                "SQL nesting depth exceeds guardrail processing limit",
                reason_code="SQL_COMPLEXITY_LIMIT",
            ) from exc
        except Exception as exc:
            logger.warning(
                "SQL validation/transpile error under dialect=%s: %s",
                target_dialect,
                type(exc).__name__,
            )
            raise QueryGuardError(
                f"SQL could not be validated or emitted for dialect '{target_dialect}'",
                reason_code="SQL_TRANSPILE_ERROR",
            ) from exc

        return GuardedQueryResult(
            original_sql=sql,
            guarded_sql=guarded_sql,
            dialect=target_dialect,
            referenced_tables=sorted(referenced_tables),
            applied_rls_policies=applied_rls_policies,
            applied_cls_columns=sorted(applied_cls_columns),
            enforced_limit=enforced_limit,
            warnings=warnings,
        )

    def _check_forbidden_nodes_and_functions(self, root: exp.Expression) -> None:
        for node in root.walk():
            if _FORBIDDEN_EXPR_TYPES and isinstance(node, _FORBIDDEN_EXPR_TYPES):
                raise QueryGuardError(
                    f"Forbidden SQL operation '{type(node).__name__}' detected",
                    reason_code="FORBIDDEN_SQL_OPERATION",
                )

            if isinstance(node, exp.With) and node.args.get("recursive"):
                raise QueryGuardError(
                    "Recursive CTEs (WITH RECURSIVE) are forbidden",
                    reason_code="RECURSIVE_CTE_BLOCKED",
                )

            if isinstance(node, exp.Select):
                if node.args.get("locks"):
                    raise QueryGuardError(
                        "Row locking clauses (FOR UPDATE / FOR SHARE) are forbidden",
                        reason_code="LOCK_CLAUSE_BLOCKED",
                    )
                if node.args.get("into"):
                    raise QueryGuardError(
                        "SELECT ... INTO statements are forbidden",
                        reason_code="SELECT_INTO_BLOCKED",
                    )

            if isinstance(node, exp.Hint):
                hint_sql = node.sql()
                if HINT_FORBIDDEN_KEYWORDS_RE.search(hint_sql):
                    raise QueryGuardError(
                        "Forbidden keyword inside SQL optimizer hint",
                        reason_code="DANGEROUS_HINT_BLOCKED",
                    )

            # Check Dot schema-qualified calls like pg_catalog.pg_sleep(5)
            if isinstance(node, exp.Dot):
                left_name = (
                    _strip_quotes(node.this.name)
                    if isinstance(node.this, (exp.Identifier, exp.Column))
                    else ""
                )
                if left_name in BLOCKED_SYSTEM_SCHEMAS:
                    raise QueryGuardError(
                        f"Access to system schema '{left_name}' is forbidden",
                        reason_code="SYSTEM_SCHEMA_BLOCKED",
                    )

            # Check any function node or specialized sqlglot source expression
            class_name = type(node).__name__.lower()
            if class_name in DANGEROUS_AST_CLASSES:
                raise QueryGuardError(
                    f"Forbidden SQL function/expression '{type(node).__name__}' detected",
                    reason_code="DANGEROUS_FUNCTION_BLOCKED",
                )

            if isinstance(node, exp.Anonymous):
                fn_name = _strip_quotes(node.name)
                if fn_name in DANGEROUS_FUNCTIONS:
                    raise QueryGuardError(
                        f"Forbidden function '{fn_name}' detected",
                        reason_code="DANGEROUS_FUNCTION_BLOCKED",
                    )
            elif isinstance(node, exp.Func):
                fn_sql_name = _strip_quotes(str(node.sql_name() or ""))  # type: ignore[no-untyped-call]
                if fn_sql_name in DANGEROUS_FUNCTIONS or class_name in DANGEROUS_FUNCTIONS:
                    raise QueryGuardError(
                        f"Forbidden function '{fn_sql_name or class_name}' detected",
                        reason_code="DANGEROUS_FUNCTION_BLOCKED",
                    )

    def _check_tables_and_schemas(
        self,
        root: exp.Expression,
        full_allowed: set[str],
        bare_allowed: set[str],
        schemas_by_table: dict[str, set[str]],
    ) -> set[str]:
        referenced: set[str] = set()
        for table in root.find_all(exp.Table):
            # Block table-valued functions in FROM/JOIN (e.g. FROM read_csv(...), FROM dblink(...))
            if not isinstance(table.this, exp.Identifier):
                raise QueryGuardError(
                    "Table-valued functions are forbidden in FROM/JOIN: "
                    f"{type(table.this).__name__}",
                    reason_code="TABLE_FUNCTION_BLOCKED",
                )

            # Unqualified reference matching an in-scope CTE alias is allowed
            if _is_in_scope_cte_ref(table):
                continue

            allowed, canonical = _is_table_allowed(
                table,
                full_allowed,
                bare_allowed,
                schemas_by_table,
                qualify_in_place=True,
            )
            if not allowed:
                raise QueryGuardError(
                    f"Access to table '{canonical}' is not allowed for this dataset",
                    reason_code="TABLE_NOT_ALLOWED",
                )
            referenced.add(canonical)
        return referenced

    def _select_own_output_names(self, select: exp.Select) -> set[str]:
        """Return output column names/aliases defined strictly by this SELECT's projections."""
        names: set[str] = set()
        for proj in select.expressions:
            if isinstance(proj, exp.Alias) and proj.alias:
                alias_ident = proj.args.get("alias")
                if isinstance(alias_ident, exp.TableAlias):
                    alias_ident = alias_ident.this
                names.add(
                    _ident_key(
                        alias_ident if isinstance(alias_ident, exp.Identifier) else proj.alias
                    )
                )
            elif isinstance(proj, exp.Column) and proj.name:
                names.add(
                    _ident_key(proj.this if isinstance(proj.this, exp.Identifier) else proj.name)
                )
        return names

    def _select_own_aliases_only(self, select: exp.Select) -> set[str]:
        names: set[str] = set()
        for proj in select.expressions:
            if isinstance(proj, exp.Alias) and proj.alias:
                alias_ident = proj.args.get("alias")
                if isinstance(alias_ident, exp.TableAlias):
                    alias_ident = alias_ident.this
                names.add(
                    _ident_key(
                        alias_ident if isinstance(alias_ident, exp.Identifier) else proj.alias
                    )
                )
        return names

    def _owned_columns_in_select(self, select: exp.Select) -> list[exp.Column]:
        """Collect exp.Column nodes directly belonging to this SELECT (not nested subqueries)."""
        cols: list[exp.Column] = []
        stack: list[exp.Expression] = []
        for key in ("expressions", "where", "group", "having", "order", "qualify", "joins"):
            val = select.args.get(key)
            if isinstance(val, list):
                stack.extend(val)
            elif isinstance(val, exp.Expression):
                stack.append(val)
        while stack:
            node = stack.pop()
            if isinstance(node, (exp.Select, exp.SetOperation, exp.Subquery)):
                continue
            if isinstance(node, exp.Column):
                cols.append(node)
                continue
            for child in node.iter_expressions():
                stack.append(child)
        return cols

    def _collect_source_outputs(
        self,
        select: exp.Select,
        cte_outputs: dict[str, set[str]],
    ) -> tuple[dict[str, set[str]], set[str], bool]:
        """Return (derived_alias_to_cols, base_aliases, has_base_table) for this SELECT."""
        derived: dict[str, set[str]] = {}
        base_aliases: set[str] = set()
        has_base = False

        def _visit_source(src: exp.Expression) -> None:
            nonlocal has_base
            if isinstance(src, exp.Subquery):
                alias = _ident_key(src.alias_or_name) if src.alias_or_name else ""
                inner = src.this
                cols: set[str] = set()
                if isinstance(inner, exp.Select):
                    cols = self._select_own_output_names(inner)
                elif isinstance(inner, exp.SetOperation) and isinstance(inner.this, exp.Select):
                    cols = self._select_own_output_names(inner.this)
                if alias:
                    derived[alias] = cols
                return
            if isinstance(src, exp.Table):
                t_key = _ident_key(src.this if isinstance(src.this, exp.Identifier) else src.name)
                src_alias = _ident_key(src.alias_or_name) if src.alias_or_name else t_key
                if _is_in_scope_cte_ref(src) and t_key in cte_outputs:
                    derived[src_alias] = cte_outputs[t_key]
                else:
                    has_base = True
                    base_aliases.add(src_alias)

        from_clause = select.args.get("from_") or select.args.get("from")
        if from_clause is not None and isinstance(from_clause.this, exp.Expression):
            _visit_source(from_clause.this)
        for join in select.args.get("joins") or []:
            if isinstance(join.this, exp.Expression):
                _visit_source(join.this)
        return derived, base_aliases, has_base

    def _check_allowed_columns(
        self,
        root: exp.Expression,
        allowed_columns: list[str],
    ) -> None:
        if not allowed_columns:
            return
        allowed_set = {_ident_key(c) for c in allowed_columns if c.strip()}
        if not allowed_set:
            raise QueryGuardError(
                "allowed_columns configuration contains no valid column names (fail-closed)",
                reason_code="INVALID_ALLOWED_COLUMNS",
            )

        # Disallow wildcard projections when an explicit column allowlist is enforced
        for star in root.find_all(exp.Star):
            if isinstance(star.parent, exp.Count):
                continue
            raise QueryGuardError(
                "Wildcard projection (*) is forbidden when allowed_columns is configured",
                reason_code="COLUMN_WILDCARD_BLOCKED",
            )

        # Build CTE output column map in declaration order
        cte_outputs: dict[str, set[str]] = {}
        for cte in root.find_all(exp.CTE):
            alias_key = _ident_key(cte.alias_or_name) if cte.alias_or_name else ""
            if not alias_key:
                continue
            if isinstance(cte.this, exp.Select):
                cte_outputs[alias_key] = self._select_own_output_names(cte.this)
            elif isinstance(cte.this, exp.SetOperation) and isinstance(cte.this.this, exp.Select):
                cte_outputs[alias_key] = self._select_own_output_names(cte.this.this)

        for select in root.find_all(exp.Select):
            derived_sources, base_aliases, has_base = self._collect_source_outputs(
                select, cte_outputs
            )
            own_aliases = self._select_own_aliases_only(select)

            for col in self._owned_columns_in_select(select):
                if isinstance(col.this, exp.Star):
                    raise QueryGuardError(
                        "Qualified wildcard projection (t.*) is forbidden when allowed_columns "
                        "is set",
                        reason_code="COLUMN_WILDCARD_BLOCKED",
                    )
                col_ident = col.this if isinstance(col.this, exp.Identifier) else None
                col_key = _ident_key(col_ident if col_ident is not None else col.name)
                if not col_key:
                    continue

                if col.table:
                    tbl_ident = col.args.get("table")
                    tbl_key = _ident_key(
                        tbl_ident if isinstance(tbl_ident, exp.Identifier) else col.table
                    )
                    if tbl_key in derived_sources and tbl_key not in base_aliases:
                        if col_key in derived_sources[tbl_key]:
                            continue
                        raise QueryGuardError(
                            f"Column '{col_key}' is not exposed by subquery/CTE '{tbl_key}'",
                            reason_code="COLUMN_NOT_ALLOWED",
                        )
                    if col_key in allowed_set:
                        continue
                    raise QueryGuardError(
                        f"Access to column '{col_key}' is not in allowed_columns",
                        reason_code="COLUMN_NOT_ALLOWED",
                    )

                # Unqualified column reference: check scope-local ORDER BY / HAVING / GROUP BY
                if (
                    col_key in own_aliases
                    and col.find_ancestor(exp.Order, exp.Having, exp.Group) is not None
                ):
                    continue
                if has_base:
                    if col_key in allowed_set:
                        continue
                else:
                    if any(col_key in cols for cols in derived_sources.values()):
                        continue
                raise QueryGuardError(
                    f"Access to column '{col_key}' is not in allowed_columns",
                    reason_code="COLUMN_NOT_ALLOWED",
                )

    def _apply_cls_governance(
        self,
        root: exp.Expression,
        effective_cls: dict[str, CLSRule],
        target_dialect: str,
    ) -> set[str]:
        if not effective_cls:
            return set()

        denied_cols = {k for k, r in effective_cls.items() if r.action == "deny"}
        masked_rules = {
            k: r for k, r in effective_cls.items() if r.action in ("mask_hash", "mask_partial")
        }
        applied: set[str] = set()

        # 4a. Deny any reference to denied columns anywhere in the AST
        for col in root.find_all(exp.Column):
            col_ident = col.this if isinstance(col.this, exp.Identifier) else None
            col_name = _ident_key(col_ident if col_ident is not None else col.name)
            if col_name in denied_cols:
                raise QueryGuardError(
                    f"Access to restricted column '{col_name}' is denied by CLS policy",
                    reason_code="CLS_COLUMN_DENIED",
                )

        # 4b. Disallow SELECT * / SELECT t.* when any deny or mask rule is active (except COUNT(*))
        if denied_cols or masked_rules:
            for star in root.find_all(exp.Star):
                if isinstance(star.parent, exp.Count):
                    continue
                raise QueryGuardError(
                    "Wildcard projection (*) is forbidden when column-level security "
                    "rules are active",
                    reason_code="CLS_WILDCARD_BLOCKED",
                )
            for col in root.find_all(exp.Column):
                if isinstance(col.this, exp.Star):
                    raise QueryGuardError(
                        "Qualified wildcard projection (t.*) is forbidden when CLS "
                        "rules are active",
                        reason_code="CLS_WILDCARD_BLOCKED",
                    )

        if not masked_rules:
            return applied

        # 4c. Handle masked columns: allow ONLY direct projection (or direct alias),
        #     block any transformation/predicate oracle reference outside projection.
        #     Track expressions we already replaced so we don't double-mask.
        handled_col_ids: set[int] = set()

        for select in list(root.find_all(exp.Select)):
            # Only apply masking directly when this SELECT reads a base (non-CTE) table
            # so outer SELECTs over an already-masked CTE don't double-mask.
            direct_tables = self._direct_base_tables_in_select(select)
            if not direct_tables:
                # Still mark bare columns referencing CTE masked outputs as handled
                for proj in select.expressions:
                    inner = proj.this if isinstance(proj, exp.Alias) else proj
                    if isinstance(inner, exp.Column):
                        c_id = inner.this if isinstance(inner.this, exp.Identifier) else None
                        if _ident_key(c_id if c_id is not None else inner.name) in masked_rules:
                            handled_col_ids.add(id(inner))
                continue

            new_expressions: list[exp.Expression] = []
            for proj in select.expressions:
                if isinstance(proj, exp.Alias) and isinstance(proj.this, exp.Column):
                    c_id = proj.this.this if isinstance(proj.this.this, exp.Identifier) else None
                    col_name = _ident_key(c_id if c_id is not None else proj.this.name)
                    if col_name in masked_rules:
                        rule = masked_rules[col_name]
                        mask_expr = _build_mask_expr(proj.this, rule, target_dialect)
                        applied.add(col_name)
                        proj.set("this", mask_expr)
                        for inner_col in mask_expr.find_all(exp.Column):
                            handled_col_ids.add(id(inner_col))
                        new_expressions.append(proj)
                        continue
                elif isinstance(proj, exp.Column):
                    c_id = proj.this if isinstance(proj.this, exp.Identifier) else None
                    col_name = _ident_key(c_id if c_id is not None else proj.name)
                    if col_name in masked_rules:
                        rule = masked_rules[col_name]
                        mask_expr = _build_mask_expr(proj, rule, target_dialect)
                        applied.add(col_name)
                        for inner_col in mask_expr.find_all(exp.Column):
                            handled_col_ids.add(id(inner_col))
                        alias_expr = exp.Alias(
                            this=mask_expr,
                            alias=exp.to_identifier(proj.name),
                        )
                        new_expressions.append(alias_expr)
                        continue
                new_expressions.append(proj)
            select.set("expressions", new_expressions)

        # Ensure no masked column remains in WHERE/HAVING/ORDER/CASE/expressions
        for col in root.find_all(exp.Column):
            if id(col) in handled_col_ids:
                continue
            c_id = col.this if isinstance(col.this, exp.Identifier) else None
            col_name = _ident_key(c_id if c_id is not None else col.name)
            if col_name not in masked_rules:
                continue
            raise QueryGuardError(
                f"Direct reference to masked column '{col_name}' inside expressions "
                "or filters is forbidden",
                reason_code="CLS_MASKED_EXPRESSION_BLOCKED",
            )

        return applied

    def _direct_base_tables_in_select(
        self,
        select: exp.Select,
    ) -> list[tuple[exp.Table, str | None]]:
        """Collect (table, qualifier) directly referenced by FROM/JOIN of this SELECT."""
        tables: list[tuple[exp.Table, str | None]] = []
        from_clause = select.args.get("from_") or select.args.get("from")
        if from_clause is not None and isinstance(from_clause.this, exp.Table):
            t = from_clause.this
            if not _is_in_scope_cte_ref(t):
                qual = t.alias_or_name or None
                tables.append((t, qual))

        for join in select.args.get("joins") or []:
            if isinstance(join.this, exp.Table):
                t = join.this
                if not _is_in_scope_cte_ref(t):
                    qual = t.alias_or_name or None
                    tables.append((t, qual))
        return tables

    def _apply_rls_predicates(
        self,
        root: exp.Expression,
        *,
        rls_rules: list[RLSPredicateRule],
        user_ctx: UserSecurityContext,
        full_allowed: set[str],
        bare_allowed: set[str],
        schemas_by_table: dict[str, set[str]],
        warnings: list[str],
    ) -> list[str]:
        if not rls_rules:
            return []

        applied_policies: list[str] = []

        for select in root.find_all(exp.Select):
            direct_tables = self._direct_base_tables_in_select(select)
            if not direct_tables:
                continue

            for table, qualifier in direct_tables:
                allowed, _ = _is_table_allowed(table, full_allowed, bare_allowed, schemas_by_table)
                if not allowed:
                    continue
                for rule in rls_rules:
                    predicate = _build_rls_predicate_ast(
                        rule,
                        table_qualifier=qualifier,
                        user_ctx=user_ctx,
                        warnings=warnings,
                    )
                    if predicate is None:
                        continue
                    select.where(predicate, append=True, copy=False)
                    if rule.policy_name not in applied_policies:
                        applied_policies.append(rule.policy_name)

        return applied_policies

    def _enforce_limit_and_offset(
        self,
        root: exp.Expression,
        *,
        max_rows: int,
        warnings: list[str],
    ) -> int:
        # Unwrap top-level Subquery if present
        target = root
        while isinstance(target, exp.Subquery) and isinstance(
            target.this, (exp.Select, exp.SetOperation, exp.Subquery)
        ):
            target = target.this

        # Validate OFFSET if present anywhere on root
        offset_node = target.args.get("offset")
        if offset_node is not None:
            off_expr = offset_node.args.get("expression")
            if not isinstance(off_expr, exp.Literal) or not off_expr.is_int:
                raise QueryGuardError(
                    "OFFSET must be a non-negative integer literal",
                    reason_code="INVALID_OFFSET",
                )
            off_val = int(off_expr.this)
            if off_val < 0 or off_val > HARD_MAX_OFFSET:
                raise QueryGuardError(
                    f"OFFSET must be between 0 and {HARD_MAX_OFFSET}",
                    reason_code="OFFSET_OUT_OF_RANGE",
                )

        limit_node = target.args.get("limit")
        if limit_node is None:
            target.set("limit", exp.Limit(expression=exp.Literal.number(max_rows)))
            return max_rows

        lim_expr = limit_node.args.get("expression")
        if not isinstance(lim_expr, exp.Literal) or not lim_expr.is_int:
            raise QueryGuardError(
                "LIMIT must be a positive integer literal",
                reason_code="INVALID_LIMIT",
            )

        requested = int(lim_expr.this)
        if requested <= 0:
            raise QueryGuardError(
                "LIMIT must be a positive integer",
                reason_code="INVALID_LIMIT",
            )

        if requested > max_rows:
            target.set("limit", exp.Limit(expression=exp.Literal.number(max_rows)))
            warnings.append(f"Requested LIMIT {requested} exceeded max_rows; capped to {max_rows}")
            return max_rows

        return requested
