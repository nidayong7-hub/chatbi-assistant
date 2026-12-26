"""Tests for CSV/XLSX upload, header cleaning, type inference, DuckDB isolation, and TTL."""

from __future__ import annotations

import asyncio
import io
import zipfile
from datetime import timedelta
from pathlib import Path

from app.core.config import Settings
from app.db.base import utc_now
from app.db.models.datasources import DataSource, UploadedFile
from app.modules.datasources.connectors.duckdb_sandbox import DuckDBConnector
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession


async def _login(client: AsyncClient, username: str, password: str) -> str:
    resp = await client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": password},
    )
    assert resp.status_code == 200
    return str(resp.json()["access_token"])


def _build_minimal_xlsx_bytes() -> bytes:
    """Build a valid OOXML .xlsx archive in memory without external dependencies."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        ct_xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType='
            '"application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" ContentType='
            '"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            '<Override PartName="/xl/worksheets/sheet1.xml" ContentType='
            '"application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            '<Override PartName="/xl/sharedStrings.xml" ContentType='
            '"application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>'
            "</Types>"
        )
        zf.writestr("[Content_Types].xml", ct_xml)
        ss_xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'count="4" uniqueCount="4">'
            "<si><t>city</t></si>"
            "<si><t>gmv_amt</t></si>"
            "<si><t>Shanghai</t></si>"
            "<si><t>Hangzhou</t></si>"
            "</sst>"
        )
        zf.writestr("xl/sharedStrings.xml", ss_xml)
        sheet_xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            "<sheetData>"
            '<row r="1"><c r="A1" t="inlineStr"><is><t>Merged Report Title</t></is></c></row>'
            '<row r="2"><c r="A2" t="s"><v>0</v></c><c r="B2" t="s"><v>1</v></c>'
            '<c r="C2" t="inlineStr"><is><t>order_date</t></is></c></row>'
            '<row r="3"><c r="A3" t="s"><v>2</v></c><c r="B3"><v>1234.56</v></c>'
            '<c r="C3" t="inlineStr"><is><t>2026-11-01</t></is></c></row>'
            '<row r="4"><c r="A4" t="s"><v>3</v></c><c r="B4"><v>987.50</v></c>'
            '<c r="C4" t="inlineStr"><is><t>2026-11-02</t></is></c></row>'
            "</sheetData></worksheet>"
        )
        zf.writestr("xl/worksheets/sheet1.xml", sheet_xml)
    return buf.getvalue()


async def test_csv_upload_cleaning_duckdb_and_ttl_cleanup(
    client: AsyncClient,
    db_session: AsyncSession,
    test_settings: Settings,
    tmp_path: Path,
    seeded_users: dict[str, dict[str, object]],
) -> None:
    test_settings.duckdb_storage_dir = str(tmp_path / "duckdb_store")
    viewer_tok = await _login(client, "viewer", str(seeded_users["viewer"]["password"]))
    admin_tok = await _login(client, "admin", str(seeded_users["admin"]["password"]))
    viewer_headers = {"Authorization": f"Bearer {viewer_tok}"}
    admin_headers = {"Authorization": f"Bearer {admin_tok}"}

    csv_content = (
        "\ufeffQ4 销售报表（合并标题）\n"
        "\n"
        "city, order_date , gmv amount, gmv amount, ret_rate, orders_cnt\n"
        'Shanghai,2026-11-01,"¥1,234.50",100,12.5%,15\n'
        'Hangzhou,2026-11-02,"¥2,500.00",200,8.2%,22\n'
    ).encode("utf-8")

    resp = await client.post(
        "/api/v1/files/upload",
        files={"file": ("../../q4_sales.csv", csv_content, "text/csv")},
        data={"ttl_hours": "24"},
        headers=viewer_headers,
    )
    assert resp.status_code == 201
    data = resp.json()
    assert data["row_count"] == 2
    assert data["skipped_rows"] == 2
    assert data["ttl_hours"] == 24
    assert data["schema_name"].startswith("sandbox_u")
    col_types = {c["clean"]: c["type"] for c in data["columns"]}
    assert col_types["city"] == "VARCHAR"
    assert col_types["order_date"] == "DATE"
    assert col_types["gmv_amount"] == "DECIMAL(18,2)"
    assert col_types["gmv_amount_2"] == "INTEGER"
    assert col_types["ret_rate"] == "DOUBLE"
    assert col_types["orders_cnt"] == "INTEGER"

    # Query the isolated DuckDB file directly
    uf = (
        await db_session.execute(
            select(UploadedFile).where(UploadedFile.owner_id == seeded_users["viewer"]["id"])
        )
    ).scalar_one()
    assert uf.duckdb_path is not None
    assert await asyncio.to_thread(Path(uf.duckdb_path).exists)
    assert await asyncio.to_thread(Path(uf.storage_path).exists)
    assert uf.original_filename == "q4_sales.csv"  # path traversal stripped

    conn = DuckDBConnector(db_path=uf.duckdb_path)
    qres = await conn.execute_sync(
        f'SELECT SUM(gmv_amount) FROM "{data["schema_name"]}"."{data["table_name"]}"'  # noqa: S608
    )
    assert qres.rows == [[3734.5]]

    # Admin sees viewer's file; force expiration & run TTL cleanup
    uf.expires_at = utc_now() - timedelta(minutes=5)
    await db_session.commit()

    clean_resp = await client.post("/api/v1/files/cleanup", headers=admin_headers)
    assert clean_resp.status_code == 200
    assert clean_resp.json()["cleaned_count"] == 1
    assert clean_resp.json()["removed_files"] == 2
    assert not await asyncio.to_thread(Path(uf.duckdb_path).exists)
    assert not await asyncio.to_thread(Path(uf.storage_path).exists)

    ds = (
        await db_session.execute(select(DataSource).where(DataSource.id == uf.datasource_id))
    ).scalar_one()
    assert ds.is_active is False


async def test_xlsx_upload_and_rejections(
    client: AsyncClient,
    test_settings: Settings,
    tmp_path: Path,
    seeded_users: dict[str, dict[str, object]],
) -> None:
    test_settings.duckdb_storage_dir = str(tmp_path / "xlsx_store")
    tok = await _login(client, "viewer", str(seeded_users["viewer"]["password"]))
    headers = {"Authorization": f"Bearer {tok}"}

    xlsx_bytes = _build_minimal_xlsx_bytes()
    resp = await client.post(
        "/api/v1/files/upload",
        files={
            "file": (
                "monthly.xlsx",
                xlsx_bytes,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
        data={"ttl_hours": "168"},
        headers=headers,
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["row_count"] == 2
    assert body["skipped_rows"] == 1
    assert body["ttl_hours"] == 168
    col_types = {c["clean"]: c["type"] for c in body["columns"]}
    assert col_types == {"city": "VARCHAR", "gmv_amt": "DECIMAL(18,2)", "order_date": "DATE"}

    # Unsupported extension rejected
    bad_ext = await client.post(
        "/api/v1/files/upload",
        files={"file": ("malware.exe", b"MZ", "application/octet-stream")},
        headers=headers,
    )
    assert bad_ext.status_code == 400

    # Empty file rejected
    empty_resp = await client.post(
        "/api/v1/files/upload",
        files={"file": ("empty.csv", b"", "text/csv")},
        headers=headers,
    )
    assert empty_resp.status_code == 400

    # Streaming size cap returns 413 FILE_TOO_LARGE
    test_settings.max_upload_file_mb = 1
    big_bytes = b"a,b\n" + (b"1,2\n" * 300_000)
    big_resp = await client.post(
        "/api/v1/files/upload",
        files={"file": ("big.csv", big_bytes, "text/csv")},
        headers=headers,
    )
    assert big_resp.status_code == 413
    assert big_resp.json()["code"] == "FILE_TOO_LARGE"
    test_settings.max_upload_file_mb = 50

    # XLSX column overflow (XFD1 -> col 16383) rejected before allocating row
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w") as zf:
        zf.writestr(
            "xl/worksheets/sheet1.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<sheetData><row r="1"><c r="XFD1"><v>1</v></c></row></sheetData></worksheet>',
        )
    wide_resp = await client.post(
        "/api/v1/files/upload",
        files={"file": ("wide.xlsx", buf.getvalue(), "application/octet-stream")},
        headers=headers,
    )
    assert wide_resp.status_code == 400
    assert wide_resp.json()["code"] == "XLSX_LIMIT_EXCEEDED"


async def test_upload_compensation_on_encrypt_failure(
    client: AsyncClient,
    test_settings: Settings,
    tmp_path: Path,
    seeded_users: dict[str, dict[str, object]],
) -> None:
    from unittest.mock import patch

    storage = tmp_path / "comp_store"
    test_settings.duckdb_storage_dir = str(storage)
    tok = await _login(client, "viewer", str(seeded_users["viewer"]["password"]))
    headers = {"Authorization": f"Bearer {tok}"}

    with patch(
        "app.modules.files.service.encrypt_credentials",
        side_effect=RuntimeError("kms unavailable"),
    ):
        resp = await client.post(
            "/api/v1/files/upload",
            files={"file": ("fail.csv", b"city,gmv\nSH,100\n", "text/csv")},
            headers=headers,
        )
    assert resp.status_code == 400
    # Zero leftover raw/duckdb files after rollback compensation
    leftovers = await asyncio.to_thread(lambda: [p for p in storage.rglob("*") if p.is_file()])
    assert leftovers == []


async def test_ttl_cleanup_keeps_ready_on_unlink_failure(
    client: AsyncClient,
    db_session: AsyncSession,
    test_settings: Settings,
    tmp_path: Path,
    seeded_users: dict[str, dict[str, object]],
) -> None:
    from unittest.mock import patch

    test_settings.duckdb_storage_dir = str(tmp_path / "ttl_fail_store")
    viewer_tok = await _login(client, "viewer", str(seeded_users["viewer"]["password"]))
    admin_tok = await _login(client, "admin", str(seeded_users["admin"]["password"]))
    resp = await client.post(
        "/api/v1/files/upload",
        files={"file": ("stuck.csv", b"city,gmv\nSH,10\n", "text/csv")},
        headers={"Authorization": f"Bearer {viewer_tok}"},
    )
    assert resp.status_code == 201
    uf = (
        await db_session.execute(
            select(UploadedFile).where(UploadedFile.owner_id == seeded_users["viewer"]["id"])
        )
    ).scalar_one()
    # Simulate legacy row with expires_at=None and expired created_at
    uf.expires_at = None
    uf.ttl_hours = 1
    uf.created_at = utc_now() - timedelta(hours=3)
    await db_session.commit()

    with patch(
        "app.modules.files.service._try_unlink_strict",
        return_value=(False, True),
    ):
        clean_fail = await client.post(
            "/api/v1/files/cleanup",
            headers={"Authorization": f"Bearer {admin_tok}"},
        )
    assert clean_fail.status_code == 200
    assert clean_fail.json()["cleaned_count"] == 0
    await db_session.refresh(uf)
    assert uf.status == "ready"


async def test_upload_middleware_content_length_413_and_cell_cap(
    test_settings: Settings,
) -> None:
    from app.core.errors import BadRequestError
    from app.main import create_app
    from app.modules.files import parser
    from httpx import ASGITransport

    test_settings.max_upload_file_mb = 1
    app = create_app(test_settings)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.post(
            "/api/v1/files/upload",
            content=b"small",
            headers={"content-length": str(10 * 1024 * 1024)},
        )
    assert resp.status_code == 413
    assert resp.json()["code"] == "FILE_TOO_LARGE"

    # Cell count cap enforced BEFORE padding rows
    orig_cap = parser.MAX_XLSX_TOTAL_CELLS
    parser.MAX_XLSX_TOTAL_CELLS = 10
    try:
        try:
            parser._build_parsed_table([["a", "b", "c", "d"], ["1"], ["2"], ["3"]])
            raise AssertionError("Expected BadRequestError for cell count limit")
        except BadRequestError as exc:
            assert exc.code == "XLSX_LIMIT_EXCEEDED"
    finally:
        parser.MAX_XLSX_TOTAL_CELLS = orig_cap
