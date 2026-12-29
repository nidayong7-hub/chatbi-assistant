"""Async repository layer for RBAC/ABAC governance entities."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.auth import RefreshToken, Role, User, UserRole
from app.db.models.datasources import DataSource
from app.db.models.governance import CLSPolicy, DomainPermission, RLSPolicy
from app.db.models.semantic import Dataset, Domain


class GovernanceRepository:
    """Data access methods for users, roles, domain permissions, RLS, and CLS policies."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    @property
    def session(self) -> AsyncSession:
        return self._session

    # ------------------------------------------------------------------
    # Users & Roles
    # ------------------------------------------------------------------
    async def list_users(
        self,
        *,
        tenant_id: uuid.UUID,
        keyword: str | None = None,
        role_name: str | None = None,
        is_active: bool | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[User], int]:
        stmt = select(User)
        count_stmt = select(func.count(User.id))

        filters: list[object] = [User.tenant_id == tenant_id]
        if keyword and keyword.strip():
            pat = f"%{keyword.strip().lower()}%"
            filters.append(
                or_(
                    func.lower(User.username).like(pat),
                    func.lower(User.email).like(pat),
                    func.lower(User.display_name).like(pat),
                )
            )
        if is_active is not None:
            filters.append(User.is_active.is_(is_active))
        if role_name and role_name.strip():
            rn = role_name.strip().lower()
            role_user_ids = (
                select(UserRole.user_id)
                .join(Role, Role.id == UserRole.role_id)
                .where(func.lower(Role.name) == rn)
            )
            filters.append(User.id.in_(role_user_ids))

        stmt = stmt.where(*filters)  # type: ignore[arg-type]
        count_stmt = count_stmt.where(*filters)  # type: ignore[arg-type]

        total = int((await self._session.execute(count_stmt)).scalar_one())
        stmt = stmt.order_by(User.created_at.asc(), User.username.asc())
        stmt = stmt.offset((page - 1) * page_size).limit(page_size)
        users = list((await self._session.execute(stmt)).scalars().all())
        return users, total

    async def count_users(self, tenant_id: uuid.UUID) -> int:
        stmt = select(func.count(User.id)).where(User.tenant_id == tenant_id)
        return int((await self._session.execute(stmt)).scalar_one() or 0)

    async def get_user_by_id(
        self, user_id: uuid.UUID, *, tenant_id: uuid.UUID | None = None
    ) -> User | None:
        stmt = select(User).where(User.id == user_id)
        if tenant_id is not None:
            stmt = stmt.where(User.tenant_id == tenant_id)
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def get_user_by_username_or_email(self, username: str, email: str) -> User | None:
        stmt = select(User).where(
            or_(
                func.lower(User.username) == username.strip().lower(),
                func.lower(User.email) == email.strip().lower(),
            )
        )
        return (await self._session.execute(stmt)).scalars().first()

    async def get_user_by_email_excluding(
        self, email: str, *, exclude_user_id: uuid.UUID
    ) -> User | None:
        stmt = select(User).where(
            func.lower(User.email) == email.strip().lower(),
            User.id != exclude_user_id,
        )
        return (await self._session.execute(stmt)).scalars().first()

    async def get_user_roles_map(
        self, user_ids: list[uuid.UUID]
    ) -> dict[uuid.UUID, list[tuple[uuid.UUID, str]]]:
        if not user_ids:
            return {}
        stmt = (
            select(UserRole.user_id, Role.id, Role.name)
            .join(Role, Role.id == UserRole.role_id)
            .where(UserRole.user_id.in_(user_ids))
            .order_by(Role.name.asc())
        )
        mapping: dict[uuid.UUID, list[tuple[uuid.UUID, str]]] = {uid: [] for uid in user_ids}
        for uid, rid, rname in (await self._session.execute(stmt)).all():
            mapping.setdefault(uid, []).append((rid, rname))
        return mapping

    async def get_active_session_counts(self, user_ids: list[uuid.UUID]) -> dict[uuid.UUID, int]:
        if not user_ids:
            return {}
        now = datetime.now(tz=UTC)
        stmt = (
            select(RefreshToken.user_id, func.count(RefreshToken.id))
            .where(
                RefreshToken.user_id.in_(user_ids),
                RefreshToken.revoked_at.is_(None),
                RefreshToken.expires_at > now,
            )
            .group_by(RefreshToken.user_id)
        )
        return {uid: int(cnt) for uid, cnt in (await self._session.execute(stmt)).all()}

    async def get_roles_by_names(self, role_names: list[str]) -> list[Role]:
        if not role_names:
            return []
        stmt = select(Role).where(func.lower(Role.name).in_([r.lower() for r in role_names]))
        return list((await self._session.execute(stmt)).scalars().all())

    async def list_roles_with_counts(
        self,
        *,
        tenant_id: uuid.UUID,
        include_platform_roles: bool = False,
    ) -> list[tuple[Role, int]]:
        tenant_user_roles = (
            select(UserRole.role_id.label("role_id"), UserRole.id.label("ur_id"))
            .join(User, User.id == UserRole.user_id)
            .where(User.tenant_id == tenant_id)
            .subquery()
        )
        stmt = (
            select(Role, func.count(tenant_user_roles.c.ur_id))
            .outerjoin(tenant_user_roles, tenant_user_roles.c.role_id == Role.id)
            .group_by(Role.id)
            .order_by(Role.is_system.desc(), Role.name.asc())
        )
        if not include_platform_roles:
            stmt = stmt.where(Role.scope == "tenant")
        return [(role, int(cnt)) for role, cnt in (await self._session.execute(stmt)).all()]

    async def count_active_admins(self, tenant_id: uuid.UUID) -> int:
        stmt = (
            select(func.count(func.distinct(User.id)))
            .join(UserRole, UserRole.user_id == User.id)
            .join(Role, Role.id == UserRole.role_id)
            .where(
                User.tenant_id == tenant_id,
                User.is_active.is_(True),
                Role.name == "admin",
            )
        )
        return int((await self._session.execute(stmt)).scalar_one())

    async def count_active_super_admins(self) -> int:
        stmt = (
            select(func.count(func.distinct(User.id)))
            .join(UserRole, UserRole.user_id == User.id)
            .join(Role, Role.id == UserRole.role_id)
            .where(
                User.is_active.is_(True),
                Role.name == "super_admin",
            )
        )
        return int((await self._session.execute(stmt)).scalar_one())

    async def set_user_roles(self, user_id: uuid.UUID, role_ids: list[uuid.UUID]) -> None:
        await self._session.execute(delete(UserRole).where(UserRole.user_id == user_id))
        for rid in role_ids:
            self._session.add(UserRole(user_id=user_id, role_id=rid))
        await self._session.flush()

    async def revoke_all_user_sessions(self, user_id: uuid.UUID) -> int:
        now = datetime.now(tz=UTC)
        stmt = (
            update(RefreshToken)
            .where(RefreshToken.user_id == user_id, RefreshToken.revoked_at.is_(None))
            .values(revoked_at=now)
        )
        result = await self._session.execute(stmt)
        await self._session.flush()
        return int(getattr(result, "rowcount", 0) or 0)

    async def get_role_by_id(self, role_id: uuid.UUID) -> Role | None:
        return await self._session.get(Role, role_id)

    async def get_roles_map(self, role_ids: set[uuid.UUID]) -> dict[uuid.UUID, Role]:
        if not role_ids:
            return {}
        res = await self._session.execute(select(Role).where(Role.id.in_(role_ids)))
        return {r.id: r for r in res.scalars().all()}

    async def get_users_map(
        self, user_ids: set[uuid.UUID], *, tenant_id: uuid.UUID
    ) -> dict[uuid.UUID, User]:
        if not user_ids:
            return {}
        res = await self._session.execute(
            select(User).where(User.tenant_id == tenant_id, User.id.in_(user_ids))
        )
        return {u.id: u for u in res.scalars().all()}

    # ------------------------------------------------------------------
    # Domains, Datasets, Datasources
    # ------------------------------------------------------------------
    async def list_domains(self, *, tenant_id: uuid.UUID) -> list[Domain]:
        res = await self._session.execute(
            select(Domain).where(Domain.tenant_id == tenant_id).order_by(Domain.code.asc())
        )
        return list(res.scalars().all())

    async def get_domains_map(self, *, tenant_id: uuid.UUID) -> dict[uuid.UUID, Domain]:
        return {d.id: d for d in await self.list_domains(tenant_id=tenant_id)}

    async def list_datasets_with_refs(
        self,
        *,
        tenant_id: uuid.UUID,
    ) -> list[tuple[Dataset, Domain, DataSource]]:
        stmt = (
            select(Dataset, Domain, DataSource)
            .join(Domain, Domain.id == Dataset.domain_id)
            .join(DataSource, DataSource.id == Dataset.datasource_id)
            .where(Dataset.tenant_id == tenant_id)
            .order_by(Domain.code.asc(), Dataset.code.asc())
        )
        rows = (await self._session.execute(stmt)).all()
        return [(ds, dom, src) for ds, dom, src in rows]

    async def get_dataset_by_id(
        self, dataset_id: uuid.UUID, *, tenant_id: uuid.UUID
    ) -> Dataset | None:
        return (
            await self._session.execute(
                select(Dataset).where(Dataset.id == dataset_id, Dataset.tenant_id == tenant_id)
            )
        ).scalar_one_or_none()

    async def get_domain_by_id(
        self, domain_id: uuid.UUID, *, tenant_id: uuid.UUID
    ) -> Domain | None:
        return (
            await self._session.execute(
                select(Domain).where(Domain.id == domain_id, Domain.tenant_id == tenant_id)
            )
        ).scalar_one_or_none()

    async def get_datasource_by_id(
        self, datasource_id: uuid.UUID, *, tenant_id: uuid.UUID
    ) -> DataSource | None:
        return (
            await self._session.execute(
                select(DataSource).where(
                    DataSource.id == datasource_id, DataSource.tenant_id == tenant_id
                )
            )
        ).scalar_one_or_none()

    # ------------------------------------------------------------------
    # Domain Permissions
    # ------------------------------------------------------------------
    async def list_domain_permissions(
        self,
        *,
        tenant_id: uuid.UUID,
        domain_id: uuid.UUID | None = None,
        subject_type: str | None = None,
        subject_id: uuid.UUID | None = None,
    ) -> list[DomainPermission]:
        stmt = select(DomainPermission).where(DomainPermission.tenant_id == tenant_id)
        if domain_id is not None:
            stmt = stmt.where(DomainPermission.domain_id == domain_id)
        if subject_type is not None:
            stmt = stmt.where(DomainPermission.subject_type == subject_type)
        if subject_id is not None:
            stmt = stmt.where(DomainPermission.subject_id == subject_id)
        stmt = stmt.order_by(DomainPermission.created_at.asc())
        return list((await self._session.execute(stmt)).scalars().all())

    async def get_domain_permission_by_id(
        self, perm_id: uuid.UUID, *, tenant_id: uuid.UUID
    ) -> DomainPermission | None:
        return (
            await self._session.execute(
                select(DomainPermission).where(
                    DomainPermission.id == perm_id,
                    DomainPermission.tenant_id == tenant_id,
                )
            )
        ).scalar_one_or_none()

    async def find_domain_permission(
        self,
        *,
        tenant_id: uuid.UUID,
        domain_id: uuid.UUID,
        subject_type: str,
        subject_id: uuid.UUID,
    ) -> DomainPermission | None:
        stmt = select(DomainPermission).where(
            DomainPermission.tenant_id == tenant_id,
            DomainPermission.domain_id == domain_id,
            DomainPermission.subject_type == subject_type,
            DomainPermission.subject_id == subject_id,
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    # ------------------------------------------------------------------
    # RLS & CLS Policies
    # ------------------------------------------------------------------
    async def list_rls_policies(
        self,
        *,
        tenant_id: uuid.UUID,
        dataset_id: uuid.UUID | None = None,
        is_active: bool | None = None,
    ) -> list[RLSPolicy]:
        stmt = select(RLSPolicy).where(RLSPolicy.tenant_id == tenant_id)
        if dataset_id is not None:
            stmt = stmt.where(RLSPolicy.dataset_id == dataset_id)
        if is_active is not None:
            stmt = stmt.where(RLSPolicy.is_active.is_(is_active))
        stmt = stmt.order_by(RLSPolicy.priority.asc(), RLSPolicy.created_at.asc())
        return list((await self._session.execute(stmt)).scalars().all())

    async def get_rls_policy_by_id(
        self, policy_id: uuid.UUID, *, tenant_id: uuid.UUID
    ) -> RLSPolicy | None:
        return (
            await self._session.execute(
                select(RLSPolicy).where(RLSPolicy.id == policy_id, RLSPolicy.tenant_id == tenant_id)
            )
        ).scalar_one_or_none()

    async def list_cls_policies(
        self,
        *,
        tenant_id: uuid.UUID,
        dataset_id: uuid.UUID | None = None,
        is_active: bool | None = None,
    ) -> list[CLSPolicy]:
        stmt = select(CLSPolicy).where(CLSPolicy.tenant_id == tenant_id)
        if dataset_id is not None:
            stmt = stmt.where(CLSPolicy.dataset_id == dataset_id)
        if is_active is not None:
            stmt = stmt.where(CLSPolicy.is_active.is_(is_active))
        stmt = stmt.order_by(CLSPolicy.column_name.asc(), CLSPolicy.created_at.asc())
        return list((await self._session.execute(stmt)).scalars().all())

    async def get_cls_policy_by_id(
        self, policy_id: uuid.UUID, *, tenant_id: uuid.UUID
    ) -> CLSPolicy | None:
        return (
            await self._session.execute(
                select(CLSPolicy).where(CLSPolicy.id == policy_id, CLSPolicy.tenant_id == tenant_id)
            )
        ).scalar_one_or_none()

    async def get_user_effective_domains(
        self,
        *,
        tenant_id: uuid.UUID,
        user_id: uuid.UUID,
        role_ids: list[uuid.UUID],
    ) -> dict[uuid.UUID, str]:
        """Return mapping domain_id -> highest permission ('read' | 'manage')."""
        clauses = [
            (DomainPermission.subject_type == "user") & (DomainPermission.subject_id == user_id)
        ]
        if role_ids:
            clauses.append(
                (DomainPermission.subject_type == "role")
                & (DomainPermission.subject_id.in_(role_ids))
            )
        stmt = select(DomainPermission.domain_id, DomainPermission.permission).where(
            DomainPermission.tenant_id == tenant_id,
            DomainPermission.is_active.is_(True),
            or_(*clauses),
        )
        out: dict[uuid.UUID, str] = {}
        for dom_id, perm in (await self._session.execute(stmt)).all():
            prev = out.get(dom_id)
            if prev is None or perm == "manage":
                out[dom_id] = perm
        return out

    async def add(self, obj: object) -> None:
        self._session.add(obj)
        await self._session.flush()

    async def delete(self, obj: object) -> None:
        await self._session.delete(obj)
        await self._session.flush()

    async def commit(self) -> None:
        await self._session.commit()
