"""Domain exceptions for sqlglot AST QueryGuardrail violations."""

from __future__ import annotations

from app.core.errors import ForbiddenError


class QueryGuardError(ForbiddenError):
    """Raised when a SQL statement fails security, governance, or syntax validation."""

    default_code = "SQL_GUARD_BLOCKED"

    def __init__(
        self,
        detail: str,
        *,
        reason_code: str = "SQL_GUARD_BLOCKED",
        code: str = "SQL_GUARD_BLOCKED",
    ) -> None:
        super().__init__(detail, code=code)
        self.reason_code = reason_code
