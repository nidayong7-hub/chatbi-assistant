import sqlite3

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from app.db.models import (
    CLSPolicy,
    Dataset,
    DataSource,
    Dimension,
    Domain,
    DomainPermission,
    Metric,
    RLSPolicy,
)
from app.modules.dashboards.router import cell
from app.modules.datasources.connectors.base import QueryResult
from app.modules.datasources.resolver import get_connector_resolver


def test_head_and_csv():
    scripts = ScriptDirectory.from_config(Config("alembic.ini"))
    assert scripts.get_heads() == ["0012_multi_tenant"]
    assert len(scripts.get_heads()[0]) <= 32
    assert cell(-12) == -12
    for s in ["  =A1", " +1", "\tstart", " \rnow", "@x", "-2"]:
        assert cell(s) == "'" + s


class Connector:
    def __init__(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.executescript("""CREATE TABLE private_orders (region TEXT, day TEXT, amount INT);
        INSERT INTO private_orders VALUES ('east','2026-11-01',10),('west','2026-11-02',20),
        ('east','2025-11-01',5),('east','2026-10-01',8);""")
        self.sql = []

    async def execute_sync(self, sql, **kwargs):
        self.sql.append(sql)
        cursor = self.conn.execute(sql)
        rows = cursor.fetchall()
        return QueryResult(
            columns=[x[0] for x in cursor.description],
            rows=rows,
            row_count=len(rows),
            duration_ms=1,
        )


@pytest.fixture
async def setup_board(db_session, seeded_users, client, test_app, sales_operator):
    viewer = seeded_users["viewer"]
    did = viewer["domain_id"]
    source = DataSource(
        name="demo", engine_type="sqlite", last_test_status="ok_readonly", credentials_encrypted="x"
    )
    db_session.add(source)
    await db_session.flush()
    ds = Dataset(
        domain_id=did,
        datasource_id=source.id,
        name="订单集",
        code="orders",
        source_table="private_orders",
        columns_json=[{"name": x} for x in ("region", "day", "amount")],
        default_time_column="day",
    )
    db_session.add(ds)
    await db_session.flush()
    metric = Metric(
        dataset_id=ds.id,
        code="total",
        name="金额",
        expression_sql="SUM(amount)",
        status="certified",
    )
    db_session.add_all(
        [
            metric,
            Dimension(
                dataset_id=ds.id,
                name="地区",
                code="area",
                column_expr="region",
                enum_values_json=["east", "west"],
            ),
            DomainPermission(
                domain_id=did, subject_type="user", subject_id=viewer["id"], permission="manage"
            ),
            RLSPolicy(
                dataset_id=ds.id,
                name="scope",
                subject_type="user",
                subject_id=viewer["id"],
                predicate_json={"column": "region", "op": "in", "attr_key": "region"},
            ),
        ]
    )
    await db_session.commit()
    conn = Connector()
    test_app.dependency_overrides[get_connector_resolver] = lambda: lambda _: conn
    headers = []
    for user in ["viewer", "admin"]:
        resp = await client.post(
            "/api/v1/auth/login",
            json={"username": user, "password": seeded_users[user]["password"]},
        )
        headers.append({"Authorization": "Bearer " + resp.json()["access_token"]})
    return f"/api/v1/dashboards/{did}", *headers, conn, metric


def run(board):
    return dict(
        layout_token=board["layout_token"], filters=dict(start="2026-11-01", end="2026-11-30")
    )


async def test_permissions_cache_export_handoff(setup_board, client, db_session):
    path, v, a, conn, m = setup_board
    board = (await client.get(path, headers=v)).json()
    assert board["tier"] == "certified" and not board["can_edit"]
    edit = (await client.get(path + "/editor", headers=a)).json()
    save = {k: edit[k] for k in ["revision", "cards", "range"]}
    assert (await client.put(path, json=save, headers=v)).status_code == 403
    assert (await client.post(path + "/reset", json={"revision": 0}, headers=v)).status_code == 403
    assert (await client.get(path + "/editor", headers=v)).status_code == 403
    detail = await client.get(path + f"/metrics/{m.id}", headers=v)
    assert "expression_sql" not in detail.text
    body = run(board)
    url = path + "/cards/" + board["cards"][0]["card_key"]
    result = await client.post(url + "/query", headers=v, json=body)
    assert result.status_code == 200, (result.text, conn.sql)
    data = result.json()
    assert data["rows"] == [[10]] and data["comparisons"][0]["change"] == 1
    assert not {"sql", "trace_id"} & data.keys() and "private_orders" not in result.text
    assert (await client.post(url + "/query", headers=v, json=body)).json()["cache_hit"]
    admin = (await client.get(path, headers=a)).json()
    other = (await client.post(url + "/query", headers=a, json=run(admin))).json()
    assert other["rows"] == [[30]] and not other["cache_hit"]
    ref = dict(body, result_ref=data["result_ref"])
    assert (await client.post(url + "/export", headers=v, json=ref)).content.startswith(
        b"\xef\xbb\xbf"
    )
    token = (await client.post(url + "/drill", headers=v, json=ref)).json()["handoff_ref"]
    create = "/api/v1/chat/sessions"
    sess = (await client.post(create, headers=v, json={"handoff_ref": token})).json()
    assert sess["dashboard_locked"] and "金额" in sess["prefill"]
    assert (await client.post(create, headers=v, json={"handoff_ref": token})).status_code == 409
    assert (
        await client.post(
            create + "/" + sess["id"] + "/ask",
            headers=v,
            json={"question": "test", "anchored_table": "other"},
        )
    ).status_code == 403
    assert not (
        await client.post(url + "/query", headers=v, json=dict(body, force_refresh=True))
    ).json()["cache_hit"]
    assert (await client.post(url + "/export", headers=v, json=ref)).status_code == 409
    for c in board["cards"][1:]:
        res = await client.post(path + "/cards/" + c["card_key"] + "/query", headers=v, json=body)
        assert res.status_code == 200, (res.text, conn.sql[-1])
    assert (await client.post(path + "/profile", headers=v, json=body)).json()[
        "latest"
    ] == "2026-11-01"
    db_session.add(
        CLSPolicy(
            dataset_id=m.dataset_id, column_name="amount", action="mask_hash", subject_type="all"
        )
    )
    await db_session.commit()
    assert (await client.post(url + "/query", headers=v, json=body)).status_code == 409
    new = run((await client.get(path, headers=v)).json())
    assert (await client.post(url + "/query", headers=v, json=new)).status_code == 403
    assert (await client.put(path, headers=a, json=save)).json()["revision"] == 1
    assert (await client.put(path, headers=a, json=save)).status_code == 409
    assert (await client.post(path + "/reset", headers=a, json={"revision": 1})).json()[
        "mode"
    ] == "auto"


async def test_tiers_and_egress(setup_board, client, db_session):
    path, v, a, conn, m = setup_board
    m.status = "draft"
    m.compute_mode = "python"
    m.no_egress = True
    await db_session.commit()
    board = (await client.get(path, headers=v)).json()
    assert board["tier"] == "draft" and board["cards"][0]["pending"]
    url = path + "/cards/" + board["cards"][0]["card_key"] + "/query"
    assert (await client.post(url, json=run(board), headers=v)).status_code == 422
    assert not conn.sql

    async def blocked():
        obj = (await client.get(path, headers=v)).json()
        assert not obj["ai"]["enabled"]
        assert (
            await client.post(path + "/insights", headers=v, json=dict(run(obj), result_refs=[]))
        ).status_code == 403

    await blocked()
    m.is_active = False
    ds = await db_session.get(Dataset, m.dataset_id)
    domain = await db_session.get(Domain, ds.domain_id)
    domain.no_egress = True
    await db_session.commit()
    await blocked()
    board = (await client.get(path, headers=v)).json()
    assert board["tier"] == "inventory"
    url = path + "/cards/" + board["cards"][0]["card_key"] + "/query"
    assert (await client.post(url, json=run(board), headers=v)).json()["rows"] == [[1]]


async def test_certified_python_and_filters(setup_board, client, db_session):
    path, v, _, conn, m = setup_board
    m.compute_mode = "python"
    m.python_config = {
        "code": 'def compute(df, params) -> float | int | None:\n    return df["amount"].mean()',
        "dependencies": ["amount"],
    }
    await db_session.commit()
    board = (await client.get(path, headers=v)).json()
    key = board["filters"][0]["key"]
    options = (
        await client.post(
            path + "/filter-options",
            headers=v,
            json={"layout_token": board["layout_token"], "key": key},
        )
    ).json()
    assert [x["label"] for x in options["items"]] == ["east"]
    payload = run(board)
    payload["filters"]["enums"] = [dict(key=key, refs=[options["items"][0]["ref"]])]
    url = path + "/cards/" + board["cards"][0]["card_key"] + "/query"
    res = await client.post(url, headers=v, json=payload)
    assert res.status_code == 200, (res.text, conn.sql[-1])
    assert res.json()["rows"] == [[10]]
    assert "LIMIT 10000" in conn.sql[-1]


async def test_aggregate_only_egress(setup_board, client, test_app, test_settings, db_session):
    from app.modules.chat.router import get_llm_gateway
    from app.modules.llm_gateway.gateway import LLMGateway
    from app.modules.llm_gateway.providers import MockTestProvider

    path, v, _, _, m = setup_board
    provider = MockTestProvider(default_content="K1 同比增长。")
    gateway = LLMGateway(settings=test_settings, session=db_session, provider=provider)
    test_app.dependency_overrides[get_llm_gateway] = lambda: gateway
    board = (await client.get(path, headers=v)).json()
    refs = []
    for card in board["cards"]:
        result = await client.post(
            path + "/cards/" + card["card_key"] + "/query", headers=v, json=run(board)
        )
        refs.append(result.json()["result_ref"])
    assert not provider.recorded_requests
    res = await client.post(path + "/insights", headers=v, json=dict(run(board), result_refs=refs))
    assert res.status_code == 200, res.text
    assert len(provider.recorded_requests) == 1
    sent = str(provider.recorded_requests[0].messages)
    assert "K1" in sent and all(x not in sent for x in ["private_orders", "east", "rows", "金额"])
    m.no_egress = True
    await db_session.commit()
    denied = await client.post(path + "/insights", headers=v, json=dict(run(board), result_refs=[]))
    assert denied.status_code == 403 and len(provider.recorded_requests) == 1


def test_roundtrip(tmp_path, monkeypatch):
    from alembic import command
    from app.core.config import get_settings

    path = tmp_path / "migration.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{path}")
    get_settings.cache_clear()
    try:
        cfg = Config("alembic.ini")
        command.upgrade(cfg, "head")
        with sqlite3.connect(path) as conn:
            assert conn.execute("SELECT revision FROM access_state").fetchone() == (0,)
            assert conn.execute("SELECT COUNT(*) FROM domain_dashboard_cards").fetchone() == (0,)
            assert "dashboard_locked" in [
                r[1] for r in conn.execute("PRAGMA table_info(chat_sessions)")
            ]
        command.downgrade(cfg, "0009_table_catalog_entries")
        with sqlite3.connect(path) as conn:
            assert not conn.execute("PRAGMA table_info(domain_dashboards)").fetchall()
    finally:
        get_settings.cache_clear()


async def test_manage_and_projection(setup_board, client, db_session, seeded_users):
    from app.modules.dashboards.layout import can_edit
    from app.modules.query_guard import UserSecurityContext

    path, v, _, _, m = setup_board
    viewer = seeded_users["viewer"]
    ctx = UserSecurityContext(
        user_id=viewer["id"],
        username="viewer",
        email="v@example.com",
        roles=["viewer", "regional_manager"],
        allowed_domain_ids=[viewer["domain_id"]],
    )
    assert await can_edit(db_session, ctx, viewer["domain_id"])
    m.description = "SELECT SUM(amount) FROM private_orders"
    await db_session.commit()
    res = await client.get(path + f"/metrics/{m.id}", headers=v)
    assert res.status_code == 200
    assert "private_orders" not in res.text and "SELECT" not in res.text
