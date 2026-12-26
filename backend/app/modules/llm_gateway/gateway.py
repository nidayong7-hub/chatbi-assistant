"""Single audited egress gateway coordinating DLP, DB policies, routing, and dual audits."""

from __future__ import annotations

import hashlib
import json
import logging
import time
import uuid
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import EgressMode, Settings
from app.core.logging import get_request_id
from app.db.models.audit import LLMEgressAudit, QueryTrace, QueryTraceStep
from app.db.models.semantic import Dataset, Domain
from app.db.session import get_session_factory
from app.modules.llm_gateway.contracts import (
    DlpLevel,
    EgressBlockedError,
    SanitizedEgressPayload,
)
from app.modules.llm_gateway.dlp import EnterpriseEgressDLP
from app.modules.llm_gateway.providers import (
    LLMProvider,
    LLMProviderError,
    LLMRequest,
    LLMResponse,
    build_provider,
)

logger = logging.getLogger("app.llm_gateway")

TModel = TypeVar("TModel", bound=BaseModel)

_MODE_TO_MAX_LEVEL: dict[EgressMode, DlpLevel] = {
    "strict": "L1",
    "summary": "L2",
    "approved": "L3",
}
_LEVEL_ORDER: dict[DlpLevel, int] = {"L1": 1, "L2": 2, "L3": 3}


def resolve_effective_dlp_level(
    requested: DlpLevel,
    settings_mode: EgressMode,
    *,
    domain_level: DlpLevel | None = None,
    dataset_level: DlpLevel | None = None,
) -> DlpLevel:
    """Choose the strictest DLP level across runtime config, domain, dataset, and request."""
    candidates: list[DlpLevel] = [requested, _MODE_TO_MAX_LEVEL[settings_mode]]
    if domain_level is not None:
        candidates.append(domain_level)
    if dataset_level is not None:
        candidates.append(dataset_level)
    return min(candidates, key=lambda lv: _LEVEL_ORDER[lv])


def _as_dlp_level(value: str | None) -> DlpLevel | None:
    if value == "L1":
        return "L1"
    if value == "L2":
        return "L2"
    if value == "L3":
        return "L3"
    return None


def _try_parse_uuid(value: Any) -> uuid.UUID | None:
    if isinstance(value, uuid.UUID):
        return value
    if isinstance(value, str) and value.strip():
        try:
            return uuid.UUID(value.strip())
        except ValueError:
            return None
    return None


def _normalize_table_name(raw: str) -> str:
    return raw.strip().strip('"`').lower()


class GatewayResult(BaseModel):
    response: LLMResponse
    egress: SanitizedEgressPayload
    audit_id: uuid.UUID | None = None
    trace_step_id: uuid.UUID | None = None


class LLMGateway:
    """Mandatory egress boundary for every outbound LLM call (ADR-002)."""

    def __init__(
        self,
        *,
        settings: Settings,
        session: AsyncSession | None = None,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
        provider: LLMProvider | None = None,
        dlp: EnterpriseEgressDLP | None = None,
        auto_commit: bool = True,
    ) -> None:
        self._settings = settings
        self._session = session
        self._session_factory = session_factory
        self._provider = provider or build_provider(
            settings.llm_provider,
            api_base_url=settings.llm_api_base_url,
            api_key=settings.llm_api_key,
        )
        self._dlp = dlp or EnterpriseEgressDLP()
        self._auto_commit = auto_commit

    def _resolve_session_factory(self) -> async_sessionmaker[AsyncSession] | None:
        if self._session_factory is not None:
            return self._session_factory
        try:
            return get_session_factory()
        except RuntimeError:
            return None

    async def _load_db_policy(
        self,
        session: AsyncSession,
        *,
        domain_id: uuid.UUID | None,
        dataset_id: uuid.UUID | None,
        referenced_tables: list[str] | None,
        metadata: dict[str, Any],
    ) -> tuple[dict[str, Any], DlpLevel | None, DlpLevel | None]:
        """Auto-load persisted no_egress and DLP levels from semantic DB tables."""
        merged = dict(metadata)
        db_domain_level: DlpLevel | None = None
        db_dataset_level: DlpLevel | None = None

        domains = list((await session.execute(select(Domain))).scalars().all())
        datasets = list((await session.execute(select(Dataset))).scalars().all())
        domains_by_id = {d.id: d for d in domains}
        domains_by_code = {d.code.lower(): d for d in domains}
        datasets_by_id = {ds.id: ds for ds in datasets}

        # Collect all persisted no_egress tables across domains & datasets
        no_egress_tables: set[str] = {
            _normalize_table_name(str(t))
            for t in (merged.get("no_egress_tables") or [])
            if str(t).strip()
        }
        for ds in datasets:
            parent = domains_by_id.get(ds.domain_id)
            if ds.no_egress or (parent is not None and parent.no_egress):
                tbl = _normalize_table_name(ds.source_table)
                if tbl:
                    no_egress_tables.add(tbl)
                if ds.source_schema and ds.source_schema.strip():
                    no_egress_tables.add(f"{_normalize_table_name(ds.source_schema)}.{tbl}")
        if no_egress_tables:
            merged["no_egress_tables"] = sorted(no_egress_tables)

        # Explicit domain lookup (arg or metadata)
        target_domain_id = domain_id or _try_parse_uuid(merged.get("domain_id"))
        target_domain_code = str(merged.get("domain_code") or "").strip().lower()
        target_domain: Domain | None = None
        if target_domain_id is not None:
            target_domain = domains_by_id.get(target_domain_id)
        elif target_domain_code:
            target_domain = domains_by_code.get(target_domain_code)

        if target_domain is not None:
            db_domain_level = _as_dlp_level(target_domain.egress_dlp_level)
            if target_domain.no_egress:
                merged["domain_no_egress"] = True

        # Explicit dataset lookup (arg or metadata)
        target_dataset_id = dataset_id or _try_parse_uuid(merged.get("dataset_id"))
        target_dataset_code = str(merged.get("dataset_code") or "").strip().lower()
        target_dataset: Dataset | None = None
        if target_dataset_id is not None:
            target_dataset = datasets_by_id.get(target_dataset_id)
        elif target_dataset_code:
            for ds in datasets:
                if ds.code.lower() == target_dataset_code and (
                    target_domain is None or ds.domain_id == target_domain.id
                ):
                    target_dataset = ds
                    break

        if target_dataset is not None:
            db_dataset_level = _as_dlp_level(target_dataset.egress_dlp_level)
            parent = domains_by_id.get(target_dataset.domain_id)
            if parent is not None:
                p_level = _as_dlp_level(parent.egress_dlp_level)
                if p_level is not None and (
                    db_domain_level is None or _LEVEL_ORDER[p_level] < _LEVEL_ORDER[db_domain_level]
                ):
                    db_domain_level = p_level
                if parent.no_egress:
                    merged["domain_no_egress"] = True
            if target_dataset.no_egress:
                merged["dataset_no_egress"] = True

        # Merge referenced_tables arg + metadata and inherit policies from matching DB datasets
        refs: set[str] = {
            _normalize_table_name(str(t))
            for t in (*(referenced_tables or ()), *(merged.get("referenced_tables") or ()))
            if str(t).strip()
        }
        if refs:
            merged["referenced_tables"] = sorted(refs)
            bare_refs = {r.split(".")[-1] for r in refs}
            for ds in datasets:
                ds_tbl = _normalize_table_name(ds.source_table)
                ds_qual = (
                    f"{_normalize_table_name(ds.source_schema)}.{ds_tbl}"
                    if ds.source_schema and ds.source_schema.strip()
                    else ds_tbl
                )
                if ds_qual in refs or ds_tbl in bare_refs:
                    ds_lv = _as_dlp_level(ds.egress_dlp_level)
                    if ds_lv is not None and (
                        db_dataset_level is None
                        or _LEVEL_ORDER[ds_lv] < _LEVEL_ORDER[db_dataset_level]
                    ):
                        db_dataset_level = ds_lv
                    parent = domains_by_id.get(ds.domain_id)
                    if parent is not None:
                        p_lv = _as_dlp_level(parent.egress_dlp_level)
                        if p_lv is not None and (
                            db_domain_level is None
                            or _LEVEL_ORDER[p_lv] < _LEVEL_ORDER[db_domain_level]
                        ):
                            db_domain_level = p_lv
                        if parent.no_egress:
                            merged["domain_no_egress"] = True
                    if ds.no_egress:
                        merged["dataset_no_egress"] = True

        return merged, db_domain_level, db_dataset_level

    async def _enrich_policy_from_db(
        self,
        *,
        domain_id: uuid.UUID | None,
        dataset_id: uuid.UUID | None,
        referenced_tables: list[str] | None,
        metadata: dict[str, Any],
    ) -> tuple[dict[str, Any], DlpLevel | None, DlpLevel | None]:
        if self._session is not None:
            return await self._load_db_policy(
                self._session,
                domain_id=domain_id,
                dataset_id=dataset_id,
                referenced_tables=referenced_tables,
                metadata=metadata,
            )
        factory = self._resolve_session_factory()
        if factory is not None:
            async with factory() as owned_session:
                return await self._load_db_policy(
                    owned_session,
                    domain_id=domain_id,
                    dataset_id=dataset_id,
                    referenced_tables=referenced_tables,
                    metadata=metadata,
                )
        return dict(metadata), None, None

    async def _write_audit_with_session(
        self,
        session: AsyncSession,
        *,
        request_id: str,
        user_id: uuid.UUID | None,
        query_trace_id: uuid.UUID | None,
        provider_name: str,
        model_name: str,
        dlp_level: DlpLevel,
        allowed: bool,
        payload_sha256: str,
        matched_rules: list[str],
        redaction_count: int,
        prompt_tokens: int | None,
        completion_tokens: int | None,
        latency_ms: int | None,
        block_reason: str | None,
        step_status: str,
        step_name: str,
        stage: str,
        summary: str,
        temperature: float,
        max_tokens: int,
        sanitized_messages: list[dict[str, Any]] | None,
        output_payload: Any,
        output_format: str | None,
        error_code: str | None,
        error_message: str | None,
        attributes: dict[str, Any],
        increment_trace_llm_count: bool,
        commit: bool,
    ) -> tuple[uuid.UUID, uuid.UUID | None]:
        audit = LLMEgressAudit(
            request_id=request_id,
            user_id=user_id,
            query_trace_id=query_trace_id,
            provider=provider_name,
            model_name=model_name,
            dlp_level=dlp_level,
            allowed=allowed,
            payload_sha256=payload_sha256,
            matched_rules_json=matched_rules,
            redaction_count=redaction_count,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            latency_ms=latency_ms,
            block_reason=block_reason,
        )
        session.add(audit)
        await session.flush()

        step_id: uuid.UUID | None = None
        if query_trace_id is not None:
            current = (
                await session.execute(
                    select(func.max(QueryTraceStep.step_order)).where(
                        QueryTraceStep.query_trace_id == query_trace_id
                    )
                )
            ).scalar()
            step_order = int(current or 0) + 1
            step = QueryTraceStep(
                query_trace_id=query_trace_id,
                span_kind="LLM",
                step_order=step_order,
                name=step_name,
                stage=stage,
                status=step_status,
                start_offset_ms=0,
                duration_ms=latency_ms or 0,
                model_name=model_name,
                temperature=temperature,
                max_tokens=max_tokens,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                dlp_masks_json=matched_rules,
                redaction_count=redaction_count,
                summary=summary,
                messages_json=sanitized_messages,
                output_payload_json=output_payload,
                output_format=output_format,
                error_code=error_code,
                error_message=error_message,
                attributes_json=attributes,
            )
            session.add(step)
            if increment_trace_llm_count:
                trace = await session.get(QueryTrace, query_trace_id)
                if trace is not None:
                    trace.llm_call_count = int(trace.llm_call_count or 0) + 1
            await session.flush()
            step_id = step.id

        if commit:
            await session.commit()
        return audit.id, step_id

    async def _persist_audit(
        self,
        *,
        request_id: str,
        user_id: uuid.UUID | None,
        query_trace_id: uuid.UUID | None,
        provider_name: str,
        model_name: str,
        dlp_level: DlpLevel,
        allowed: bool,
        payload_sha256: str,
        matched_rules: list[str],
        redaction_count: int,
        prompt_tokens: int | None,
        completion_tokens: int | None,
        latency_ms: int | None,
        block_reason: str | None,
        step_status: str,
        step_name: str,
        stage: str,
        summary: str,
        temperature: float,
        max_tokens: int,
        sanitized_messages: list[dict[str, Any]] | None,
        output_payload: Any,
        output_format: str | None,
        error_code: str | None,
        error_message: str | None,
        attributes: dict[str, Any],
        increment_trace_llm_count: bool,
    ) -> tuple[uuid.UUID | None, uuid.UUID | None]:
        kwargs: dict[str, Any] = {
            "request_id": request_id,
            "user_id": user_id,
            "query_trace_id": query_trace_id,
            "provider_name": provider_name,
            "model_name": model_name,
            "dlp_level": dlp_level,
            "allowed": allowed,
            "payload_sha256": payload_sha256,
            "matched_rules": matched_rules,
            "redaction_count": redaction_count,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "latency_ms": latency_ms,
            "block_reason": block_reason,
            "step_status": step_status,
            "step_name": step_name,
            "stage": stage,
            "summary": summary,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "sanitized_messages": sanitized_messages,
            "output_payload": output_payload,
            "output_format": output_format,
            "error_code": error_code,
            "error_message": error_message,
            "attributes": attributes,
            "increment_trace_llm_count": increment_trace_llm_count,
        }
        if self._session is not None:
            return await self._write_audit_with_session(
                self._session, commit=self._auto_commit, **kwargs
            )
        factory = self._resolve_session_factory()
        if factory is not None:
            async with factory() as owned_session:
                return await self._write_audit_with_session(owned_session, commit=True, **kwargs)
        return None, None

    async def chat_completion(
        self,
        *,
        messages: list[dict[str, Any]],
        model: str | None = None,
        dlp_level: DlpLevel = "L1",
        domain_dlp_level: DlpLevel | None = None,
        dataset_dlp_level: DlpLevel | None = None,
        domain_id: uuid.UUID | None = None,
        dataset_id: uuid.UUID | None = None,
        referenced_tables: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
        temperature: float = 0.0,
        max_tokens: int = 1024,
        json_mode: bool = False,
        timeout_seconds: float | None = None,
        max_retries: int = 2,
        user_id: uuid.UUID | None = None,
        query_trace_id: uuid.UUID | None = None,
        stage: str = "llm_completion",
        step_name: str = "LLM 推理调用（已过 DLP 网关）",
        request_id: str | None = None,
    ) -> GatewayResult:
        """Load DB policies, sanitize via DLP, route to provider, and persist dual audits."""
        req_id = request_id or get_request_id()
        model_name = model or self._settings.llm_model_sql or "default-model"
        t0 = time.perf_counter()

        # Auto-load persisted no_egress and DLP levels from semantic layer DB
        merged_meta, db_domain_level, db_dataset_level = await self._enrich_policy_from_db(
            domain_id=domain_id,
            dataset_id=dataset_id,
            referenced_tables=referenced_tables,
            metadata=metadata or {},
        )

        # Pick strictest DLP level across caller, runtime config, and DB policies
        eff_domain_level = domain_dlp_level
        if db_domain_level is not None and (
            eff_domain_level is None
            or _LEVEL_ORDER[db_domain_level] < _LEVEL_ORDER[eff_domain_level]
        ):
            eff_domain_level = db_domain_level

        eff_dataset_level = dataset_dlp_level
        if db_dataset_level is not None and (
            eff_dataset_level is None
            or _LEVEL_ORDER[db_dataset_level] < _LEVEL_ORDER[eff_dataset_level]
        ):
            eff_dataset_level = db_dataset_level

        effective_level = resolve_effective_dlp_level(
            dlp_level,
            self._settings.llm_egress_mode,
            domain_level=eff_domain_level,
            dataset_level=eff_dataset_level,
        )

        try:
            redaction = self._dlp.sanitize_with_map(
                provider=self._provider.name,
                model_name=model_name,
                messages=messages,
                dlp_level=effective_level,
                metadata=merged_meta,
            )
        except EgressBlockedError as exc:
            blocked_ms = max(0, int((time.perf_counter() - t0) * 1000))
            blocked_hash = hashlib.sha256(
                json.dumps(
                    {
                        "blocked": True,
                        "request_id": req_id,
                        "rules": sorted(exc.matched_rules),
                        "dlp_level": exc.dlp_level,
                    },
                    sort_keys=True,
                ).encode("utf-8")
            ).hexdigest()
            await self._persist_audit(
                request_id=req_id,
                user_id=user_id,
                query_trace_id=query_trace_id,
                provider_name=self._provider.name,
                model_name=model_name,
                dlp_level=effective_level,
                allowed=False,
                payload_sha256=blocked_hash,
                matched_rules=exc.matched_rules,
                redaction_count=0,
                prompt_tokens=None,
                completion_tokens=None,
                latency_ms=blocked_ms,
                block_reason=exc.detail,
                step_status="blocked",
                step_name=step_name,
                stage=stage,
                summary=f"DLP 阻断: {', '.join(exc.matched_rules)}",
                temperature=temperature,
                max_tokens=max_tokens,
                sanitized_messages=None,
                output_payload=None,
                output_format="json" if json_mode else "text",
                error_code=exc.code,
                error_message=exc.detail,
                attributes={"blocked": True, "matched_rules": exc.matched_rules},
                increment_trace_llm_count=False,
            )
            raise

        egress = redaction.payload
        llm_req = LLMRequest(
            model=model_name,
            messages=egress.sanitized_messages,
            temperature=temperature,
            max_tokens=max_tokens,
            timeout_seconds=timeout_seconds or float(self._settings.llm_request_timeout_seconds),
            max_retries=max_retries,
            json_mode=json_mode,
        )

        try:
            response = await self._provider.complete(llm_req)
        except Exception as exc:
            err_ms = max(0, int((time.perf_counter() - t0) * 1000))
            if isinstance(exc, LLMProviderError):
                provider_err = exc
            else:
                provider_err = LLMProviderError(
                    f"LLM provider call failed ({type(exc).__name__})",
                    code="LLM_PROVIDER_ERROR",
                )
            await self._persist_audit(
                request_id=req_id,
                user_id=user_id,
                query_trace_id=query_trace_id,
                provider_name=self._provider.name,
                model_name=model_name,
                dlp_level=effective_level,
                allowed=True,
                payload_sha256=egress.payload_sha256,
                matched_rules=egress.matched_rules,
                redaction_count=egress.redaction_count,
                prompt_tokens=None,
                completion_tokens=None,
                latency_ms=err_ms,
                block_reason=None,
                step_status="error",
                step_name=step_name,
                stage=stage,
                summary=f"DLP {egress.redaction_summary} · Provider 错误: {provider_err.code}",
                temperature=temperature,
                max_tokens=max_tokens,
                sanitized_messages=egress.sanitized_messages,
                output_payload=None,
                output_format="json" if json_mode else "text",
                error_code=provider_err.code,
                error_message=provider_err.detail,
                attributes={
                    "placeholder_counts": egress.placeholder_counts,
                    "redaction_summary": egress.redaction_summary,
                },
                increment_trace_llm_count=True,
            )
            if isinstance(exc, LLMProviderError):
                raise
            raise provider_err from exc

        audit_id, step_id = await self._persist_audit(
            request_id=req_id,
            user_id=user_id,
            query_trace_id=query_trace_id,
            provider_name=response.provider,
            model_name=response.model,
            dlp_level=effective_level,
            allowed=True,
            payload_sha256=egress.payload_sha256,
            matched_rules=egress.matched_rules,
            redaction_count=egress.redaction_count,
            prompt_tokens=response.prompt_tokens,
            completion_tokens=response.completion_tokens,
            latency_ms=response.latency_ms,
            block_reason=None,
            step_status="ok",
            step_name=step_name,
            stage=stage,
            summary=(
                f"DLP {egress.redaction_summary} · 脱敏 {egress.redaction_count} 处 · "
                f"耗时 {response.latency_ms}ms"
            ),
            temperature=temperature,
            max_tokens=max_tokens,
            sanitized_messages=egress.sanitized_messages,
            output_payload=response.parsed_json
            if response.parsed_json is not None
            else {"text": response.content},
            output_format="json" if json_mode else "text",
            error_code=None,
            error_message=None,
            attributes={
                "placeholder_counts": egress.placeholder_counts,
                "redaction_summary": egress.redaction_summary,
                "payload_sha256": egress.payload_sha256,
            },
            increment_trace_llm_count=True,
        )
        return GatewayResult(
            response=response,
            egress=egress,
            audit_id=audit_id,
            trace_step_id=step_id,
        )

    async def structured_json(
        self,
        *,
        response_model: type[TModel],
        messages: list[dict[str, Any]],
        **kwargs: Any,
    ) -> tuple[TModel, GatewayResult]:
        """Call gateway with json_mode=True and validate output into a Pydantic model."""
        kwargs["json_mode"] = True
        result = await self.chat_completion(messages=messages, **kwargs)
        parsed = result.response.parsed_json
        if parsed is None:
            err = LLMProviderError(
                "Structured JSON output missing from LLM response",
                code="LLM_INVALID_JSON",
            )
            await self._persist_audit(
                request_id=str(kwargs.get("request_id") or get_request_id()),
                user_id=kwargs.get("user_id"),
                query_trace_id=kwargs.get("query_trace_id"),
                provider_name=result.response.provider,
                model_name=result.response.model,
                dlp_level=result.egress.dlp_level,
                allowed=True,
                payload_sha256=result.egress.payload_sha256,
                matched_rules=result.egress.matched_rules,
                redaction_count=result.egress.redaction_count,
                prompt_tokens=result.response.prompt_tokens,
                completion_tokens=result.response.completion_tokens,
                latency_ms=result.response.latency_ms,
                block_reason=None,
                step_status="error",
                step_name=str(kwargs.get("step_name") or "LLM 结构化输出校验"),
                stage=str(kwargs.get("stage") or "structured_json"),
                summary=f"结构化 JSON 校验失败: {err.code}",
                temperature=float(kwargs.get("temperature", 0.0)),
                max_tokens=int(kwargs.get("max_tokens", 1024)),
                sanitized_messages=result.egress.sanitized_messages,
                output_payload=None,
                output_format="json",
                error_code=err.code,
                error_message=err.detail,
                attributes={"validation_failed": True},
                increment_trace_llm_count=False,
            )
            raise err
        try:
            model_obj = response_model.model_validate(parsed)
        except ValidationError as exc:
            err = LLMProviderError(
                "LLM JSON output failed target schema validation",
                code="LLM_SCHEMA_VALIDATION_FAILED",
            )
            await self._persist_audit(
                request_id=str(kwargs.get("request_id") or get_request_id()),
                user_id=kwargs.get("user_id"),
                query_trace_id=kwargs.get("query_trace_id"),
                provider_name=result.response.provider,
                model_name=result.response.model,
                dlp_level=result.egress.dlp_level,
                allowed=True,
                payload_sha256=result.egress.payload_sha256,
                matched_rules=result.egress.matched_rules,
                redaction_count=result.egress.redaction_count,
                prompt_tokens=result.response.prompt_tokens,
                completion_tokens=result.response.completion_tokens,
                latency_ms=result.response.latency_ms,
                block_reason=None,
                step_status="error",
                step_name=str(kwargs.get("step_name") or "LLM 结构化输出校验"),
                stage=str(kwargs.get("stage") or "structured_json"),
                summary=f"结构化 JSON 校验失败: {err.code}",
                temperature=float(kwargs.get("temperature", 0.0)),
                max_tokens=int(kwargs.get("max_tokens", 1024)),
                sanitized_messages=result.egress.sanitized_messages,
                output_payload=parsed,
                output_format="json",
                error_code=err.code,
                error_message=err.detail,
                attributes={"validation_failed": True},
                increment_trace_llm_count=False,
            )
            raise err from exc
        return model_obj, result
