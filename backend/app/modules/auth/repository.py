"""Data access repository for users, roles, tenants, and refresh tokens."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.auth import RefreshToken, Role, User, UserRole
from app.db.models.semantic import Dataset, Domain
from app.db.models.tenant import DEFAULT_TENANT_ID, Tenant


class AuthRepository:
    """Async repository encapsulating all auth-related SQL queries."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    @property
    def session(self) -> AsyncSession:
        return self._session

    async def get_tenant_by_id(self, tenant_id: uuid.UUID) -> Tenant | None:
        stmt = select(Tenant).where(Tenant.id == tenant_id)
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def count_effective_tenants(self) -> int:
        """Count non-archived tenants (controls single-tenant auto-hide UI flags)."""
        stmt = select(func.count(Tenant.id)).where(Tenant.status != "archived")
        return int((await self._session.execute(stmt)).scalar_one() or 0)

    async def get_user_by_id(self, user_id: uuid.UUID) -> User | None:
        stmt = select(User).where(User.id == user_id)
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_user_by_identifier(self, identifier: str) -> User | None:
        cleaned = identifier.strip()
        stmt = select(User).where(or_(User.username == cleaned, User.email == cleaned.lower()))
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_role_snapshot(
        self, user_id: uuid.UUID, *, tenant_id: uuid.UUID
    ) -> tuple[list[str], bool]:
        """Single-query atomic snapshot of (effective_role_names, is_platform_super_admin)."""
        platform_clause = (
            (Role.scope == "platform")
            & (Role.name == "super_admin")
            & or_(Role.tenant_id.is_(None), Role.tenant_id == DEFAULT_TENANT_ID)
        )
        tenant_clause = (
            (Role.scope == "tenant")
            & (Role.tenant_id == tenant_id)
            & (Role.name != "super_admin")
        )
        stmt = (
            select(Role.name, Role.scope)
            .join(UserRole, UserRole.role_id == Role.id)
            .where(UserRole.user_id == user_id, or_(platform_clause, tenant_clause))
            .order_by(Role.name)
        )
        rows = (await self._session.execute(stmt)).all()
        names = [str(name) for name, _ in rows]
        is_super = any(scope == "platform" and name == "super_admin" for name, scope in rows)
        return names, is_super

    async def get_user_roles(self, user_id: uuid.UUID, *, tenant_id: uuid.UUID) -> list[str]:
        """Resolve platform super_admin + tenant-scoped roles strictly belonging to tenant_id."""
        names, _ = await self.get_role_snapshot(user_id, tenant_id=tenant_id)
        return names

    async def has_platform_super_admin_role(self, user_id: uuid.UUID) -> bool:
        """Strictly verify platform-scoped super_admin assignment (never by name alone)."""
        stmt = (
            select(Role.id)
            .join(UserRole, UserRole.role_id == Role.id)
            .where(
                UserRole.user_id == user_id,
                Role.scope == "platform",
                Role.name == "super_admin",
                or_(Role.tenant_id.is_(None), Role.tenant_id == DEFAULT_TENANT_ID),
            )
            .limit(1)
        )
        return (await self._session.execute(stmt)).scalar_one_or_none() is not None

    async def lock_user(self, user_id: uuid.UUID) -> User | None:
        """Acquire row-level lock on user to serialize concurrent refresh/password/revoke ops."""
        stmt = select(User).where(User.id == user_id).with_for_update()
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def consume_refresh_token_atomic(
        self,
        *,
        token_id: uuid.UUID,
        user_id: uuid.UUID,
        tenant_id: uuid.UUID,
        replaced_by_hash: str,
        now: datetime,
    ) -> bool:
        """Atomically mark a valid, unrevoked refresh token consumed; False if already raced."""
        stmt = (
            update(RefreshToken)
            .where(
                RefreshToken.id == token_id,
                RefreshToken.user_id == user_id,
                RefreshToken.tenant_id == tenant_id,
                RefreshToken.revoked_at.is_(None),
                RefreshToken.expires_at > now,
            )
            .values(revoked_at=now, replaced_by_hash=replaced_by_hash)
            .execution_options(synchronize_session=False)
        )
        result = await self._session.execute(stmt)
        await self._session.flush()
        return int(getattr(result, "rowcount", 0) or 0) == 1

    async def get_allowed_domain_codes(
        self,
        *,
        tenant_id: uuid.UUID,
        allowed_domain_ids: list[uuid.UUID],
    ) -> list[str]:
        if not allowed_domain_ids:
            return []
        stmt = (
            select(Domain.code)
            .where(
                Domain.tenant_id == tenant_id,
                Domain.is_active.is_(True),
                Domain.id.in_(allowed_domain_ids),
            )
            .order_by(Domain.code)
        )
        result = await self._session.execute(stmt)
        return list(result.scalars().all())

    async def get_domains_by_ids(
        self,
        *,
        tenant_id: uuid.UUID,
        domain_ids: list[uuid.UUID],
    ) -> list[Domain]:
        if not domain_ids:
            return []
        stmt = (
            select(Domain)
            .where(Domain.tenant_id == tenant_id, Domain.id.in_(domain_ids))
            .order_by(Domain.code)
        )
        result = await self._session.execute(stmt)
        return list(result.scalars().all())

    async def get_active_datasets_for_domains(
        self, domain_ids: list[uuid.UUID], *, tenant_id: uuid.UUID
    ) -> list[Dataset]:
        if not domain_ids:
            return []
        stmt = (
            select(Dataset)
            .where(
                Dataset.tenant_id == tenant_id,
                Dataset.is_active.is_(True),
                Dataset.domain_id.in_(domain_ids),
            )
            .order_by(Dataset.code.asc())
        )
        return list((await self._session.execute(stmt)).scalars().all())

    async def is_refresh_token_active(
        self,
        token_id: uuid.UUID,
        user_id: uuid.UUID,
    ) -> bool:
        stmt = select(RefreshToken.expires_at, RefreshToken.revoked_at).where(
            RefreshToken.id == token_id,
            RefreshToken.user_id == user_id,
        )
        row = (await self._session.execute(stmt)).first()
        if row is None:
            return False
        expires_at, revoked_at = row
        if revoked_at is not None:
            return False
        exp = expires_at if expires_at.tzinfo is not None else expires_at.replace(tzinfo=UTC)
        return bool(exp > datetime.now(tz=UTC))

    async def update_last_login(self, user: User, login_time: datetime) -> None:
        user.last_login_at = login_time
        await self._session.flush()

    async def save_refresh_token(
        self,
        *,
        tenant_id: uuid.UUID,
        user_id: uuid.UUID,
        token_hash: str,
        expires_at: datetime,
    ) -> RefreshToken:
        record = RefreshToken(
            tenant_id=tenant_id,
            user_id=user_id,
            token_hash=token_hash,
            expires_at=expires_at,
        )
        self._session.add(record)
        await self._session.flush()
        return record

    async def get_refresh_token_by_hash(self, token_hash: str) -> RefreshToken | None:
        stmt = select(RefreshToken).where(RefreshToken.token_hash == token_hash)
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def revoke_refresh_token(
        self,
        token: RefreshToken,
        *,
        replaced_by_hash: str | None = None,
    ) -> None:
        token.revoked_at = datetime.now(tz=UTC)
        token.replaced_by_hash = replaced_by_hash
        await self._session.flush()

    async def revoke_refresh_token_chain(
        self,
        *,
        user_id: uuid.UUID,
        seed_token_id: uuid.UUID | None = None,
        seed_token_hash: str | None = None,
    ) -> int:
        """Revoke all tokens in the same rotation family (requires caller to hold user lock)."""
        rows = (
            await self._session.execute(
                select(
                    RefreshToken.id,
                    RefreshToken.token_hash,
                    RefreshToken.replaced_by_hash,
                    RefreshToken.revoked_at,
                ).where(RefreshToken.user_id == user_id)
            )
        ).all()
        if not rows:
            return 0
        by_hash = {r.token_hash: r for r in rows}
        predecessors: dict[str, list[object]] = {}
        for r in rows:
            if r.replaced_by_hash:
                predecessors.setdefault(r.replaced_by_hash, []).append(r)

        queue: list[object] = []
        if seed_token_id is not None:
            queue.extend(r for r in rows if r.id == seed_token_id)
        if seed_token_hash is not None and seed_token_hash in by_hash:
            queue.append(by_hash[seed_token_hash])

        seen_ids: set[uuid.UUID] = set()
        to_revoke: list[uuid.UUID] = []
        while queue:
            cur = queue.pop()
            if cur.id in seen_ids:  # type: ignore[attr-defined]
                continue
            seen_ids.add(cur.id)  # type: ignore[attr-defined]
            if cur.revoked_at is None:  # type: ignore[attr-defined]
                to_revoke.append(cur.id)  # type: ignore[attr-defined]
            nxt_hash = cur.replaced_by_hash  # type: ignore[attr-defined]
            if nxt_hash and nxt_hash in by_hash:
                queue.append(by_hash[nxt_hash])
            for prev in predecessors.get(cur.token_hash, ()):  # type: ignore[attr-defined]
                queue.append(prev)

        if not to_revoke:
            return 0
        now = datetime.now(tz=UTC)
        stmt = (
            update(RefreshToken)
            .where(RefreshToken.id.in_(to_revoke), RefreshToken.revoked_at.is_(None))
            .values(revoked_at=now)
            .execution_options(synchronize_session=False)
        )
        result = await self._session.execute(stmt)
        await self._session.flush()
        return int(getattr(result, "rowcount", 0) or 0)

    async def revoke_all_user_refresh_tokens(self, user_id: uuid.UUID) -> int:
        now = datetime.now(tz=UTC)
        stmt = (
            update(RefreshToken)
            .where(RefreshToken.user_id == user_id, RefreshToken.revoked_at.is_(None))
            .values(revoked_at=now)
        )
        result = await self._session.execute(stmt)
        await self._session.flush()
        return int(getattr(result, "rowcount", 0) or 0)

    async def commit(self) -> None:
        await self._session.commit()
