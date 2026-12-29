"""Wave 2: real subprocess, API governance and guarded SQLite end-to-end results."""

from __future__ import annotations

import json
from typing import Any

import pytest
import yaml
from app.core.errors import BadRequestError
from app.db.models.audit import QueryTraceStep
from tests.access_helpers import grant_dataset_policy
from app.db.models.semantic import Metric
from app.modules.chat.router import get_connector_resolver, get_nl2sql_orchestrator
from app.modules.llm_gateway.gateway import LLMGateway
from app.modules.llm_gateway.providers import LLMResponse, MockTestProvider
from app.modules.nl2sql.orchestrator import NL2SQLOrchestrator
from app.modules.python_metrics.config import PythonConfig
from app.modules.python_metrics.sandbox import run_python
from sqlalchemy import select

from test_nl2sql_and_chat import (
    _build_sales_sqlite,
    _InMemorySQLiteConnector,
    _login,
    _parse_sse,
    _seed_sales_semantic,
)

CODE = 'def compute(df, params) -> float | int | None:\n    return df["gmv_amount"].mean()'
CONFIG = {"code": CODE, "dependencies": ["gmv_amount"]}
PATH = "/api/v1/semantic/metrics"
RECOMPUTE = "/api/v1/chat/recompute"
SPEC = {
    "dataset": "dws_sales_orders",
    "metrics": ["gmv", "py_avg"],
    "dimensions": ["city"],
    "order_by": [{"field": "py_avg", "direction": "desc"}],
    "top_n": 1,
}


@pytest.mark.parametrize(
    "stmt",
    [
        "import os",
        "import sys",
        "import subprocess",
        "import socket",
        "import pathlib",
        "import pandas.io",
        "from numpy import load",
        "import pickle",
        "return open('file')",
        "return eval('1')",
        "return exec('x')",
        "return compile('x','x','eval')",
        "return __import__('os')",
        "return df.__class__",
        "return getattr(df,'sum')",
        "return pd.read_csv('x')",
        "return df.to_pickle('x')",
        "return np.load('x')",
        "return df.query('a')",
        "return globals()",
        "return df['x'].apply(sum)",
        "return (lambda: 2)()",
    ],
)
def test_static_reject(stmt):
    with pytest.raises(ValueError):
        PythonConfig(code=f"def compute(df, params):\n    {stmt}", dependencies=["x"])


async def test_worker_both_scopes_and_kill():
    data = [["east", 1], ["east", 3], ["west", 7]]
    group = PythonConfig(
        code="import numpy as np\ndef compute(df, params): return np.mean(df['x'])",
        dependencies=["x"],
    )
    table = PythonConfig(
        scope="table",
        dependencies=["x"],
        code=(
            "def compute_table(df, group_cols, params) -> pd.DataFrame:\n"
            "    return df.groupby(group_cols)['x'].mean().reset_index(name='value')"
        ),
    )
    for config in (group, table):
        assert await run_python(config, ["region"], ["region", "x"], data) == [
            ["east", 2],
            ["west", 7],
        ]
    loop = PythonConfig(code="def compute(df, params):\n    while True: pass", dependencies=["x"])
    with pytest.raises(BadRequestError) as exc:
        await run_python(loop, [], ["x"], [[1]], timeout_seconds=2.5)
    assert exc.value.code == "PYTHON_TIMEOUT"


@pytest.fixture
async def sales(test_app, client, db_session, test_settings, seeded_users, sales_operator):
    seed = await _seed_sales_semantic(
        db_session, test_settings, sales_domain_id=seeded_users["viewer"]["domain_id"]
    )
    conn = _build_sales_sqlite()
    connector = _InMemorySQLiteConnector(conn)
    test_app.dependency_overrides[get_connector_resolver] = lambda: lambda ds: connector
    admin = {"Authorization": "Bearer " + await _login(client, "admin", "AdminPass!2026")}
    viewer = {"Authorization": "Bearer " + await _login(client, "viewer", "ViewerPass!2026")}
    yield seed["dataset"], conn, connector, admin, viewer
    conn.close()


async def test_delete_revokes_only_the_deleted_metrics_trial(sales, client):
    ds, _, _, admin, _ = sales
    common = dict(dataset_id=str(ds.id), python_config=CONFIG)
    for code in ("py_avg", "py_other"):
        trial = {**common, "code": code, "mode": "mock", "rows": [{"gmv_amount": 5}]}
        assert (await client.post(PATH + "/trial", headers=admin, json=trial)).status_code == 200

    create = {
        **common,
        "compute_mode": "python",
        "code": "py_avg",
        "name": "均额",
        "status": "certified",
    }
    created = await client.post(PATH, headers=admin, json=create)
    assert created.status_code == 201
    removed = await client.delete(PATH + "/" + created.json()["id"], headers=admin)
    assert removed.status_code == 200
    recreated = await client.post(PATH, headers=admin, json=create)
    assert recreated.status_code == 400
    assert recreated.json()["code"] == "PYTHON_TRIAL_REQUIRED"
    other = await client.post(PATH, headers=admin, json={**create, "code": "py_other"})
    assert other.status_code == 201


async def test_governance_and_trials(sales, client, db_session):
    ds, _, connector, admin, viewer = sales
    common = dict(dataset_id=str(ds.id), code="py_avg", python_config=CONFIG)
    create = {**common, "compute_mode": "python", "name": "均额", "status": "certified"}
    fail = await client.post(PATH, headers=admin, json=create)
    assert fail.json()["code"] == "PYTHON_TRIAL_REQUIRED"
    mock = {**common, "mode": "mock", "rows": [{"gmv_amount": 2}, {"gmv_amount": 4}]}
    assert (await client.post(PATH + "/trial", headers=viewer, json=mock)).status_code == 403
    trial = await client.post(PATH + "/trial", headers=admin, json=mock)
    assert trial.json()["rows"] == [[3.0]] and not connector.executed_sqls
    created = await client.post(PATH, headers=admin, json=create)
    assert created.status_code == 201, created.text
    url = PATH + "/" + created.json()["id"]
    updated = {**CONFIG, "pre_filter": "gmv_amount >= 300", "pre_aggregate": {"gmv_amount": "sum"}}
    edit = await client.patch(
        url, headers=admin, json={"python_config": updated, "metadata_json": {"trial_passed": True}}
    )
    assert (
        edit.json()["status"] == "draft"
        and edit.json()["history_json"][0]["python_config"]["code"] == CODE
    )
    cert = await client.post(url + "/status", headers=admin, json={"status": "certified"})
    assert cert.json()["code"] == "PYTHON_TRIAL_REQUIRED"
    assert (await client.post(RECOMPUTE, headers=viewer, json=SPEC)).json()[
        "code"
    ] == "PYTHON_NOT_CERTIFIED"
    real = {**common, "python_config": updated, "mode": "real", "group_cols": ["region"]}
    trial = await client.post(PATH + "/trial", headers=admin, json=real)
    assert trial.status_code == 200, trial.text
    assert trial.json()["status"] == "passed" and trial.json()["input_rows"] == 2
    assert dict(trial.json()["rows"]) == {"east": 800, "south": 800}
    assert "LIMIT 50001" in connector.executed_sqls[-1]
    assert "GROUP BY region" in connector.executed_sqls[-1]
    assert (
        await client.post(url + "/status", headers=admin, json={"status": "certified"})
    ).status_code == 200
    for key, val in [
        ("code", CODE.replace("mean", "max")),
        ("dependencies", ["gmv_amount", "city"]),
    ]:
        resp = await client.patch(url, headers=admin, json={"python_config": {**updated, key: val}})
        assert resp.json()["status"] == "draft"
        assert (
            await client.post(url + "/status", headers=admin, json={"status": "certified"})
        ).status_code == 400
        await client.patch(url, headers=admin, json={"python_config": updated})
        assert (
            await client.post(url + "/status", headers=admin, json={"status": "certified"})
        ).status_code == 200

    table_code = (
        "def compute_table(df, group_cols, params): "
        "return df.groupby(group_cols)['gmv_amount'].mean().reset_index(name='value')"
    )
    table_config = {**updated, "scope": "table", "code": table_code}
    edit = await client.patch(url, headers=admin, json={"python_config": table_config})
    assert edit.json()["status"] == "draft"
    assert len(edit.json()["history_json"]) == 4
    assert (
        await client.post(url + "/status", headers=admin, json={"status": "certified"})
    ).status_code == 400
    metric = {
        "code": "py_avg",
        "name": "导入",
        "status": "certified",
        "compute_mode": "python",
        "python_config": updated,
    }
    bundle = {
        "domain": {"code": "sales", "name": "Sales"},
        "datasets": [
            dict(
                code=ds.code,
                name=ds.name,
                source_table=ds.source_table,
                datasource_id=str(ds.datasource_id),
                columns=ds.columns_json,
                metrics=[metric],
            )
        ],
    }

    async def do_import():
        return await client.post(
            "/api/v1/semantic/yaml/import",
            headers=admin,
            json={"yaml_content": yaml.safe_dump(bundle), "dry_run": False},
        )

    metric["python_config"] = {**CONFIG, "code": "def compute(df, params): return open('x')"}
    assert (await do_import()).status_code == 422
    metric["python_config"] = updated
    imported = await do_import()
    assert imported.status_code == 200, imported.text
    stored = await client.get(url, headers=admin)
    assert stored.json()["status"] == "draft"
    assert (
        await client.post(url + "/status", headers=admin, json={"status": "certified"})
    ).status_code == 400


async def test_ask_mixed_and_recompute(sales, client, db_session, test_app, test_settings):
    ds, _, connector, _, viewer = sales
    m = Metric(
        dataset_id=ds.id,
        code="py_avg",
        name="均额",
        status="certified",
        compute_mode="python",
        expression_sql="",
        python_config=CONFIG,
    )
    db_session.add(m)
    await db_session.commit()
    provider = MockTestProvider(
        handler=lambda _: LLMResponse(
            provider="mock",
            model="gpt-4o-mini",
            content=json.dumps(SPEC),
            parsed_json=SPEC,
            latency_ms=1,
        )
    )
    test_app.dependency_overrides[get_nl2sql_orchestrator] = lambda: NL2SQLOrchestrator(
        session=db_session,
        connector_resolver=lambda ds: connector,
        llm_configured=True,
        llm_gateway=LLMGateway(
            settings=test_settings, session=db_session, provider=provider, auto_commit=False
        ),
    )
    ask = await client.post(
        "/api/v1/chat/ask",
        headers=viewer,
        json={"domain": "sales", "question": "按城市查询 GMV 和均额"},
    )
    events = _parse_sse(ask.text)
    assert events[-1]["data"]["status"] == "completed", events[-2:]
    assert next(e["data"]["rows"] for e in events if e["event"] == "result") == [["上海", 500, 500]]
    assert "def compute" not in str(provider.recorded_requests)
    assert "LIMIT 50001" in connector.executed_sqls[-1]
    assert "ORDER BY" not in connector.executed_sqls[-1] and "region" in connector.executed_sqls[-1]
    res = await client.post(
        RECOMPUTE,
        headers=viewer,
        json={**SPEC, "filters": [{"field": "city", "op": "neq", "value": "上海"}], "share": True},
    )
    assert res.status_code == 200, res.text
    assert res.json()["raw_rows"] == [["杭州", 300, 300, 0.6, 0.6]]
    assert res.json()["llm_call_count"] == 0 and len(provider.recorded_requests) == 1
    m.python_config = {**CONFIG, "max_input_rows": 2}
    await db_session.commit()
    fail = await client.post(RECOMPUTE, headers=viewer, json=SPEC)
    assert fail.json()["code"] == "PYTHON_ROW_LIMIT"
    assert "LIMIT 3" in connector.executed_sqls[-1]
    spans = (
        await db_session.scalars(
            select(QueryTraceStep).where(QueryTraceStep.span_kind == "PYTHON_COMPUTE")
        )
    ).all()
    assert len(spans) == 3
    assert sorted(s.attributes_json["input_rows"] for s in spans) == [2, 3, 3]
    assert {s.status for s in spans} == {"ok", "error"}
    for s in spans:
        assert s.duration_ms > 0 and s.attributes_json["scope"] == "group"
        assert s.input_payload_json is None and s.output_payload_json is None
        assert "上海" not in str(vars(s)) and "gmv_amount" not in str(vars(s))


async def test_guard_all_inputs_before_fetch(sales, client, db_session):
    ds, _, connector, admin, viewer = sales
    config = {
        "dependencies": ["refund_amount"],
        "code": CODE.replace("gmv_amount", "refund_amount"),
    }
    from app.db.models import DEFAULT_TENANT_ID

    await grant_dataset_policy(
        db_session,
        tenant_id=DEFAULT_TENANT_ID,
        role_name="admin",
        dataset=ds,
        mode="all_rows",
        column_overrides={"refund_amount": "deny"},
    )
    await grant_dataset_policy(
        db_session,
        tenant_id=DEFAULT_TENANT_ID,
        role_name="viewer",
        dataset=ds,
        mode="all_rows",
        column_overrides={"refund_amount": "deny"},
    )
    db_session.add(
        Metric(
            dataset_id=ds.id,
            code="py_avg",
            name="均额",
            status="certified",
            compute_mode="python",
            expression_sql="",
            python_config=config,
        )
    )
    await db_session.commit()
    assert (await client.post(RECOMPUTE, headers=viewer, json=SPEC)).status_code == 403
    req = dict(mode="real", dataset_id=str(ds.id), code="py_avg", python_config=config)
    assert (await client.post(PATH + "/trial", headers=admin, json=req)).status_code == 403
    for invalid in ("gmv_amount in (select 1)", "gmv_amount > 1; select 1"):
        req["python_config"] = {**CONFIG, "pre_filter": invalid}
        response = await client.post(PATH + "/trial", headers=admin, json=req)
        assert response.json()["code"] == "PYTHON_FILTER"
    assert not connector.executed_sqls


async def test_table_trial_must_cover_exact_groups(sales, client):
    ds, _, _, admin, _ = sales
    code = (
        "def compute_table(df, group_cols, params): "
        "return pd.DataFrame({'city':['missing'], 'value':[10]})"
    )
    response = await client.post(
        PATH + "/trial",
        headers=admin,
        json=dict(
            dataset_id=str(ds.id),
            mode="mock",
            code="py_avg",
            python_config={**CONFIG, "scope": "table", "code": code},
            group_cols=["city"],
            rows=[{"city": "private-city", "gmv_amount": 1}],
        ),
    )
    assert response.json()["code"] == "PYTHON_COMPUTE_FAILED"
    assert "private-city" not in response.text


async def test_bi_periods_and_share(sales, client):
    _, conn, connector, _, viewer = sales
    conn.executemany(
        "INSERT INTO dws_sales_orders(pay_date,region,city,order_status,gmv_amount) "
        "VALUES (?, 'east', ?, 'paid', ?)",
        [("2025-11-30", "上海", 250), ("2026-10-31", "上海", 400), ("2026-10-01", "杭州", 0)],
    )
    spec: dict[str, Any] = {
        "dataset": "dws_sales_orders",
        "metrics": ["gmv"],
        "dimensions": ["city"],
        "time_range": {"column": "pay_date", "start": "2026-11-01", "end": "2026-11-30"},
        "top_n": 1,
        "share": True,
    }
    res = await client.post(RECOMPUTE, headers=viewer, json=spec)
    assert res.status_code == 200, res.text
    assert res.json()["raw_rows"] == [["上海", 500, 0.5]]
    assert "OVER" in connector.executed_sqls[-1] and "LIMIT 1" in connector.executed_sqls[-1]
    spec.update(comparisons=["yoy", "mom"], top_n=2)
    res = await client.post(RECOMPUTE, headers=viewer, json=spec)
    assert res.status_code == 200, res.text
    assert res.json()["raw_rows"] == [["上海", 500, 1, 0.25, 0.5], ["杭州", 300, None, None, 0.3]]
    assert res.json()["llm_call_count"] == 0 and len(connector.executed_sqls) == 4
    assert all("region" in sql and "order_status" in sql for sql in connector.executed_sqls)
    spec["dimensions"] = ["pay_date"]
    spec["time_range"]["granularity"] = "month"
    res = await client.post(RECOMPUTE, headers=viewer, json=spec)
    assert res.json()["raw_rows"] == [["2026-11-01", 1000, 3, 1.5, 1]]
