"""Enterprise Egress DLP scanner, <MASK_n> placeholder redactor, and hard-block policy."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any

from app.modules.llm_gateway.contracts import (
    DlpLevel,
    EgressBlockedError,
    EgressDLP,
    SanitizedEgressPayload,
)

# ---------------------------------------------------------------------------
# Hard-block patterns (raw DB error stack traces & internal engine errors)
# ---------------------------------------------------------------------------
_DB_ERROR_STACK_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("DB_TRACEBACK", re.compile(r"Traceback \(most recent call last\):", re.IGNORECASE)),
    (
        "DB_EXCEPTION_FRAME",
        re.compile(
            r"\b(?:sqlalchemy\.exc|asyncpg\.exceptions|psycopg2?\.errors|"
            r"pymysql\.err|clickhouse_driver\.errors|duckdb\.(?:Error|BinderException|"
            r"CatalogException|ParserException|IOException)|sqlite3\.(?:OperationalError|"
            r"ProgrammingError|IntegrityError))\b",
            re.IGNORECASE,
        ),
    ),
    (
        "DB_PG_ERROR_DETAIL",
        re.compile(
            r"(?:^|\n)\s*(?:FATAL|PANIC):\s+.+|"
            r"ERROR:\s+(?:column|relation|syntax error|permission denied).+(?:\n\s*LINE\s+\d+:)?",
            re.IGNORECASE,
        ),
    ),
    (
        "DB_PY_FILE_LINE",
        re.compile(r'File\s+"[^"]+\.py",\s+line\s+\d+,\s+in\s+\w+'),
    ),
)

# ---------------------------------------------------------------------------
# Placeholder redaction patterns (order matters: most specific first!)
# ---------------------------------------------------------------------------
_PEM_KEY_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?-----END [A-Z0-9 ]*PRIVATE KEY-----",
    re.DOTALL,
)
_DSN_RE = re.compile(
    r"\b(?:postgres(?:ql)?|mysql|mariadb|mongodb(?:\+srv)?|redis(?:s)?|"
    r"clickhouse|mssql|oracle|snowflake|starrocks|doris)(?:\+\w+)?://[^\s\"'<>)\]}]+",
    re.IGNORECASE,
)
_BEARER_RE = re.compile(r"\bBearer\s+[A-Za-z0-9._\-~+/]+=*", re.IGNORECASE)
_API_KEY_RE = re.compile(
    r"\b(?:sk-(?:ant-|proj-)?[A-Za-z0-9_\-]{12,}|AKIA[0-9A-Z]{16}|ghp_[A-Za-z0-9]{20,})\b"
)
_KV_SECRET_RE = re.compile(
    r"(?i)(?P<prefix>\b(?:password|passwd|pwd|secret|api[_-]?key|access[_-]?token|"
    r"refresh[_-]?token|client[_-]?secret|dsn|auth[_-]?token|token|private[_-]?key|"
    r"db[_-]?password)\b\s*[:=]\s*)"
    r"(?P<quote>['\"]?)(?P<value>[^\s'\",;}]+)(?P=quote)"
)
_CN_ID_CARD_RE = re.compile(
    r"(?<!\d)[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx](?!\d)"
)
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")
_CN_PHONE_RE = re.compile(r"(?<!\d)(?:\+?86[\-\s]?)?1[3-9]\d{9}(?!\d)")
_BANK_CARD_RE = re.compile(r"(?<!\d)(?:4|5|6|3)\d{15,18}(?!\d)")
_IPV4_RE = re.compile(
    r"(?<!\d)(?:(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\.){3}"
    r"(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)(?!\d)"
)
_INTERNAL_HOST_RE = re.compile(
    r"\b[a-zA-Z0-9][a-zA-Z0-9\-]*(?:\.[a-zA-Z0-9\-]+)*\."
    r"(?:internal|corp|local|lan|intranet|svc\.cluster\.local)\b",
    re.IGNORECASE,
)

_CREDENTIAL_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("pem_private_key", _PEM_KEY_RE),
    ("dsn", _DSN_RE),
    ("bearer_token", _BEARER_RE),
    ("api_key", _API_KEY_RE),
)

_PII_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("id_card", _CN_ID_CARD_RE),
    ("bank_card", _BANK_CARD_RE),
    ("email", _EMAIL_RE),
    ("phone", _CN_PHONE_RE),
    ("ipv4", _IPV4_RE),
    ("internal_host", _INTERNAL_HOST_RE),
)

_ROW_INDICATOR_KEYS: frozenset[str] = frozenset(
    {
        "order_id",
        "user_id",
        "customer_id",
        "member_id",
        "phone",
        "mobile",
        "email",
        "id_card",
        "bank_card",
        "gmv",
        "gmv_amount",
        "net_rev",
        "net_revenue",
        "amount",
        "price",
        "salary",
        "address",
        "pay_date",
        "order_status",
        "customer_phone",
    }
)

_JSON_ARRAY_RE = re.compile(r"\[\s*\{.*?\}\s*(?:,\s*\{.*?\}\s*)+\]", re.DOTALL)


def _canonical_sha256(payload: Any) -> str:
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
        "utf-8"
    )
    return hashlib.sha256(encoded).hexdigest()


def _normalize_table_set(values: Any) -> set[str]:
    if not isinstance(values, (list, tuple, set)):
        return set()
    return {str(v).strip().strip('"`').lower() for v in values if str(v).strip()}


def _looks_like_schema_list(items: list[dict[str, Any]]) -> bool:
    """Distinguish column schema descriptors from raw business detail rows."""
    schema_keys = {
        "name",
        "column",
        "type",
        "data_type",
        "role",
        "comment",
        "description",
        "nullable",
    }
    for item in items:
        keys = {str(k).lower() for k in item}
        if not keys or not keys.issubset(schema_keys):
            return False
    return True


def _detect_raw_rows_in_text(text: str) -> bool:
    """Heuristically detect serialized business detail row dumps inside outbound text."""
    for match in _JSON_ARRAY_RE.finditer(text):
        snippet = match.group(0)
        try:
            parsed = json.loads(snippet)
        except json.JSONDecodeError:
            continue
        if (
            isinstance(parsed, list)
            and len(parsed) >= 2
            and all(isinstance(row, dict) for row in parsed)
        ):
            if _looks_like_schema_list(parsed):
                continue
            all_keys = {str(k).lower() for row in parsed for k in row}
            if all_keys & _ROW_INDICATOR_KEYS or len(parsed) >= 3:
                return True

    # Markdown table with header + separator + >= 2 data rows
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    pipe_run = 0
    has_sep = False
    for line in lines:
        if line.startswith("|") and line.endswith("|") and line.count("|") >= 3:
            pipe_run += 1
            if re.fullmatch(r"\|[\s:|\-]+\|", line):
                has_sep = True
            if has_sep and pipe_run >= 4:
                return True
        else:
            pipe_run = 0
            has_sep = False
    return False


@dataclass
class DLPRedactionResult:
    """Internal result holding both the audit-safe payload and in-memory mask map."""

    payload: SanitizedEgressPayload
    mask_map: dict[str, str] = field(default_factory=dict, repr=False)

    def unmask_text(self, text: str) -> str:
        """Restore <MASK_n> tokens strictly inside the private network."""
        result = text
        for placeholder, original in self.mask_map.items():
            result = result.replace(placeholder, original)
        return result


class EnterpriseEgressDLP(EgressDLP):
    """Production Egress DLP implementing ADR-002 boundaries and <MASK_n> redaction."""

    def __init__(
        self,
        *,
        block_on_credentials: bool = False,
        block_on_db_stack: bool = True,
        block_on_raw_rows: bool = True,
        extra_no_egress_tables: set[str] | None = None,
    ) -> None:
        self._block_on_credentials = block_on_credentials
        self._block_on_db_stack = block_on_db_stack
        self._block_on_raw_rows = block_on_raw_rows
        self._extra_no_egress_tables = _normalize_table_set(list(extra_no_egress_tables or ()))

    def _check_no_egress_policy(self, metadata: dict[str, Any], dlp_level: DlpLevel) -> None:
        if any(
            bool(metadata.get(flag))
            for flag in ("no_egress", "domain_no_egress", "dataset_no_egress", "table_no_egress")
        ):
            raise EgressBlockedError(
                "Outbound LLM call blocked by no_egress high-sensitivity policy",
                dlp_level=dlp_level,
                matched_rules=["NO_EGRESS_POLICY"],
            )

        no_egress_tables = self._extra_no_egress_tables | _normalize_table_set(
            metadata.get("no_egress_tables")
        )
        referenced_tables = _normalize_table_set(metadata.get("referenced_tables"))
        if no_egress_tables and referenced_tables:
            overlap = sorted(
                t
                for t in referenced_tables
                if t in no_egress_tables
                or t.split(".")[-1] in {nt.split(".")[-1] for nt in no_egress_tables}
            )
            if overlap:
                raise EgressBlockedError(
                    "Outbound LLM call blocked: references no_egress table(s)",
                    dlp_level=dlp_level,
                    matched_rules=["NO_EGRESS_TABLE_BLOCKED"],
                )

    def _check_raw_rows_metadata(self, metadata: dict[str, Any], dlp_level: DlpLevel) -> bool:
        """Return True if aggregated summary data is explicitly approved for this call."""
        is_agg = bool(metadata.get("is_aggregated_summary")) and dlp_level in ("L2", "L3")
        is_approved_l3 = bool(metadata.get("approved_zdr")) and dlp_level == "L3"
        has_raw = any(
            bool(metadata.get(k))
            for k in ("contains_raw_rows", "has_detail_rows", "row_data_present", "raw_rows")
        )
        if has_raw and not is_approved_l3:
            raise EgressBlockedError(
                "Raw business detail rows are strictly forbidden from leaving the network",
                dlp_level=dlp_level,
                matched_rules=["RAW_DETAIL_ROWS_BLOCKED"],
            )
        return is_agg or is_approved_l3

    def _redact_string(
        self,
        text: str,
        *,
        value_to_mask: dict[str, str],
        mask_to_value: dict[str, str],
        placeholder_counts: dict[str, int],
        matched_rules: set[str],
        dlp_level: DlpLevel,
        allow_agg_or_l3: bool,
        skip_row_detection: bool,
        extra_sensitive_values: list[str],
    ) -> str:
        # 1. Hard-block raw DB error stack traces (never leak internals)
        for rule_name, pat in _DB_ERROR_STACK_PATTERNS:
            if pat.search(text):
                if self._block_on_db_stack:
                    raise EgressBlockedError(
                        "Raw database error stack trace is forbidden from leaving the network",
                        dlp_level=dlp_level,
                        matched_rules=["RAW_DB_ERROR_STACK_BLOCKED", rule_name],
                    )
                matched_rules.add(rule_name)

        # 2. Hard-block embedded business detail row dumps
        if (
            self._block_on_raw_rows
            and not allow_agg_or_l3
            and not skip_row_detection
            and _detect_raw_rows_in_text(text)
        ):
            raise EgressBlockedError(
                "Detected business detail rows in outbound payload (blocked under DLP policy)",
                dlp_level=dlp_level,
                matched_rules=["RAW_DETAIL_ROWS_BLOCKED"],
            )

        def _placeholder_for(raw: str, category: str) -> str:
            existing = value_to_mask.get(raw)
            if existing is not None:
                return existing
            token = f"<MASK_{len(value_to_mask) + 1}>"
            value_to_mask[raw] = token
            mask_to_value[token] = raw
            placeholder_counts[category] = placeholder_counts.get(category, 0) + 1
            matched_rules.add(f"REDACT_{category.upper()}")
            return token

        out = text

        # 3. Credentials / DSNs / API keys / private keys
        for category, pat in _CREDENTIAL_RULES:
            if pat.search(out):
                if self._block_on_credentials:
                    raise EgressBlockedError(
                        f"Credential or connection secret ({category}) blocked from egress",
                        dlp_level=dlp_level,
                        matched_rules=["CREDENTIAL_EGRESS_BLOCKED", category.upper()],
                    )

                def _cred_replace(match: re.Match[str], cat: str = category) -> str:
                    return _placeholder_for(match.group(0), cat)

                out = pat.sub(_cred_replace, out)

        if _KV_SECRET_RE.search(out):
            if self._block_on_credentials:
                raise EgressBlockedError(
                    "Inline secret assignment blocked from egress",
                    dlp_level=dlp_level,
                    matched_rules=["CREDENTIAL_EGRESS_BLOCKED", "KV_SECRET"],
                )

            def _kv_replace(match: re.Match[str]) -> str:
                raw_val = match.group("value")
                if raw_val.startswith("<MASK_") and raw_val.endswith(">"):
                    return match.group(0)
                token = _placeholder_for(raw_val, "secret_value")
                return f"{match.group('prefix')}{match.group('quote')}{token}{match.group('quote')}"

            out = _KV_SECRET_RE.sub(_kv_replace, out)

        # 4. PII / Internal Network Identifiers
        for category, pat in _PII_RULES:

            def _pii_replace(match: re.Match[str], cat: str = category) -> str:
                return _placeholder_for(match.group(0), cat)

            out = pat.sub(_pii_replace, out)

        # 5. Caller-provided sensitive entity values (e.g. no_egress dimension literals)
        for sensitive in extra_sensitive_values:
            if sensitive and sensitive in out:
                token = _placeholder_for(sensitive, "sensitive_entity")
                out = out.replace(sensitive, token)

        # 6. Defense-in-depth post-scan: fail-closed if anything slipped through
        for residual_name, residual_pat in (
            ("RESIDUAL_PEM", _PEM_KEY_RE),
            ("RESIDUAL_DSN", _DSN_RE),
            ("RESIDUAL_EMAIL", _EMAIL_RE),
            ("RESIDUAL_CN_ID", _CN_ID_CARD_RE),
            ("RESIDUAL_PHONE", _CN_PHONE_RE),
        ):
            if residual_pat.search(out):
                raise EgressBlockedError(
                    "Post-redaction verification detected residual sensitive data",
                    dlp_level=dlp_level,
                    matched_rules=["RESIDUAL_SENSITIVE_DATA_BLOCKED", residual_name],
                )

        return out

    def _walk_and_redact(
        self,
        value: Any,
        *,
        value_to_mask: dict[str, str],
        mask_to_value: dict[str, str],
        placeholder_counts: dict[str, int],
        matched_rules: set[str],
        dlp_level: DlpLevel,
        allow_agg_or_l3: bool,
        skip_row_detection: bool,
        extra_sensitive_values: list[str],
    ) -> Any:
        if isinstance(value, str):
            return self._redact_string(
                value,
                value_to_mask=value_to_mask,
                mask_to_value=mask_to_value,
                placeholder_counts=placeholder_counts,
                matched_rules=matched_rules,
                dlp_level=dlp_level,
                allow_agg_or_l3=allow_agg_or_l3,
                skip_row_detection=skip_row_detection,
                extra_sensitive_values=extra_sensitive_values,
            )
        if isinstance(value, list):
            return [
                self._walk_and_redact(
                    item,
                    value_to_mask=value_to_mask,
                    mask_to_value=mask_to_value,
                    placeholder_counts=placeholder_counts,
                    matched_rules=matched_rules,
                    dlp_level=dlp_level,
                    allow_agg_or_l3=allow_agg_or_l3,
                    skip_row_detection=skip_row_detection,
                    extra_sensitive_values=extra_sensitive_values,
                )
                for item in value
            ]
        if isinstance(value, dict):
            return {
                k: self._walk_and_redact(
                    v,
                    value_to_mask=value_to_mask,
                    mask_to_value=mask_to_value,
                    placeholder_counts=placeholder_counts,
                    matched_rules=matched_rules,
                    dlp_level=dlp_level,
                    allow_agg_or_l3=allow_agg_or_l3,
                    skip_row_detection=skip_row_detection,
                    extra_sensitive_values=extra_sensitive_values,
                )
                for k, v in value.items()
            }
        return value

    def sanitize_with_map(
        self,
        *,
        provider: str,
        model_name: str,
        messages: list[dict[str, Any]],
        dlp_level: DlpLevel = "L1",
        metadata: dict[str, Any] | None = None,
    ) -> DLPRedactionResult:
        """Inspect, block violations, redact PII/credentials to <MASK_n>, and return mask map."""
        meta = metadata or {}
        self._check_no_egress_policy(meta, dlp_level)
        allow_agg_or_l3 = self._check_raw_rows_metadata(meta, dlp_level)
        skip_row_detection = meta.get("content_kind") == "schema"
        raw_extra = meta.get("sensitive_values") or meta.get("mask_values") or []
        extra_sensitive_values = sorted(
            {str(v) for v in raw_extra if str(v).strip()},
            key=len,
            reverse=True,
        )

        value_to_mask: dict[str, str] = {}
        mask_to_value: dict[str, str] = {}
        placeholder_counts: dict[str, int] = {}
        matched_rules: set[str] = set()

        sanitized_messages = self._walk_and_redact(
            messages,
            value_to_mask=value_to_mask,
            mask_to_value=mask_to_value,
            placeholder_counts=placeholder_counts,
            matched_rules=matched_rules,
            dlp_level=dlp_level,
            allow_agg_or_l3=allow_agg_or_l3,
            skip_row_detection=skip_row_detection,
            extra_sensitive_values=extra_sensitive_values,
        )

        redaction_count = sum(placeholder_counts.values())
        if placeholder_counts:
            parts = ", ".join(f"{k}={v}" for k, v in sorted(placeholder_counts.items()))
            summary = f"REDACTED({parts})"
        else:
            summary = "PASSED"

        payload = SanitizedEgressPayload(
            provider=provider,
            model_name=model_name,
            dlp_level=dlp_level,
            payload_sha256=_canonical_sha256(sanitized_messages),
            sanitized_messages=sanitized_messages,
            matched_rules=sorted(matched_rules),
            redaction_count=redaction_count,
            placeholder_counts=placeholder_counts,
            redaction_summary=summary,
        )
        return DLPRedactionResult(payload=payload, mask_map=mask_to_value)

    def sanitize_and_authorize(
        self,
        *,
        provider: str,
        model_name: str,
        messages: list[dict[str, Any]],
        dlp_level: DlpLevel = "L1",
        metadata: dict[str, Any] | None = None,
    ) -> SanitizedEgressPayload:
        return self.sanitize_with_map(
            provider=provider,
            model_name=model_name,
            messages=messages,
            dlp_level=dlp_level,
            metadata=metadata,
        ).payload
