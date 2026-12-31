"""Single writer for V3 per-tenant access config (functional identity + data groups + labels)."""

from __future__ import annotations

import re
import uuid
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
from app.modules.access.engine import (
    BUILTIN_TIERS,
    _load_semantic_sensitive_columns,
    fields,
    group_covers_dataset,
    group_dataset_row_match,
    group_required_attributes,
    resolve_tier,
    sensitive_columns_for_group,
)
from app.modules.access.models import (
    Account,
    Config,
    DataGroup,
    Edit,
    MemberBinding,
)
from app.modules.auth.schemas import ChangePasswordRequest
from app.modules.query_guard.contracts import UserSecurityContext
from app.modules.tenants.service import enforce_tenant_quota

_RESERVED_ATTR_KEYS = frozenset({"__proto__", "constructor", "prototype"})
_RESERVED_GROUP_IDS = frozenset({"__admin_default__", "super_admin"})


def check(ok: bool, message: str) -> None:
    if not ok:
        raise BadRequestError(message, code="INVALID_ACCESS_CONFIG")


def _slugify_group_id(name: str, existing: set[str]) -> str:
    base = re.sub(r"[^a-zA-Z0-9_-]+", "_", name.strip()).strip("_").lower()
    if not base or len(base) < 2:
        base = f"grp_{uuid.uuid4().hex[:8]}"
    candidate = base[:56]
    idx = 2
    while candidate.casefold() in existing or candidate in _RESERVED_GROUP_IDS:
        candidate = f"{base[:48]}_{idx}"
        idx += 1
    return candidate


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
        (Role.scope == "tenant") & (Role.tenant_id == tenant_id) & (Role.name != "super_admin")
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


async def _count_active_admins(db: AsyncSession, tenant_id: UUID) -> int:
    """Count active users in this tenant who hold the built-in admin identity."""
    cnt = await db.scalar(
        select(func.count(func.distinct(User.id)))
        .join(UserRole, UserRole.user_id == User.id)
        .join(Role, Role.id == UserRole.role_id)
        .where(
            User.tenant_id == tenant_id,
            User.is_active.is_(True),
            Role.tenant_id == tenant_id,
            Role.scope == "tenant",
            Role.name == "admin",
        )
    )
    return int(cnt or 0)


async def _set_user_roles(db: AsyncSession, user_id: UUID, role_ids: list[UUID]) -> None:
    await db.execute(delete(UserRole).where(UserRole.user_id == user_id))
    for rid in role_ids:
        db.add(UserRole(user_id=user_id, role_id=rid))
    await db.flush()


async def _revoke_user_sessions(db: AsyncSession, tenant_id: UUID, user_ids: list[UUID]) -> None:
    if not user_ids:
        return
    ordered = sorted(set(user_ids))
    # Lock affected users in ascending ID order to serialize with /auth/refresh.
    await db.execute(
        select(User.id).where(User.id.in_(ordered)).order_by(User.id.asc()).with_for_update()
    )
    await db.execute(
        update(RefreshToken)
        .where(
            RefreshToken.tenant_id == tenant_id,
            RefreshToken.user_id.in_(ordered),
            RefreshToken.revoked_at.is_(None),
        )
        .values(revoked_at=utc_now())
    )
    await db.flush()


async def _load_builtin_roles(
    db: AsyncSession, *, tenant_id: UUID, allow_platform: bool
) -> dict[str, Role]:
    stmt = select(Role).where(
        Role.tenant_id == tenant_id,
        Role.scope == "tenant",
        Role.name.in_(BUILTIN_TIERS),
    )
    roles = {r.name: r for r in await db.scalars(stmt)}
    # Ensure the 3 built-in identities always exist for the tenant.
    descs = {
        "viewer": "普通成员（问数、看板、已授权数据集浏览、上传文件、本人链路摘要）",
        "analyst": "分析师（含普通成员全部能力 + 语义层编辑 + 研发链路追踪）",
        "admin": "租户管理员（本租户全部功能与全量已建模数据访问）",
    }
    for name in ("viewer", "analyst", "admin"):
        if name not in roles:
            role_obj = Role(
                tenant_id=tenant_id,
                name=name,
                description=descs[name],
                scope="tenant",
                is_system=True,
            )
            db.add(role_obj)
            await db.flush()
            roles[name] = role_obj
    if allow_platform:
        sa = await db.scalar(
            select(Role).where(
                Role.name == "super_admin",
                Role.scope == "platform",
                (Role.tenant_id.is_(None)) | (Role.tenant_id == DEFAULT_TENANT_ID),
            )
        )
        if sa is not None:
            roles[sa.name] = sa
    return roles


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

    domain_rows = list(
        await db.scalars(
            select(Domain)
            .where(Domain.tenant_id == tenant_id, Domain.is_active.is_(True))
            .order_by(Domain.name)
        )
    )
    domain_name_by_id = {d.id: d.name for d in domain_rows}
    dataset_rows = list(
        await db.scalars(
            select(Dataset)
            .where(
                Dataset.tenant_id == tenant_id,
                Dataset.is_active.is_(True),
                Dataset.domain_id.in_(list(domain_name_by_id.keys()) or [uuid.UUID(int=0)]),
            )
            .order_by(Dataset.name)
        )
    )
    ds_fields_map = {d.id: fields(d) for d in dataset_rows}
    sens_map = await _load_semantic_sensitive_columns(
        db, tenant_id=tenant_id, dataset_ids=[d.id for d in dataset_rows]
    )
    rebound_set = set(cfg.rebound_datasets)

    # Count datasets per domain
    ds_count_by_domain: dict[UUID, int] = {}
    for d in dataset_rows:
        ds_count_by_domain[d.domain_id] = ds_count_by_domain.get(d.domain_id, 0) + 1

    # Count members per group
    member_count_by_group: dict[str, int] = {gid: 0 for gid in cfg.data_groups}
    for u in users:
        mb = cfg.members.get(str(u.id))
        if mb:
            for gid in set(mb.groups):
                if gid in member_count_by_group:
                    member_count_by_group[gid] += 1

    # Attribute usage across groups
    attr_used_by: dict[str, list[str]] = {k: [] for k in cfg.attributes}
    groups_out: list[dict[str, Any]] = []
    for grp in sorted(cfg.data_groups.values(), key=lambda g: g.name.casefold()):
        req_attrs = group_required_attributes(grp)
        for ak in req_attrs:
            if ak in attr_used_by and grp.name not in attr_used_by[ak]:
                attr_used_by[ak].append(grp.name)

        covered = [d for d in dataset_rows if group_covers_dataset(grp, d)]
        matched_row = 0
        absent_row_names: list[str] = []
        sensitive_hit_total = 0
        for d in covered:
            row_info = group_dataset_row_match(grp, d)
            if row_info["row_mode"] == "by_attributes":
                if row_info["matched_columns"]:
                    matched_row += 1
                if row_info["absent_attributes"]:
                    absent_row_names.append(d.name)
            elif row_info["row_mode"] == "all_rows":
                matched_row += 1
            col_levels = sensitive_columns_for_group(grp, ds_fields_map[d.id], sens_map.get(d.id))
            ov = grp.overrides.get(str(d.id))
            if ov and ov.columns:
                fmap = {c.casefold(): c for c in ds_fields_map[d.id]}
                for ocol, olevel in ov.columns.items():
                    phys = fmap.get(ocol.casefold())
                    if phys is not None:
                        col_levels[phys] = olevel
            sensitive_hit_total += sum(1 for lv in col_levels.values() if lv != "allow")

        groups_out.append(
            {
                **grp.model_dump(mode="json"),
                "member_count": member_count_by_group.get(grp.id, 0),
                "required_attributes": req_attrs,
                "coverage": {
                    "total_datasets": len(covered),
                    "matched_row_datasets": matched_row,
                    "absent_row_datasets": len(absent_row_names),
                    "absent_dataset_names": absent_row_names[:20],
                    "sensitive_hit_count": sensitive_hit_total,
                },
            }
        )

    datasets_out: list[dict[str, Any]] = []
    for d in dataset_rows:
        d_fields = ds_fields_map[d.id]
        known_raw = cfg.known_columns.get(str(d.id))
        known_cf = {c.casefold() for c in known_raw} if known_raw is not None else None
        unreviewed = (
            [col for col in d_fields if col.casefold() not in known_cf]
            if known_cf is not None
            else []
        )
        datasets_out.append(
            {
                "id": str(d.id),
                "code": d.code,
                "name": d.name,
                "domain_id": str(d.domain_id),
                "domain": domain_name_by_id.get(d.domain_id, ""),
                "fields": d_fields,
                "sensitive_columns": sorted(sens_map.get(d.id, set())),
                "unreviewed_columns": unreviewed,
                "rebound": str(d.id) in rebound_set,
            }
        )

    log = await db.scalars(
        select(AccessChange)
        .where(AccessChange.tenant_id == tenant_id)
        .order_by(AccessChange.revision.desc())
        .limit(100)
    )

    users_out: list[dict[str, Any]] = []
    for u in users:
        role_names = [k for _, k, _ in links[u.id]]
        mb = cfg.members.get(str(u.id)) or MemberBinding()
        valid_groups = [gid for gid in mb.groups if gid in cfg.data_groups]
        users_out.append(
            {
                "id": str(u.id),
                "username": u.username,
                "display_name": u.display_name,
                "email": u.email,
                "active": u.is_active,
                "tier": resolve_tier(role_names),
                "is_super_admin": "super_admin" in role_names,
                "roles": role_names,
                "groups": valid_groups,
                "values": dict(mb.values),
            }
        )

    return {
        "version": cfg.version,
        "revision": state.revision if state else 0,
        "can_manage_platform_roles": allow_platform,
        "users": users_out,
        "attributes": [
            {
                **a.model_dump(),
                "used_by_groups": attr_used_by.get(a.name, []),
            }
            for a in cfg.attributes.values()
        ],
        "domains": [
            {
                "id": str(dom.id),
                "code": dom.code,
                "name": dom.name,
                "dataset_count": ds_count_by_domain.get(dom.id, 0),
            }
            for dom in domain_rows
        ],
        "datasets": datasets_out,
        "data_groups": groups_out,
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
    builtin_roles: dict[str, Role],
    *,
    allow_platform_roles: bool,
) -> UUID:
    tenant_id = ctx.effective_tenant_id
    if item.id == ctx.user_id:
        raise ForbiddenError("不能修改自己的身份、权限组、状态或凭据", code="SELF_CHANGE")
    if item.is_super_admin and not allow_platform_roles:
        raise ForbiddenError("无权在此租户分配平台超管身份", code="PLATFORM_ROLE_FORBIDDEN")
    if not item.is_super_admin:
        check(
            item.tier in BUILTIN_TIERS,
            "请为成员选择一个功能身份（租户管理员 / 分析师 / 普通成员）",
        )
    elif item.tier is not None:
        check(item.tier in BUILTIN_TIERS, "功能身份无效")

    deduped_groups = list(dict.fromkeys(g.strip() for g in item.groups if g.strip()))
    unknown_groups = [g for g in deduped_groups if g not in cfg.data_groups]
    check(not unknown_groups, f"数据权限组不存在：{', '.join(unknown_groups)}")

    check(item.values.keys() <= cfg.attributes.keys(), "包含未定义的数据标签")
    cleaned_values: dict[str, list[str]] = {}
    for k, vals in item.values.items():
        deduped = list(dict.fromkeys(v.strip() for v in vals if v.strip()))
        opts = cfg.attributes[k].options
        for v in deduped:
            check(not opts or v in opts, f"标签值「{v}」不在标签「{k}」候选项中")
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

    target_role_ids: list[UUID] = []
    if item.tier is not None and item.tier in builtin_roles:
        target_role_ids.append(builtin_roles[item.tier].id)
    if item.is_super_admin and "super_admin" in builtin_roles:
        target_role_ids.append(builtin_roles["super_admin"].id)
    await _set_user_roles(db, user.id, target_role_ids)
    await db.flush()

    check(await _count_active_admins(db, tenant_id) > 0, "必须保留至少一个启用的租户管理员")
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

    cfg.members[str(user.id)] = MemberBinding(groups=deduped_groups, values=cleaned_values)
    await _revoke_user_sessions(db, tenant_id, [user.id])
    return user.id


async def _validate_group(
    db: AsyncSession,
    *,
    tenant_id: UUID,
    cfg: Config,
    grp: DataGroup,
) -> None:
    check(grp.id not in _RESERVED_GROUP_IDS, "权限组标识为系统保留值")
    for other in cfg.data_groups.values():
        if other.id != grp.id and other.name.casefold() == grp.name.casefold():
            raise BadRequestError(f"权限组名称「{grp.name}」已存在", code="INVALID_ACCESS_CONFIG")

    valid_domains = set(
        await db.scalars(
            select(Domain.id).where(Domain.tenant_id == tenant_id, Domain.is_active.is_(True))
        )
    )
    active_datasets = {
        d.id: d
        for d in await db.scalars(
            select(Dataset).where(Dataset.tenant_id == tenant_id, Dataset.is_active.is_(True))
        )
    }

    seen_doms: set[UUID] = set()
    for dg in grp.domains:
        check(dg.domain_id in valid_domains, "包含不可用或跨租户的主题域")
        check(dg.domain_id not in seen_doms, "同一主题域不可重复添加")
        seen_doms.add(dg.domain_id)
        for ex_id in dg.exclude_datasets:
            check(ex_id in active_datasets, "排除的数据集不存在或未启用")
        for in_id in dg.include_datasets:
            check(in_id in active_datasets, "指定的数据集不存在或未启用")

    for ds_id in grp.extra_datasets:
        check(ds_id in active_datasets, "额外授权的数据集不存在或未启用")

    if grp.row_rule.mode == "by_attributes":
        for cond in grp.row_rule.conditions:
            check(cond.attribute in cfg.attributes, f"行过滤标签「{cond.attribute}」尚未定义")

    for ds_key, ov in grp.overrides.items():
        try:
            ds_uuid = UUID(ds_key)
        except ValueError as exc:
            raise BadRequestError(
                "单表覆盖的数据集 ID 格式错误", code="INVALID_ACCESS_CONFIG"
            ) from exc
        ds = active_datasets.get(ds_uuid)
        check(ds is not None, "单表覆盖的数据集不存在或未启用")
        assert ds is not None
        ds_cols_cf = {c.casefold() for c in fields(ds)}
        for col_name in ov.columns:
            check(col_name.casefold() in ds_cols_cf, f"表「{ds.name}」不存在字段「{col_name}」")
        if ov.row_mode == "by_attributes":
            for flt in ov.filters:
                check(
                    flt.column.casefold() in ds_cols_cf,
                    f"表「{ds.name}」不存在过滤字段「{flt.column}」",
                )
                check(flt.attribute in cfg.attributes, f"标签「{flt.attribute}」尚未定义")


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
    cfg = Config.model_validate(state.config or {})
    allow_platform = (
        ctx.is_super_admin and tenant_id == ctx.tenant_id and tenant_id == DEFAULT_TENANT_ID
    )
    builtin_roles = await _load_builtin_roles(
        db, tenant_id=tenant_id, allow_platform=allow_platform
    )
    caller_groups = set((cfg.members.get(str(ctx.user_id)) or MemberBinding()).groups)
    affected_group_ids: set[str] = set()

    if edit.account:
        await save_user(
            db,
            cfg,
            edit.account,
            ctx,
            builtin_roles,
            allow_platform_roles=allow_platform,
        )
        action, target = "编辑成员" if edit.account.id else "新建成员", edit.account.username
    elif edit.group:
        grp = edit.group
        if grp.id in caller_groups:
            raise ForbiddenError("不可修改本人所属数据权限组", code="SELF_CHANGE")
        await _validate_group(db, tenant_id=tenant_id, cfg=cfg, grp=grp)
        is_new = grp.id not in cfg.data_groups
        cfg.data_groups[grp.id] = grp
        affected_group_ids.add(grp.id)
        action = "新建权限组" if is_new else "更新权限组"
        target = grp.name
    elif edit.copy_group:
        spec = edit.copy_group
        src = cfg.data_groups.get(spec.source_id)
        check(src is not None, "来源数据权限组不存在")
        assert src is not None
        new_id = spec.id or _slugify_group_id(
            spec.name, {k.casefold() for k in cfg.data_groups}
        )
        check(new_id not in cfg.data_groups, "权限组标识已存在")
        copied = src.model_copy(deep=True, update={"id": new_id, "name": spec.name})
        await _validate_group(db, tenant_id=tenant_id, cfg=cfg, grp=copied)
        cfg.data_groups[new_id] = copied
        action, target = "复制权限组", f"{src.name} → {copied.name}"
    elif edit.delete_group:
        gid = edit.delete_group
        del_grp = cfg.data_groups.get(gid)
        check(del_grp is not None, "数据权限组不存在")
        assert del_grp is not None
        if gid in caller_groups:
            raise ForbiddenError("不可删除本人所属数据权限组", code="SELF_CHANGE")
        holders = [uid for uid, mb in cfg.members.items() if gid in mb.groups]
        check(not holders, f"该权限组下仍有 {len(holders)} 名成员，请先移除成员后再删除")
        del cfg.data_groups[gid]
        action, target = "删除权限组", del_grp.name
    elif edit.attribute:
        attr = edit.attribute
        action, target = "设置标签", attr.name
        check(attr.name not in _RESERVED_ATTR_KEYS, "保留标签名称")
        check(len(attr.options) == len(set(attr.options)), "标签候选项重复")
        if attr.options:
            for m in cfg.members.values():
                for val in m.values.get(attr.name, []):
                    check(val in attr.options, f"候选项「{val}」仍被成员使用")
        cfg.attributes[attr.name] = attr
    elif edit.delete_attribute:
        aname = edit.delete_attribute
        check(aname in cfg.attributes, "标签不存在")
        used_groups = [
            g.name for g in cfg.data_groups.values() if aname in group_required_attributes(g)
        ]
        check(not used_groups, f"标签仍被权限组「{'、'.join(used_groups)}」使用")
        used_members = sum(1 for m in cfg.members.values() if m.values.get(aname))
        check(used_members == 0, f"标签仍有 {used_members} 名成员持有值，请先清理")
        del cfg.attributes[aname]
        action, target = "删除标签", aname
    elif edit.ack_columns:
        ack = edit.ack_columns
        ds = await db.scalar(
            select(Dataset).where(Dataset.id == ack.dataset_id, Dataset.tenant_id == tenant_id)
        )
        check(ds is not None, "数据集不存在")
        assert ds is not None
        cols = sorted(set(ack.columns) | set(fields(ds))) if ack.columns else sorted(fields(ds))
        ds_key = str(ds.id)
        cfg.known_columns[ds_key] = cols
        cfg.rebound_datasets = [x for x in cfg.rebound_datasets if x != ds_key]
        action, target = "确认新增列", ds.name
    else:
        raise BadRequestError("不支持的变更请求")

    if affected_group_ids:
        uid_rows = [
            UUID(uid)
            for uid, mb in cfg.members.items()
            if set(mb.groups) & affected_group_ids
        ]
        await _revoke_user_sessions(db, tenant_id, uid_rows)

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
