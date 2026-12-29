"""Single writer for the per-tenant V2 configuration and its identity links."""

import re
from typing import Any
from uuid import UUID

from sqlalchemy import func, select, update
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
from app.modules.access.engine import ancestors, binding, fields, operations
from app.modules.access.models import (
    Account,
    Condition,
    Config,
    Draft,
    Edit,
    Groups,
    Membership,
    Organization,
    RoleSpec,
    Template,
)
from app.modules.auth.schemas import ChangePasswordRequest
from app.modules.governance.repository import GovernanceRepository
from app.modules.query_guard.contracts import UserSecurityContext
from app.modules.tenants.service import enforce_tenant_quota

RESERVED = {
    "admin",
    "analyst",
    "viewer",
    "data_steward",
    "developer",
    "engineer",
    "security_auditor",
    "auditor",
    "系统管理员",
    "owner",
    "superadmin",
    "super_admin",
    "constructor",
    "prototype",
    "__proto__",
}


def check(ok: bool, message: str) -> None:
    if not ok:
        raise BadRequestError(message, code="INVALID_ACCESS_CONFIG")


def portable(cfg: Config) -> Template:
    """Discard all live IDs, physical names, org mappings and literal comparisons."""
    drafts: list[Draft] = []
    for policy in cfg.policies:
        if policy.role not in cfg.operations:
            continue
        labels = {n: f"字段{i + 1}" for i, n in enumerate(policy.columns)}

        def slots(groups: Groups, labels: dict[str, str] = labels) -> Groups:
            return [
                [
                    Condition(
                        column=labels[c.column],
                        source=c.source,
                        key="待填写" if c.source == "constant" else c.key,
                    )
                    for c in group
                ]
                for group in groups
            ]

        drafts.append(
            Draft(
                role=policy.role,
                resource=f"资源{len(drafts) + 1}",
                all_rows=policy.all_rows,
                allow=slots(policy.allow),
                deny=slots(policy.deny),
                columns={labels[c]: level for c, level in policy.columns.items()},
            )
        )
    return Template(
        version=2,
        organizations=[
            Organization(name=o.name, parent=o.parent) for o in cfg.organizations.values()
        ],
        attributes=list(cfg.attributes.values()),
        roles=[RoleSpec(name=r, operations=ops) for r, ops in cfg.operations.items()],
        drafts=[*cfg.drafts, *drafts],
    )


async def snapshot(db: AsyncSession, ctx: UserSecurityContext) -> dict[str, Any]:
    tenant_id = ctx.effective_tenant_id
    state = await db.get(AccessState, tenant_id)
    cfg = Config.model_validate(state.config if state else {})
    users = list(
        await db.scalars(select(User).where(User.tenant_id == tenant_id).order_by(User.username))
    )
    links = await GovernanceRepository(db).get_user_roles_map([u.id for u in users])
    role_stmt = select(Role.name).order_by(Role.name)
    if not (ctx.is_super_admin and tenant_id == ctx.tenant_id and tenant_id == DEFAULT_TENANT_ID):
        role_stmt = role_stmt.where(Role.scope == "tenant")
    roles = list(await db.scalars(role_stmt))
    datasets = await db.execute(
        select(Dataset, Domain.name)
        .join(Domain, Domain.id == Dataset.domain_id)
        .where(
            Dataset.tenant_id == tenant_id,
            Domain.tenant_id == tenant_id,
            Dataset.is_active,
            Domain.is_active,
        )
        .order_by(Domain.name, Dataset.name)
    )
    log = await db.scalars(
        select(AccessChange)
        .where(AccessChange.tenant_id == tenant_id)
        .order_by(AccessChange.revision.desc())
        .limit(100)
    )
    return dict(
        revision=state.revision if state else 0,
        users=[
            dict(
                id=u.id,
                username=u.username,
                display_name=u.display_name,
                email=u.email,
                active=u.is_active,
                roles=[k for _, k in links[u.id]],
                legacy=str(u.id) not in cfg.members,
                **cfg.members.get(str(u.id), Membership()).model_dump(),
            )
            for u in users
        ],
        organizations=list(cfg.organizations.values()),
        attributes=list(cfg.attributes.values()),
        roles=[
            dict(name=r, operations=operations(cfg, r), custom=r in cfg.operations) for r in roles
        ],
        policies=cfg.policies,
        drafts=cfg.drafts,
        datasets=[dict(id=d.id, name=d.name, domain=n, fields=fields(d)) for d, n in datasets],
        changes=[
            dict(
                revision=c.revision,
                actor=c.actor,
                action=c.action,
                target=c.target,
                at=c.created_at,
            )
            for c in log
        ],
    )


async def save_user(
    db: AsyncSession, cfg: Config, item: Account, ctx: UserSecurityContext, roles: dict[str, Role]
) -> UUID:
    tenant_id = ctx.effective_tenant_id
    if item.id == ctx.user_id:
        raise ForbiddenError("不能修改自己的授权、状态或凭据", code="SELF_CHANGE")
    check(set(item.roles) <= roles.keys(), "角色不存在")
    selected_role_objs = [roles[n] for n in set(item.roles)]
    allow_platform_roles = (
        ctx.is_super_admin and tenant_id == ctx.tenant_id and tenant_id == DEFAULT_TENANT_ID
    )
    if not allow_platform_roles and any(
        r.scope == "platform" or r.name == "super_admin" for r in selected_role_objs
    ):
        raise ForbiddenError("无权在此租户分配平台级角色", code="PLATFORM_ROLE_FORBIDDEN")

    check(set(item.orgs) <= cfg.organizations.keys(), "组织不存在")
    check(len(set(item.orgs)) == len(item.orgs), "组织重复")
    check(item.values.keys() <= cfg.attributes.keys(), "属性未定义")
    for k, v in item.values.items():
        opts = cfg.attributes[k].options
        check(not opts or v in opts, "属性值不在字典中")
    user = (
        await db.scalar(select(User).where(User.id == item.id, User.tenant_id == tenant_id))
        if item.id
        else None
    )
    check(not item.id or user is not None, "用户不存在")
    repo = GovernanceRepository(db)
    if user is not None:
        current_roles = await repo.get_user_roles_map([user.id])
        current_names = {rn for _, rn in current_roles.get(user.id, [])}
        if "super_admin" in current_names and not ctx.is_super_admin:
            raise ForbiddenError("租户管理员不能修改平台超管账号", code="PLATFORM_ROLE_FORBIDDEN")

    email = item.email.strip().lower() or f"{item.username.lower()}@local.invalid"
    check(bool(re.fullmatch(r"[^@\s]+@[^@\s]+", email)), "邮箱格式错误")
    if not user:
        current_count = await repo.count_users(tenant_id)
        await enforce_tenant_quota(
            db,
            tenant_id=tenant_id,
            quota_key="max_users",
            current_count=current_count,
        )
        check(
            bool(re.fullmatch(r"[\w.-]{2,64}", item.username)), "账号需为 2–64 位中英文、数字或 ._-"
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
    await repo.set_user_roles(user.id, [r.id for r in selected_role_objs])
    await db.flush()
    check(await repo.count_active_admins(tenant_id) > 0, "必须保留至少一个启用的租户管理员")
    super_admin_count = await db.scalar(
        select(func.count(func.distinct(User.id)))
        .join(UserRole, UserRole.user_id == User.id)
        .join(Role, Role.id == UserRole.role_id)
        .where(User.is_active.is_(True), Role.name == "super_admin")
    )
    if allow_platform_roles and (super_admin_count or 0) <= 0:
        raise ConflictError("必须保留至少一个启用的平台超管", code="LAST_SUPER_ADMIN_PROTECTION")
    cfg.members[str(user.id)] = Membership(orgs=item.orgs, values=item.values)
    await repo.revoke_all_user_sessions(user.id)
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
    roles = {r.name: r for r in await db.scalars(select(Role))}
    affected: set[str] = set()

    def add_role(spec: RoleSpec) -> None:
        check(
            spec.name.casefold() not in RESERVED | {r.casefold() for r in roles},
            "角色重名或保留名称",
        )
        check(not spec.copy_from or spec.copy_from in roles, "未知角色")
        role = Role(name=spec.name, scope="tenant", is_system=False)
        roles[role.name] = role
        db.add(role)
        cfg.operations[role.name] = spec.operations
        if spec.copy_from:
            cfg.policies.extend(
                [
                    p.model_copy(update={"role": role.name})
                    for p in cfg.policies
                    if p.role == spec.copy_from
                ]
            )

    def add_org(org: Organization) -> None:
        if org.name in cfg.organizations:
            check(edit.template is None and bool(org.code), "组织名称重复")
            affected.update(
                p.role
                for p in cfg.policies
                if any(c.source in {"org", "primary", "tree"} for g in p.allow + p.deny for c in g)
            )
            del cfg.organizations[org.name]
        if org.code:
            check(org.code not in {o.code for o in cfg.organizations.values()}, "组织业务编码重复")
        cfg.organizations[org.name] = org

    if edit.account:
        await save_user(db, cfg, edit.account, ctx, roles)
        action, target = "编辑用户" if edit.account.id else "新建用户", edit.account.username
    elif edit.role:
        action, target = "配置角色", edit.role.name
        if target not in roles:
            add_role(edit.role)
        else:
            check(target in cfg.operations and not edit.role.copy_from, "内置角色只读，请复制")
            cfg.operations[target] = edit.role.operations
            affected.add(target)
    elif edit.attribute:
        attr = edit.attribute
        action, target = "设置属性", attr.name
        check(len(attr.options) == len(set(attr.options)), "字典值重复")
        for m in cfg.members.values():
            check(
                not attr.options or target not in m.values or m.values[target] in attr.options,
                "字典项仍被成员使用",
            )
        cfg.attributes[target] = attr
    elif edit.organization:
        check(bool(edit.organization.code), "请确认组织编码")
        action, target = "配置组织", edit.organization.name
        add_org(edit.organization)
    elif edit.policy:
        p = edit.policy
        check(p.role in roles and p.role not in {"admin", "super_admin"}, "请单独分配业务角色")
        ds = await db.scalar(
            select(Dataset).where(Dataset.id == p.dataset, Dataset.tenant_id == tenant_id)
        )
        if not ds or not ds.is_active:
            raise BadRequestError("资源不可用")
        cols = fields(ds)
        check(bool(cols) and len({n.casefold() for n in cols}) == len(cols), "字段缺失或重名")
        check(set(cols) == p.columns.keys(), "请确认全部字段的保护级别")
        for group in p.allow + p.deny:
            for term in group:
                check(term.column in cols, "字段尚未映射")
                if term.source == "attribute":
                    check(term.key in cfg.attributes, "属性尚未定义")
                if term.source == "constant":
                    check(term.key != "待填写", "请填写条件值")
        action, target = "授权配置", f"{p.role} · {ds.code}"
        affected.add(p.role)
        p.binding = binding(ds)
        cfg.policies = [q for q in cfg.policies if (q.role, q.dataset) != (p.role, p.dataset)]
        cfg.policies.append(p)
    else:
        t = edit.template
        assert t
        action, target = "导入模板", f"{len(t.roles)} 个角色 · {len(t.drafts)} 条待映射规则"
        for o in t.organizations:
            add_org(o.model_copy(update={"code": None}))
        for a in t.attributes:
            check(a.name not in cfg.attributes, "属性重名")
            cfg.attributes[a.name] = a
        for spec in t.roles:
            check(not spec.copy_from, "禁止从本地复制权限")
            add_role(spec)
        for draft in t.drafts:
            check(draft.role in {r.name for r in t.roles}, "草稿角色未定义")
            check(not draft.all_rows or not draft.allow, "草稿范围冲突")
            for group in draft.allow + draft.deny:
                for term in group:
                    check(term.column in draft.columns, "草稿字段缺失")
                    check(term.source != "constant" or term.key == "待填写", "模板禁止携带业务常量")
                    check(
                        term.source != "attribute" or term.key in cfg.attributes, "草稿属性未定义"
                    )
            cfg.drafts.append(draft)
    check(
        not set(cfg.attributes).intersection({"__proto__", "constructor", "prototype"}),
        "保留属性名称",
    )
    for n in cfg.organizations:
        check(len(ancestors(cfg, n)) <= 50, "组织超过 50 层")
    if affected.intersection(ctx.roles):
        raise ForbiddenError("不可修改本人持有角色的权限", code="SELF_CHANGE")
    if edit.organization or edit.template:
        # Adding a descendant can expand a tree grant even with unchanged roles.
        affected.update(
            p.role
            for p in cfg.policies
            if any(c.source == "tree" for g in p.allow + p.deny for c in g)
        )
        if affected.intersection(ctx.roles):
            raise ForbiddenError("本人拥有下级组织范围，请由其他管理员配置")
    if affected:
        ids = (
            select(UserRole.user_id)
            .join(User, User.id == UserRole.user_id)
            .where(
                User.tenant_id == tenant_id,
                UserRole.role_id.in_([roles[r].id for r in affected]),
            )
        )
        await db.execute(
            update(RefreshToken)
            .where(
                RefreshToken.tenant_id == tenant_id,
                RefreshToken.user_id.in_(ids),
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
