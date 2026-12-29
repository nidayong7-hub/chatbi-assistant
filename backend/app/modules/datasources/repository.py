"""Database repository for DataSource ORM operations."""

from __future__ import annotations

import uuid

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.datasources import DataSource
from app.db.models.semantic import Dataset


class DatasourceRepository:
    """Async SQLAlchemy repository for datasources."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    @property
    def session(self) -> AsyncSession:
        return self._session

    async def list_all(self, *, tenant_id: uuid.UUID, active_only: bool = True) -> list[DataSource]:
        stmt = (
            select(DataSource)
            .where(DataSource.tenant_id == tenant_id)
            .order_by(DataSource.created_at.desc())
        )
        if active_only:
            stmt = stmt.where(DataSource.is_active.is_(True))
        result = await self._session.execute(stmt)
        return list(result.scalars().all())

    async def count_non_sandbox(self, tenant_id: uuid.UUID) -> int:
        stmt = select(func.count(DataSource.id)).where(
            DataSource.tenant_id == tenant_id,
            DataSource.engine_type != "duckdb",
        )
        return int((await self._session.execute(stmt)).scalar_one() or 0)

    async def get_by_id(
        self, datasource_id: uuid.UUID, *, tenant_id: uuid.UUID
    ) -> DataSource | None:
        result = await self._session.execute(
            select(DataSource).where(
                DataSource.id == datasource_id,
                DataSource.tenant_id == tenant_id,
            )
        )
        return result.scalar_one_or_none()

    async def get_by_name(self, name: str, *, tenant_id: uuid.UUID) -> DataSource | None:
        result = await self._session.execute(
            select(DataSource).where(
                DataSource.name == name,
                DataSource.tenant_id == tenant_id,
            )
        )
        return result.scalar_one_or_none()

    async def list_active_schemaless_datasets(self, datasource_id: uuid.UUID) -> list[Dataset]:
        stmt = select(Dataset).where(
            Dataset.datasource_id == datasource_id,
            Dataset.is_active.is_(True),
            or_(
                Dataset.source_schema.is_(None),
                func.trim(Dataset.source_schema) == "",
            ),
        )
        result = await self._session.execute(stmt)
        return list(result.scalars().all())

    async def deactivate_datasets(self, datasets: list[Dataset]) -> int:
        for ds in datasets:
            ds.is_active = False
        if datasets:
            await self._session.flush()
        return len(datasets)

    async def add(self, ds: DataSource) -> DataSource:
        self._session.add(ds)
        await self._session.flush()
        return ds

    async def delete(self, ds: DataSource) -> None:
        await self._session.delete(ds)
        await self._session.flush()

    async def commit(self) -> None:
        await self._session.commit()

    async def refresh(self, ds: DataSource) -> None:
        await self._session.refresh(ds)
