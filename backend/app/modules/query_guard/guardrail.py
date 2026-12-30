"""sqlglot AST-based QueryGuardrail enforcing read-only, RLS, CLS, and LIMIT."""

from __future__ import annotations

import logging
from typing import Any

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError, TokenError

from app.modules.query_guard.bindings import (
    TableAllowlist,
    alias_ident,
    config_column_key,
    cte_binding,
    name_key,
)
from app.modules.query_guard.columns import check_allowed_columns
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


def _literal_expr(value: Any) -> exp.Expression:
    """Safely convert a Python scalar into a sqlglot AST Literal (never raw SQL)."""
    if isinstance(value, bool):
        return exp.Boolean(this=value)
    if isinstance(value, (int, float)):
        return exp.Literal.number(value)
    return exp.Literal.string(str(value))


def _group_expression(
    groups: list[list[dict[str, Any]]], qualifier: exp.Identifier
) -> exp.Expression:
    """Only server-resolved terms. No SQL text or user-defined operators."""
    if not groups:
        return exp.true()
    return exp.or_(
        *(
            exp.and_(
                *(
                    exp.In(
                        this=exp.Column(
                            this=exp.to_identifier(term["column"], quoted=True),
                            table=qualifier.copy(),
                        ),
                        expressions=[exp.Literal.string(value) for value in term["values"]],
                    )
                    for term in group
                )
            )
            for group in groups
        )
    )


def _build_rls_predicate_ast(
    rule: RLSPredicateRule,
    *,
    table_qualifier: exp.Identifier,
    user_ctx: UserSecurityContext,
    dialect: str,
    warnings: list[str],
) -> exp.Expression | None:
    """Construct a parameterized AST boolean predicate for a single RLS rule."""
    if rule.scope is not None:
        if "mode" in rule.scope:
            mode = rule.scope["mode"]
            if mode == "all_rows":
                return None
            if mode == "empty" or not rule.scope.get("groups"):
                warnings.append(f"RLS policy '{rule.policy_name}': fail-closed 1=0 applied")
                return exp.EQ(this=exp.Literal.number(1), expression=exp.Literal.number(0))
            return _group_expression(rule.scope["groups"], table_qualifier)
        accepted = _group_expression(rule.scope["allow"], table_qualifier)
        if rule.scope["deny"]:
            forbidden = _group_expression(rule.scope["deny"], table_qualifier)
            return exp.and_(accepted, exp.not_(forbidden))
        return accepted
    pred = rule.predicate_json or {}
    bypass_roles = pred.get("bypass_roles")
    if isinstance(bypass_roles, list) and user_ctx.has_any_role([str(r) for r in bypass_roles]):
        return None

    column = str(pred.get("column", "")).strip()
    if not column:
        raise QueryGuardError(
            f"Invalid RLS predicate column configuration in policy {rule.policy_name!r}",
            reason_code="RLS_INVALID_CONFIG",
        )
    try:
        col_ident = sqlglot.parse_one(column, into=exp.Identifier, read=dialect)
    except (ParseError, TokenError, ValueError) as exc:
        raise QueryGuardError(
            f"Invalid RLS predicate column configuration in policy {rule.policy_name!r}",
            reason_code="RLS_INVALID_CONFIG",
        ) from exc
    if not isinstance(col_ident, exp.Identifier) or not IDENTIFIER_RE.match(col_ident.name):
        raise QueryGuardError(
            f"Invalid RLS predicate column configuration in policy {rule.policy_name!r}",
            reason_code="RLS_INVALID_CONFIG",
        )
    if pred.get("column_quoted") is True and not col_ident.quoted:
        col_ident = exp.Identifier(this=col_ident.name, quoted=True)

    op = str(pred.get("op", "eq")).strip().lower()
    col_expr: exp.Expression = exp.Column(
        this=col_ident.copy(),
        table=table_qualifier.copy(),
    )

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


def _protected_projection(
    col: exp.Column, rule: CLSRule, dialect: str, tables: list[tuple[exp.Table, exp.Identifier]]
) -> exp.Expression:
    masked = _build_mask_expr(col, rule, dialect)
    if not rule.conditions:
        return masked
    if len(tables) != 1:
        raise QueryGuardError("Ambiguous CLS source", reason_code="CLS_UNRESOLVED_SOURCE")
    # Conditional protection is only used on a direct base-table projection.
    # Hide before masking, so an overlapping grant cannot reveal a denied cell.
    branches = []
    for level in ("deny", "mask_partial"):
        for c in rule.conditions:
            if c["level"] == level:
                branches.append(
                    exp.If(
                        this=_group_expression(c["groups"], tables[0][1]),
                        true=exp.Null() if level == "deny" else masked.copy(),
                    )
                )
    return exp.Case(ifs=branches, default=exp.Cast(this=col.copy(), to=exp.DataType.build("TEXT")))


def _resolve_effective_cls(cls_rules: list[CLSRule], dialect: str) -> dict[str, CLSRule]:
    """Deduplicate CLS rules per column using fail-closed highest severity."""
    effective: dict[str, CLSRule] = {}
    for rule in cls_rules:
        col_key = config_column_key(rule.column_name, dialect)
        if not col_key:
            continue
        existing = effective.get(col_key)
        if existing is None or _CLS_SEVERITY[rule.action] >= _CLS_SEVERITY[existing.action]:
            effective[col_key] = rule
    return effective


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
            allowlist = TableAllowlist(dataset_cfg.allowed_tables, target_dialect)
            bindings = allowlist.check(root, qualify=True)
            if dataset_cfg.single_table_only:
                physical = [binding for binding in bindings if binding.cte_index is None]
                if len(physical) != 1 or root.find(exp.Join) is not None:
                    raise QueryGuardError(
                        "Exactly one base table is required", reason_code="SINGLE_TABLE_REQUIRED"
                    )
                if any(not isinstance(s.parent, exp.Count) for s in root.find_all(exp.Star)):
                    raise QueryGuardError(
                        "Explicit projections required", reason_code="CLS_WILDCARD_BLOCKED"
                    )
            check_allowed_columns(root, dataset_cfg.allowed_columns, target_dialect)

            # 4. CLS column governance (deny / wildcard block / masking rewrite)
            effective_cls = _resolve_effective_cls(dataset_cfg.cls_rules, target_dialect)
            applied_cls_columns = self._apply_cls_governance(root, effective_cls, target_dialect)

            # 5. RLS row-level predicate injection (every SELECT referencing base tables)
            applied_rls_policies = self._apply_rls_predicates(
                root,
                rls_rules=dataset_cfg.rls_rules,
                user_ctx=user_ctx,
                dialect=target_dialect,
                warnings=warnings,
            )

            # 6. LIMIT & OFFSET guardrails
            enforced_limit = self._enforce_limit_and_offset(
                root,
                max_rows=min(dataset_cfg.max_rows, HARD_MAX_ROWS),
                warnings=warnings,
            )

            guarded_sql = root.sql(
                dialect=target_dialect, pretty=False, unsupported_level=sqlglot.ErrorLevel.RAISE
            )
            emitted = sqlglot.parse_one(guarded_sql, read=target_dialect)
            if allowlist.check(emitted, qualify=False) != bindings:
                raise QueryGuardError(
                    "Emitted SQL changed table identity", reason_code="TABLE_IDENTITY_CHANGED"
                )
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
            referenced_tables=sorted(
                {
                    allowlist.tables[b.name].sql(dialect=target_dialect)
                    for b in bindings
                    if b.cte_index is None
                }
            ),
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
            col_name = name_key(col.this, target_dialect)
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
            direct_tables = self._direct_base_tables_in_select(select, target_dialect)
            if not direct_tables:
                # Still mark bare columns referencing CTE masked outputs as handled
                for proj in select.expressions:
                    inner = proj.this if isinstance(proj, exp.Alias) else proj
                    if (
                        isinstance(inner, exp.Column)
                        and name_key(inner.this, target_dialect) in masked_rules
                    ):
                        handled_col_ids.add(id(inner))
                continue

            new_expressions: list[exp.Expression] = []
            for proj in select.expressions:
                if isinstance(proj, exp.Alias) and isinstance(proj.this, exp.Column):
                    col_name = name_key(proj.this.this, target_dialect)
                    if col_name in masked_rules:
                        rule = masked_rules[col_name]
                        mask_expr = _protected_projection(
                            proj.this, rule, target_dialect, direct_tables
                        )
                        applied.add(col_name)
                        proj.set("this", mask_expr)
                        for inner_col in mask_expr.find_all(exp.Column):
                            handled_col_ids.add(id(inner_col))
                        new_expressions.append(proj)
                        continue
                elif isinstance(proj, exp.Column):
                    col_name = name_key(proj.this, target_dialect)
                    if col_name in masked_rules:
                        rule = masked_rules[col_name]
                        mask_expr = _protected_projection(proj, rule, target_dialect, direct_tables)
                        applied.add(col_name)
                        for inner_col in mask_expr.find_all(exp.Column):
                            handled_col_ids.add(id(inner_col))
                        alias_expr = exp.Alias(
                            this=mask_expr,
                            alias=proj.this.copy(),
                        )
                        new_expressions.append(alias_expr)
                        continue
                new_expressions.append(proj)
            select.set("expressions", new_expressions)

        # Ensure no masked column remains in WHERE/HAVING/ORDER/CASE/expressions
        for col in root.find_all(exp.Column):
            if id(col) in handled_col_ids:
                continue
            col_name = name_key(col.this, target_dialect)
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
        dialect: str,
    ) -> list[tuple[exp.Table, exp.Identifier]]:
        tables: list[tuple[exp.Table, exp.Identifier]] = []
        from_clause = select.args.get("from_") or select.args.get("from")
        sources = [from_clause] if from_clause is not None else []
        for source in [*sources, *(select.args.get("joins") or [])]:
            table = source.this
            if isinstance(table, exp.Table) and cte_binding(table, dialect) is None:
                qualifier = alias_ident(table)
                if qualifier is not None:
                    tables.append((table, qualifier))
        return tables

    def _apply_rls_predicates(
        self,
        root: exp.Expression,
        *,
        rls_rules: list[RLSPredicateRule],
        user_ctx: UserSecurityContext,
        dialect: str,
        warnings: list[str],
    ) -> list[str]:
        if not rls_rules:
            return []

        applied_policies: list[str] = []
        bound: set[int] = set()

        for select in root.find_all(exp.Select):
            direct_tables = self._direct_base_tables_in_select(select, dialect)
            if not direct_tables:
                continue

            for table, qualifier in direct_tables:
                alias = table.args.get("alias")
                if isinstance(alias, exp.TableAlias) and alias.columns:
                    raise QueryGuardError(
                        "Cannot bind a policy to renamed base columns",
                        reason_code="RLS_UNRESOLVED_SOURCE",
                    )
                bound.add(id(table))
                for rule in rls_rules:
                    predicate = _build_rls_predicate_ast(
                        rule,
                        table_qualifier=qualifier,
                        user_ctx=user_ctx,
                        dialect=dialect,
                        warnings=warnings,
                    )
                    if predicate is None:
                        continue
                    select.where(predicate, append=True, copy=False)
                    if rule.policy_name not in applied_policies:
                        applied_policies.append(rule.policy_name)

        if any(
            id(t) not in bound and cte_binding(t, dialect) is None for t in root.find_all(exp.Table)
        ):
            raise QueryGuardError(
                "Cannot locate physical source for RLS", reason_code="RLS_UNRESOLVED_SOURCE"
            )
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
