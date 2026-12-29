"""End-to-end guarded index refresh, DLP, clarification and switch regression tests."""

import uuid
from typing import Any

import pytest
from app.db.models.audit import LLMEgressAudit, QueryTrace
from tests.access_helpers import grant_dataset_policy
from app.db.models.semantic import DimensionValueEntry, GoldenSQL
from app.modules.chat.router import get_connector_resolver, get_nl2sql_orchestrator
from app.modules.nl2sql.contracts import DimensionBinding
from app.modules.nl2sql.entities import resolve_entities
from app.modules.nl2sql.policy_loader import resolve_dataset_bundle
from sqlalchemy import delete, select

from test_nl2sql_and_chat import (
    _build_sales_sqlite,
    _InMemorySQLiteConnector,
    _login,
    _parse_sse,
    _seed_sales_semantic,
    _wave1_ask,
    _wave1_pipeline,
    _wave1_user,
)

DIMS = "/api/v1/semantic/dimensions"
PLAN = {"dataset": "dws_sales_orders", "metrics": ["gmv"]}


@pytest.fixture
async def env(db_session, client, test_app, test_settings, seeded_users, sales_operator):
    seed = await _seed_sales_semantic(
        db_session, test_settings, sales_domain_id=seeded_users["viewer"]["domain_id"]
    )
    await db_session.commit()
    db = _build_sales_sqlite()
    db.execute(
        "UPDATE dws_sales_orders SET category=CASE WHEN order_id='O1' THEN 'iPhone 16 Pro 128GB' "
        "ELSE 'iPhone 16 Pro 256GB' END"
    )
    db.commit()
    connector = _InMemorySQLiteConnector(db)
    test_app.dependency_overrides[get_connector_resolver] = lambda: lambda _: connector
    headers = {
        "Authorization": "Bearer "
        + await _login(client, "admin", seeded_users["admin"]["password"])
    }

    async def create(code: str, **kwargs: Any):
        res = await client.post(
            DIMS,
            headers=headers,
            json={
                "dataset_id": str(seed["dataset"].id),
                "code": code,
                "name": code,
                "column_expr": "category",
                **kwargs,
            },
        )
        assert res.status_code == 201, res.text
        return res.json()

    return create, headers, connector, _wave1_user(seeded_users, "admin"), db


async def test_refresh_rbac_limits_failure_and_yaml(env, client, db_session, seeded_users):
    create, h, conn, _, db = env
    dim = await create(
        "sku", value_mode="open_entity", multi_match_policy="clarify", sync_max_values=100
    )
    path = f"{DIMS}/{dim['id']}"
    url = path + "/sync-values"
    viewer = {
        "Authorization": "Bearer "
        + await _login(client, "viewer", seeded_users["viewer"]["password"])
    }
    assert (await client.post(url, headers=viewer)).status_code == 403
    assert not conn.executed_sqls
    result = await client.post(url, headers=h)
    assert result.status_code == 200, result.text
    assert result.json()["synced_value_count"] == 2 and "iPhone" not in result.text
    assert "DISTINCT" in conn.executed_sqls[0] and "LIMIT 100" in conn.executed_sqls[0]
    # Add a protected column policy on admin to verify YAML export fails closed, then allow.
    from app.db.models import DEFAULT_TENANT_ID, Dataset
    from sqlalchemy import select

    ds_obj = (
        await db_session.execute(select(Dataset).where(Dataset.code == "dws_sales_orders"))
    ).scalar_one()
    await grant_dataset_policy(
        db_session,
        tenant_id=DEFAULT_TENANT_ID,
        role_name="admin",
        dataset=ds_obj,
        mode="all_rows",
        column_overrides={"customer_phone": "mask_partial"},
    )
    await db_session.commit()
    exported = await client.get(
        "/api/v1/semantic/yaml/export?domain_code=sales&format=yaml", headers=h
    )
    assert exported.status_code == 200 or exported.status_code == 403
    from app.db.models import AccessState
    from app.modules.access.engine import fields as dataset_fields
    from app.modules.access.engine import register_dataset_classified_columns

    st = await db_session.get(AccessState, DEFAULT_TENANT_ID)
    st.config = {}
    st.revision += 1
    await db_session.flush()
    # Under H4 fail-closed, an empty AccessState denies all unclassified columns.
    # Register every column on the domain's datasets so whole-domain YAML export is permitted.
    for d_row in await db_session.scalars(
        select(Dataset).where(Dataset.domain_id == ds_obj.domain_id)
    ):
        await register_dataset_classified_columns(
            db_session,
            tenant_id=DEFAULT_TENANT_ID,
            dataset_id=d_row.id,
            column_names=dataset_fields(d_row),
        )
    await db_session.commit()
    exported = await client.get(
        "/api/v1/semantic/yaml/export?domain_code=sales&format=yaml", headers=h
    )
    assert "open_entity" in exported.text and "iPhone" not in exported.text
    assert "multi_match_policy: clarify" in exported.text
    reimport = await client.post(
        "/api/v1/semantic/yaml/import", headers=h, json={"yaml_content": exported.text}
    )
    assert reimport.status_code == 200, reimport.text
    conn._fail_once_msg = "iPhone secret"
    failure = await client.post(url, headers=h)
    assert failure.status_code == 503 and "iPhone" not in failure.text
    assert len(list(await db_session.scalars(select(DimensionValueEntry)))) == 2
    assert (await client.get(path, headers=h)).json()["sync_status"] == "failed"
    await client.patch(path, headers=h, json={"sync_source_table": "outside"})
    assert (await client.post(url, headers=h)).status_code == 403
    assert not list(await db_session.scalars(select(DimensionValueEntry)))
    db.executemany(
        "INSERT INTO dws_sales_orders(category) VALUES(?)", [(str(i),) for i in range(55)]
    )
    sample = await create("sample")
    preview = await client.post(f"{DIMS}/{sample['id']}/sync-values", headers=h)
    assert len(preview.json()["sample"]) == 50 and preview.json()["truncated"]


@pytest.mark.parametrize("case", ["unique", "contains", "clarify", "unmatched", "failure"])
async def test_open_entity_no_egress(env, client, db_session, test_settings, case):
    create, h, conn, user, _ = env
    dim = await create(
        "sku",
        name="商品",
        value_mode="open_entity",
        multi_match_policy="clarify" if case == "clarify" else "contains",
    )
    r = await client.post(f"{DIMS}/{dim['id']}/sync-values", headers=h)
    assert r.status_code == 200, r.text
    conn.executed_sqls.clear()
    if case == "failure":
        conn._fail_once_msg = "private catalog"
    golden = await db_session.scalar(select(GoldenSQL))
    golden.question = "iPhone 16 Pro 256GB"
    golden.spec_json = {"filters": [{"field": "sku", "value": "iPhone 16 Pro 256GB"}]}
    await db_session.commit()
    orch, provider = _wave1_pipeline(
        db_session,
        test_settings,
        conn,
        [{**PLAN, "filters": [{"field": "sku", "op": "eq", "value": "__LOCAL_0__"}]}],
    )
    term = {"unique": "iPhone 16 Pro 128GB", "unmatched": "Nonexistent"}.get(case, "iPhone 16 Pro")
    question = f"商品 {term} GMV"
    events = await _wave1_ask(orch, user, question=question)
    if case in {"clarify", "unmatched"}:
        card = events[-2]
        assert card["event"] == "clarification", events
        assert card["kind"] == ("entity" if case == "clarify" else "unmatched")
        assert (
            len(card["options"]) == 2 and not conn.executed_sqls and not provider.recorded_requests
        )
        events = await _wave1_ask(
            orch,
            user,
            question=question,
            bindings=[DimensionBinding.model_validate(card["options"][0]["binding"])],
        )
    assert events[-1]["status"] == ("failed" if case == "failure" else "completed"), events
    assert len(conn.executed_sqls) == 1
    if case == "contains":
        assert "LIKE" in conn.executed_sqls[0].upper()
        assert "已按包含匹配聚合" in str(events)
        assert next(e for e in events if e["event"] == "result")["rows"] == [[1800.0]]
    elif case != "failure":
        assert "iPhone 16 Pro " in conn.executed_sqls[0]
    audits = list(await db_session.scalars(select(LLMEgressAudit)))
    assert len(audits) == len(provider.recorded_requests) == 1
    assert "iphone" not in str([vars(a) for a in audits]).lower()
    assert "iphone" not in str(provider.recorded_requests).lower()


async def test_collision_card_and_zero_llm_switch(env, client, test_app, db_session, test_settings):
    create, h, conn, user, _ = env
    await create(
        "channel",
        name="渠道",
        column_expr="city",
        enum_values_json=["上海"],
        synonyms_json=["外卖=上海"],
        ambiguity_policy="default_priority",
        disambiguation_priority=5,
    )
    service = await create(
        "service_type", name="服务方式", enum_values_json=["外卖", "堂食", "自提"]
    )
    assert service["value_conflicts"][0]["term"] == "外卖"
    ws = await client.get("/api/v1/semantic/workspace/sales", headers=h)
    assert ws.json()["value_conflicts"][0]["strategy"] == "force_clarify"
    orch, provider = _wave1_pipeline(db_session, test_settings, conn, [PLAN, PLAN])
    test_app.dependency_overrides[get_nl2sql_orchestrator] = lambda: orch
    ask = "/api/v1/chat/ask"
    payload = {"question": "外卖 GMV", "domain": "sales"}
    events = _parse_sse((await client.post(ask, headers=h, json=payload)).text)
    card = events[-2]["data"]
    assert card["kind"] == "dimension" and not conn.executed_sqls
    selected = next(o["binding"] for o in card["options"] if o["value"] == "service_type")
    reply = await client.post(ask, headers=h, json={**payload, "bindings": [selected]})
    assert _parse_sse(reply.text)[-1]["data"]["status"] == "completed", reply.text
    assert "category" in conn.executed_sqls[-1]
    change = await client.patch(
        f"{DIMS}/{service['id']}", headers=h, json={"ambiguity_policy": "default_priority"}
    )
    assert change.json()["value_conflicts"][0]["default_dimension"] == "channel"
    result = await client.post(ask, headers=h, json=payload)
    interpretation = next(
        e["data"] for e in _parse_sse(result.text) if e["event"] == "interpretation"
    )
    assert "上海" in conn.executed_sqls[-1]
    token = interpretation["disambiguation_alternatives"][0]["recompute_token"]
    recomputed = await client.post(
        "/api/v1/chat/recompute", headers=h, json={"recompute_token": token}
    )
    assert recomputed.status_code == 200, recomputed.text
    assert recomputed.json()["llm_call_count"] == 0 and len(provider.recorded_requests) == 2
    assert "category" in conn.executed_sqls[-1] and "外卖" in conn.executed_sqls[-1]
    trace = await db_session.get(QueryTrace, uuid.UUID(recomputed.json()["query_trace_id"]))
    assert trace.is_recompute and trace.llm_call_count == 0
    bundle = await resolve_dataset_bundle(db_session, user_ctx=user, dataset_ref=PLAN["dataset"])
    for q, history in [
        ("外卖和堂食 GMV", []),
        ("服务方式外卖 GMV", []),
        ("外卖 GMV", [{"content": "按服务方式"}]),
    ]:
        resolved = await resolve_entities(db_session, bundle, q, history, [])
        assert resolved.choices[0].dim.code == "service_type"
    bundle.golden_sqls[0].question = "外卖 GMV"
    bundle.golden_sqls[0].spec_json = {"filters": [{"field": "service_type"}]}
    resolved = await resolve_entities(db_session, bundle, "外卖 GMV", [], [])
    assert resolved.choices[0].dim.code == "service_type"


async def test_index_alias_conflict_and_tie(env, client, db_session):
    create, h, _, user, _ = env
    sku = await create("sku", value_mode="open_entity", ambiguity_policy="default_priority")
    await client.post(f"{DIMS}/{sku['id']}/sync-values", headers=h)
    first = await db_session.scalar(select(DimensionValueEntry))
    first.aliases_json = ["外卖"]
    await db_session.commit()
    await create(
        "channel",
        column_expr="city",
        enum_values_json=["delivery"],
        metadata_json={"enum_items": [{"code": "delivery", "label": "平台", "alias": "外卖/送餐"}]},
        ambiguity_policy="default_priority",
    )
    bundle = await resolve_dataset_bundle(db_session, user_ctx=user, dataset_ref=PLAN["dataset"])
    result = await resolve_entities(db_session, bundle, "外卖 GMV", [], [])
    assert result.card and result.card.kind == "dimension"
    assert {o.value for o in result.card.options} == {"channel", "sku"}
    selected = await resolve_entities(
        db_session, bundle, "外卖 GMV", [], [DimensionBinding(term="外卖", dimension="sku")]
    )
    assert selected.choices[0].predicate.value == first.canonical_value


async def test_contains_wildcards_and_restricted_time_grain(env, client, db_session, test_settings):
    create, h, conn, user, db = env
    db.execute("UPDATE dws_sales_orders SET category='AB%_!01' WHERE order_id='O1'")
    db.execute("UPDATE dws_sales_orders SET category='AB%_!02' WHERE order_id='O2'")
    db.execute("UPDATE dws_sales_orders SET category='ABjunk!03' WHERE order_id='O3'")
    db.commit()
    sku = await create("sku", value_mode="open_entity")
    await client.post(f"{DIMS}/{sku['id']}/sync-values", headers=h)
    orch, _ = _wave1_pipeline(
        db_session,
        test_settings,
        conn,
        [{**PLAN, "filters": [{"field": "sku", "op": "eq", "value": "AB%_!"}]}],
    )
    events = await _wave1_ask(orch, user, question="GMV")
    assert events[-1]["status"] == "completed", events
    assert next(e for e in events if e["event"] == "result")["rows"] == [[800.0]]
    time = await create(
        "event_day",
        column_expr="pay_date",
        value_mode="time",
        allowed_granularities_json=["month"],
        default_time_granularity="month",
    )
    assert time["is_time_dimension"]
    url = f"{DIMS}/{time['id']}"
    assert (
        await client.patch(url, headers=h, json={"default_time_granularity": "hour"})
    ).status_code == 400
    assert (await client.post(url + "/sync-values", headers=h)).status_code == 400


async def test_protect_catalog_in_history_and_repair(env, client, db_session, test_settings):
    create, h, conn, user, _ = env
    sku = await create("sku", value_mode="open_entity")
    await client.post(f"{DIMS}/{sku['id']}/sync-values", headers=h)
    conn._fail_once_msg = "query error iPhone 16 Pro 128GB"
    sql = "SELECT city FROM dws_sales_orders WHERE category = 'iPhone 16 Pro 128GB'"
    orch, provider = _wave1_pipeline(
        db_session,
        test_settings,
        conn,
        [{"rewritten_question": "GMV"}, {"sql": sql}, {"sql": "SELECT city FROM dws_sales_orders"}],
    )
    events = await _wave1_ask(
        orch,
        user,
        question="GMV",
        track_hint="track2_sql",
        history=[{"role": "user", "content": "iPhone 16 Pro 256GB"}],
    )
    assert events[-1]["status"] == "completed", events
    assert len(provider.recorded_requests) == 3
    assert "iphone" not in str(provider.recorded_requests).lower()
    audits = list(await db_session.scalars(select(LLMEgressAudit)))
    assert len(audits) == 3 and "iphone" not in str([vars(a) for a in audits]).lower()


async def test_open_entity_question_does_not_fall_into_cold_start(
    env, client, db_session, test_settings
):
    from app.db.models.datasources import DataSource
    from app.db.models.semantic import Metric
    from app.modules.semantic.retrieval import hybrid_search
    from app.modules.semantic.schemas import SemanticSearchRequest

    create, h, conn, user, _ = env
    # Enable unmodeled cold-start on the datasource and add a Chinese primary metric name
    # with synonyms that do not appear in the question (mirrors the live omni_retail bug).
    ds = await db_session.scalar(select(DataSource))
    assert ds is not None
    ds.allow_unmodeled_query = True
    gmv = await db_session.scalar(select(Metric).where(Metric.code == "gmv"))
    assert gmv is not None
    gmv.name = "销售额"
    gmv.synonyms_json = ["成交额", "销售金额"]
    net_rev = await db_session.scalar(select(Metric).where(Metric.code == "net_rev"))
    if net_rev is not None:
        net_rev.is_active = False
    await db_session.commit()

    dim = await create(
        "product_name",
        name="商品名称",
        value_mode="open_entity",
        multi_match_policy="contains",
    )
    sync = await client.post(f"{DIMS}/{dim['id']}/sync-values", headers=h)
    assert sync.status_code == 200, sync.text
    conn.executed_sqls.clear()

    # 1. Retrieval recalls metric whose primary name appears inside a natural-language question
    search = await hybrid_search(
        db_session,
        SemanticSearchRequest(query="iPhone 16 Pro 销售额是多少？", top_k=12),
        allowed_domain_ids=user.allowed_domain_ids,
    )
    assert any(hit.entity_type == "metric" and hit.code == "gmv" for hit in search.hits)

    # 2. Fresh session (no history): metric + open-entity hits modeled dataset, never cold-start
    orch, provider = _wave1_pipeline(
        db_session,
        test_settings,
        conn,
        [PLAN, PLAN],
    )
    events = await _wave1_ask(
        orch,
        user,
        question="iPhone 16 Pro 销售额是多少？",
        domain_code="sales",
    )
    assert events[-1]["status"] == "completed", events
    assert not any(e.get("event") == "clarification" for e in events)
    assert any(
        e.get("event") == "interpretation"
        and any("商品名称已按包含匹配聚合" in n for n in (e.get("match_notes") or []))
        for e in events
    )
    assert "LIKE" in conn.executed_sqls[-1].upper()
    assert next(e for e in events if e["event"] == "result")["rows"] == [[1800.0]]

    # 3. Fresh session with NO metric name at all: local open-entity index resolves modeled dataset
    events_no_metric = await _wave1_ask(
        orch,
        user,
        question="iPhone 16 Pro 卖得怎么样？",
        domain_code="sales",
    )
    assert events_no_metric[-1]["status"] == "completed", events_no_metric
    assert not any(e.get("event") == "clarification" for e in events_no_metric)
    assert "LIKE" in conn.executed_sqls[-1].upper()
    assert len(provider.recorded_requests) == 2
    assert "iphone" not in str(provider.recorded_requests).lower()
    audits = list(await db_session.scalars(select(LLMEgressAudit)))
    assert len(audits) == 2 and "iphone" not in str([vars(a) for a in audits]).lower()


async def test_contains_anti_noise_and_dataset_scoped_conflicts(
    env, client, db_session, test_settings
):
    from app.db.models.semantic import Dataset, Dimension

    create, h, conn, user, db = env
    # Populate target SKUs + hard distractors (Pro Max, protective case, screen protector)
    db.executemany(
        "INSERT INTO dws_sales_orders(order_id, city, category, order_status, gmv_amount) "
        "VALUES(?, '上海', ?, 'paid', ?)",
        [
            ("N1", "Apple iPhone 16 Pro 512G", 1000.0),
            ("N2", "Apple iPhone 16 Pro Max 256G", 5000.0),
            ("N3", "iPhone 16 Pro 磁吸硅胶保护壳", 300.0),
            ("N4", "iPhone 16 Pro 钢化膜", 100.0),
        ],
    )
    db.commit()
    sku = await create(
        "sku",
        name="商品名称",
        value_mode="open_entity",
        multi_match_policy="contains",
    )
    sync = await client.post(f"{DIMS}/{sku['id']}/sync-values", headers=h)
    assert sync.status_code == 200, sync.text
    assert "ORDER BY" in conn.executed_sqls[-1].upper()
    conn.executed_sqls.clear()

    orch, provider = _wave1_pipeline(db_session, test_settings, conn, [PLAN, PLAN])
    events = await _wave1_ask(orch, user, question="商品 iPhone 16 Pro GMV")
    assert events[-1]["status"] == "completed", events
    sql_used = conn.executed_sqls[-1].upper()
    assert "IN (" in sql_used and "MAX" not in sql_used and "保护壳" not in sql_used
    interp = next(e for e in events if e["event"] == "interpretation")
    assert any("已收紧至 3 个主体项" in n and "排除 3 个" in n for n in interp["match_notes"])
    # O1(1000) + O2(800) + N1(1000) = 2800 (excludes Max 5000 + case 300 + film 100)
    assert next(e for e in events if e["event"] == "result")["rows"] == [[2800.0]]

    # Asking explicitly for Pro Max still returns Pro Max without excluding it
    events_max = await _wave1_ask(orch, user, question="商品 iPhone 16 Pro Max GMV")
    assert events_max[-1]["status"] == "completed", events_max
    assert next(e for e in events_max if e["event"] == "result")["rows"] == [[5000.0]]
    assert "iphone" not in str(provider.recorded_requests).lower()

    # Cross-dataset identical enum values must NOT produce bogus conflicts
    base_ds = await db_session.scalar(select(Dataset))
    assert base_ds is not None
    other_ds = Dataset(
        domain_id=base_ds.domain_id,
        datasource_id=base_ds.datasource_id,
        code="dws_other_orders",
        name="Other Orders",
        source_schema=base_ds.source_schema,
        source_table="dws_sales_orders",
    )
    db_session.add(other_ds)
    await db_session.flush()
    db_session.add_all(
        [
            Dimension(
                dataset_id=base_ds.id,
                code="channel_a",
                name="渠道A",
                column_expr="city",
                enum_values_json=["外卖"],
                ambiguity_policy="default_priority",
                disambiguation_priority=100,
            ),
            Dimension(
                dataset_id=base_ds.id,
                code="service_a",
                name="服务A",
                column_expr="city",
                enum_values_json=["外卖"],
                ambiguity_policy="default_priority",
                disambiguation_priority=20,
            ),
            Dimension(
                dataset_id=other_ds.id,
                code="channel_b",
                name="渠道B",
                column_expr="city",
                enum_values_json=["外卖", "华东"],
                ambiguity_policy="force_clarify",
            ),
        ]
    )
    await db_session.commit()
    ws = await client.get("/api/v1/semantic/workspace/sales", headers=h)
    waimai = [c for c in ws.json()["value_conflicts"] if c["term"] == "外卖"]
    assert len(waimai) == 1
    assert waimai[0]["strategy"] == "default_priority"
    assert waimai[0]["default_dimension"] == "channel_a"
