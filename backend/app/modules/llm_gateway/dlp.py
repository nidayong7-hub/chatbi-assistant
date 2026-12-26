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
# Zero-width & full-width normalization (defeats obfuscated PII bypasses)
# ---------------------------------------------------------------------------
_ZERO_WIDTH_CHARS: frozenset[str] = frozenset(
    {"\u200b", "\u200c", "\u200d", "\u200e", "\u200f", "\u2060", "\ufeff", "\u00ad"}
)

# Map full-width digits and ASCII punctuation (U+FF01..U+FF5E -> U+0021..U+007E, U+3000 -> space)
_FULLWIDTH_OFFSET = 0xFEE0


def _normalize_char(ch: str) -> str:
    code = ord(ch)
    if 0xFF01 <= code <= 0xFF5E:
        return chr(code - _FULLWIDTH_OFFSET)
    if code == 0x3000:
        return " "
    return ch


def _normalize_with_span_map(text: str) -> tuple[str, list[tuple[int, int]]]:
    """Strip zero-width chars and fold full-width ASCII while tracking original indices."""
    norm_chars: list[str] = []
    spans: list[tuple[int, int]] = []
    for idx, ch in enumerate(text):
        if ch in _ZERO_WIDTH_CHARS:
            continue
        norm_chars.append(_normalize_char(ch))
        spans.append((idx, idx + 1))
    return "".join(norm_chars), spans


def _normalize_plain(text: str) -> str:
    return "".join(_normalize_char(ch) for ch in text if ch not in _ZERO_WIDTH_CHARS)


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
    r"(?:jdbc:)?\b(?:postgres(?:ql)?|mysql|mariadb|mongodb(?:\+srv)?|redis(?:s)?|"
    r"clickhouse|mssql|sqlserver|oracle|snowflake|starrocks|doris)(?:\+\w+)?://[^\s\"'<>)\]}]+",
    re.IGNORECASE,
)
_BEARER_RE = re.compile(r"\bBearer\s+[A-Za-z0-9._\-~+/]+=*", re.IGNORECASE)
_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_\-]{6,}\.eyJ[A-Za-z0-9_\-]{6,}\.[A-Za-z0-9_\-]{6,}\b")
_API_KEY_RE = re.compile(
    r"\b(?:sk-(?:ant-|proj-)?[A-Za-z0-9_\-]{12,}|"
    r"AKIA[0-9A-Z]{16}|"
    r"ASIA[0-9A-Z]{16}|"
    r"ghp_[A-Za-z0-9]{20,}|"
    r"glpat-[A-Za-z0-9_\-]{12,}|"
    r"xox[baprs]-[A-Za-z0-9\-]{10,})\b"
)
_KV_SECRET_RE = re.compile(
    r"(?i)(?P<prefix>\b(?:password|passwd|pwd|secret|api[_-]?key|access[_-]?token|"
    r"refresh[_-]?token|client[_-]?secret|dsn|auth[_-]?token|token|private[_-]?key|"
    r"db[_-]?password|aws[_-]?secret[_-]?access[_-]?key|aws[_-]?access[_-]?key[_-]?id|"
    r"aws[_-]?session[_-]?token)\b\s*[:=]\s*)"
    r"(?P<quote>['\"]?)(?P<value>[^\s'\",;}]+)(?P=quote)"
)

# PII patterns run on zero-width-stripped, full-width-folded text!
_CN_ID_CARD_RE = re.compile(
    r"(?<!\d)[1-9]\d{5}[\-\s]?(?:19|20)\d{2}[\-\s]?(?:0[1-9]|1[0-2])[\-\s]?"
    r"(?:0[1-9]|[12]\d|3[01])[\-\s]?\d{3}[\dXx](?!\d)"
)
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")
_OBFUSCATED_EMAIL_RE = re.compile(
    r"\b[A-Za-z0-9._%+\-]+"
    r"(?:\s*(?:@|\[at\]|\(at\))\s*)"
    r"[A-Za-z0-9.\-]+"
    r"(?:\s*(?:\.|\[dot\]|\(dot\))\s*)"
    r"[A-Za-z]{2,}\b",
    re.IGNORECASE,
)
_CN_PHONE_RE = re.compile(r"(?<!\d)(?:\+?86[\-\s.]?)?1[3-9](?:[\-\s.]?\d){9}(?!\d)")
_BANK_CARD_RE = re.compile(r"(?<!\d)(?:4|5|6|3)(?:[\-\s]?\d){15,18}(?!\d)")
_IPV6_RE = re.compile(
    r"(?<![0-9a-fA-F:])(?:"
    r"(?:[0-9a-fA-F]{1,4}:){7}[0-9a-fA-F]{1,4}|"
    r"(?:[0-9a-fA-F]{1,4}:){1,7}:|"
    r"(?:[0-9a-fA-F]{1,4}:){1,6}:[0-9a-fA-F]{1,4}|"
    r"(?:[0-9a-fA-F]{1,4}:){1,5}(?::[0-9a-fA-F]{1,4}){1,2}|"
    r"(?:[0-9a-fA-F]{1,4}:){1,4}(?::[0-9a-fA-F]{1,4}){1,3}|"
    r"(?:[0-9a-fA-F]{1,4}:){1,3}(?::[0-9a-fA-F]{1,4}){1,4}|"
    r"(?:[0-9a-fA-F]{1,4}:){1,2}(?::[0-9a-fA-F]{1,4}){1,5}|"
    r"[0-9a-fA-F]{1,4}:(?:(?::[0-9a-fA-F]{1,4}){1,6})|"
    r"::(?:[fF]{4}(?::0{1,4})?:)?(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}"
    r"(?:25[0-5]|2[0-4]\d|1?\d?\d)|"
    r"::(?:[0-9a-fA-F]{1,4}:){0,5}[0-9a-fA-F]{1,4}|"
    r"::1"
    r")(?![0-9a-fA-F:])"
)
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
    ("jwt", _JWT_RE),
    ("api_key", _API_KEY_RE),
)

_PII_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("id_card", _CN_ID_CARD_RE),
    ("bank_card", _BANK_CARD_RE),
    ("email", _EMAIL_RE),
    ("obfuscated_email", _OBFUSCATED_EMAIL_RE),
    ("phone", _CN_PHONE_RE),
    ("ipv6", _IPV6_RE),
    ("ipv4", _IPV4_RE),
    ("internal_host", _INTERNAL_HOST_RE),
)

# Record-level PII / unique-identifier keys forbidden even inside L2/L3 summaries
_RECORD_PII_KEYS: frozenset[str] = frozenset(
    {
        "order_id",
        "user_id",
        "customer_id",
        "member_id",
        "buyer_id",
        "account_id",
        "transaction_id",
        "txn_id",
        "phone",
        "mobile",
        "tel",
        "email",
        "id_card",
        "identity_no",
        "bank_card",
        "card_no",
        "salary",
        "address",
        "home_address",
        "customer_phone",
        "customer_name",
        "real_name",
        # Chinese PII / record-identifier keys
        "姓名",
        "真实姓名",
        "客户姓名",
        "用户名",
        "联系人",
        "手机",
        "手机号",
        "电话",
        "联系电话",
        "邮箱",
        "电子邮箱",
        "身份证",
        "身份证号",
        "银行卡",
        "银行卡号",
        "卡号",
        "地址",
        "收货地址",
        "家庭住址",
        "订单号",
        "订单编号",
        "用户id",
        "客户id",
        "会员id",
        "工号",
        "薪资",
        "工资",
    }
)

_ROW_INDICATOR_KEYS: frozenset[str] = _RECORD_PII_KEYS | frozenset(
    {
        "gmv",
        "gmv_amount",
        "net_rev",
        "net_revenue",
        "amount",
        "price",
        "refund_amount",
        "pay_date",
        "order_date",
        "created_at",
        "order_status",
        # Chinese business detail keys
        "城市",
        "大区",
        "门店",
        "金额",
        "消费金额",
        "支付金额",
        "成交金额",
        "退款金额",
        "订单金额",
        "实付金额",
        "单价",
        "总价",
        "营收",
        "净营收",
        "日期",
        "支付日期",
        "下单日期",
        "订单状态",
        "品类",
        "商品",
        "数量",
    }
)

_SCHEMA_KEYS: frozenset[str] = frozenset(
    {
        "name",
        "column",
        "type",
        "data_type",
        "role",
        "comment",
        "description",
        "nullable",
    }
)

_JSON_ARRAY_RE = re.compile(r"\[\s*\{.*?\}\s*(?:,\s*\{.*?\}\s*)*\]", re.DOTALL)
_JSON_OBJECT_RE = re.compile(r"\{[^{}]{2,2000}\}")
_CSV_HEADER_TOKEN_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")


def _canonical_sha256(payload: Any) -> str:
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
        "utf-8"
    )
    return hashlib.sha256(encoded).hexdigest()


def _normalize_table_set(values: Any) -> set[str]:
    if not isinstance(values, (list, tuple, set)):
        return set()
    return {str(v).strip().strip('"`').lower() for v in values if str(v).strip()}


def _looks_like_schema_object(item: dict[str, Any]) -> bool:
    keys = {str(k).lower() for k in item}
    return bool(keys) and keys.issubset(_SCHEMA_KEYS)


def _looks_like_schema_list(items: list[dict[str, Any]]) -> bool:
    return bool(items) and all(_looks_like_schema_object(item) for item in items)


def _object_has_record_pii_keys(item: dict[str, Any]) -> bool:
    return bool({str(k).lower() for k in item} & _RECORD_PII_KEYS)


def _object_looks_like_detail_row(item: dict[str, Any]) -> bool:
    if _looks_like_schema_object(item):
        return False
    keys = {str(k).lower() for k in item}
    if keys & _RECORD_PII_KEYS:
        return True
    if len(keys & _ROW_INDICATOR_KEYS) >= 2:
        return True
    # Single row with indicator key + non-type/non-metadata scalar value
    return bool(keys & _ROW_INDICATOR_KEYS) and len(keys) >= 2


def _detect_csv_rows(text: str) -> bool:
    """Detect CSV-formatted business detail rows (header + >=1 row, or >=3 uniform CSV rows)."""
    raw_lines = [line.strip() for line in text.splitlines() if line.strip()]
    if len(raw_lines) < 2:
        return False

    run: list[list[str]] = []
    for line in raw_lines:
        if "," not in line or line.startswith("{") or line.startswith("[") or line.startswith("|"):
            if _is_csv_row_run(run):
                return True
            run = []
            continue
        cells = [c.strip().strip('"').strip("'") for c in line.split(",")]
        if len(cells) >= 2:
            if run and len(cells) != len(run[-1]):
                if _is_csv_row_run(run):
                    return True
                run = [cells]
            else:
                run.append(cells)
        else:
            if _is_csv_row_run(run):
                return True
            run = []
    return _is_csv_row_run(run)


def _is_csv_row_run(run: list[list[str]]) -> bool:
    if len(run) < 2:
        return False
    header = run[0]
    col_count = len(header)
    if col_count < 2:
        return False
    header_lower = {c.lower() for c in header}
    if (
        all(_CSV_HEADER_TOKEN_RE.match(c) for c in header)
        and (header_lower & _ROW_INDICATOR_KEYS)
        and len(run) >= 2
    ):
        return True
    # Three or more rows with >= 3 uniform comma-separated columns and non-empty cells
    return (
        col_count >= 3
        and len(run) >= 3
        and all(all(cell != "" for cell in row) for row in run)
        and bool(header_lower & _ROW_INDICATOR_KEYS or any(c.isdigit() for c in run[1]))
    )


def _detect_raw_rows_in_text(text: str, *, allow_aggregated: bool = False) -> bool:
    """Detect business detail rows in JSON arrays, single JSON objects, JSONL, CSV, or MD."""
    # 1. JSON arrays of objects (including single-element arrays)
    for match in _JSON_ARRAY_RE.finditer(text):
        snippet = match.group(0)
        try:
            parsed = json.loads(snippet)
        except json.JSONDecodeError:
            continue
        if (
            isinstance(parsed, list)
            and parsed
            and all(isinstance(row, dict) for row in parsed)
            and not _looks_like_schema_list(parsed)
        ):
            if allow_aggregated:
                # Even in L2/L3 aggregated summaries, record-level PII/unique IDs are forbidden
                if any(_object_has_record_pii_keys(row) for row in parsed):
                    return True
                continue
            all_keys = {str(k).lower() for row in parsed for k in row}
            if all_keys & _ROW_INDICATOR_KEYS or len(parsed) >= 3:
                return True

    # 2. Single-row JSON objects & JSONL
    json_objs_on_lines: list[dict[str, Any]] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not (stripped.startswith("{") and stripped.endswith("}")):
            if len(json_objs_on_lines) >= 2 and not _looks_like_schema_list(json_objs_on_lines):
                if allow_aggregated:
                    if any(_object_has_record_pii_keys(obj) for obj in json_objs_on_lines):
                        return True
                else:
                    return True
            json_objs_on_lines = []
            continue
        try:
            obj = json.loads(stripped)
        except json.JSONDecodeError:
            json_objs_on_lines = []
            continue
        if isinstance(obj, dict):
            json_objs_on_lines.append(obj)
            if allow_aggregated and _object_has_record_pii_keys(obj):
                return True
            if not allow_aggregated and _object_looks_like_detail_row(obj):
                return True
    if len(json_objs_on_lines) >= 2 and not _looks_like_schema_list(json_objs_on_lines):
        if allow_aggregated:
            if any(_object_has_record_pii_keys(obj) for obj in json_objs_on_lines):
                return True
        else:
            return True

    # 3. Embedded single JSON object inside prose (e.g. "明细: {\"order_id\":\"O1\",\"amount\":9}")
    for match in _JSON_OBJECT_RE.finditer(text):
        snippet = match.group(0)
        try:
            obj = json.loads(snippet)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            if allow_aggregated and _object_has_record_pii_keys(obj):
                return True
            if not allow_aggregated and _object_looks_like_detail_row(obj):
                return True

    # 4. CSV rows
    if _detect_csv_rows(text):
        if not allow_aggregated:
            return True
        # Check header for record-level PII keys even when aggregated
        for line in text.splitlines():
            tokens = {t.strip().strip('"').lower() for t in line.split(",")}
            if tokens & _RECORD_PII_KEYS:
                return True

    # 5. Markdown table with header + separator + >= 1 data row
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    pipe_run = 0
    has_sep = False
    header_tokens: set[str] = set()
    for line in lines:
        if line.startswith("|") and line.endswith("|") and line.count("|") >= 3:
            if pipe_run == 0:
                header_tokens = {c.strip().lower() for c in line.strip("|").split("|")}
            pipe_run += 1
            if re.fullmatch(r"\|[\s:|\-]+\|", line):
                has_sep = True
            if has_sep and pipe_run >= 3:
                if not allow_aggregated:
                    return True
                if header_tokens & _RECORD_PII_KEYS:
                    return True
        else:
            pipe_run = 0
            has_sep = False
            header_tokens = set()
    return False


def _replace_normalized_pattern(
    text: str,
    pattern: re.Pattern[str],
    placeholder_fn: Any,
    category: str,
) -> str:
    """Match pattern on zero-width-stripped + full-width-folded text, replace spans in orig."""
    norm, spans = _normalize_with_span_map(text)
    if not norm:
        return text
    matches = list(pattern.finditer(norm))
    if not matches:
        return text

    # Build non-overlapping original-text spans to replace right-to-left
    replacements: list[tuple[int, int, str]] = []
    last_end = -1
    for m in matches:
        n_start, n_end = m.start(), m.end()
        if n_start < last_end or n_start >= len(spans) or n_end - 1 >= len(spans):
            continue
        o_start = spans[n_start][0]
        o_end = spans[n_end - 1][1]
        raw_canonical = m.group(0)
        token = str(placeholder_fn(raw_canonical, category))
        replacements.append((o_start, o_end, token))
        last_end = n_end

    if not replacements:
        return text
    out = text
    for o_start, o_end, token in reversed(replacements):
        out = out[:o_start] + token + out[o_end:]
    return out


def _collect_strings(value: Any, out: list[str]) -> None:
    if isinstance(value, str):
        out.append(value)
    elif isinstance(value, list):
        for item in value:
            _collect_strings(item, out)
    elif isinstance(value, dict):
        for item in value.values():
            _collect_strings(item, out)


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
            no_egress_bare = {nt.split(".")[-1] for nt in no_egress_tables}
            overlap = sorted(
                t
                for t in referenced_tables
                if t in no_egress_tables or t.split(".")[-1] in no_egress_bare
            )
            if overlap:
                raise EgressBlockedError(
                    "Outbound LLM call blocked: references no_egress table(s)",
                    dlp_level=dlp_level,
                    matched_rules=["NO_EGRESS_TABLE_BLOCKED"],
                )

    def _check_raw_rows_metadata(self, metadata: dict[str, Any], dlp_level: DlpLevel) -> bool:
        """Strictly forbid raw business detail rows across ALL DLP levels (including L3).

        Returns True only when metadata explicitly marks an aggregated summary under L2/L3.
        """
        has_raw = any(
            bool(metadata.get(k))
            for k in ("contains_raw_rows", "has_detail_rows", "row_data_present", "raw_rows")
        )
        if has_raw:
            raise EgressBlockedError(
                "Raw business detail rows are strictly forbidden from leaving the network "
                "(no L3 exception)",
                dlp_level=dlp_level,
                matched_rules=["RAW_DETAIL_ROWS_BLOCKED"],
            )
        return bool(metadata.get("is_aggregated_summary")) and dlp_level in ("L2", "L3")

    def _redact_string(
        self,
        text: str,
        *,
        value_to_mask: dict[str, str],
        mask_to_value: dict[str, str],
        placeholder_counts: dict[str, int],
        matched_rules: set[str],
        dlp_level: DlpLevel,
        allow_aggregated: bool,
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

        # 2. Hard-block embedded business detail row dumps (NO L3 raw-row exception!)
        if (
            self._block_on_raw_rows
            and not skip_row_detection
            and _detect_raw_rows_in_text(text, allow_aggregated=allow_aggregated)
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

        # 3. Credentials / DSNs / JWTs / API keys / private keys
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

        # 4. PII / Internal Network Identifiers (zero-width + full-width aware!)
        for category, pat in _PII_RULES:
            out = _replace_normalized_pattern(out, pat, _placeholder_for, category)

        # 5. Caller-provided sensitive entity values (e.g. no_egress dimension literals)
        for sensitive in extra_sensitive_values:
            if sensitive and sensitive in out:
                token = _placeholder_for(sensitive, "sensitive_entity")
                out = out.replace(sensitive, token)

        # 6. Defense-in-depth post-scan on normalized text: fail-closed if anything slipped through
        norm_out = _normalize_plain(out)
        for residual_name, residual_pat in (
            ("RESIDUAL_PEM", _PEM_KEY_RE),
            ("RESIDUAL_DSN", _DSN_RE),
            ("RESIDUAL_JWT", _JWT_RE),
            ("RESIDUAL_API_KEY", _API_KEY_RE),
            ("RESIDUAL_EMAIL", _EMAIL_RE),
            ("RESIDUAL_OBFUSCATED_EMAIL", _OBFUSCATED_EMAIL_RE),
            ("RESIDUAL_CN_ID", _CN_ID_CARD_RE),
            ("RESIDUAL_PHONE", _CN_PHONE_RE),
            ("RESIDUAL_IPV6", _IPV6_RE),
        ):
            if residual_pat.search(norm_out):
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
        allow_aggregated: bool,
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
                allow_aggregated=allow_aggregated,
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
                    allow_aggregated=allow_aggregated,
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
                    allow_aggregated=allow_aggregated,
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
        allow_aggregated = self._check_raw_rows_metadata(meta, dlp_level)
        skip_row_detection = meta.get("content_kind") == "schema"

        # Cross-message split detail-row defense: scan concatenated message contents
        # (excluding framing keys like 'role' so adjacent CSV/JSONL/MD rows stay contiguous).
        if self._block_on_raw_rows and not skip_row_detection:
            parts: list[str] = []
            for msg in messages:
                if isinstance(msg, dict) and "content" in msg:
                    _collect_strings(msg["content"], parts)
                else:
                    _collect_strings(msg, parts)
            combined = "\n".join(parts)
            if _detect_raw_rows_in_text(combined, allow_aggregated=allow_aggregated):
                raise EgressBlockedError(
                    "Detected business detail rows across outbound messages "
                    "(blocked under DLP policy)",
                    dlp_level=dlp_level,
                    matched_rules=["RAW_DETAIL_ROWS_BLOCKED"],
                )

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
            allow_aggregated=allow_aggregated,
            skip_row_detection=skip_row_detection,
            extra_sensitive_values=extra_sensitive_values,
        )

        redaction_count = sum(placeholder_counts.values())
        if placeholder_counts:
            parts_summary = ", ".join(f"{k}={v}" for k, v in sorted(placeholder_counts.items()))
            summary = f"REDACTED({parts_summary})"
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
