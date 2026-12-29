"""Data access repository for users, roles, domain permissions, and refresh tokens."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.auth import RefreshToken, Role, User, UserRole
from app.db.models.governance import CLSPolicy, DomainPermission, RLSPolicy
from app.db.models.semantic import Dataset, Domain
from app.db.models.tenant import Tenant


class AuthRepository:
    """Async repository encapsulating all auth-related SQL queries."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_tenant_by_id(self, tenant_id: uuid.UUID) -> Tenant | None:
        stmt = select(Tenant).where(Tenant.id == tenant_id)
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_user_by_id(self, user_id: uuid.UUID) -> User | None:
        stmt = select(User).where(User.id == user_id)
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    @property
    def session(self) -> AsyncSession:
        return self._session

    async def get_user_by_identifier(self, identifier: str) -> User | None:
        cleaned = identifier.strip()
        stmt = select(User).where(or_(User.username == cleaned, User.email == cleaned.lower()))
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_user_roles(self, user_id: uuid.UUID) -> list[str]:
        stmt = (
            select(Role.name)
            .join(UserRole, UserRole.role_id == Role.id)
            .where(UserRole.user_id == user_id)
            .order_by(Role.name)
        )
        result = await self._session.execute(stmt)
        return list(result.scalars().all())

    async def get_user_role_ids(self, user_id: uuid.UUID) -> list[uuid.UUID]:
        stmt = select(UserRole.role_id).where(UserRole.user_id == user_id)
        result = await self._session.execute(stmt)
        return list(result.scalars().all())

    async def get_allowed_domain_ids(
        self,
        user_id: uuid.UUID,
        role_ids: list[uuid.UUID],
        *,
        tenant_id: uuid.UUID,
    ) -> list[uuid.UUID]:
        conditions = [
            (DomainPermission.subject_type == "user") & (DomainPermission.subject_id == user_id)
        ]
        if role_ids:
            conditions.append(
                (DomainPermission.subject_type == "role")
                & (DomainPermission.subject_id.in_(role_ids))
                & (DomainPermission.subject_id.not_in(select(Role.id).where(Role.name == "admin")))
            )
        stmt = (
            select(DomainPermission.domain_id)
            .join(Domain, Domain.id == DomainPermission.domain_id)
            .where(
                DomainPermission.tenant_id == tenant_id,
                Domain.tenant_id == tenant_id,
                Domain.is_active.is_(True),
                DomainPermission.is_active.is_(True),
            )
            .where(or_(*conditions))
            .distinct()
        )
        result = await self._session.execute(stmt)
        return list(result.scalars().all())

    async def get_allowed_domain_codes(
        self,
        *,
        tenant_id: uuid.UUID,
        is_admin: bool,
        allowed_domain_ids: list[uuid.UUID],
    ) -> list[str]:
        if is_admin:
            stmt = (
                select(Domain.code)
                .where(Domain.tenant_id == tenant_id, Domain.is_active.is_(True))
                .order_by(Domain.code)
            )
        elif not allowed_domain_ids:
            return []
        else:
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

    async def get_all_active_domain_ids(self, *, tenant_id: uuid.UUID) -> list[uuid.UUID]:
        stmt = (
            select(Domain.id)
            .where(Domain.tenant_id == tenant_id, Domain.is_active.is_(True))
            .order_by(Domain.code)
        )
        result = await self._session.execute(stmt)
        return list(result.scalars().all())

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

    async def get_active_domains_with_access(
        self,
        *,
        tenant_id: uuid.UUID,
        is_admin: bool,
        user_id: uuid.UUID,
        role_ids: list[uuid.UUID],
    ) -> list[tuple[Domain, str]]:
        """Return (Domain, access_level) strictly scoped to what the user may access."""
        dom_stmt = (
            select(Domain)
            .where(Domain.tenant_id == tenant_id, Domain.is_active.is_(True))
            .order_by(Domain.code.asc())
        )
        domains = list((await self._session.execute(dom_stmt)).scalars().all())
        if is_admin:
            return [(d, "admin") for d in domains]

        clauses = [
            (DomainPermission.subject_type == "user") & (DomainPermission.subject_id == user_id)
        ]
        if role_ids:
            clauses.append(
                (DomainPermission.subject_type == "role")
                & (DomainPermission.subject_id.in_(role_ids))
                & (DomainPermission.subject_id.not_in(select(Role.id).where(Role.name == "admin")))
            )
        perm_stmt = select(DomainPermission.domain_id, DomainPermission.permission).where(
            DomainPermission.tenant_id == tenant_id,
            DomainPermission.is_active.is_(True),
            or_(*clauses),
        )
        perm_map: dict[uuid.UUID, str] = {}
        for dom_id, perm in (await self._session.execute(perm_stmt)).all():
            prev = perm_map.get(dom_id)
            if prev is None or perm == "manage":
                perm_map[dom_id] = perm

        return [
            (d, "manage" if perm_map[d.id] == "manage" else "read")
            for d in domains
            if d.id in perm_map
        ]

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

    async def get_applicable_rls_policies(
        self,
        *,
        tenant_id: uuid.UUID,
        dataset_ids: list[uuid.UUID],
        user_id: uuid.UUID,
        role_ids: list[uuid.UUID],
    ) -> list[RLSPolicy]:
        if not dataset_ids:
            return []
        clauses = [
            RLSPolicy.subject_type == "all",
            (RLSPolicy.subject_type == "user") & (RLSPolicy.subject_id == user_id),
        ]
        if role_ids:
            clauses.append(
                (RLSPolicy.subject_type == "role") & (RLSPolicy.subject_id.in_(role_ids))
            )
        stmt = (
            select(RLSPolicy)
            .where(
                RLSPolicy.tenant_id == tenant_id,
                RLSPolicy.is_active.is_(True),
                RLSPolicy.dataset_id.in_(dataset_ids),
                or_(*clauses),
            )
            .order_by(RLSPolicy.priority.asc(), RLSPolicy.created_at.asc())
        )
        return list((await self._session.execute(stmt)).scalars().all())

    async def get_applicable_cls_policies(
        self,
        *,
        tenant_id: uuid.UUID,
        dataset_ids: list[uuid.UUID],
        user_id: uuid.UUID,
        role_ids: list[uuid.UUID],
    ) -> list[CLSPolicy]:
        if not dataset_ids:
            return []
        clauses = [
            CLSPolicy.subject_type == "all",
            (CLSPolicy.subject_type == "user") & (CLSPolicy.subject_id == user_id),
        ]
        if role_ids:
            clauses.append(
                (CLSPolicy.subject_type == "role") & (CLSPolicy.subject_id.in_(role_ids))
            )
        stmt = (
            select(CLSPolicy)
            .where(
                CLSPolicy.tenant_id == tenant_id,
                CLSPolicy.is_active.is_(True),
                CLSPolicy.dataset_id.in_(dataset_ids),
                or_(*clauses),
            )
            .order_by(CLSPolicy.column_name.asc(), CLSPolicy.created_at.asc())
        )
        return list((await self._session.execute(stmt)).scalars().all())

    async def commit(self) -> None:
        await self._session.commit()
