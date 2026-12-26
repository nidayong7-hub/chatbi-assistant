"""Safe CSV and XLSX parsing, header cleaning, and column type inference."""

from __future__ import annotations

import csv
import io
import re
import zipfile
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Literal
from xml.etree import ElementTree as ET

from app.core.errors import BadRequestError

SqlColumnType = Literal["VARCHAR", "DATE", "DECIMAL(18,2)", "DOUBLE", "INTEGER"]
SemanticRole = Literal["维度", "指标", "时间字段"]

MAX_XLSX_ENTRIES = 200
MAX_XLSX_UNCOMPRESSED_BYTES = 200 * 1024 * 1024  # 200 MB zip-bomb cap
MAX_XLSX_COMPRESSION_RATIO = 100
MAX_XLSX_ROWS = 200_000
MAX_XLSX_COLS = 256
MAX_XLSX_TOTAL_CELLS = 500_000
MAX_CSV_ROWS = 200_000
MAX_CSV_COLS = 256
MAX_SAMPLE_ROWS_FOR_INFERENCE = 500

_XML_FORBIDDEN_DECL_RE = re.compile(rb"(?i)<!\s*(DOCTYPE|ENTITY)")
_CELL_REF_COL_RE = re.compile(r"^([A-Z]+)")
_CURRENCY_RE = re.compile(r"^[¥$€£￥]\s*")
_PERCENT_RE = re.compile(r"^-?\d+(?:,\d{3})*(?:\.\d+)?%$")
_INT_RE = re.compile(r"^-?\d+$")
_NUM_RE = re.compile(r"^-?\d+(?:\.\d+)?$")
_DATE_RE = re.compile(r"^\d{4}[-/]\d{1,2}[-/]\d{1,2}(?:[ T]\d{1,2}:\d{2}(?::\d{2})?)?$")
_NON_IDENT_RE = re.compile(r"[^a-zA-Z0-9_]+")
_TIME_NAME_HINT_RE = re.compile(r"(?i)(date|time|dt|month|year|day|日期|时间|月份|年份)")
_METRIC_NAME_HINT_RE = re.compile(
    r"(?i)(amt|amount|gmv|rev|revenue|sales|price|cost|cnt|count|qty|rate|pct|ratio|"
    r"金额|销售额|成交|利润|成本|数量|退单|折扣|占比|率)"
)
_STRING_ID_NAME_HINT_RE = re.compile(
    r"(?i)(phone|mobile|tel|id_card|idcard|card_no|ssn|zip|postal|code|sku|barcode|"
    r"手机|电话|身份证|邮编|编码|编号|卡号|单号)"
)
_INT32_MIN = -2_147_483_648
_INT32_MAX = 2_147_483_647


@dataclass(slots=True)
class InferredColumn:
    raw: str
    clean: str
    sql_type: SqlColumnType
    role: SemanticRole
    sample: str


@dataclass(slots=True)
class ParsedTable:
    headers: list[InferredColumn]
    rows: list[list[str | None]]
    sample_rows: list[list[str]]
    skipped_rows: int


def sanitize_identifier(raw: str, fallback: str) -> str:
    """Convert an arbitrary header or filename into a safe lowercase SQL identifier."""
    cleaned = raw.strip().lower()
    cleaned = _NON_IDENT_RE.sub("_", cleaned).strip("_")
    cleaned = re.sub(r"_+", "_", cleaned)
    if not cleaned:
        cleaned = fallback
    if cleaned[0].isdigit():
        cleaned = f"c_{cleaned}"
    return cleaned[:64]


def _clean_headers(raw_headers: list[str]) -> list[tuple[str, str]]:
    """Return list of (original_header, unique_clean_identifier)."""
    seen: dict[str, int] = {}
    result: list[tuple[str, str]] = []
    for idx, raw in enumerate(raw_headers):
        orig = " ".join(str(raw or "").split()).strip() or f"col_{idx + 1}"
        base = sanitize_identifier(orig, fallback=f"col_{idx + 1}")
        count = seen.get(base, 0)
        seen[base] = count + 1
        unique = base if count == 0 else f"{base}_{count + 1}"
        result.append((orig, unique))
    return result


def _strip_numeric_decorations(val: str) -> str:
    s = val.strip()
    s = _CURRENCY_RE.sub("", s)
    s = s.replace(",", "").replace(" ", "")
    return s


def _try_parse_date(val: str) -> date | None:
    s = val.strip()
    if not _DATE_RE.match(s):
        return None
    date_part = s.split("T", 1)[0].split(" ", 1)[0].replace("/", "-")
    try:
        return datetime.strptime(date_part, "%Y-%m-%d").date()
    except ValueError:
        return None


def _infer_column_type_and_role(
    raw_name: str,
    clean_name: str,
    values: list[str | None],
) -> tuple[SqlColumnType, SemanticRole]:
    non_empty = [v.strip() for v in values if v is not None and str(v).strip() != ""]
    if not non_empty:
        return "VARCHAR", "维度"

    hint_text = f"{raw_name} {clean_name}"
    if _STRING_ID_NAME_HINT_RE.search(hint_text):
        return "VARCHAR", "维度"

    sample = non_empty[:MAX_SAMPLE_ROWS_FOR_INFERENCE]
    date_hits = 0
    int_hits = 0
    decimal_hits = 0
    double_hits = 0
    has_leading_zero_or_int64 = False

    for val in sample:
        if _try_parse_date(val) is not None:
            date_hits += 1
            continue
        if _PERCENT_RE.match(val.strip()):
            double_hits += 1
            continue
        stripped = _strip_numeric_decorations(val)
        if _INT_RE.match(stripped):
            digits = stripped.lstrip("-")
            if (len(digits) > 1 and digits.startswith("0")) or not (
                _INT32_MIN <= int(stripped) <= _INT32_MAX
            ):
                has_leading_zero_or_int64 = True
            int_hits += 1
            continue
        if _NUM_RE.match(stripped):
            frac = stripped.split(".", 1)[1]
            if len(frac) <= 2:
                decimal_hits += 1
            else:
                double_hits += 1
            continue

    total = len(sample)
    numeric_total = int_hits + decimal_hits + double_hits

    if date_hits >= max(1, int(total * 0.8)):
        return "DATE", "时间字段"
    if numeric_total >= max(1, int(total * 0.85)):
        if has_leading_zero_or_int64 and decimal_hits == 0 and double_hits == 0:
            return "VARCHAR", "维度"
        if double_hits > 0:
            col_type: SqlColumnType = "DOUBLE"
        elif decimal_hits > 0:
            col_type = "DECIMAL(18,2)"
        else:
            col_type = "INTEGER"
        role: SemanticRole = (
            "指标" if _METRIC_NAME_HINT_RE.search(hint_text) or col_type != "INTEGER" else "维度"
        )
        if _TIME_NAME_HINT_RE.search(hint_text) and col_type == "INTEGER":
            role = "时间字段"
        return col_type, role

    if _TIME_NAME_HINT_RE.search(hint_text):
        return "VARCHAR", "时间字段"
    return "VARCHAR", "维度"


def normalize_cell_for_type(
    val: str | None, sql_type: SqlColumnType
) -> str | int | float | date | None:
    """Convert raw string cell to typed Python value matching the inferred DuckDB column type."""
    if val is None:
        return None
    s = val.strip()
    if s == "" or s.lower() in {"null", "none", "n/a", "na", "-"}:
        return None
    if sql_type == "DATE":
        return _try_parse_date(s)
    if sql_type == "INTEGER":
        stripped = _strip_numeric_decorations(s)
        try:
            return int(stripped)
        except ValueError:
            try:
                return int(Decimal(stripped))
            except (InvalidOperation, ValueError):
                return None
    if sql_type in ("DECIMAL(18,2)", "DOUBLE"):
        if _PERCENT_RE.match(s):
            try:
                return float(Decimal(_strip_numeric_decorations(s[:-1])) / Decimal("100"))
            except (InvalidOperation, ValueError):
                return None
        stripped = _strip_numeric_decorations(s)
        try:
            return float(Decimal(stripped))
        except (InvalidOperation, ValueError):
            return None
    return s


def _detect_header_index(raw_rows: list[list[str]]) -> int:
    """Skip leading blank or single-cell merged title rows to find the real table header."""
    if not raw_rows:
        return 0
    candidate_limit = min(len(raw_rows), 10)
    non_empty_counts = [
        sum(1 for cell in raw_rows[i] if cell.strip()) for i in range(candidate_limit)
    ]
    max_cols = max(non_empty_counts) if non_empty_counts else 0
    if max_cols == 0:
        return 0
    # First row reaching >= 80% of the widest column count within the first 10 rows
    threshold = max(2, int(max_cols * 0.8)) if max_cols >= 2 else 1
    for i, cnt in enumerate(non_empty_counts):
        if cnt >= threshold:
            return i
    return 0


def _build_parsed_table(raw_rows: list[list[str]]) -> ParsedTable:
    # Remove completely empty trailing/leading noise rows while keeping index math clear
    if not raw_rows:
        raise BadRequestError("Uploaded file contains no rows", code="EMPTY_FILE")

    header_idx = _detect_header_index(raw_rows)
    header_row = raw_rows[header_idx]
    body_raw = raw_rows[header_idx + 1 :]

    # Determine effective column width across header and ALL body rows (capped)
    width = len(header_row)
    non_empty_body: list[list[str]] = []
    for r in body_raw:
        if not any(cell.strip() for cell in r):
            continue
        if len(r) > width:
            width = len(r)
        if width > MAX_XLSX_COLS:
            raise BadRequestError(
                f"Uploaded file exceeds maximum allowed column count ({MAX_XLSX_COLS})",
                code="XLSX_LIMIT_EXCEEDED",
            )
        non_empty_body.append(r)

    if width == 0:
        raise BadRequestError("Uploaded file contains no columns", code="EMPTY_FILE")
    if not non_empty_body:
        raise BadRequestError(
            "Uploaded file must contain a header row and at least one data row",
            code="EMPTY_FILE",
        )
    # Check total padded cell count BEFORE expanding rows to prevent memory exhaustion
    if (len(non_empty_body) + 1) * width > MAX_XLSX_TOTAL_CELLS:
        raise BadRequestError(
            f"Uploaded file exceeds maximum allowed cell count ({MAX_XLSX_TOTAL_CELLS})",
            code="XLSX_LIMIT_EXCEEDED",
        )

    padded_headers = [header_row[i] if i < len(header_row) else "" for i in range(width)]
    cleaned_pairs = _clean_headers(padded_headers)

    norm_rows: list[list[str | None]] = [
        [r[i].strip() if i < len(r) and r[i].strip() != "" else None for i in range(width)]
        for r in non_empty_body
    ]

    inferred_cols: list[InferredColumn] = []
    for col_idx, (raw_h, clean_h) in enumerate(cleaned_pairs):
        col_vals = [r[col_idx] for r in norm_rows[:MAX_SAMPLE_ROWS_FOR_INFERENCE]]
        sql_type, role = _infer_column_type_and_role(raw_h, clean_h, col_vals)
        sample_val = next((str(v) for v in col_vals if v is not None and str(v).strip() != ""), "")
        inferred_cols.append(
            InferredColumn(
                raw=raw_h,
                clean=clean_h,
                sql_type=sql_type,
                role=role,
                sample=sample_val[:80],
            )
        )

    sample_rows = [["" if v is None else str(v) for v in r] for r in norm_rows[:5]]
    return ParsedTable(
        headers=inferred_cols,
        rows=norm_rows,
        sample_rows=sample_rows,
        skipped_rows=header_idx,
    )


def _decode_csv_bytes(data: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def parse_csv_bytes(data: bytes) -> ParsedTable:
    """Parse CSV/TXT bytes into cleaned headers, inferred types, and normalized rows."""
    text = _decode_csv_bytes(data)
    if not text.strip():
        raise BadRequestError("CSV file is empty", code="EMPTY_FILE")

    sample = text[:8192]
    delimiter = ","
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",\t;|")
        delimiter = dialect.delimiter
    except csv.Error:
        delimiter = ","

    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    raw_rows: list[list[str]] = []
    for row in reader:
        if len(row) > MAX_CSV_COLS:
            raise BadRequestError(
                f"CSV exceeds maximum allowed column count ({MAX_CSV_COLS})",
                code="CSV_LIMIT_EXCEEDED",
            )
        if len(raw_rows) >= MAX_CSV_ROWS:
            raise BadRequestError(
                f"CSV exceeds maximum allowed row count ({MAX_CSV_ROWS})",
                code="CSV_LIMIT_EXCEEDED",
            )
        raw_rows.append([str(cell) for cell in row])
    return _build_parsed_table(raw_rows)


def _safe_xml_root(xml_bytes: bytes) -> ET.Element:
    if _XML_FORBIDDEN_DECL_RE.search(xml_bytes):
        raise BadRequestError(
            "Unsafe XML declaration detected in XLSX archive", code="INVALID_XLSX"
        )
    try:
        return ET.fromstring(xml_bytes)  # noqa: S314
    except ET.ParseError as exc:
        raise BadRequestError(f"Malformed XLSX XML content: {exc}", code="INVALID_XLSX") from exc


def _col_letters_to_index(letters: str) -> int:
    idx = 0
    for ch in letters.upper():
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return max(0, idx - 1)


def _excel_serial_to_date(serial: float) -> str | None:
    try:
        if 1 <= serial <= 80000:
            base = date(1899, 12, 30)
            return (base + timedelta(days=int(serial))).isoformat()
    except (ValueError, OverflowError):
        return None
    return None


def parse_xlsx_bytes(data: bytes) -> ParsedTable:
    """Safely parse the first worksheet of an .xlsx file using stdlib zipfile + XML."""
    try:
        zf = zipfile.ZipFile(io.BytesIO(data), mode="r")
    except zipfile.BadZipFile as exc:
        raise BadRequestError("File is not a valid .xlsx archive", code="INVALID_XLSX") from exc

    with zf:
        infos = zf.infolist()
        if len(infos) > MAX_XLSX_ENTRIES:
            raise BadRequestError(
                "XLSX archive exceeds maximum allowed entry count", code="INVALID_XLSX"
            )
        total_uncompressed = 0
        for info in infos:
            total_uncompressed += info.file_size
            if total_uncompressed > MAX_XLSX_UNCOMPRESSED_BYTES:
                raise BadRequestError(
                    "XLSX archive uncompressed size exceeds limit", code="INVALID_XLSX"
                )
            ratio = info.file_size / max(1, info.compress_size)
            if info.file_size > 1_048_576 and ratio > MAX_XLSX_COMPRESSION_RATIO:
                raise BadRequestError(
                    "XLSX archive compression ratio exceeds safety limit", code="INVALID_XLSX"
                )

        names = set(zf.namelist())
        shared_strings: list[str] = []
        if "xl/sharedStrings.xml" in names:
            ss_root = _safe_xml_root(zf.read("xl/sharedStrings.xml"))
            for si in ss_root.iter():
                if si.tag.endswith("}si") or si.tag == "si":
                    parts = [
                        t.text or "" for t in si.iter() if t.tag.endswith("}t") or t.tag == "t"
                    ]
                    shared_strings.append("".join(parts))

        # Locate first worksheet XML
        sheet_path = "xl/worksheets/sheet1.xml"
        if sheet_path not in names:
            candidates = sorted(
                n for n in names if n.startswith("xl/worksheets/") and n.endswith(".xml")
            )
            if not candidates:
                raise BadRequestError("XLSX archive contains no worksheet", code="INVALID_XLSX")
            sheet_path = candidates[0]

        # Inspect basic date number formats from styles.xml if present
        date_style_indices: set[int] = set()
        if "xl/styles.xml" in names:
            styles_root = _safe_xml_root(zf.read("xl/styles.xml"))
            custom_date_fmts: set[int] = set()
            for num_fmt in styles_root.iter():
                if num_fmt.tag.endswith("}numFmt") or num_fmt.tag == "numFmt":
                    fmt_id = num_fmt.attrib.get("numFmtId", "")
                    code = num_fmt.attrib.get("formatCode", "").lower()
                    if fmt_id.isdigit() and any(tok in code for tok in ("yy", "mm", "dd")):
                        custom_date_fmts.add(int(fmt_id))
            builtin_date_fmts = set(range(14, 23)) | custom_date_fmts
            for xf_parent in styles_root.iter():
                if xf_parent.tag.endswith("}cellXfs") or xf_parent.tag == "cellXfs":
                    idx = 0
                    for xf in list(xf_parent):
                        if xf.tag.endswith("}xf") or xf.tag == "xf":
                            fid = xf.attrib.get("numFmtId", "")
                            if fid.isdigit() and int(fid) in builtin_date_fmts:
                                date_style_indices.add(idx)
                            idx += 1

        sheet_root = _safe_xml_root(zf.read(sheet_path))
        raw_rows: list[list[str]] = []
        total_cells = 0
        for row_el in sheet_root.iter():
            if not (row_el.tag.endswith("}row") or row_el.tag == "row"):
                continue
            if len(raw_rows) >= MAX_XLSX_ROWS:
                raise BadRequestError(
                    f"XLSX exceeds maximum allowed row count ({MAX_XLSX_ROWS})",
                    code="XLSX_LIMIT_EXCEEDED",
                )
            row_cells: dict[int, str] = {}
            max_col_idx = -1
            for c_el in list(row_el):
                if not (c_el.tag.endswith("}c") or c_el.tag == "c"):
                    continue
                ref = c_el.attrib.get("r", "")
                m = _CELL_REF_COL_RE.match(ref)
                col_idx = _col_letters_to_index(m.group(1)) if m else max_col_idx + 1
                if col_idx >= MAX_XLSX_COLS:
                    raise BadRequestError(
                        f"XLSX exceeds maximum allowed column count ({MAX_XLSX_COLS})",
                        code="XLSX_LIMIT_EXCEEDED",
                    )
                max_col_idx = max(max_col_idx, col_idx)
                cell_type = c_el.attrib.get("t", "")
                style_idx = int(c_el.attrib["s"]) if c_el.attrib.get("s", "").isdigit() else -1

                val_str = ""
                if cell_type == "inlineStr":
                    val_str = "".join(
                        t.text or "" for t in c_el.iter() if t.tag.endswith("}t") or t.tag == "t"
                    )
                else:
                    v_el = next(
                        (
                            child
                            for child in list(c_el)
                            if child.tag.endswith("}v") or child.tag == "v"
                        ),
                        None,
                    )
                    raw_val = v_el.text if v_el is not None and v_el.text is not None else ""
                    if cell_type == "s" and raw_val.isdigit():
                        s_idx = int(raw_val)
                        val_str = shared_strings[s_idx] if s_idx < len(shared_strings) else ""
                    elif cell_type == "b":
                        val_str = "true" if raw_val == "1" else "false"
                    elif style_idx in date_style_indices and raw_val:
                        try:
                            dt = _excel_serial_to_date(float(raw_val))
                            val_str = dt or raw_val
                        except ValueError:
                            val_str = raw_val
                    else:
                        val_str = raw_val

                row_cells[col_idx] = val_str

            if max_col_idx >= 0:
                total_cells += max_col_idx + 1
                if total_cells > MAX_XLSX_TOTAL_CELLS:
                    raise BadRequestError(
                        f"XLSX exceeds maximum allowed cell count ({MAX_XLSX_TOTAL_CELLS})",
                        code="XLSX_LIMIT_EXCEEDED",
                    )
                raw_rows.append([row_cells.get(i, "") for i in range(max_col_idx + 1)])

    return _build_parsed_table(raw_rows)
