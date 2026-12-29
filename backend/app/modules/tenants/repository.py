"""Data access repository for platform tenant management."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.auth import RefreshToken, User
from app.db.models.datasources import DataSource
from app.db.models.semantic import Domain
from app.db.models.tenant import Tenant


class TenantRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    @property
    def session(self) -> AsyncSession:
        return self._session

    async def list_tenants(
        self,
        *,
        keyword: str | None = None,
        status: str | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[Tenant], int]:
        stmt = select(Tenant)
        count_stmt = select(func.count(Tenant.id))

        if keyword and keyword.strip():
            like = f"%{keyword.strip()}%"
            cond = or_(Tenant.code.ilike(like), Tenant.name.ilike(like))
            stmt = stmt.where(cond)
            count_stmt = count_stmt.where(cond)

        if status and status.strip():
            stmt = stmt.where(Tenant.status == status.strip())
            count_stmt = count_stmt.where(Tenant.status == status.strip())
        else:
            # Exclude archived tenants by default so effective counts stay consistent.
            stmt = stmt.where(Tenant.status != "archived")
            count_stmt = count_stmt.where(Tenant.status != "archived")

        total = int((await self._session.execute(count_stmt)).scalar_one() or 0)
        stmt = (
            stmt.order_by(Tenant.is_default.desc(), Tenant.created_at.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        items = list((await self._session.execute(stmt)).scalars().all())
        return items, total

    async def get_by_id(self, tenant_id: uuid.UUID) -> Tenant | None:
        return (
            await self._session.execute(select(Tenant).where(Tenant.id == tenant_id))
        ).scalar_one_or_none()

    async def get_by_code(self, code: str) -> Tenant | None:
        return (
            await self._session.execute(select(Tenant).where(Tenant.code == code.strip().lower()))
        ).scalar_one_or_none()

    async def get_counts_for_tenants(
        self, tenant_ids: list[uuid.UUID]
    ) -> tuple[dict[uuid.UUID, int], dict[uuid.UUID, int], dict[uuid.UUID, int]]:
        if not tenant_ids:
            return {}, {}, {}
        u_rows = (
            await self._session.execute(
                select(User.tenant_id, func.count(User.id))
                .where(User.tenant_id.in_(tenant_ids))
                .group_by(User.tenant_id)
            )
        ).all()
        ds_rows = (
            await self._session.execute(
                select(DataSource.tenant_id, func.count(DataSource.id))
                .where(DataSource.tenant_id.in_(tenant_ids), DataSource.engine_type != "duckdb")
                .group_by(DataSource.tenant_id)
            )
        ).all()
        dom_rows = (
            await self._session.execute(
                select(Domain.tenant_id, func.count(Domain.id))
                .where(Domain.tenant_id.in_(tenant_ids))
                .group_by(Domain.tenant_id)
            )
        ).all()
        return (
            {tid: int(cnt) for tid, cnt in u_rows},
            {tid: int(cnt) for tid, cnt in ds_rows},
            {tid: int(cnt) for tid, cnt in dom_rows},
        )

    async def get_user_by_username_or_email(self, username: str, email: str) -> User | None:
        return (
            await self._session.execute(
                select(User).where(or_(User.username == username, User.email == email.lower()))
            )
        ).scalar_one_or_none()

    async def revoke_all_tenant_refresh_tokens(self, tenant_id: uuid.UUID) -> int:
        from app.db.models.auth import User

        user_ids = sorted(
            set(
                (
                    await self._session.execute(
                        select(User.id).where(User.tenant_id == tenant_id)
                    )
                )
                .scalars()
                .all()
            )
        )
        if user_ids:
            # Lock tenant users in ascending ID order to serialize with concurrent /auth/refresh.
            await self._session.execute(
                select(User.id)
                .where(User.id.in_(user_ids))
                .order_by(User.id.asc())
                .with_for_update()
            )
        now = datetime.now(tz=UTC)
        stmt = (
            update(RefreshToken)
            .where(RefreshToken.tenant_id == tenant_id, RefreshToken.revoked_at.is_(None))
            .values(revoked_at=now)
            .execution_options(synchronize_session=False)
        )
        res = await self._session.execute(stmt)
        await self._session.flush()
        return int(getattr(res, "rowcount", 0) or 0)

    def add(self, obj: object) -> None:
        self._session.add(obj)

    async def flush(self) -> None:
        await self._session.flush()

    async def commit(self) -> None:
        await self._session.commit()
