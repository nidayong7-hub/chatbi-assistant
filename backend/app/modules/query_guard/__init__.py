"""sqlglot AST security gateway package."""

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
from app.modules.query_guard.guardrail import SqlGlotQueryGuardrail
from app.modules.query_guard.rules import normalize_dialect

__all__ = [
    "CLSAction",
    "CLSRule",
    "DatasetGuardConfig",
    "GuardedQueryResult",
    "QueryGuardError",
    "QueryGuardrail",
    "RLSPredicateRule",
    "SqlGlotQueryGuardrail",
    "UserSecurityContext",
    "normalize_dialect",
]
