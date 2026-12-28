"""V2 decision, guard, preview, account and migration-boundary regressions."""

from uuid import uuid4

import pytest
from app.db.models import Dataset, DataSource, Domain
from app.modules.access.engine import binding, decision, rules_for
from app.modules.access.management import portable
from app.modules.access.models import (
    Attribute,
    Condition,
    Config,
    Membership,
    Organization,
    Policy,
    Template,
)
from app.modules.access.preview import simulate
from app.modules.nl2sql.policy_loader import ResolvedDatasetBundle
from app.modules.query_guard import QueryGuardError, SqlGlotQueryGuardrail, UserSecurityContext
from pydantic import ValidationError


def configured():
    domain = Domain(id=uuid4(), name="演示", code="data")
    source = DataSource(id=uuid4(), max_rows=100, engine_type="duckdb")
    ds = Dataset(
        id=uuid4(),
        domain_id=domain.id,
        datasource_id=source.id,
        source_table="orders",
        columns_json=[{"name": c} for c in ("unit", "zone", "contact", "flag")],
    )
    member = Membership(orgs=["总部", "兼职"], values={"辖区": "客户区域"})
    cfg = Config(
        operations={"业务": ["chat:ask"], "禁止": []},
        organizations={
            "总部": Organization(name="总部", code="org1"),
            "下级": Organization(name="下级", parent="总部", code="org2"),
            "兼职": Organization(name="兼职", code="org3"),
        },
        attributes={"辖区": Attribute(name="辖区")},
        members={str(uuid4()): member},
    )
    protection = dict(unit="allow", zone="allow", contact="mask_partial", flag="deny")
    cfg.policies = [
        Policy(
            role="业务",
            dataset=ds.id,
            binding=binding(ds),
            columns=protection,
            allow=[
                [
                    Condition(column="unit", source="tree"),
                    Condition(column="zone", source="attribute", key="辖区"),
                ],
                [Condition(column="unit", source="primary")],
            ],
        ),
        Policy(
            role="禁止",
            dataset=ds.id,
            binding=binding(ds),
            columns=protection,
            deny=[[Condition(column="flag", source="constant", key="受限值")]],
        ),
    ]
    return cfg, member, ds, source, domain


def test_deny_missing_even_with_second_grant_and_template_boundaries():
    cfg, member, ds, _, _ = configured()
    cfg.policies.append(Policy(role="全量", dataset=ds.id, all_rows=True, binding=binding(ds)))
    result = decision(ds, cfg, Membership(orgs=member.orgs), ["业务", "全量"], False)
    assert "缺少必要属性" in result["reason"]
    assert "reason" in decision(ds, cfg, member, ["admin"], False)
    payload = portable(cfg)
    text = payload.model_dump_json()
    assert not any(
        v in text for v in ("客户区域", "org1", "受限值", str(ds.id), "contact", "members")
    )
    assert all(o.code is None for o in payload.organizations)
    with pytest.raises(ValidationError):
        Template.model_validate({**payload.model_dump(), "users": [{"password": "sensitive"}]})
    ds.source_table = "changed"
    assert "映射" in decision(ds, cfg, member, ["业务"], False)["reason"]


def test_synthetic_rows_execute_real_guard_with_ban_mask_and_hiding():
    cfg, member, ds, source, domain = configured()
    scope = decision(ds, cfg, member, ["业务", "禁止"], False)
    assert scope["grants"][0]["groups"][0][0]["values"] == ["org1", "org2", "org3"]
    ctx = UserSecurityContext(
        user_id=uuid4(),
        username="member",
        email="m@test",
        scopes={ds.id: scope},
        allowed_domain_ids=[domain.id],
        capabilities=["chat:ask"],
    )
    assert not ctx.dataset_allowed(uuid4(), domain.id)
    rls, cls = rules_for(scope)
    bundle = ResolvedDatasetBundle(
        domain=domain,
        dataset=ds,
        datasource=source,
        dialect="duckdb",
        rls_rules=rls,
        cls_rules=cls,
        mapped=True,
    )
    preview = simulate(ctx, bundle)
    assert "flag" not in preview["columns"]
    assert [r["state"] for r in preview["rows"]] == ["ok", "deny", "ok", "deny", "out"]
    assert "****" in preview["rows"][0]["values"][2]
    for sql in ("SELECT flag FROM orders", "SELECT lower(contact) FROM orders"):
        with pytest.raises(QueryGuardError):
            SqlGlotQueryGuardrail().validate_and_rewrite(
                sql, user_ctx=ctx, dataset_cfg=bundle.build_guard_config()
            )
    assert ctx.stamp != ctx.model_copy(update={"revision": 1}).stamp

    # A second matching grant cannot reveal a hidden cell. A non-overlapping
    # row must retain its original partial mask.
    cfg.policies.append(
        Policy(
            role="限阅",
            dataset=ds.id,
            binding=binding(ds),
            columns={**cfg.policies[0].columns, "contact": "deny"},
            allow=[[Condition(column="zone", source="attribute", key="辖区")]],
        )
    )
    scope = decision(ds, cfg, member, ["业务", "限阅"], False)
    bundle.rls_rules, bundle.cls_rules = rules_for(scope)
    ctx.scopes = {ds.id: scope}
    rows = simulate(ctx, bundle)["rows"]
    assert rows[0]["values"][2] is None
    assert "****" in rows[1]["values"][2]


async def test_admin_no_business_rights_and_atomic_edits(client, seeded_users):
    async def login(name, password):
        r = await client.post("/api/v1/auth/login", json=dict(username=name, password=password))
        assert r.status_code == 200
        return {"Authorization": "Bearer " + r.json()["access_token"]}

    admin = await login("admin", seeded_users["admin"]["password"])
    path = "/api/v1/access"
    for route in ("/chat/sessions", "/audit/traces", "/semantic/metrics"):
        assert (await client.get("/api/v1" + route, headers=admin)).status_code == 403
    snap = (await client.get(path, headers=admin)).json()
    assert not snap["attributes"] and not snap["organizations"]
    assert "password" not in str(snap)
    me = next(u for u in snap["users"] if u["username"] == "admin")
    me.pop("legacy")
    me.update(active=False, roles=[])

    async def put(revision, **kwargs):
        return await client.put(path, headers=admin, json=dict(revision=revision, **kwargs))

    assert (await put(0, account=me)).status_code == 403
    role = dict(name="问数员", operations=["chat:ask"])
    assert (await put(0, role=role)).status_code == 200
    assert (await put(0, role=role)).status_code == 409
    account = dict(username="member", display_name="成员", roles=["问数员"], password="Initial-123")
    assert (await put(1, account=account)).status_code == 200
    user = await login("member", account["password"])
    assert (await client.get(path, headers=user)).status_code == 403
    assert (await client.get("/api/v1/chat/sessions", headers=user)).status_code == 200
    assert (await put(2, role={**role, "operations": []})).status_code == 200
    assert (await client.get("/api/v1/chat/sessions", headers=user)).status_code == 401
    exported = (await client.get(path + "/template", headers=admin)).text
    assert account["password"] not in exported and "member" not in exported
    assert (
        await client.post("/api/v1/governance/users", headers=admin, json=account)
    ).status_code == 403
