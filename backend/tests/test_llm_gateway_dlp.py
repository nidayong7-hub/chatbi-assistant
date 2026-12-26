"""Tests for LLM Gateway routing, Egress DLP <MASK_n> redaction, hard blocks, and audits."""

from __future__ import annotations

import json
import uuid

import httpx
import pytest
from app.core.config import Settings
from app.db.models.audit import LLMEgressAudit, QueryTrace, QueryTraceStep
from app.db.models.auth import User
from app.modules.llm_gateway import (
    AnthropicProvider,
    EgressBlockedError,
    EnterpriseEgressDLP,
    LLMGateway,
    LLMProviderError,
    LLMRequest,
    MockTestProvider,
    OpenAICompatibleProvider,
)
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession


class _PlanOutput(BaseModel):
    metric: str
    dimension: str


def test_dlp_masks_pii_credentials_and_network_identifiers() -> None:
    dlp = EnterpriseEgressDLP()
    raw_secret = "SuperDbPassword!123"
    raw_dsn = "postgresql+asyncpg://admin:SecretPass@10.24.8.10:5432/dw_sales"
    raw_phone = "13812345678"
    raw_email = "alice.zhang@example.com"
    raw_id = "110101199001011234"
    raw_api_key = "sk-proj-abcdef1234567890XYZ"
    raw_host = "pg-prod-01.internal"

    result = dlp.sanitize_with_map(
        provider="mock",
        model_name="test-model",
        dlp_level="L1",
        messages=[
            {
                "role": "user",
                "content": (
                    f"联系 {raw_phone} 或 {raw_email}，身份证 {raw_id}，"
                    f"再次提及 {raw_phone}。连接 {raw_dsn} password={raw_secret} "
                    f"key={raw_api_key} host={raw_host}"
                ),
            }
        ],
    )
    sanitized_text = result.payload.sanitized_messages[0]["content"]
    for forbidden in (raw_secret, raw_dsn, raw_phone, raw_email, raw_id, raw_api_key, raw_host):
        assert forbidden not in sanitized_text
    assert "<MASK_1>" in sanitized_text
    # Repeated phone number MUST reuse the exact same placeholder
    assert result.payload.redaction_count >= 6
    assert result.unmask_text(sanitized_text) == (
        f"联系 {raw_phone} 或 {raw_email}，身份证 {raw_id}，"
        f"再次提及 {raw_phone}。连接 {raw_dsn} password={raw_secret} "
        f"key={raw_api_key} host={raw_host}"
    )


def test_dlp_blocks_no_egress_domain_and_table() -> None:
    dlp = EnterpriseEgressDLP(extra_no_egress_tables={"dw_hr.payroll"})

    with pytest.raises(EgressBlockedError) as exc1:
        dlp.sanitize_and_authorize(
            provider="mock",
            model_name="m",
            messages=[{"role": "user", "content": "本月工资总额？"}],
            metadata={"no_egress": True},
        )
    assert "NO_EGRESS_POLICY" in exc1.value.matched_rules

    with pytest.raises(EgressBlockedError) as exc2:
        dlp.sanitize_and_authorize(
            provider="mock",
            model_name="m",
            messages=[{"role": "user", "content": "查询薪酬表"}],
            metadata={"referenced_tables": ["dw_hr.payroll"]},
        )
    assert "NO_EGRESS_TABLE_BLOCKED" in exc2.value.matched_rules


def test_dlp_blocks_raw_detail_rows_and_db_error_stacks() -> None:
    dlp = EnterpriseEgressDLP()

    # Metadata flag indicating raw rows
    with pytest.raises(EgressBlockedError) as exc_meta:
        dlp.sanitize_and_authorize(
            provider="mock",
            model_name="m",
            dlp_level="L1",
            messages=[{"role": "user", "content": "分析结果"}],
            metadata={"contains_raw_rows": True},
        )
    assert "RAW_DETAIL_ROWS_BLOCKED" in exc_meta.value.matched_rules

    # Inline JSON row dump
    row_dump = json.dumps(
        [
            {"order_id": "O1", "phone": "13800001111", "gmv_amount": 120.5},
            {"order_id": "O2", "phone": "13900002222", "gmv_amount": 340.0},
        ]
    )
    with pytest.raises(EgressBlockedError) as exc_json:
        dlp.sanitize_and_authorize(
            provider="mock",
            model_name="m",
            dlp_level="L1",
            messages=[{"role": "user", "content": f"请分析这些订单明细：{row_dump}"}],
        )
    assert "RAW_DETAIL_ROWS_BLOCKED" in exc_json.value.matched_rules

    # Inline schema descriptor JSON MUST be allowed in L1!
    schema_json = json.dumps(
        [
            {"name": "region", "type": "varchar", "comment": "大区"},
            {"name": "gmv_amount", "type": "decimal", "comment": "成交额"},
        ],
        ensure_ascii=False,
    )
    ok_schema = dlp.sanitize_and_authorize(
        provider="mock",
        model_name="m",
        dlp_level="L1",
        messages=[{"role": "user", "content": f"表结构：{schema_json}"}],
    )
    assert ok_schema.redaction_count == 0

    # L2 allows explicitly approved aggregated summary (still blocks raw rows!)
    ok_l2 = dlp.sanitize_and_authorize(
        provider="mock",
        model_name="m",
        dlp_level="L2",
        messages=[
            {
                "role": "user",
                "content": json.dumps(
                    [
                        {"region": "华东", "gmv_amount": 120000},
                        {"region": "华南", "gmv_amount": 95000},
                    ],
                    ensure_ascii=False,
                ),
            }
        ],
        metadata={"is_aggregated_summary": True},
    )
    assert ok_l2.dlp_level == "L2"

    # Raw DB error stack traces blocked even in L3
    db_stack = (
        "Traceback (most recent call last):\n"
        '  File "/app/db.py", line 42, in execute\n'
        "asyncpg.exceptions.UndefinedColumnError: column foo does not exist"
    )
    with pytest.raises(EgressBlockedError) as exc_stack:
        dlp.sanitize_and_authorize(
            provider="mock",
            model_name="m",
            dlp_level="L3",
            messages=[{"role": "user", "content": db_stack}],
            metadata={"approved_zdr": True},
        )
    assert "RAW_DB_ERROR_STACK_BLOCKED" in exc_stack.value.matched_rules


async def test_gateway_writes_audits_and_trace_steps_without_leaking_secrets(
    db_session: AsyncSession,
    test_settings: Settings,
    seeded_users: dict[str, dict[str, object]],
) -> None:
    user = (await db_session.execute(select(User).where(User.username == "admin"))).scalar_one()
    trace = QueryTrace(
        request_id="req-dlp-001",
        user_id=user.id,
        question="统计华东净营收",
        track="track1_spec",
    )
    db_session.add(trace)
    await db_session.commit()
    await db_session.refresh(trace)

    mock_provider = MockTestProvider(
        default_content='{"metric": "net_rev", "dimension": "region"}',
        prompt_tokens=111,
        completion_tokens=22,
    )
    gw = LLMGateway(settings=test_settings, session=db_session, provider=mock_provider)

    phone = "13987654321"
    secret = "TopSecretToken999"
    plan, result = await gw.structured_json(
        response_model=_PlanOutput,
        messages=[
            {"role": "system", "content": "Output strict JSON."},
            {"role": "user", "content": f"帮我查手机号 {phone}，token={secret}"},
        ],
        user_id=user.id,
        query_trace_id=trace.id,
        request_id="req-dlp-001",
        stage="plan_spec",
        step_name="规划 SemanticQuerySpec",
    )
    assert plan == _PlanOutput(metric="net_rev", dimension="region")
    assert result.audit_id is not None
    assert result.trace_step_id is not None

    # Provider received ONLY redacted <MASK_n> text
    sent_text = mock_provider.recorded_requests[0].messages[1]["content"]
    assert phone not in sent_text
    assert secret not in sent_text
    assert "<MASK_1>" in sent_text
    assert "<MASK_2>" in sent_text

    # Audit & QueryTraceStep persisted cleanly with zero raw PII/secrets
    audit = await db_session.get(LLMEgressAudit, result.audit_id)
    assert audit is not None
    assert audit.allowed is True
    assert audit.redaction_count == 2
    assert audit.prompt_tokens == 111
    assert audit.completion_tokens == 22
    assert phone not in (audit.block_reason or "")

    step = await db_session.get(QueryTraceStep, result.trace_step_id)
    assert step is not None
    assert step.span_kind == "LLM"
    assert step.status == "ok"
    assert step.redaction_count == 2
    assert phone not in json.dumps(step.messages_json, ensure_ascii=False)
    assert secret not in json.dumps(step.messages_json, ensure_ascii=False)

    await db_session.refresh(trace)
    assert trace.llm_call_count == 1

    # Now trigger a hard block (no_egress) and verify audit + blocked step are persisted
    with pytest.raises(EgressBlockedError):
        await gw.chat_completion(
            messages=[{"role": "user", "content": f"绝密薪酬 {uuid.uuid4().hex}"}],
            metadata={"no_egress": True},
            user_id=user.id,
            query_trace_id=trace.id,
            request_id="req-dlp-002",
        )

    blocked_audit = (
        await db_session.execute(
            select(LLMEgressAudit).where(LLMEgressAudit.request_id == "req-dlp-002")
        )
    ).scalar_one()
    assert blocked_audit.allowed is False
    assert "NO_EGRESS_POLICY" in blocked_audit.matched_rules_json

    blocked_steps = (
        (
            await db_session.execute(
                select(QueryTraceStep).where(
                    QueryTraceStep.query_trace_id == trace.id,
                    QueryTraceStep.status == "blocked",
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(blocked_steps) == 1
    assert blocked_steps[0].error_code == "LLM_EGRESS_BLOCKED"
    # Provider must NOT have been called for the blocked request
    assert len(mock_provider.recorded_requests) == 1


async def test_openai_and_anthropic_providers_retry_and_json_mode() -> None:
    calls_oai = 0

    def oai_handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls_oai
        calls_oai += 1
        if calls_oai == 1:
            return httpx.Response(429, json={"error": "rate_limited"})
        body = json.loads(request.content)
        assert body["response_format"] == {"type": "json_object"}
        return httpx.Response(
            200,
            json={
                "model": "gpt-4o-mini",
                "choices": [{"message": {"content": '{"metric": "gmv", "dimension": "city"}'}}],
                "usage": {"prompt_tokens": 30, "completion_tokens": 10},
            },
        )

    oai = OpenAICompatibleProvider(
        api_base_url="https://api.openai.example/v1",
        api_key="sk-test-key",
        transport=httpx.MockTransport(oai_handler),
        retry_base_delay=0.001,
    )
    res_oai = await oai.complete(
        LLMRequest(
            model="gpt-4o-mini",
            messages=[{"role": "user", "content": "hi"}],
            json_mode=True,
            max_retries=2,
        )
    )
    assert calls_oai == 2
    assert res_oai.parsed_json == {"metric": "gmv", "dimension": "city"}
    assert res_oai.prompt_tokens == 30

    def anth_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert body["system"] == "Be concise."
        assert request.headers["x-api-key"] == "sk-ant-test"
        return httpx.Response(
            200,
            json={
                "model": "claude-3-5-sonnet",
                "content": [{"type": "text", "text": '```json\n{"ok": true}\n```'}],
                "usage": {"input_tokens": 25, "output_tokens": 8},
            },
        )

    anth = AnthropicProvider(
        api_base_url="https://api.anthropic.example/v1",
        api_key="sk-ant-test",
        transport=httpx.MockTransport(anth_handler),
        retry_base_delay=0.001,
    )
    res_anth = await anth.complete(
        LLMRequest(
            model="claude-3-5-sonnet",
            messages=[
                {"role": "system", "content": "Be concise."},
                {"role": "user", "content": "test"},
            ],
            json_mode=True,
        )
    )
    assert res_anth.parsed_json == {"ok": True}
    assert res_anth.completion_tokens == 8

    # Error never leaks api_key
    failing = OpenAICompatibleProvider(
        api_base_url="https://api.openai.example/v1",
        api_key="sk-ultra-secret-value",
        transport=httpx.MockTransport(lambda _r: httpx.Response(401, text="bad key")),
        retry_base_delay=0.001,
    )
    with pytest.raises(LLMProviderError) as exc:
        await failing.complete(
            LLMRequest(model="m", messages=[{"role": "user", "content": "x"}], max_retries=0)
        )
    assert "sk-ultra-secret-value" not in exc.value.detail


def test_dlp_cancels_l3_raw_rows_exception_and_blocks_split_and_single_rows() -> None:
    dlp = EnterpriseEgressDLP()

    # L3 + approved_zdr MUST STILL block raw detail rows metadata flag
    with pytest.raises(EgressBlockedError) as exc_l3_meta:
        dlp.sanitize_and_authorize(
            provider="mock",
            model_name="m",
            dlp_level="L3",
            messages=[{"role": "user", "content": "请总结"}],
            metadata={"contains_raw_rows": True, "approved_zdr": True},
        )
    assert "RAW_DETAIL_ROWS_BLOCKED" in exc_l3_meta.value.matched_rules

    # L3 + approved_zdr MUST STILL block inline JSON rows
    with pytest.raises(EgressBlockedError):
        dlp.sanitize_and_authorize(
            provider="mock",
            model_name="m",
            dlp_level="L3",
            messages=[
                {
                    "role": "user",
                    "content": '[{"order_id": "O1", "phone": "13800138000", "amount": 50}]',
                }
            ],
            metadata={"approved_zdr": True},
        )

    # Single-row JSON object
    with pytest.raises(EgressBlockedError):
        dlp.sanitize_and_authorize(
            provider="mock",
            model_name="m",
            dlp_level="L1",
            messages=[
                {"role": "user", "content": '单行数据：{"order_id": "O99", "gmv_amount": 88.5}'}
            ],
        )

    # JSONL rows
    jsonl = '{"order_id": "O1", "amount": 10}\n{"order_id": "O2", "amount": 20}'
    with pytest.raises(EgressBlockedError):
        dlp.sanitize_and_authorize(
            provider="mock",
            model_name="m",
            dlp_level="L1",
            messages=[{"role": "user", "content": jsonl}],
        )

    # CSV rows
    csv_text = "order_id,city,amount\nO1,Shanghai,100\nO2,Beijing,200"
    with pytest.raises(EgressBlockedError):
        dlp.sanitize_and_authorize(
            provider="mock",
            model_name="m",
            dlp_level="L1",
            messages=[{"role": "user", "content": csv_text}],
        )

    # Cross-message split detail rows (header in msg 1, rows in msg 2)
    with pytest.raises(EgressBlockedError):
        dlp.sanitize_and_authorize(
            provider="mock",
            model_name="m",
            dlp_level="L1",
            messages=[
                {"role": "user", "content": "order_id,city,amount"},
                {"role": "user", "content": "O1,Shanghai,100"},
            ],
        )


def test_dlp_masks_adversarial_obfuscated_pii_and_new_secret_formats() -> None:
    dlp = EnterpriseEgressDLP()
    obf_phone_space = "138 1234 5678"
    obf_phone_hyphen = "139-8765-4321"
    obf_phone_fullwidth = "１３７１２３４５６７８"
    obf_phone_zw = "136\u200b1234\u200d5678"
    obf_id = "110101 19900101 1234"
    obf_email = "alice [at] example [dot] com"
    aws_secret = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"
    glpat = "glpat-abcdefghijklmnop1234"
    xoxb = "xoxb-1234567890-abcdef123456"
    jwt_tok = (
        "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTYifQ.SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c"
    )
    ipv6 = "2001:0db8:85a3::8a2e:0370:7334"
    sqlserver_dsn = "sqlserver://sa:StrongPass!1@db.corp:1433/master"

    res = dlp.sanitize_with_map(
        provider="mock",
        model_name="m",
        dlp_level="L1",
        messages=[
            {
                "role": "user",
                "content": (
                    f"p1={obf_phone_space} p2={obf_phone_hyphen} p3={obf_phone_fullwidth} "
                    f"p4={obf_phone_zw} id={obf_id} mail={obf_email} "
                    f"aws_secret_access_key={aws_secret} g={glpat} s={xoxb} "
                    f"j={jwt_tok} v6={ipv6} d={sqlserver_dsn}"
                ),
            }
        ],
    )
    sanitized = res.payload.sanitized_messages[0]["content"]
    for leak in (
        "1234 5678",
        "8765-4321",
        obf_phone_fullwidth,
        obf_phone_zw,
        "19900101",
        "alice [at] example",
        aws_secret,
        glpat,
        xoxb,
        jwt_tok,
        ipv6,
        sqlserver_dsn,
        "StrongPass!1",
    ):
        assert leak not in sanitized
    assert res.payload.redaction_count >= 11


async def test_gateway_auto_loads_db_no_egress_and_audits_all_error_paths(
    db_session: AsyncSession,
    test_settings: Settings,
    seeded_users: dict[str, dict[str, object]],
) -> None:
    from app.db.models.datasources import DataSource
    from app.db.models.semantic import Dataset, Domain

    user = (await db_session.execute(select(User).where(User.username == "admin"))).scalar_one()
    ds = DataSource(
        name="hr_pg_test",
        engine_type="postgresql",
        connection_meta_json={"database": "hr"},
        credentials_encrypted="v1:dummy",
        encryption_key_version="v1",
        is_read_only=True,
        is_active=True,
        last_test_status="ok_readonly",
    )
    hr_dom = Domain(code="hr_locked", name="高敏人事域", egress_dlp_level="L1", no_egress=True)
    db_session.add_all([ds, hr_dom])
    await db_session.flush()
    hr_dataset = Dataset(
        domain_id=hr_dom.id,
        datasource_id=ds.id,
        code="payroll_tbl",
        name="薪酬明细",
        source_schema="dw_hr",
        source_table="employee_payroll",
        no_egress=True,
    )
    trace = QueryTrace(
        request_id="req-db-policy",
        user_id=user.id,
        question="查薪酬",
        track="track1_spec",
    )
    db_session.add_all([hr_dataset, trace])
    await db_session.commit()

    mock_p = MockTestProvider(default_content='{"metric": "net_rev"}')
    gw = LLMGateway(settings=test_settings, session=db_session, provider=mock_p)

    # Caller does NOT pass metadata={"no_egress": True}; DB policy MUST auto-block!
    with pytest.raises(EgressBlockedError) as exc_auto:
        await gw.chat_completion(
            messages=[{"role": "user", "content": "查一下员工薪酬汇总"}],
            referenced_tables=["dw_hr.employee_payroll"],
            user_id=user.id,
            query_trace_id=trace.id,
            request_id="req-db-auto-block",
        )
    assert exc_auto.value.matched_rules

    # Provider malformed JSON response -> LLM_INVALID_RESPONSE + dual-table audit
    bad_json_provider = OpenAICompatibleProvider(
        api_base_url="https://api.example/v1",
        api_key="sk-test",
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, text="NOT_JSON")),
        retry_base_delay=0.001,
    )
    gw_bad = LLMGateway(settings=test_settings, session=db_session, provider=bad_json_provider)
    with pytest.raises(LLMProviderError) as exc_bad:
        await gw_bad.chat_completion(
            messages=[{"role": "user", "content": "normal metadata question"}],
            user_id=user.id,
            query_trace_id=trace.id,
            request_id="req-bad-provider-json",
            max_retries=0,
        )
    assert exc_bad.value.code == "LLM_INVALID_RESPONSE"

    # structured_json schema mismatch -> LLM_SCHEMA_VALIDATION_FAILED + trace error step
    with pytest.raises(LLMProviderError) as exc_schema:
        await gw.structured_json(
            response_model=_PlanOutput,
            messages=[{"role": "user", "content": "normal metadata question"}],
            user_id=user.id,
            query_trace_id=trace.id,
            request_id="req-schema-mismatch",
        )
    assert exc_schema.value.code == "LLM_SCHEMA_VALIDATION_FAILED"

    audits = (
        (
            await db_session.execute(
                select(LLMEgressAudit).where(LLMEgressAudit.query_trace_id == trace.id)
            )
        )
        .scalars()
        .all()
    )
    steps = (
        (
            await db_session.execute(
                select(QueryTraceStep).where(QueryTraceStep.query_trace_id == trace.id)
            )
        )
        .scalars()
        .all()
    )
    assert len(audits) >= 3
    assert any(a.allowed is False for a in audits)
    assert any(s.status == "blocked" for s in steps)
    assert any(s.error_code == "LLM_INVALID_RESPONSE" for s in steps)
    assert any(s.error_code == "LLM_SCHEMA_VALIDATION_FAILED" for s in steps)


def test_dlp_blocks_chinese_non_indicator_json_detail_rows() -> None:
    dlp = EnterpriseEgressDLP()
    cn_rows = json.dumps(
        [
            {"姓名": "张三", "城市": "上海", "消费金额": 328.5},
            {"姓名": "李四", "城市": "北京", "消费金额": 512.0},
        ],
        ensure_ascii=False,
    )
    with pytest.raises(EgressBlockedError) as exc:
        dlp.sanitize_and_authorize(
            provider="mock",
            model_name="m",
            dlp_level="L1",
            messages=[{"role": "user", "content": f"客户数据：{cn_rows}"}],
        )
    assert "RAW_DETAIL_ROWS_BLOCKED" in exc.value.matched_rules


async def test_gateway_full_path_audit_no_trace_id_policy_error_and_single_final_step(
    db_session: AsyncSession,
    test_settings: Settings,
    seeded_users: dict[str, dict[str, object]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.core.errors import ServiceUnavailableError

    user = (await db_session.execute(select(User).where(User.username == "admin"))).scalar_one()
    admin_user_id = user.id
    mock_ok = MockTestProvider(default_content='{"metric": "net_rev", "dimension": "region"}')
    gw = LLMGateway(settings=test_settings, session=db_session, provider=mock_ok)

    # 1a. No trace_id AND no user_id -> ONLY writes llm_egress_audits (never misattributes trace)
    res_anon = await gw.chat_completion(
        messages=[{"role": "user", "content": "匿名系统调用"}],
        request_id="req-anon-no-trace",
    )
    assert res_anon.audit_id is not None
    assert res_anon.trace_step_id is None
    assert res_anon.query_trace_id is None
    anon_audit = (
        await db_session.execute(
            select(LLMEgressAudit).where(LLMEgressAudit.request_id == "req-anon-no-trace")
        )
    ).scalar_one()
    assert anon_audit.user_id is None
    assert anon_audit.query_trace_id is None
    anon_traces = (
        (
            await db_session.execute(
                select(QueryTrace).where(QueryTrace.request_id == "req-anon-no-trace")
            )
        )
        .scalars()
        .all()
    )
    assert anon_traces == []

    # 1b. No trace_id WITH explicit user_id -> auto-creates QueryTrace owned by that user
    res_no_trace = await gw.chat_completion(
        messages=[{"role": "user", "content": "查净营收"}],
        user_id=admin_user_id,
        request_id="req-auto-trace-001",
    )
    assert res_no_trace.audit_id is not None
    assert res_no_trace.trace_step_id is not None
    assert res_no_trace.query_trace_id is not None
    auto_audit = (
        await db_session.execute(
            select(LLMEgressAudit).where(LLMEgressAudit.request_id == "req-auto-trace-001")
        )
    ).scalar_one()
    auto_trace = await db_session.get(QueryTrace, res_no_trace.query_trace_id)
    auto_steps = (
        (
            await db_session.execute(
                select(QueryTraceStep).where(
                    QueryTraceStep.query_trace_id == res_no_trace.query_trace_id
                )
            )
        )
        .scalars()
        .all()
    )
    assert auto_trace is not None and auto_trace.user_id == admin_user_id
    assert auto_audit.query_trace_id == res_no_trace.query_trace_id
    assert len(auto_steps) == 1
    assert auto_steps[0].status == "ok"

    # 2. Structured JSON validation failure -> EXACTLY ONE step with status="error" (no "ok"!)
    bad_schema_provider = MockTestProvider(default_content='{"metric": "only_metric"}')
    gw_bad_schema = LLMGateway(
        settings=test_settings, session=db_session, provider=bad_schema_provider
    )
    with pytest.raises(LLMProviderError) as exc_sv:
        await gw_bad_schema.structured_json(
            response_model=_PlanOutput,
            messages=[{"role": "user", "content": "规划查询"}],
            user_id=admin_user_id,
            request_id="req-single-step-sv",
        )
    assert exc_sv.value.code == "LLM_SCHEMA_VALIDATION_FAILED"
    sv_audits = (
        (
            await db_session.execute(
                select(LLMEgressAudit).where(LLMEgressAudit.request_id == "req-single-step-sv")
            )
        )
        .scalars()
        .all()
    )
    assert len(sv_audits) == 1
    assert sv_audits[0].query_trace_id is not None
    sv_steps = (
        (
            await db_session.execute(
                select(QueryTraceStep).where(
                    QueryTraceStep.query_trace_id == sv_audits[0].query_trace_id
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(sv_steps) == 1
    assert sv_steps[0].status == "error"
    assert sv_steps[0].error_code == "LLM_SCHEMA_VALIDATION_FAILED"

    # 3. Invalid LLMRequest parameters -> rollback_first + zero prompt text in audit/step
    rollback_calls = 0
    orig_rollback = db_session.rollback

    async def _tracked_rollback() -> None:
        nonlocal rollback_calls
        rollback_calls += 1
        await orig_rollback()

    monkeypatch.setattr(db_session, "rollback", _tracked_rollback)
    invalid_prompt = "unredacted_prompt_marker_xyz_789"
    with pytest.raises(LLMProviderError) as exc_req:
        await gw.chat_completion(
            messages=[{"role": "user", "content": invalid_prompt}],
            user_id=admin_user_id,
            temperature=9.9,
            request_id="req-invalid-params",
        )
    assert exc_req.value.code == "INVALID_LLM_REQUEST"
    assert rollback_calls == 1
    inv_audit = (
        await db_session.execute(
            select(LLMEgressAudit).where(LLMEgressAudit.request_id == "req-invalid-params")
        )
    ).scalar_one()
    inv_steps = (
        (
            await db_session.execute(
                select(QueryTraceStep).where(
                    QueryTraceStep.query_trace_id == inv_audit.query_trace_id
                )
            )
        )
        .scalars()
        .all()
    )
    assert inv_audit.allowed is False
    assert invalid_prompt not in (inv_audit.block_reason or "")
    assert len(inv_steps) == 1
    assert inv_steps[0].status == "error"
    assert inv_steps[0].error_code == "INVALID_LLM_REQUEST"
    assert inv_steps[0].messages_json is None
    assert inv_steps[0].output_payload_json is None

    # 4. DB policy load failure -> fail-closed + dual-table audit with zero raw plaintext
    async def _boom(*_args: object, **_kwargs: object) -> object:
        raise RuntimeError("db connection lost")

    monkeypatch.setattr(gw, "_load_db_policy", _boom)
    secret_prompt = "secret_value_should_never_persist_12345"
    with pytest.raises(ServiceUnavailableError) as exc_pol:
        await gw.chat_completion(
            messages=[{"role": "user", "content": secret_prompt}],
            user_id=admin_user_id,
            request_id="req-policy-boom",
        )
    assert exc_pol.value.code == "DLP_POLICY_LOAD_FAILED"
    pol_audit = (
        await db_session.execute(
            select(LLMEgressAudit).where(LLMEgressAudit.request_id == "req-policy-boom")
        )
    ).scalar_one()
    pol_steps = (
        (
            await db_session.execute(
                select(QueryTraceStep).where(
                    QueryTraceStep.query_trace_id == pol_audit.query_trace_id
                )
            )
        )
        .scalars()
        .all()
    )
    assert pol_audit.allowed is False
    assert "DLP_POLICY_LOAD_FAILED" in pol_audit.matched_rules_json
    assert secret_prompt not in (pol_audit.block_reason or "")
    assert len(pol_steps) == 1
    assert pol_steps[0].status == "error"
    assert pol_steps[0].error_code == "DLP_POLICY_LOAD_FAILED"
    assert pol_steps[0].messages_json is None


@pytest.mark.asyncio
async def test_openai_compatible_null_content_and_track1_prompt_enums() -> None:
    """Handle null message content cleanly and expose exact enums for DeepSeek JSON mode."""
    from types import SimpleNamespace

    from app.modules.nl2sql.prompts import build_track1_spec_messages

    async def _handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://api.deepseek.com/v1/chat/completions"
        return httpx.Response(
            200,
            json={
                "model": "deepseek-chat",
                "choices": [{"message": {"role": "assistant", "content": None}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 0},
            },
        )

    provider = OpenAICompatibleProvider(
        api_base_url="https://api.deepseek.com/v1",
        api_key="sk-test-dummy",
        transport=httpx.MockTransport(_handler),
    )
    resp = await provider.complete(
        LLMRequest(model="deepseek-chat", messages=[{"role": "user", "content": "hi"}])
    )
    assert resp.content == ""
    assert resp.model == "deepseek-chat"

    fake_ds = SimpleNamespace(
        code="dws_sales_orders",
        name="销售订单宽表",
        default_time_column="pay_date",
        columns_json=[{"name": "pay_date", "type": "date", "role": "time", "comment": "支付日期"}],
    )
    msgs = build_track1_spec_messages(
        question="统计上月各区域净营收",
        dataset=fake_ds,  # type: ignore[arg-type]
        metrics=[],
        dimensions=[],
        rules=[],
        golden_sqls=[],
    )
    sys_content = msgs[0]["content"]
    assert "JSON" in sys_content
    for token in (
        "eq/neq/gt/gte/lt/lte/in/not_in/between/like/is_null/is_not_null",
        "last_month",
        "asc/desc",
        "needs_track2",
        "fallback_reason",
    ):
        assert token in sys_content
