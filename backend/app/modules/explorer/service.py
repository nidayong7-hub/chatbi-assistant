"""Read-only data explorer service guarded by sqlglot AST + QueryTrace audit."""

from __future__ import annotations

import logging
import time
import uuid
from datetime import datetime
from typing import Literal

import sqlglot
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlglot import exp
from sqlglot.errors import ParseError, TokenError

from app.core.errors import BadRequestError, ForbiddenError, NotFoundError, ServiceUnavailableError
from app.core.logging import get_request_id, redact_text
from app.db.base import utc_now
from app.db.models.audit import QueryTrace, QueryTraceStep
from app.db.models.auth import Role
from app.db.models.datasources import DataSource, UploadedFile
from app.db.models.governance import CLSPolicy, RLSPolicy
from app.db.models.semantic import Dataset, Domain, GoldenSQL, Metric
from app.modules.audit.repository import AuditRepository
from app.modules.datasources.connectors.base import TableMeta, mark_ambiguous_names
from app.modules.datasources.service import DatasourceService
from app.modules.explorer.schemas import (
    ClsStatus,
    ExplorerColumnSchema,
    ExplorerGoldenSqlRefSchema,
    ExplorerMetricRefSchema,
    ExplorerPreviewRequest,
    ExplorerPreviewResponse,
    ExplorerTableSchema,
    ExplorerTableSchemaResponse,
    ExplorerTreeResponse,
)
from app.modules.query_guard import (
    CLSAction,
    CLSRule,
    DatasetGuardConfig,
    QueryGuardError,
    RLSPredicateRule,
    SqlGlotQueryGuardrail,
    UserSecurityContext,
    normalize_dialect,
)

logger = logging.getLogger("app.explorer")
HARD_PREVIEW_LIMIT = 200
HARD_PREVIEW_OFFSET = 100_000


def _ensure_datasource_queryable(ds: DataSource) -> None:
    """Enforce read-only verification and fail-closed sandbox TTL expiry."""
    if ds.last_test_status != "ok_readonly":
        raise ForbiddenError(
            "Datasource has not passed read-only verification",
            code="DATASOURCE_NOT_VERIFIED",
        )
    if ds.engine_type.lower() == "duckdb":
        exp_raw = (ds.connection_meta_json or {}).get("expires_at")
        if not exp_raw:
            raise ForbiddenError(
                "Sandbox expiration metadata is missing (fail-closed)",
                code="FILE_EXPIRED",
            )
        try:
            now = utc_now()
            exp_dt = datetime.fromisoformat(str(exp_raw))
            if exp_dt.tzinfo is None:
                exp_dt = exp_dt.replace(tzinfo=now.tzinfo)
            if exp_dt <= now:
                raise ForbiddenError(
                    "Uploaded sandbox file has expired",
                    code="FILE_EXPIRED",
                )
        except ValueError as exc:
            raise ForbiddenError(
                "Sandbox expiration metadata is invalid (fail-closed)",
                code="FILE_EXPIRED",
            ) from exc


def _quote_ident(name: str, dialect: str) -> str:
    if dialect in ("mysql", "starrocks", "doris", "clickhouse"):
        return "`" + name.replace("`", "``") + "`"
    return '"' + name.replace('"', '""') + '"'


def _split_table_ref(table_ref: str) -> tuple[str | None, str]:
    cleaned = table_ref.strip()
    if "." in cleaned:
        schema_part, table_part = cleaned.split(".", 1)
        return schema_part.strip().strip('"`'), table_part.strip().strip('"`')
    return None, cleaned.strip('"`')


def _format_rows_est(count: int | None) -> str:
    if count is None:
        return "未知"
    return f"{count:,} 行"


def _cls_action_to_status(action: str | None) -> ClsStatus:
    if action == "deny":
        return "denied"
    if action in ("mask_hash", "mask_partial"):
        return "masked"
    return "normal"


def _domain_key_for(
    domain_code: str | None, engine_type: str
) -> Literal["sales", "finance", "excel"]:
    if engine_type.lower() == "duckdb":
        return "excel"
    if domain_code and "fin" in domain_code.lower():
        return "finance"
    return "sales"


class ExplorerService:
    """Provides read-only table tree, schema inspection, and audited CLS/RLS preview."""

    def __init__(
        self,
        session: AsyncSession,
        ds_service: DatasourceService,
        guardrail: SqlGlotQueryGuardrail | None = None,
    ) -> None:
        self._session = session
        self._ds_service = ds_service
        self._guardrail = guardrail or SqlGlotQueryGuardrail()
        self._audit_repo = AuditRepository(session)

    async def _ensure_uploaded_file_valid(self, ds: DataSource) -> None:
        """For DuckDB sandboxes, also verify UploadedFile DB row status & expires_at."""
        if ds.engine_type.lower() != "duckdb":
            return
        uf = (
            await self._session.execute(
                select(UploadedFile).where(UploadedFile.datasource_id == ds.id)
            )
        ).scalar_one_or_none()
        if uf is None or uf.status != "ready" or uf.expires_at is None:
            raise ForbiddenError(
                "Uploaded sandbox file is missing, inactive, or lacks expiry",
                code="FILE_EXPIRED",
            )
        now = utc_now()
        exp_dt = uf.expires_at
        if exp_dt.tzinfo is None:
            exp_dt = exp_dt.replace(tzinfo=now.tzinfo)
        if exp_dt <= now:
            raise ForbiddenError("Uploaded sandbox file has expired", code="FILE_EXPIRED")

    async def _load_role_ids(self, role_names: list[str]) -> set[uuid.UUID]:
        if not role_names:
            return set()
        res = await self._session.execute(select(Role.id).where(Role.name.in_(role_names)))
        return set(res.scalars().all())

    async def _datasets_by_table(
        self, ds: DataSource, tables: list[TableMeta]
    ) -> dict[str, list[Dataset]]:
        mark_ambiguous_names(tables, ((t.schema_name, t.table_name) for t in tables))
        rows = await self._session.scalars(select(Dataset).where(Dataset.datasource_id == ds.id))
        by_name: dict[str, list[Dataset]] = {}
        for dataset in rows:
            by_name.setdefault(dataset.source_table.casefold(), []).append(dataset)
        return by_name

    async def _find_dataset_and_policies(
        self,
        table: TableMeta,
        by_name: dict[str, list[Dataset]],
        user_ctx: UserSecurityContext,
    ) -> tuple[
        Dataset | None,
        Domain | None,
        list[RLSPredicateRule],
        list[CLSRule],
        dict[str, CLSAction],
        bool,
    ]:
        if table.ambiguous_qualified_name:
            raise ForbiddenError(
                "Physical table identity is ambiguous", code="AMBIGUOUS_PHYSICAL_TABLE"
            )
        matched = []
        for candidate in by_name.get(table.table_name.casefold(), []):
            schema = candidate.source_schema
            if schema and schema.strip():
                if table.schema_name and schema.casefold() != table.schema_name.casefold():
                    continue
                if (schema, candidate.source_table) != (table.schema_name, table.table_name):
                    raise ForbiddenError(
                        "Qualified dataset identity is unconfirmed", code="AMBIGUOUS_PHYSICAL_TABLE"
                    )
            elif table.ambiguous_bare_name:
                raise ForbiddenError(
                    "Dataset requires an explicit source schema", code="AMBIGUOUS_PHYSICAL_TABLE"
                )
            matched.append(candidate)
        active_matches = [d for d in matched if d.is_active]
        if len(active_matches) > 1:
            raise ForbiddenError(
                "Ambiguous multiple active datasets matched this table (fail-closed)",
                code="AMBIGUOUS_DATASET",
            )
        if len(active_matches) == 1:
            dataset = active_matches[0]
        elif matched:
            return None, None, [], [], {}, True
        else:
            return None, None, [], [], {}, False

        domain = (
            await self._session.execute(select(Domain).where(Domain.id == dataset.domain_id))
        ).scalar_one_or_none()

        role_ids = await self._load_role_ids(user_ctx.roles)

        def _applies(subject_type: str, subject_id: uuid.UUID | None) -> bool:
            if subject_type == "all":
                return True
            if subject_type == "user" and subject_id == user_ctx.user_id:
                return True
            return subject_type == "role" and subject_id is not None and subject_id in role_ids

        rls_rows = (
            (
                await self._session.execute(
                    select(RLSPolicy)
                    .where(RLSPolicy.dataset_id == dataset.id, RLSPolicy.is_active.is_(True))
                    .order_by(RLSPolicy.priority.asc())
                )
            )
            .scalars()
            .all()
        )
        rls_rules = [
            RLSPredicateRule(policy_name=r.name, predicate_json=r.predicate_json or {})
            for r in rls_rows
            if _applies(r.subject_type, r.subject_id)
        ]

        cls_rows = (
            (
                await self._session.execute(
                    select(CLSPolicy).where(
                        CLSPolicy.dataset_id == dataset.id, CLSPolicy.is_active.is_(True)
                    )
                )
            )
            .scalars()
            .all()
        )
        severity: dict[str, int] = {"allow": 0, "mask_partial": 1, "mask_hash": 2, "deny": 3}
        cls_rules: list[CLSRule] = []
        effective_actions: dict[str, CLSAction] = {}
        for c in cls_rows:
            if not _applies(c.subject_type, c.subject_id):
                continue
            action: CLSAction = (
                c.action  # type: ignore[assignment]
                if c.action in ("deny", "mask_hash", "mask_partial", "allow")
                else "mask_partial"
            )
            cls_rules.append(
                CLSRule(
                    column_name=c.column_name,
                    action=action,
                    mask_config_json=c.mask_config_json or {},
                )
            )
            key = c.column_name.lower()
            prev = effective_actions.get(key)
            if prev is None or severity[action] >= severity[prev]:
                effective_actions[key] = action

        return dataset, domain, rls_rules, cls_rules, effective_actions, False

    def _is_table_authorized(
        self,
        ds: DataSource,
        dataset: Dataset | None,
        is_inactive: bool,
        user_ctx: UserSecurityContext,
    ) -> bool:
        if is_inactive:
            return False
        if dataset is not None:
            return user_ctx.has_role("admin") or dataset.domain_id in user_ctx.allowed_domain_ids
        if ds.engine_type.lower() == "duckdb":
            return True
        return user_ctx.has_role("admin")

    def _assert_table_authorized(
        self,
        ds: DataSource,
        dataset: Dataset | None,
        is_inactive: bool,
        user_ctx: UserSecurityContext,
    ) -> None:
        if is_inactive:
            raise ForbiddenError(
                "Dataset associated with this table is inactive",
                code="DATASET_INACTIVE",
            )
        if dataset is not None:
            allowed_domain = (
                user_ctx.has_role("admin") or dataset.domain_id in user_ctx.allowed_domain_ids
            )
            if not allowed_domain:
                raise ForbiddenError(
                    "You do not have permission to access this dataset's domain",
                    code="DOMAIN_FORBIDDEN",
                )
            return
        if ds.engine_type.lower() != "duckdb" and not user_ctx.has_role("admin"):
            raise ForbiddenError(
                "Unregistered physical table cannot be browsed directly",
                code="TABLE_NOT_REGISTERED",
            )

    def _match_table(self, tables: list[TableMeta], table_ref: str) -> TableMeta:
        req_schema, req_table = _split_table_ref(table_ref)
        matches = [
            t
            for t in tables
            if t.table_name.casefold() == req_table.casefold()
            and (req_schema is None or (t.schema_name or "").casefold() == req_schema.casefold())
        ]
        if len(matches) > 1 or any(
            t.ambiguous_qualified_name or (req_schema is None and t.ambiguous_bare_name)
            for t in matches
        ):
            raise ForbiddenError(
                "Physical table identity is ambiguous", code="AMBIGUOUS_PHYSICAL_TABLE"
            )
        if matches:
            return matches[0]
        raise NotFoundError(
            f"Table '{table_ref}' not found in datasource",
            code="TABLE_NOT_FOUND",
        )

    async def get_tree(
        self,
        datasource_id: uuid.UUID,
        user_ctx: UserSecurityContext,
    ) -> ExplorerTreeResponse:
        ds = await self._ds_service.get_datasource_orm(datasource_id, user_ctx, require_active=True)
        _ensure_datasource_queryable(ds)
        await self._ensure_uploaded_file_valid(ds)
        connector = self._ds_service.build_connector_for(ds)
        tables = await connector.list_tables()
        by_name = await self._datasets_by_table(ds, tables)

        result_tables: list[ExplorerTableSchema] = []
        for t in tables:
            (
                dataset,
                domain,
                rls_rules,
                _,
                cls_map,
                is_inactive,
            ) = await self._find_dataset_and_policies(t, by_name, user_ctx)
            if not self._is_table_authorized(ds, dataset, is_inactive, user_ctx):
                continue
            columns = [
                ExplorerColumnSchema(
                    name=col.name,
                    cn=col.comment or col.name,
                    type=col.data_type,
                    key="PK" if col.is_primary_key else "",
                    cls=_cls_action_to_status(cls_map.get(col.name.lower())),
                    semantic="",
                )
                for col in t.columns
            ]

            metrics: list[ExplorerMetricRefSchema] = []
            golden_sqls: list[ExplorerGoldenSqlRefSchema] = []
            if dataset is not None:
                m_rows = (
                    (
                        await self._session.execute(
                            select(Metric).where(
                                Metric.dataset_id == dataset.id, Metric.is_active.is_(True)
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                metrics = [
                    ExplorerMetricRefSchema(code=m.code, name=m.name, expr=m.expression_sql)
                    for m in m_rows
                ]
                g_rows = (
                    (
                        await self._session.execute(
                            select(GoldenSQL).where(
                                GoldenSQL.dataset_id == dataset.id, GoldenSQL.is_verified.is_(True)
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                golden_sqls = [
                    ExplorerGoldenSqlRefSchema(q=g.question, sql=g.sql_text) for g in g_rows
                ]

            cls_count = sum(1 for v in cls_map.values() if v != "allow")
            guardrail_desc = (
                f"AST 只读 · RLS {len(rls_rules)} 条 · CLS {cls_count} 列"
                if (rls_rules or cls_map)
                else "AST 只读 · LIMIT 护栏"
            )
            table_type: Literal["TABLE", "VIEW", "TEMP TABLE"] = (
                "TEMP TABLE"
                if ds.engine_type.lower() == "duckdb"
                else "VIEW"
                if t.table_type == "view"
                else "TABLE"
            )
            result_tables.append(
                ExplorerTableSchema(
                    id=t.table_name,
                    dsId=str(ds.id),
                    dsName=ds.name,
                    schema_name=t.schema_name or "main",
                    type=table_type,
                    cnName=dataset.name if dataset else (t.comment or t.table_name),
                    rowsEst=_format_rows_est(t.row_estimate),
                    domain=domain.name
                    if domain
                    else ("文件沙箱" if ds.engine_type.lower() == "duckdb" else "默认域"),
                    domainKey=_domain_key_for(domain.code if domain else None, ds.engine_type),
                    domainCode=domain.code if domain else None,
                    certified=dataset is not None,
                    guardrail=guardrail_desc,
                    columns=columns,
                    rows=[],
                    metrics=metrics,
                    goldenSqls=golden_sqls,
                )
            )

        return ExplorerTreeResponse(
            datasource_id=str(ds.id),
            datasource_name=ds.name,
            tables=result_tables,
        )

    async def get_table_schema(
        self,
        datasource_id: uuid.UUID,
        table_ref: str,
        user_ctx: UserSecurityContext,
    ) -> ExplorerTableSchemaResponse:
        ds = await self._ds_service.get_datasource_orm(datasource_id, user_ctx, require_active=True)
        _ensure_datasource_queryable(ds)
        await self._ensure_uploaded_file_valid(ds)
        connector = self._ds_service.build_connector_for(ds)
        tables = await connector.list_tables()
        by_name = await self._datasets_by_table(ds, tables)
        table = self._match_table(tables, table_ref)

        dataset, _, rls_rules, _, cls_map, is_inactive = await self._find_dataset_and_policies(
            table, by_name, user_ctx
        )
        self._assert_table_authorized(ds, dataset, is_inactive, user_ctx)
        columns = [
            ExplorerColumnSchema(
                name=col.name,
                cn=col.comment or col.name,
                type=col.data_type,
                key="PK" if col.is_primary_key else "",
                cls=_cls_action_to_status(cls_map.get(col.name.lower())),
                semantic="",
            )
            for col in table.columns
        ]
        qualified = (
            f"{table.schema_name}.{table.table_name}" if table.schema_name else table.table_name
        )
        cls_count = sum(1 for v in cls_map.values() if v != "allow")
        guardrail_desc = (
            f"AST 只读 · RLS {len(rls_rules)} 条 · CLS {cls_count} 列"
            if (rls_rules or cls_map)
            else "AST 只读 · LIMIT 护栏"
        )
        return ExplorerTableSchemaResponse(
            datasource_id=str(ds.id),
            table=qualified,
            columns=columns,
            rows_est=_format_rows_est(table.row_estimate),
            guardrail=guardrail_desc,
        )

    async def preview_table(
        self,
        datasource_id: uuid.UUID,
        table_ref: str,
        req: ExplorerPreviewRequest,
        user_ctx: UserSecurityContext,
    ) -> ExplorerPreviewResponse:
        ds = await self._ds_service.get_datasource_orm(datasource_id, user_ctx, require_active=True)
        _ensure_datasource_queryable(ds)
        await self._ensure_uploaded_file_valid(ds)
        connector = self._ds_service.build_connector_for(ds)
        tables = await connector.list_tables()
        by_name = await self._datasets_by_table(ds, tables)
        table = self._match_table(tables, table_ref)

        (
            dataset,
            _,
            rls_rules,
            cls_rules,
            cls_map,
            is_inactive,
        ) = await self._find_dataset_and_policies(table, by_name, user_ctx)
        self._assert_table_authorized(ds, dataset, is_inactive, user_ctx)

        effective_limit = min(req.page_size or req.limit, HARD_PREVIEW_LIMIT)
        page = max(1, req.page)
        offset = (page - 1) * effective_limit
        if offset > HARD_PREVIEW_OFFSET:
            raise BadRequestError(
                f"Requested page offset exceeds maximum allowed ({HARD_PREVIEW_OFFSET})",
                code="OFFSET_OUT_OF_RANGE",
            )
        dialect = normalize_dialect(connector.dialect)
        qualified_plain = (
            f"{table.schema_name}.{table.table_name}" if table.schema_name else table.table_name
        )
        if table.schema_name:
            qs = _quote_ident(table.schema_name, dialect)
            qt = _quote_ident(table.table_name, dialect)
            quoted_table = f"{qs}.{qt}"
        else:
            quoted_table = _quote_ident(table.table_name, dialect)

        # Explicitly omit CLS-denied columns so we never emit SELECT *
        visible_cols = [
            col.name for col in table.columns if cls_map.get(col.name.lower()) != "deny"
        ]
        if not visible_cols:
            raise QueryGuardError(
                "No readable columns available after applying CLS policies",
                reason_code="CLS_ALL_COLUMNS_DENIED",
            )

        # Deterministic ORDER BY: all safe PK cols, or all safe non-masked readable tie-breakers
        safe_order_cols = [
            col.name
            for col in table.columns
            if col.is_primary_key and cls_map.get(col.name.lower(), "allow") == "allow"
        ]
        if not safe_order_cols:
            safe_order_cols = [
                c for c in visible_cols if cls_map.get(c.lower(), "allow") == "allow"
            ]
        order_clause = (
            " ORDER BY " + ", ".join(_quote_ident(c, dialect) for c in safe_order_cols)
            if safe_order_cols
            else ""
        )
        offset_clause = f" OFFSET {offset}" if offset > 0 else ""

        select_list = ", ".join(_quote_ident(c, dialect) for c in visible_cols)
        raw_sql = (
            f"SELECT {select_list} FROM {quoted_table}{order_clause} "  # noqa: S608
            f"LIMIT {effective_limit + 1}{offset_clause}"
        )

        physical_cls: list[CLSRule] = []
        for rule in cls_rules:
            columns = [c for c in table.columns if c.name.lower() == rule.column_name.lower()]
            if columns:
                physical_cls.extend(
                    rule.model_copy(update={"column_name": _quote_ident(c.name, dialect)})
                    for c in columns
                )
            else:
                physical_cls.append(rule)

        physical_rls: list[RLSPredicateRule] = []
        for rls_rule in rls_rules:
            pred = dict(rls_rule.predicate_json or {})
            raw_col = str(pred.get("column", "")).strip()
            if not raw_col:
                physical_rls.append(rls_rule)
                continue
            try:
                parsed_col = sqlglot.parse_one(raw_col, into=exp.Identifier, read=dialect)
            except (ParseError, TokenError, ValueError):
                physical_rls.append(rls_rule)
                continue
            if not isinstance(parsed_col, exp.Identifier):
                physical_rls.append(rls_rule)
                continue
            if parsed_col.quoted or pred.get("column_quoted") is True:
                # Preserve exact quoted identifier identity — never expand to other case variants.
                exact_match = next((c for c in table.columns if c.name == parsed_col.name), None)
                if exact_match is not None:
                    physical_rls.append(
                        rls_rule.model_copy(
                            update={
                                "predicate_json": {
                                    **pred,
                                    "column": _quote_ident(exact_match.name, dialect),
                                    "column_quoted": True,
                                }
                            }
                        )
                    )
                else:
                    physical_rls.append(rls_rule)
            else:
                # Unquoted RLS column: on PostgreSQL match ONLY the folded lowercase target column
                # (do NOT expand to quoted mixed-case siblings and do NOT force quoting).
                if dialect == "postgres":
                    folded = parsed_col.name.lower()
                    folded_match = next((c for c in table.columns if c.name == folded), None)
                    if folded_match is not None:
                        physical_rls.append(
                            rls_rule.model_copy(
                                update={
                                    "predicate_json": {
                                        **pred,
                                        "column": folded_match.name,
                                        "column_quoted": False,
                                    }
                                }
                            )
                        )
                    else:
                        physical_rls.append(rls_rule)
                else:
                    physical_rls.append(rls_rule)

        guard_cfg = DatasetGuardConfig(
            dataset_id=dataset.id if dataset else uuid.uuid4(),
            datasource_id=ds.id,
            dialect=dialect,
            allowed_tables=[quoted_table],
            allowed_columns=[_quote_ident(c, dialect) for c in visible_cols],
            default_time_column=dataset.default_time_column if dataset else None,
            allow_track2_sql=False,
            max_rows=effective_limit + 1,
            rls_rules=physical_rls,
            cls_rules=physical_cls,
        )

        t_total = time.perf_counter()
        t_gr = time.perf_counter()
        try:
            guarded = self._guardrail.validate_and_rewrite(
                raw_sql,
                user_ctx=user_ctx,
                dataset_cfg=guard_cfg,
                source_dialect=dialect,
            )
            gr_ms = max(0, int((time.perf_counter() - t_gr) * 1000))
        except QueryGuardError as exc:
            gr_ms = max(0, int((time.perf_counter() - t_gr) * 1000))
            trace = QueryTrace(
                request_id=get_request_id(),
                user_id=user_ctx.user_id,
                dataset_id=dataset.id if dataset else None,
                datasource_id=ds.id,
                question=f"[数据浏览预览] {qualified_plain} (LIMIT {effective_limit})",
                track="explorer_preview",
                generated_sql=raw_sql,
                guarded_sql=None,
                dialect=dialect,
                guard_status="blocked",
                guard_notes_json=[exc.reason_code],
                execution_status="blocked",
                row_count=0,
                duration_ms=gr_ms,
                llm_call_count=0,
                is_recompute=False,
                error_code=exc.code,
                error_message="Query blocked by AST security policy",
            )
            gr_step = QueryTraceStep(
                span_kind="GUARDRAIL",
                step_order=1,
                name="sqlglot AST 安全校验",
                stage="guardrail",
                status="blocked",
                start_offset_ms=0,
                duration_ms=gr_ms,
                summary=f"Blocked: {exc.reason_code}",
                before_sql=raw_sql,
                error_code=exc.reason_code,
                error_message="Query blocked by AST security policy",
            )
            await self._audit_repo.create_trace(trace, [gr_step])
            await self._audit_repo.commit()
            raise

        # Execute guarded SQL via connector SPI
        t_db = time.perf_counter()
        try:
            qres = await connector.execute_sync(
                guarded.guarded_sql,
                timeout_seconds=min(ds.default_timeout_seconds, 30),
                max_rows=effective_limit + 1,
            )
            db_ms = max(0, int((time.perf_counter() - t_db) * 1000))
        except Exception as exc:
            db_ms = max(0, int((time.perf_counter() - t_db) * 1000))
            total_ms = max(0, int((time.perf_counter() - t_total) * 1000))
            logger.warning(
                "Explorer preview execution failed ds=%s err=%s",
                ds.id,
                redact_text(type(exc).__name__),
            )
            safe_err = f"Query failed ({type(exc).__name__})"
            trace = QueryTrace(
                request_id=get_request_id(),
                user_id=user_ctx.user_id,
                dataset_id=dataset.id if dataset else None,
                datasource_id=ds.id,
                question=(
                    f"[数据浏览预览] {qualified_plain} (PAGE {page}, LIMIT {effective_limit})"
                ),
                track="explorer_preview",
                generated_sql=raw_sql,
                guarded_sql=guarded.guarded_sql,
                dialect=dialect,
                guard_status="pass",
                guard_notes_json=guarded.applied_rls_policies + guarded.warnings,
                execution_status="failed",
                row_count=0,
                duration_ms=total_ms,
                llm_call_count=0,
                is_recompute=False,
                error_code="QUERY_EXECUTION_FAILED",
                error_message=safe_err,
            )
            await self._audit_repo.create_trace(
                trace,
                [
                    QueryTraceStep(
                        span_kind="GUARDRAIL",
                        step_order=1,
                        name="sqlglot AST 安全校验与 RLS/CLS 改写",
                        stage="guardrail",
                        status="ok",
                        start_offset_ms=0,
                        duration_ms=gr_ms,
                        summary=(
                            f"RLS={len(guarded.applied_rls_policies)} · "
                            f"CLS={len(guarded.applied_cls_columns)}"
                        ),
                        before_sql=raw_sql,
                        after_sql=guarded.guarded_sql,
                    ),
                    QueryTraceStep(
                        span_kind="DB",
                        step_order=2,
                        name="只读数据源执行预览查询",
                        stage="execute",
                        status="error",
                        start_offset_ms=gr_ms,
                        duration_ms=db_ms,
                        summary="只读查询执行失败",
                        after_sql=guarded.guarded_sql,
                        error_code="QUERY_EXECUTION_FAILED",
                        error_message=safe_err,
                    ),
                ],
            )
            await self._audit_repo.commit()
            raise ServiceUnavailableError(
                "Query execution failed on target datasource",
                code="QUERY_EXECUTION_FAILED",
            ) from exc

        has_more = qres.truncated or len(qres.rows) > effective_limit
        sliced_rows = qres.rows[:effective_limit]
        row_dicts = [dict(zip(qres.columns, r, strict=False)) for r in sliced_rows]
        total_ms = max(0, int((time.perf_counter() - t_total) * 1000))

        guard_notes = [
            *(f"RLS:{p}" for p in guarded.applied_rls_policies),
            *(f"CLS:{c}" for c in guarded.applied_cls_columns),
            *guarded.warnings,
        ]
        trace = QueryTrace(
            request_id=get_request_id(),
            user_id=user_ctx.user_id,
            dataset_id=dataset.id if dataset else None,
            datasource_id=ds.id,
            question=f"[数据浏览预览] {qualified_plain} (LIMIT {effective_limit})",
            track="explorer_preview",
            generated_sql=raw_sql,
            guarded_sql=guarded.guarded_sql,
            dialect=dialect,
            guard_status="pass",
            guard_notes_json=guard_notes,
            execution_status="completed",
            row_count=len(row_dicts),
            duration_ms=total_ms,
            llm_call_count=0,
            is_recompute=False,
        )
        gr_step = QueryTraceStep(
            span_kind="GUARDRAIL",
            step_order=1,
            name="sqlglot AST 安全校验与 RLS/CLS 改写",
            stage="guardrail",
            status="ok",
            start_offset_ms=0,
            duration_ms=gr_ms,
            summary=(
                f"已注入 {len(guarded.applied_rls_policies)} 条 RLS、"
                f"{len(guarded.applied_cls_columns)} 列 CLS"
            ),
            before_sql=raw_sql,
            after_sql=guarded.guarded_sql,
            attributes_json={
                "applied_rls": guarded.applied_rls_policies,
                "applied_cls": guarded.applied_cls_columns,
                "enforced_limit": guarded.enforced_limit,
            },
        )
        db_step = QueryTraceStep(
            span_kind="DB",
            step_order=2,
            name="只读数据源执行预览查询",
            stage="execute",
            status="ok",
            start_offset_ms=gr_ms,
            duration_ms=db_ms,
            summary=f"返回 {len(row_dicts)} 行（耗时 {db_ms}ms）",
            after_sql=guarded.guarded_sql,
            attributes_json={
                "dialect": dialect,
                "row_count": len(row_dicts),
                "has_more": has_more,
            },
        )
        await self._audit_repo.create_trace(trace, [gr_step, db_step])
        await self._audit_repo.commit()

        return ExplorerPreviewResponse(
            tableId=table.table_name,
            datasourceId=str(ds.id),
            columns=qres.columns,
            limit=effective_limit,
            hasMore=has_more,
            rows=row_dicts,
            durationMs=total_ms,
            traceId=str(trace.id),
            auditWritten=True,
            executionTrack="explorer_preview",
            guardrailStatus="PASS",
            page=page,
            offset=offset,
        )
