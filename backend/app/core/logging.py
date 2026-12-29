"""Structured JSON logging with automatic redaction of secrets and DSNs."""

from __future__ import annotations

import json
import logging
import re
import sys
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

REDACTED = "[REDACTED]"

_request_id_ctx: ContextVar[str] = ContextVar("request_id", default="-")
_tenant_id_ctx: ContextVar[str] = ContextVar("tenant_id", default="-")

_SENSITIVE_KEY_PARTS = (
    "password",
    "passwd",
    "secret",
    "token",
    "authorization",
    "api_key",
    "apikey",
    "dsn",
    "connection_string",
    "credential",
    "cookie",
    "private_key",
    "master_key",
)

_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # Bearer tokens
    (re.compile(r"(?i)(Bearer\s+)[A-Za-z0-9\-._~+/]+=*"), r"\1[REDACTED]"),
    # Database / Redis / HTTP connection strings with embedded user:pass
    (
        re.compile(r"(?i)([a-z][a-z0-9+.\-]*://)([^:/\s]+):([^@/\s]+)@"),
        r"\1\2:[REDACTED]@",
    ),
    # Key=value or key: value secrets in free-form strings
    (
        re.compile(
            r"(?i)(password|passwd|secret|access_token|refresh_token|"
            r"api_key|token|credentials_master_key)"
            r'(\s*[:=]\s*)(?:"[^"]*"|\'[^\']*\'|[^\s,;}\]]+)'
        ),
        r"\1\2[REDACTED]",
    ),
    # OpenAI-style API keys
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{16,}\b"), REDACTED),
    # SQL credential literals (PASSWORD '...', IDENTIFIED BY '...')
    (
        re.compile(r"(?i)(\b(?:identified\s+by|password|secret)\s+)('(?:''|[^'])*'|\"[^\"]*\")"),
        r"\1'[REDACTED]'",
    ),
    # Common PII literals in error/audit summaries (mainland phone & 18-digit ID)
    (re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"), "[PHONE]"),
    (
        re.compile(
            r"(?<!\d)[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx](?!\d)"
        ),
        "[ID_CARD]",
    ),
)

_STANDARD_RECORD_ATTRS = frozenset(
    {
        "name",
        "msg",
        "args",
        "levelname",
        "levelno",
        "pathname",
        "filename",
        "module",
        "exc_info",
        "exc_text",
        "stack_info",
        "lineno",
        "funcName",
        "created",
        "msecs",
        "relativeCreated",
        "thread",
        "threadName",
        "processName",
        "process",
        "message",
        "taskName",
    }
)


def set_request_id(request_id: str) -> None:
    """Bind current request ID to the active async context."""
    _request_id_ctx.set(request_id)


def get_request_id() -> str:
    """Return current request ID or '-' outside a request context."""
    return _request_id_ctx.get()


def set_tenant_id(tenant_id: str) -> None:
    """Bind current effective tenant ID to the active async context."""
    _tenant_id_ctx.set(tenant_id)


def get_tenant_id() -> str:
    """Return current effective tenant ID or '-' outside an authenticated context."""
    return _tenant_id_ctx.get()


def redact_text(value: str) -> str:
    """Scrub secret values, bearer tokens, and DSN passwords from text."""
    result = value
    for pattern, replacement in _PATTERNS:
        result = pattern.sub(replacement, result)
    return result


def _is_sensitive_key(key: str) -> bool:
    lowered = key.lower()
    return any(part in lowered for part in _SENSITIVE_KEY_PARTS)


def redact_value(value: Any, *, _depth: int = 0) -> Any:
    """Recursively redact sensitive fields in dicts/lists/tuples/strings."""
    if _depth > 8:
        return "[TRUNCATED]"
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, dict):
        return {
            str(k): REDACTED if _is_sensitive_key(str(k)) else redact_value(v, _depth=_depth + 1)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [redact_value(item, _depth=_depth + 1) for item in value]
    if isinstance(value, tuple):
        return [redact_value(item, _depth=_depth + 1) for item in value]
    return value


class SensitiveDataFilter(logging.Filter):
    """Logging filter that scrubs secrets from log messages and args."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            rendered = record.getMessage()
        except Exception:
            rendered = str(record.msg)
        record.msg = redact_text(rendered)
        record.args = ()
        record.request_id = get_request_id()
        record.tenant_id = get_tenant_id()
        return True


class JsonLogFormatter(logging.Formatter):
    """Emit structured single-line JSON log entries."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "request_id": getattr(record, "request_id", get_request_id()),
            "tenant_id": getattr(record, "tenant_id", get_tenant_id()),
            "message": redact_text(record.getMessage()),
        }

        extras: dict[str, Any] = {}
        for key, val in record.__dict__.items():
            if (
                key in _STANDARD_RECORD_ATTRS
                or key in {"request_id", "tenant_id"}
                or key.startswith("_")
            ):
                continue
            extras[key] = REDACTED if _is_sensitive_key(key) else redact_value(val)
        if extras:
            payload["extra"] = extras

        if record.exc_info:
            payload["exception"] = redact_text(self.formatException(record.exc_info))

        return json.dumps(payload, ensure_ascii=False, default=str)


def configure_logging(level: str = "INFO") -> None:
    """Configure root logger with JSON formatting and sensitive-data redaction."""
    root = logging.getLogger()
    root.setLevel(level.upper())

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonLogFormatter())
    handler.addFilter(SensitiveDataFilter())

    root.handlers.clear()
    root.addHandler(handler)
