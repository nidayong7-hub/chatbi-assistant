"""Security context & semantic bundle loader for NL2SQL and 0-LLM /recompute."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlglot import exp

from app.core.errors import ForbiddenError, NotFoundError
from app.db.base import utc_now
from app.db.models.datasources import DataSource, UploadedFile
from app.db.models.semantic import (
    BusinessRule,
    Dataset,
    Domain,
    GoldenSQL,
    Metric,
    TableCatalogEntry,
)
from app.db.models.semantic import Dimension as SemanticDimension
from app.modules.access.engine import rules_for
from app.modules.catalog_policy import read_catalog_policy
from app.modules.datasources.service import can_access_datasource
from app.modules.query_guard.contracts import (
    CLSRule,
    DatasetGuardConfig,
    RLSPredicateRule,
    UserSecurityContext,
)
from app.modules.query_guard.rules import normalize_dialect


@dataclass
class ResolvedDatasetBundle:
    """Authorized dataset + domain + datasource + semantic assets + RLS/CLS rules."""

    domain: Domain
    dataset: Dataset
    datasource: DataSource
    dialect: str
    metrics: list[Metric] = field(default_factory=list)
    dimensions: list[SemanticDimension] = field(default_factory=list)
    business_rules: list[BusinessRule] = field(default_factory=list)
    golden_sqls: list[GoldenSQL] = field(default_factory=list)
    rls_rules: list[RLSPredicateRule] = field(default_factory=list)
    cls_rules: list[CLSRule] = field(default_factory=list)
    unmodeled: bool = False
    mapped: bool = False
    catalog_entry: TableCatalogEntry | None = None
    no_egress: bool = False
    egress_dlp_level: str = "L1"

    def build_guard_config(
        self,
        *,
        allowed_columns: list[str] | None = None,
        max_rows: int | None = None,
    ) -> DatasetGuardConfig:
        table_ref = (
            f"{self.dataset.source_schema}.{self.dataset.source_table}"
            if self.dataset.source_schema and self.dataset.source_schema.strip()
            else self.dataset.source_table
        )
        cols = allowed_columns
        if cols is None:
            raw_cols = [
                str(c["name"]).strip()
                for c in (self.dataset.columns_json or [])
                if isinstance(c, dict) and c.get("name")
            ]
            cols = raw_cols
        cls = list(self.cls_rules)
        if any(r.scope is not None for r in self.rls_rules) or self.mapped:
            cols = [exp.to_identifier(c, quoted=True).sql(dialect=self.dialect) for c in cols]
            physical = {c.get("name") for c in self.dataset.columns_json or []}
            cls = [
                c.model_copy(
                    update={
                        "column_name": exp.to_identifier(c.column_name, quoted=True).sql(
                            dialect=self.dialect
                        )
                    }
                )
                if c.column_name in physical
                else c
                for c in cls
            ]
        if self.unmodeled:
            # Introspection returns physical spelling, including quoted mixed-case names.
            table_ref = ".".join(
                exp.to_identifier(part, quoted=True).sql(dialect=self.dialect)
                for part in (self.dataset.source_schema, self.dataset.source_table)
                if part
            )
            cols = [exp.to_identifier(c, quoted=True).sql(dialect=self.dialect) for c in cols]
        effective_max = min(
            max_rows or self.datasource.max_rows or 1000,
            self.datasource.max_rows or 10000,
            10000,
        )
        return DatasetGuardConfig(
            dataset_id=self.dataset.id,
            single_table_only=True,
            datasource_id=self.datasource.id,
            dialect=self.dialect,
            allowed_tables=[table_ref],
            allowed_columns=cols,
            default_time_column=self.dataset.default_time_column,
            allow_track2_sql=bool(self.dataset.allow_track2_sql),
            max_rows=effective_max,
            rls_rules=list(self.rls_rules),
            cls_rules=cls,
        )


def ensure_datasource_ready(ds: DataSource) -> None:
    """Enforce active + read-only verification + fail-closed sandbox TTL check."""
    if not ds.is_active:
        raise ForbiddenError("Datasource is inactive", code="DATASOURCE_INACTIVE")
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
                raise ForbiddenError("Uploaded sandbox file has expired", code="FILE_EXPIRED")
        except ValueError as exc:
            raise ForbiddenError(
                "Sandbox expiration metadata is invalid (fail-closed)",
                code="FILE_EXPIRED",
            ) from exc


async def _ensure_uploaded_file_valid(session: AsyncSession, ds: DataSource) -> None:
    if ds.engine_type.lower() != "duckdb":
        return
    uf = (
        await session.execute(select(UploadedFile).where(UploadedFile.datasource_id == ds.id))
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


def _dataset_matches_ref(ds: Dataset, ref: str) -> bool:
    norm = ref.strip().strip('"`').lower()
    if not norm:
        return False
    # Support opaque dataset UUID references (sent by viewers redacted in explorer tree).
    try:
        return uuid.UUID(norm) == ds.id
    except ValueError:
        pass
    table_only = ds.source_table.strip().lower()
    full_name = (
        f"{ds.source_schema.strip().lower()}.{table_only}"
        if ds.source_schema and ds.source_schema.strip()
        else table_only
    )
    return norm in {ds.code.lower(), table_only, full_name, ds.name.lower()}


async def resolve_domain_by_key_or_id(
    session: AsyncSession,
    *,
    domain_id: uuid.UUID | None = None,
    domain_code: str | None = None,
    user_ctx: UserSecurityContext,
) -> Domain | None:
    tenant_id = user_ctx.effective_tenant_id
    if domain_id is not None:
        dom = (
            await session.execute(
                select(Domain).where(Domain.id == domain_id, Domain.tenant_id == tenant_id)
            )
        ).scalar_one_or_none()
    elif domain_code:
        res = await session.execute(
            select(Domain).where(Domain.tenant_id == tenant_id, Domain.code == domain_code.strip())
        )
        dom = res.scalar_one_or_none()
    else:
        return None
    if dom is None:
        return None
    if dom.id not in user_ctx.allowed_domain_ids:
        raise ForbiddenError(
            "You do not have access to this semantic domain",
            code="DOMAIN_FORBIDDEN",
        )
    return dom


async def resolve_dataset_bundle(
    session: AsyncSession,
    *,
    user_ctx: UserSecurityContext,
    dataset_id: uuid.UUID | None = None,
    dataset_ref: str | None = None,
    datasource_id: uuid.UUID | None = None,
    domain_id: uuid.UUID | None = None,
    domain_code: str | None = None,
    require_datasource_ready: bool = True,
) -> ResolvedDatasetBundle:
    """Resolve an authorized Dataset and load its semantic bundle and unified RLS/CLS rules."""
    tenant_id = user_ctx.effective_tenant_id
    stmt = select(Dataset).where(Dataset.tenant_id == tenant_id, Dataset.is_active.is_(True))
    if datasource_id is not None:
        stmt = stmt.where(Dataset.datasource_id == datasource_id)
    if dataset_id is not None:
        stmt = stmt.where(Dataset.id == dataset_id)
    if domain_id is not None:
        stmt = stmt.where(Dataset.domain_id == domain_id)

    candidates = list((await session.execute(stmt)).scalars().all())
    domains_map = {
        d.id: d
        for d in (await session.execute(select(Domain).where(Domain.tenant_id == tenant_id)))
        .scalars()
        .all()
    }

    if domain_code and domain_id is None:
        code_lower = domain_code.strip().lower()
        candidates = [
            ds
            for ds in candidates
            if ds.domain_id in domains_map and domains_map[ds.domain_id].code.lower() == code_lower
        ]

    if dataset_ref:
        matched = [ds for ds in candidates if _dataset_matches_ref(ds, dataset_ref)]
        candidates = matched

    if not candidates:
        raise NotFoundError(
            f"No active dataset found matching '{dataset_ref or dataset_id or domain_code}'",
            code="DATASET_NOT_FOUND",
        )

    authorized = [ds for ds in candidates if user_ctx.dataset_allowed(ds.id, ds.domain_id)]
    if not authorized:
        raise ForbiddenError(
            "You do not have permission to access this dataset's domain",
            code="DOMAIN_FORBIDDEN",
        )

    dataset = authorized[0]
    domain = domains_map.get(dataset.domain_id)
    if domain is None or not domain.is_active:
        raise NotFoundError("Semantic domain not found or inactive", code="DOMAIN_NOT_FOUND")

    datasource = (
        await session.execute(
            select(DataSource).where(
                DataSource.id == dataset.datasource_id,
                DataSource.tenant_id == tenant_id,
            )
        )
    ).scalar_one_or_none()
    if datasource is None:
        raise NotFoundError("Target datasource not found", code="DATASOURCE_NOT_FOUND")
    if not can_access_datasource(datasource, user_ctx):
        raise ForbiddenError(
            "You do not have access to this dataset's datasource",
            code="DATASOURCE_FORBIDDEN",
        )
    if require_datasource_ready:
        ensure_datasource_ready(datasource)
        await _ensure_uploaded_file_valid(session, datasource)

    dialect = normalize_dialect(datasource.engine_type)

    metrics = list(
        (
            await session.execute(
                select(Metric).where(
                    Metric.tenant_id == tenant_id,
                    Metric.dataset_id == dataset.id,
                    Metric.is_active.is_(True),
                )
            )
        )
        .scalars()
        .all()
    )
    dimensions = list(
        (
            await session.execute(
                select(SemanticDimension).where(
                    SemanticDimension.tenant_id == tenant_id,
                    SemanticDimension.dataset_id == dataset.id,
                    SemanticDimension.is_active.is_(True),
                )
            )
        )
        .scalars()
        .all()
    )
    rules = list(
        (
            await session.execute(
                select(BusinessRule)
                .where(
                    BusinessRule.tenant_id == tenant_id,
                    BusinessRule.domain_id == domain.id,
                    BusinessRule.is_active.is_(True),
                    or_(
                        BusinessRule.dataset_id.is_(None),
                        BusinessRule.dataset_id == dataset.id,
                    ),
                )
                .order_by(BusinessRule.priority.asc())
            )
        )
        .scalars()
        .all()
    )
    goldens = list(
        (
            await session.execute(
                select(GoldenSQL).where(
                    GoldenSQL.tenant_id == tenant_id,
                    GoldenSQL.dataset_id == dataset.id,
                    GoldenSQL.is_verified.is_(True),
                )
            )
        )
        .scalars()
        .all()
    )

    scope = (user_ctx.scopes or {}).get(dataset.id)
    rls_rules, cls_rules = rules_for(scope)

    level_order = {"L1": 1, "L2": 2, "L3": 3}
    dom_lv = domain.egress_dlp_level if domain.egress_dlp_level in level_order else "L1"
    ds_lv = dataset.egress_dlp_level if dataset.egress_dlp_level in level_order else "L1"
    source_lv = (datasource.connection_meta_json or {}).get("egress_dlp_level")
    levels = [dom_lv, ds_lv]
    if source_lv in level_order:
        levels.append(source_lv)
    eff_lv = min(levels, key=lambda lv: level_order[lv])

    catalog_entry = await read_catalog_policy(session, dataset)
    return ResolvedDatasetBundle(
        catalog_entry=catalog_entry,
        domain=domain,
        dataset=dataset,
        datasource=datasource,
        dialect=dialect,
        metrics=metrics,
        dimensions=dimensions,
        business_rules=rules,
        golden_sqls=goldens,
        rls_rules=rls_rules,
        cls_rules=cls_rules,
        mapped=bool(scope),
        no_egress=bool(
            (catalog_entry and catalog_entry.no_egress)
            or domain.no_egress
            or dataset.no_egress
            or (datasource.connection_meta_json or {}).get("no_egress")
        ),
        egress_dlp_level=eff_lv,
    )
