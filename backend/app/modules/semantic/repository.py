"""Async SQLAlchemy repository for semantic layer entities."""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.datasources import DataSource
from app.db.models.semantic import BusinessRule, Dataset, Dimension, Domain, GoldenSQL, Metric


class SemanticRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    @property
    def session(self) -> AsyncSession:
        return self._session

    # --- Domains ---
    async def list_domains(
        self,
        *,
        tenant_id: uuid.UUID | None = None,
        allowed_domain_ids: set[uuid.UUID] | None = None,
        active_only: bool = False,
    ) -> list[Domain]:
        if allowed_domain_ids is not None and not allowed_domain_ids:
            return []
        stmt = select(Domain).order_by(Domain.created_at.asc())
        if tenant_id is not None:
            stmt = stmt.where(Domain.tenant_id == tenant_id)
        if allowed_domain_ids is not None:
            stmt = stmt.where(Domain.id.in_(allowed_domain_ids))
        if active_only:
            stmt = stmt.where(Domain.is_active.is_(True))
        return list((await self._session.execute(stmt)).scalars().all())

    async def get_domain_by_id(
        self, domain_id: uuid.UUID, *, tenant_id: uuid.UUID | None = None
    ) -> Domain | None:
        stmt = select(Domain).where(Domain.id == domain_id)
        if tenant_id is not None:
            stmt = stmt.where(Domain.tenant_id == tenant_id)
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def get_domain_by_code(
        self, code: str, *, tenant_id: uuid.UUID | None = None
    ) -> Domain | None:
        stmt = select(Domain).where(Domain.code == code)
        if tenant_id is not None:
            stmt = stmt.where(Domain.tenant_id == tenant_id)
        return (await self._session.execute(stmt)).scalar_one_or_none()

    # --- Datasets ---
    async def list_datasets(
        self,
        *,
        tenant_id: uuid.UUID | None = None,
        allowed_domain_ids: set[uuid.UUID] | None = None,
        domain_id: uuid.UUID | None = None,
        datasource_id: uuid.UUID | None = None,
        active_only: bool = False,
    ) -> list[Dataset]:
        if allowed_domain_ids is not None and not allowed_domain_ids:
            return []
        stmt = select(Dataset).order_by(Dataset.created_at.asc())
        if tenant_id is not None:
            stmt = stmt.where(Dataset.tenant_id == tenant_id)
        if allowed_domain_ids is not None:
            stmt = stmt.where(Dataset.domain_id.in_(allowed_domain_ids))
        if domain_id is not None:
            stmt = stmt.where(Dataset.domain_id == domain_id)
        if datasource_id is not None:
            stmt = stmt.where(Dataset.datasource_id == datasource_id)
        if active_only:
            stmt = stmt.where(Dataset.is_active.is_(True))
        return list((await self._session.execute(stmt)).scalars().all())

    async def get_dataset_by_id(
        self, dataset_id: uuid.UUID, *, tenant_id: uuid.UUID | None = None
    ) -> Dataset | None:
        stmt = select(Dataset).where(Dataset.id == dataset_id)
        if tenant_id is not None:
            stmt = stmt.where(Dataset.tenant_id == tenant_id)
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def get_dataset_by_domain_code(self, domain_id: uuid.UUID, code: str) -> Dataset | None:
        stmt = select(Dataset).where(Dataset.domain_id == domain_id, Dataset.code == code)
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def get_datasource_by_id(
        self, datasource_id: uuid.UUID, *, tenant_id: uuid.UUID | None = None
    ) -> DataSource | None:
        stmt = select(DataSource).where(DataSource.id == datasource_id)
        if tenant_id is not None:
            stmt = stmt.where(DataSource.tenant_id == tenant_id)
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def get_datasource_by_name(
        self, name: str, *, tenant_id: uuid.UUID | None = None
    ) -> DataSource | None:
        stmt = select(DataSource).where(DataSource.name == name)
        if tenant_id is not None:
            stmt = stmt.where(DataSource.tenant_id == tenant_id)
        return (await self._session.execute(stmt)).scalar_one_or_none()

    # --- Metrics ---
    async def list_metrics(
        self,
        *,
        tenant_id: uuid.UUID | None = None,
        allowed_domain_ids: set[uuid.UUID] | None = None,
        domain_id: uuid.UUID | None = None,
        dataset_id: uuid.UUID | None = None,
        status: str | None = None,
        active_only: bool = False,
    ) -> list[Metric]:
        if allowed_domain_ids is not None and not allowed_domain_ids:
            return []
        stmt = (
            select(Metric)
            .join(Dataset, Metric.dataset_id == Dataset.id)
            .order_by(Metric.created_at.asc())
        )
        if tenant_id is not None:
            stmt = stmt.where(Metric.tenant_id == tenant_id)
        if allowed_domain_ids is not None:
            stmt = stmt.where(Dataset.domain_id.in_(allowed_domain_ids))
        if domain_id is not None:
            stmt = stmt.where(Dataset.domain_id == domain_id)
        if dataset_id is not None:
            stmt = stmt.where(Metric.dataset_id == dataset_id)
        if status is not None:
            stmt = stmt.where(Metric.status == status)
        if active_only:
            stmt = stmt.where(Metric.is_active.is_(True))
        return list((await self._session.execute(stmt)).scalars().all())

    async def get_metric_by_id(
        self,
        metric_id: uuid.UUID,
        *,
        tenant_id: uuid.UUID | None = None,
        lock: bool = False,
    ) -> Metric | None:
        stmt = select(Metric).where(Metric.id == metric_id)
        if tenant_id is not None:
            stmt = stmt.where(Metric.tenant_id == tenant_id)
        if lock:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def get_metric_by_dataset_code(self, dataset_id: uuid.UUID, code: str) -> Metric | None:
        stmt = (
            select(Metric)
            .where(Metric.dataset_id == dataset_id, Metric.code == code)
            .with_for_update()
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    # --- Dimensions ---
    async def list_dimensions(
        self,
        *,
        tenant_id: uuid.UUID | None = None,
        allowed_domain_ids: set[uuid.UUID] | None = None,
        domain_id: uuid.UUID | None = None,
        dataset_id: uuid.UUID | None = None,
        active_only: bool = False,
    ) -> list[Dimension]:
        if allowed_domain_ids is not None and not allowed_domain_ids:
            return []
        stmt = (
            select(Dimension)
            .join(Dataset, Dimension.dataset_id == Dataset.id)
            .order_by(Dimension.created_at.asc())
        )
        if tenant_id is not None:
            stmt = stmt.where(Dimension.tenant_id == tenant_id)
        if allowed_domain_ids is not None:
            stmt = stmt.where(Dataset.domain_id.in_(allowed_domain_ids))
        if domain_id is not None:
            stmt = stmt.where(Dataset.domain_id == domain_id)
        if dataset_id is not None:
            stmt = stmt.where(Dimension.dataset_id == dataset_id)
        if active_only:
            stmt = stmt.where(Dimension.is_active.is_(True))
        return list((await self._session.execute(stmt)).scalars().all())

    async def get_dimension_by_id(
        self, dimension_id: uuid.UUID, *, tenant_id: uuid.UUID | None = None
    ) -> Dimension | None:
        stmt = select(Dimension).where(Dimension.id == dimension_id)
        if tenant_id is not None:
            stmt = stmt.where(Dimension.tenant_id == tenant_id)
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def get_dimension_by_dataset_code(
        self, dataset_id: uuid.UUID, code: str
    ) -> Dimension | None:
        stmt = select(Dimension).where(Dimension.dataset_id == dataset_id, Dimension.code == code)
        return (await self._session.execute(stmt)).scalar_one_or_none()

    # --- BusinessRules ---
    async def list_rules(
        self,
        *,
        tenant_id: uuid.UUID | None = None,
        allowed_domain_ids: set[uuid.UUID] | None = None,
        domain_id: uuid.UUID | None = None,
        dataset_id: uuid.UUID | None = None,
        rule_type: str | None = None,
        is_active: bool | None = None,
    ) -> list[BusinessRule]:
        if allowed_domain_ids is not None and not allowed_domain_ids:
            return []
        stmt = select(BusinessRule).order_by(
            BusinessRule.priority.asc(), BusinessRule.created_at.asc()
        )
        if tenant_id is not None:
            stmt = stmt.where(BusinessRule.tenant_id == tenant_id)
        if allowed_domain_ids is not None:
            stmt = stmt.where(BusinessRule.domain_id.in_(allowed_domain_ids))
        if domain_id is not None:
            stmt = stmt.where(BusinessRule.domain_id == domain_id)
        if dataset_id is not None:
            stmt = stmt.where(BusinessRule.dataset_id == dataset_id)
        if rule_type is not None:
            stmt = stmt.where(BusinessRule.rule_type == rule_type)
        if is_active is not None:
            stmt = stmt.where(BusinessRule.is_active.is_(is_active))
        return list((await self._session.execute(stmt)).scalars().all())

    async def get_rule_by_id(
        self, rule_id: uuid.UUID, *, tenant_id: uuid.UUID | None = None
    ) -> BusinessRule | None:
        stmt = select(BusinessRule).where(BusinessRule.id == rule_id)
        if tenant_id is not None:
            stmt = stmt.where(BusinessRule.tenant_id == tenant_id)
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def get_rule_by_domain_code(self, domain_id: uuid.UUID, code: str) -> BusinessRule | None:
        stmt = select(BusinessRule).where(
            BusinessRule.domain_id == domain_id, BusinessRule.code == code
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def get_rule_by_natural_key(
        self, domain_id: uuid.UUID, dataset_id: uuid.UUID | None, title: str
    ) -> BusinessRule | None:
        stmt = select(BusinessRule).where(
            BusinessRule.domain_id == domain_id,
            BusinessRule.title == title,
        )
        if dataset_id is None:
            stmt = stmt.where(BusinessRule.dataset_id.is_(None))
        else:
            stmt = stmt.where(BusinessRule.dataset_id == dataset_id)
        return (await self._session.execute(stmt)).scalars().first()

    # --- GoldenSQLs ---
    async def list_golden_sqls(
        self,
        *,
        tenant_id: uuid.UUID | None = None,
        allowed_domain_ids: set[uuid.UUID] | None = None,
        domain_id: uuid.UUID | None = None,
        dataset_id: uuid.UUID | None = None,
        status: str | None = None,
        is_verified: bool | None = None,
    ) -> list[GoldenSQL]:
        if allowed_domain_ids is not None and not allowed_domain_ids:
            return []
        stmt = (
            select(GoldenSQL)
            .join(Dataset, GoldenSQL.dataset_id == Dataset.id)
            .order_by(GoldenSQL.hit_count.desc(), GoldenSQL.created_at.asc())
        )
        if tenant_id is not None:
            stmt = stmt.where(GoldenSQL.tenant_id == tenant_id)
        if allowed_domain_ids is not None:
            stmt = stmt.where(Dataset.domain_id.in_(allowed_domain_ids))
        if domain_id is not None:
            stmt = stmt.where(Dataset.domain_id == domain_id)
        if dataset_id is not None:
            stmt = stmt.where(GoldenSQL.dataset_id == dataset_id)
        if status is not None:
            stmt = stmt.where(GoldenSQL.status == status)
        if is_verified is not None:
            stmt = stmt.where(GoldenSQL.is_verified.is_(is_verified))
        return list((await self._session.execute(stmt)).scalars().all())

    async def get_golden_sql_by_id(
        self, golden_sql_id: uuid.UUID, *, tenant_id: uuid.UUID | None = None
    ) -> GoldenSQL | None:
        stmt = select(GoldenSQL).where(GoldenSQL.id == golden_sql_id)
        if tenant_id is not None:
            stmt = stmt.where(GoldenSQL.tenant_id == tenant_id)
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def get_golden_sql_by_dataset_code(
        self, dataset_id: uuid.UUID, code: str
    ) -> GoldenSQL | None:
        stmt = select(GoldenSQL).where(GoldenSQL.dataset_id == dataset_id, GoldenSQL.code == code)
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def get_golden_sql_by_question(
        self, dataset_id: uuid.UUID, question: str, dialect: str
    ) -> GoldenSQL | None:
        stmt = select(GoldenSQL).where(
            GoldenSQL.dataset_id == dataset_id,
            GoldenSQL.question == question,
            GoldenSQL.dialect == dialect,
        )
        return (await self._session.execute(stmt)).scalars().first()

    # --- Persistence ---
    def add(self, obj: object) -> None:
        self._session.add(obj)

    async def delete(self, obj: object) -> None:
        await self._session.delete(obj)

    async def flush(self) -> None:
        await self._session.flush()

    async def commit(self) -> None:
        await self._session.commit()

    async def refresh(self, obj: object) -> None:
        await self._session.refresh(obj)
