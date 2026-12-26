"""Contracts for LLM Egress DLP sanitization and blocking."""

from __future__ import annotations

from typing import Any, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, Field

from app.core.errors import ForbiddenError

DlpLevel = Literal["L1", "L2", "L3"]


class EgressBlockedError(ForbiddenError):
    """Raised when an outbound LLM payload violates enterprise DLP policy."""

    default_code = "LLM_EGRESS_BLOCKED"

    def __init__(
        self,
        detail: str,
        *,
        dlp_level: DlpLevel = "L1",
        matched_rules: list[str] | None = None,
    ) -> None:
        super().__init__(detail, code=self.default_code)
        self.dlp_level = dlp_level
        self.matched_rules = matched_rules or []


class SanitizedEgressPayload(BaseModel):
    """Approved, redacted payload cleared to leave the private network."""

    provider: str
    model_name: str
    dlp_level: DlpLevel
    payload_sha256: str = Field(min_length=64, max_length=64)
    sanitized_messages: list[dict[str, Any]]
    matched_rules: list[str] = Field(default_factory=list)
    redaction_count: int = Field(default=0, ge=0)
    placeholder_counts: dict[str, int] = Field(default_factory=dict)
    redaction_summary: str = "PASSED"


@runtime_checkable
class EgressDLP(Protocol):
    """Protocol implemented by the internal LLM Egress DLP scanner/redactor."""

    def sanitize_and_authorize(
        self,
        *,
        provider: str,
        model_name: str,
        messages: list[dict[str, Any]],
        dlp_level: DlpLevel = "L1",
        metadata: dict[str, Any] | None = None,
    ) -> SanitizedEgressPayload:
        """Inspect outbound messages, redact allowed PII, or raise EgressBlockedError."""
        ...
