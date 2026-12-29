"""Single writer for simplified per-tenant access config and tenant-isolated roles."""

from __future__ import annotations

import re
from typing import Any
from uuid import UUID

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import BadRequestError, ConflictError, ForbiddenError
from app.core.security import hash_password
from app.db.base import utc_now
from app.db.models import (
    AccessChange,
    AccessState,
    Dataset,
    Domain,
    RefreshToken,
    Role,
    User,
    UserRole,
)
from app.db.models.tenant import DEFAULT_TENANT_ID
from app.modules.access.engine import fields, operations, role_def
from app.modules.access.models import (
    Account,
    Config,
    Edit,
    Membership,
    RoleDef,
    RoleSpec,
)
from app.modules.auth.schemas import ChangePasswordRequest
from app.modules.query_guard.contracts import UserSecurityContext
from app.modules.tenants.service import enforce_tenant_quota

# Minimal reserved names to prevent spoofing platform or built-in tier role codes.
_RESERVED_ROLE_NAMES = frozenset({"super_admin", "admin", "analyst", "viewer"})
_RESERVED_ATTR_KEYS = frozenset({"__proto__", "constructor", "prototype"})


def check(ok: bool, message: str) -> None:
    if not ok:
        raise BadRequestError(message, code="INVALID_ACCESS_CONFIG")


async def _get_user_roles_map(
    db: AsyncSession, tenant_id: UUID, user_ids: list[UUID]
) -> dict[UUID, list[tuple[UUID, str, str]]]:
    if not user_ids:
        return {}
    platform_clause = (
        (Role.scope == "platform")
        & (Role.name == "super_admin")
        & ((Role.tenant_id.is_(None)) | (Role.tenant_id == DEFAULT_TENANT_ID))
    )
    tenant_clause = (
        (Role.scope == "tenant")
        & (Role.tenant_id == tenant_id)
        & (Role.name != "super_admin")
    )
    stmt = (
        select(UserRole.user_id, Role.id, Role.name, Role.scope)
        .join(Role, Role.id == UserRole.role_id)
        .where(UserRole.user_id.in_(user_ids), platform_clause | tenant_clause)
        .order_by(Role.name.asc())
    )
    mapping: dict[UUID, list[tuple[UUID, str, str]]] = {uid: [] for uid in user_ids}
    for uid, rid, rname, rscope in (await db.execute(stmt)).all():
        mapping.setdefault(uid, []).append((rid, rname, rscope))
    return mapping


async def _count_users(db: AsyncSession, tenant_id: UUID) -> int:
    return int(
        (await db.scalar(select(func.count(User.id)).where(User.tenant_id == tenant_id))) or 0
    )


async def _count_active_admins(db: AsyncSession, tenant_id: UUID, cfg: Config) -> int:
    """Count active users in this tenant who hold at least one admin-tier role."""
    rows = (
        await db.execute(
            select(User.id, Role.name)
            .join(UserRole, UserRole.user_id == User.id)
            .join(Role, Role.id == UserRole.role_id)
            .where(
                User.tenant_id == tenant_id,
                User.is_active.is_(True),
                Role.tenant_id == tenant_id,
                Role.scope == "tenant",
            )
        )
    ).all()
    admin_users = {
        uid
        for uid, rname in rows
        if (rd := role_def(cfg, rname)) is not None and rd.tier == "admin"
    }
    return len(admin_users)


async def _set_user_roles(db: AsyncSession, user_id: UUID, role_ids: list[UUID]) -> None:
    await db.execute(delete(UserRole).where(UserRole.user_id == user_id))
    for rid in role_ids:
        db.add(UserRole(user_id=user_id, role_id=rid))
    await db.flush()


async def _revoke_all_user_sessions(db: AsyncSession, user_id: UUID) -> None:
    # Serialize with concurrent /auth/refresh via row-level lock on users.
    await db.execute(select(User.id).where(User.id == user_id).with_for_update())
    await db.execute(
        update(RefreshToken)
        .where(RefreshToken.user_id == user_id, RefreshToken.revoked_at.is_(None))
        .values(revoked_at=utc_now())
    )
    await db.flush()


async def _load_tenant_roles(
    db: AsyncSession, *, tenant_id: UUID, allow_platform: bool
) -> dict[str, Role]:
    stmt = select(Role).where(
        Role.tenant_id == tenant_id, Role.scope == "tenant", Role.name != "super_admin"
    )
    tenant_roles = {r.name: r for r in await db.scalars(stmt)}
    if allow_platform:
        sa = await db.scalar(
            select(Role).where(
                Role.name == "super_admin",
                Role.scope == "platform",
                (Role.tenant_id.is_(None)) | (Role.tenant_id == DEFAULT_TENANT_ID),
            )
        )
        if sa is not None:
            tenant_roles[sa.name] = sa
    return tenant_roles


async def snapshot(db: AsyncSession, ctx: UserSecurityContext) -> dict[str, Any]:
    tenant_id = ctx.effective_tenant_id
    state = await db.get(AccessState, tenant_id)
    cfg = Config.model_validate(state.config if state else {})
    users = list(
        await db.scalars(select(User).where(User.tenant_id == tenant_id).order_by(User.username))
    )
    links = await _get_user_roles_map(db, tenant_id, [u.id for u in users])
    allow_platform = (
        ctx.is_super_admin and tenant_id == ctx.tenant_id and tenant_id == DEFAULT_TENANT_ID
    )
    role_map = await _load_tenant_roles(db, tenant_id=tenant_id, allow_platform=allow_platform)
    datasets = (
        await db.execute(
            select(Dataset, Domain.name)
            .join(Domain, Domain.id == Dataset.domain_id)
            .where(
                Dataset.tenant_id == tenant_id,
                Domain.tenant_id == tenant_id,
                Dataset.is_active.is_(True),
                Domain.is_active.is_(True),
            )
            .order_by(Domain.name, Dataset.name)
        )
    ).all()
    ds_fields_map = {d.id: fields(d) for d, _ in datasets}
    log = await db.scalars(
        select(AccessChange)
        .where(AccessChange.tenant_id == tenant_id)
        .order_by(AccessChange.revision.desc())
        .limit(100)
    )

    roles_out: list[dict[str, Any]] = []
    for rname, robj in sorted(
        role_map.items(),
        key=lambda kv: (kv[1].scope != "platform", not kv[1].is_system, kv[0]),
    ):
        rd = role_def(cfg, rname)
        roles_out.append(
            {
                "name": rname,
                "scope": robj.scope,
                "is_system": robj.is_system,
                "custom": not robj.is_system and robj.scope == "tenant",
                "tier": rd.tier if rd else None,
                "can_export": rd.can_export if rd else False,
                "operations": operations(cfg, rname),
            }
        )

    policies_out: list[dict[str, Any]] = []
    for p in cfg.policies:
        d_fields = ds_fields_map.get(p.dataset, [])
        unclassified = [col for col in d_fields if col not in p.columns]
        policies_out.append(
            {
                **p.model_dump(mode="json"),
                "unclassified_columns": unclassified,
            }
        )

    return {
        "revision": state.revision if state else 0,
        "users": [
            {
                "id": u.id,
                "username": u.username,
                "display_name": u.display_name,
                "email": u.email,
                "active": u.is_active,
                "roles": [k for _, k, _ in links[u.id]],
                "values": dict(cfg.members.get(str(u.id), Membership()).values),
            }
            for u in users
        ],
        "attributes": [a.model_dump() for a in cfg.attributes.values()],
        "roles": roles_out,
        "policies": policies_out,
        "datasets": [
            {"id": d.id, "name": d.name, "domain": n, "fields": ds_fields_map[d.id]}
            for d, n in datasets
        ],
        "changes": [
            {
                "revision": c.revision,
                "actor": c.actor,
                "action": c.action,
                "target": c.target,
                "at": c.created_at,
            }
            for c in log
        ],
    }


async def save_user(
    db: AsyncSession,
    cfg: Config,
    item: Account,
    ctx: UserSecurityContext,
    roles: dict[str, Role],
    *,
    allow_platform_roles: bool,
) -> UUID:
    tenant_id = ctx.effective_tenant_id
    if item.id == ctx.user_id:
        raise ForbiddenError("不能修改自己的授权、状态或凭据", code="SELF_CHANGE")
    if not allow_platform_roles and "super_admin" in item.roles:
        raise ForbiddenError("无权在此租户分配平台级角色", code="PLATFORM_ROLE_FORBIDDEN")
    check(set(item.roles) <= roles.keys(), "角色不存在")
    selected_role_objs = [roles[n] for n in set(item.roles)]
    if not allow_platform_roles and any(
        r.scope == "platform" or r.name == "super_admin" for r in selected_role_objs
    ):
        raise ForbiddenError("无权在此租户分配平台级角色", code="PLATFORM_ROLE_FORBIDDEN")

    check(item.values.keys() <= cfg.attributes.keys(), "属性未定义")
    cleaned_values: dict[str, list[str]] = {}
    for k, vals in item.values.items():
        deduped = list(dict.fromkeys(v.strip() for v in vals if v.strip()))
        opts = cfg.attributes[k].options
        for v in deduped:
            check(not opts or v in opts, f"属性值「{v}」不在属性「{k}」字典中")
        if deduped:
            cleaned_values[k] = deduped

    user = (
        await db.scalar(select(User).where(User.id == item.id, User.tenant_id == tenant_id))
        if item.id
        else None
    )
    check(not item.id or user is not None, "用户不存在")
    if user is not None:
        current_roles = await _get_user_roles_map(db, tenant_id, [user.id])
        has_platform_sa = any(
            rs == "platform" and rn == "super_admin" for _, rn, rs in current_roles.get(user.id, [])
        )
        if has_platform_sa and not ctx.is_super_admin:
            raise ForbiddenError("租户管理员不能修改平台超管账号", code="PLATFORM_ROLE_FORBIDDEN")

    email = item.email.strip().lower() or f"{item.username.lower()}@local.invalid"
    check(bool(re.fullmatch(r"[^@\s]+@[^@\s]+", email)), "邮箱格式错误")
    if not user:
        current_count = await _count_users(db, tenant_id)
        await enforce_tenant_quota(
            db,
            tenant_id=tenant_id,
            quota_key="max_users",
            current_count=current_count,
        )
        check(
            bool(re.fullmatch(r"[\w.-]{2,64}", item.username)),
            "账号需为 2–64 位中英文、数字或 ._-",
        )
    check(not user or user.username == item.username, "不可更名登录账号")
    keys = [item.username.lower(), email]
    duplicate = select(User.id).where(
        func.lower(User.username).in_(keys) | func.lower(User.email).in_(keys)
    )
    if user:
        duplicate = duplicate.where(User.id != user.id)
    check(await db.scalar(duplicate) is None, "账号或邮箱已使用")
    if not user:
        check(item.password is not None, "请设置初始密码")
        user = User(tenant_id=tenant_id, username=item.username)
        db.add(user)
    if item.password is not None:
        raw = item.password.get_secret_value()
        check(8 <= len(raw) <= 128, "密码需为 8–128 位")
        ChangePasswordRequest._validate_new_password_complexity(raw)
        user.password_hash = hash_password(raw)
    user.email = email
    user.display_name = item.display_name
    user.is_active = item.active
    await db.flush()
    await _set_user_roles(db, user.id, [r.id for r in selected_role_objs])
    await db.flush()
    check(await _count_active_admins(db, tenant_id, cfg) > 0, "必须保留至少一个启用的租户管理员")
    if allow_platform_roles:
        super_admin_count = await db.scalar(
            select(func.count(func.distinct(User.id)))
            .join(UserRole, UserRole.user_id == User.id)
            .join(Role, Role.id == UserRole.role_id)
            .where(
                User.is_active.is_(True),
                Role.scope == "platform",
                Role.name == "super_admin",
                (Role.tenant_id.is_(None)) | (Role.tenant_id == DEFAULT_TENANT_ID),
            )
        )
        if (super_admin_count or 0) <= 0:
            raise ConflictError(
                "必须保留至少一个启用的平台超管", code="LAST_SUPER_ADMIN_PROTECTION"
            )
    cfg.members[str(user.id)] = Membership(values=cleaned_values)
    await _revoke_all_user_sessions(db, user.id)
    return user.id


async def apply(db: AsyncSession, ctx: UserSecurityContext, edit: Edit) -> int:
    tenant_id = ctx.effective_tenant_id
    state = await db.scalar(
        select(AccessState)
        .where(AccessState.tenant_id == tenant_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if not state:
        state = AccessState(tenant_id=tenant_id, revision=0, config={})
        db.add(state)
    if edit.revision != state.revision or ctx.revision != state.revision:
        raise ConflictError("配置已变化，请刷新后再保存", code="ACCESS_CONFLICT")
    cfg = Config.model_validate(state.config)
    allow_platform = (
        ctx.is_super_admin and tenant_id == ctx.tenant_id and tenant_id == DEFAULT_TENANT_ID
    )
    roles = await _load_tenant_roles(db, tenant_id=tenant_id, allow_platform=allow_platform)
    affected: set[str] = set()

    def add_role(spec: RoleSpec) -> None:
        check(
            spec.name.casefold() not in _RESERVED_ROLE_NAMES | {r.casefold() for r in roles},
            "角色重名或与内置档位冲突",
        )
        check(not spec.copy_from or spec.copy_from in roles, "未知来源角色")
        role = Role(tenant_id=tenant_id, name=spec.name, scope="tenant", is_system=False)
        roles[role.name] = role
        db.add(role)
        cfg.role_defs[role.name] = RoleDef(tier=spec.tier, can_export=spec.can_export)
        if spec.copy_from:
            cfg.policies.extend(
                p.model_copy(update={"role": role.name})
                for p in cfg.policies
                if p.role == spec.copy_from
            )

    if edit.account:
        await save_user(db, cfg, edit.account, ctx, roles, allow_platform_roles=allow_platform)
        action, target = "编辑用户" if edit.account.id else "新建用户", edit.account.username
    elif edit.role:
        action, target = "配置角色", edit.role.name
        if target not in roles:
            add_role(edit.role)
        else:
            existing = roles[target]
            check(
                not existing.is_system and existing.scope == "tenant" and not edit.role.copy_from,
                "内置档位只读，请新建自定义业务角色",
            )
            cfg.role_defs[target] = RoleDef(tier=edit.role.tier, can_export=edit.role.can_export)
            affected.add(target)
    elif edit.delete_role:
        target = edit.delete_role
        check(target in roles, "角色不存在")
        existing = roles[target]
        check(not existing.is_system and existing.scope == "tenant", "不可删除内置或平台角色")
        member_cnt = await db.scalar(
            select(func.count(UserRole.id)).where(UserRole.role_id == existing.id)
        )
        check((member_cnt or 0) == 0, "请先移除该角色下的所有用户再删除")
        if target in ctx.roles:
            raise ForbiddenError("不可删除本人持有的角色", code="SELF_CHANGE")
        cfg.role_defs.pop(target, None)
        cfg.policies = [p for p in cfg.policies if p.role != target]
        await db.delete(existing)
        action = "删除角色"
    elif edit.attribute:
        attr = edit.attribute
        action, target = "设置属性", attr.name
        check(target not in _RESERVED_ATTR_KEYS, "保留属性名称")
        check(len(attr.options) == len(set(attr.options)), "字典值重复")
        if attr.options:
            for m in cfg.members.values():
                for val in m.values.get(target, []):
                    check(val in attr.options, f"字典项「{val}」仍被成员使用")
        cfg.attributes[target] = attr
    elif edit.policy:
        p = edit.policy
        check(p.role in roles and p.role != "super_admin", "请选择本租户业务角色")
        ds = await db.scalar(
            select(Dataset).where(Dataset.id == p.dataset, Dataset.tenant_id == tenant_id)
        )
        if not ds or not ds.is_active:
            raise BadRequestError("资源不可用")
        cols = fields(ds)
        check(bool(cols) and len({n.casefold() for n in cols}) == len(cols), "字段缺失或重名")
        # Allow partial column mappings so schema drift (new columns) never blocks saving;
        # unclassified columns automatically default to "deny".
        unknown_cols = set(p.columns.keys()) - set(cols)
        check(not unknown_cols, f"未知字段：{', '.join(sorted(unknown_cols))}")
        for flt in p.filters:
            check(flt.column in cols, f"过滤字段「{flt.column}」不存在")
            check(flt.attribute in cfg.attributes, f"属性「{flt.attribute}」尚未定义")
        action, target = "授权配置", f"{p.role} · {ds.code}"
        affected.add(p.role)
        cfg.policies = [q for q in cfg.policies if (q.role, q.dataset) != (p.role, p.dataset)]
        cfg.policies.append(p)
        # Update explicit per-dataset classified inventory so schema-drift new columns default deny
        # across ALL tiers (including admin), while keeping existing classified columns intact.
        prev_cls = set(cfg.dataset_classified.get(str(ds.id), []))
        cfg.dataset_classified[str(ds.id)] = sorted(prev_cls | set(p.columns.keys()))
    elif edit.delete_policy:
        ref = edit.delete_policy
        check(ref.role in roles and ref.role != "super_admin", "角色不存在")
        affected.add(ref.role)
        cfg.policies = [q for q in cfg.policies if (q.role, q.dataset) != (ref.role, ref.dataset)]
        action, target = "移除授权", f"{ref.role} · {ref.dataset}"
    else:
        raise BadRequestError("不支持的变更请求")

    if affected.intersection(ctx.roles):
        raise ForbiddenError("不可修改本人持有角色的权限", code="SELF_CHANGE")
    if affected:
        role_ids = [roles[r].id for r in affected if r in roles]
        if role_ids:
            uid_rows = sorted(
                set(
                    await db.scalars(
                        select(UserRole.user_id)
                        .join(User, User.id == UserRole.user_id)
                        .where(
                            User.tenant_id == tenant_id,
                            UserRole.role_id.in_(role_ids),
                        )
                    )
                )
            )
            if uid_rows:
                # Lock affected users in ascending ID order to serialize with /auth/refresh.
                await db.execute(
                    select(User.id)
                    .where(User.id.in_(uid_rows))
                    .order_by(User.id.asc())
                    .with_for_update()
                )
                await db.execute(
                    update(RefreshToken)
                    .where(
                        RefreshToken.tenant_id == tenant_id,
                        RefreshToken.user_id.in_(uid_rows),
                        RefreshToken.revoked_at.is_(None),
                    )
                    .values(revoked_at=utc_now())
                )
    state.config = cfg.model_dump(mode="json")
    state.revision += 1
    revision = state.revision
    db.add(
        AccessChange(
            tenant_id=tenant_id,
            revision=revision,
            actor=ctx.username,
            action=action,
            target=target,
        )
    )
    await db.commit()
    return revision
