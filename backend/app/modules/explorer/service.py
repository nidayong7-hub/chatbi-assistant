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
from app.db.models.datasources import DataSource, UploadedFile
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

    async def _datasets_by_table(
        self, ds: DataSource, tables: list[TableMeta]
    ) -> dict[str, list[Dataset]]:
        mark_ambiguous_names(tables, ((t.schema_name, t.table_name) for t in tables))
        rows = await self._session.scalars(
            select(Dataset).where(
                Dataset.datasource_id == ds.id,
                Dataset.tenant_id == ds.tenant_id,
            )
        )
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

        if not user_ctx.dataset_allowed(dataset.id, dataset.domain_id):
            return dataset, domain, [], [], {}, True
        from app.modules.nl2sql.policy_loader import resolve_dataset_bundle

        bundle = await resolve_dataset_bundle(
            self._session, user_ctx=user_ctx, dataset_id=dataset.id
        )
        severity = {"allow": 0, "mask_partial": 1, "mask_hash": 2, "deny": 3}
        actions: dict[str, CLSAction] = {}
        for rule in bundle.cls_rules:
            key = rule.column_name.lower()
            if severity[rule.action] >= severity[actions.get(key, "allow")]:
                actions[key] = rule.action
        scope = (user_ctx.scopes or {}).get(dataset.id)
        if scope:
            for col in table.columns:
                if col.name not in scope["fields"] or col.name in scope.get(
                    "unclassified_columns", ()
                ):
                    actions[col.name.lower()] = "deny"
        return dataset, domain, bundle.rls_rules, bundle.cls_rules, actions, False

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
            return user_ctx.dataset_allowed(dataset.id, dataset.domain_id)
        return ds.engine_type.lower() == "duckdb" or user_ctx.permits("explorer:browse_raw")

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
            allowed_domain = user_ctx.dataset_allowed(dataset.id, dataset.domain_id)
            if not allowed_domain:
                raise ForbiddenError(
                    "You do not have permission to access this dataset's domain",
                    code="DOMAIN_FORBIDDEN",
                )
            return
        if ds.engine_type.lower() != "duckdb" and not user_ctx.permits("explorer:browse_raw"):
            raise ForbiddenError(
                "Unregistered physical table cannot be browsed directly",
                code="TABLE_NOT_REGISTERED",
            )

    def _match_table(
        self, tables: list[TableMeta], by_name: dict[str, list[Dataset]], table_ref: str
    ) -> TableMeta:
        # Support opaque dataset UUID lookup for redacted viewer responses.
        try:
            ds_uuid = uuid.UUID(table_ref.strip())
        except ValueError:
            ds_uuid = None
        if ds_uuid is not None:
            for candidates in by_name.values():
                for ds_obj in candidates:
                    if ds_obj.id == ds_uuid:
                        target_ref = (
                            f"{ds_obj.source_schema}.{ds_obj.source_table}"
                            if ds_obj.source_schema and ds_obj.source_schema.strip()
                            else ds_obj.source_table
                        )
                        return self._match_table(tables, {}, target_ref)
            # Support opaque datasource UUID for unregistered single-table DuckDB sandboxes.
            if len(tables) == 1:
                return tables[0]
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
                if cls_map.get(col.name.lower()) != "deny"
            ]

            is_privileged = (
                user_ctx.permits("trace:view_dev")
                or user_ctx.permits("explorer:browse_raw")
                or user_ctx.permits("semantic:manage")
            )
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
                    ExplorerMetricRefSchema(
                        code=m.code,
                        name=m.name,
                        expr=m.expression_sql if is_privileged else "",
                    )
                    for m in m_rows
                ]
                if is_privileged:
                    g_rows = (
                        (
                            await self._session.execute(
                                select(GoldenSQL).where(
                                    GoldenSQL.dataset_id == dataset.id,
                                    GoldenSQL.is_verified.is_(True),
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
            opaque_id = (
                str(dataset.id)
                if (dataset is not None and not is_privileged)
                else (
                    str(ds.id)
                    if (not is_privileged and ds.engine_type.lower() == "duckdb")
                    else t.table_name
                )
            )
            display_schema = (t.schema_name or "main") if is_privileged else ""
            safe_cn_name = (
                dataset.name
                if dataset
                else (
                    ds.name
                    if (not is_privileged and ds.engine_type.lower() == "duckdb")
                    else (t.comment or t.table_name)
                )
            )
            result_tables.append(
                ExplorerTableSchema(
                    id=opaque_id,
                    dsId=str(ds.id),
                    dsName=ds.name,
                    schema_name=display_schema,
                    type=table_type,
                    cnName=safe_cn_name,
                    rowsEst=_format_rows_est(t.row_estimate),
                    domain=domain.name
                    if domain
                    else ("文件沙箱" if ds.engine_type.lower() == "duckdb" else "默认域"),
                    domainKey=_domain_key_for(domain.code if domain else None, ds.engine_type),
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
        table = self._match_table(tables, by_name, table_ref)

        dataset, _, rls_rules, _, cls_map, is_inactive = await self._find_dataset_and_policies(
            table, by_name, user_ctx
        )
        self._assert_table_authorized(ds, dataset, is_inactive, user_ctx)
        is_privileged = (
            user_ctx.permits("trace:view_dev")
            or user_ctx.permits("explorer:browse_raw")
            or user_ctx.permits("semantic:manage")
        )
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
            if cls_map.get(col.name.lower()) != "deny"
        ]
        qualified = (
            f"{table.schema_name}.{table.table_name}" if table.schema_name else table.table_name
        )
        display_table = qualified if is_privileged else (dataset.name if dataset else "数据表")
        cls_count = sum(1 for v in cls_map.values() if v != "allow")
        guardrail_desc = (
            f"AST 只读 · RLS {len(rls_rules)} 条 · CLS {cls_count} 列"
            if (rls_rules or cls_map)
            else "AST 只读 · LIMIT 护栏"
        )
        return ExplorerTableSchemaResponse(
            datasource_id=str(ds.id),
            table=display_table,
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
        table = self._match_table(tables, by_name, table_ref)

        (
            dataset,
            _,
            rls_rules,
            cls_rules,
            cls_map,
            is_inactive,
        ) = await self._find_dataset_and_policies(table, by_name, user_ctx)
        self._assert_table_authorized(ds, dataset, is_inactive, user_ctx)
        is_privileged = (
            user_ctx.permits("trace:view_dev")
            or user_ctx.permits("explorer:browse_raw")
            or user_ctx.permits("semantic:manage")
        )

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
        trace_target = (
            qualified_plain
            if is_privileged
            else (dataset.name if dataset is not None else "数据表")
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
            if cls_map.get(col.name.lower()) != "deny"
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
                tenant_id=user_ctx.effective_tenant_id,
                access_stamp=user_ctx.stamp,
                request_id=get_request_id(),
                user_id=user_ctx.user_id,
                dataset_id=dataset.id if dataset else None,
                datasource_id=ds.id,
                question=f"[数据浏览预览] {trace_target} (LIMIT {effective_limit})",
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
                tenant_id=user_ctx.effective_tenant_id,
                access_stamp=user_ctx.stamp,
                request_id=get_request_id(),
                user_id=user_ctx.user_id,
                dataset_id=dataset.id if dataset else None,
                datasource_id=ds.id,
                question=(
                    f"[数据浏览预览] {trace_target} (PAGE {page}, LIMIT {effective_limit})"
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
            tenant_id=user_ctx.effective_tenant_id,
            access_stamp=user_ctx.stamp,
            request_id=get_request_id(),
            user_id=user_ctx.user_id,
            dataset_id=dataset.id if dataset else None,
            datasource_id=ds.id,
            question=f"[数据浏览预览] {trace_target} (LIMIT {effective_limit})",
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

        opaque_table_id = (
            str(dataset.id)
            if (dataset is not None and not is_privileged)
            else (
                str(ds.id)
                if (not is_privileged and ds.engine_type.lower() == "duckdb")
                else table.table_name
            )
        )
        return ExplorerPreviewResponse(
            tableId=opaque_table_id,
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
