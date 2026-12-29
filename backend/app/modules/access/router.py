"""Administrative surface. Preview never opens a business datasource connection."""

from typing import Annotated, Any
from uuid import UUID

import duckdb
from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.exc import StaleDataError
from starlette.concurrency import run_in_threadpool

from app.core.errors import AppError, BadRequestError, ConflictError
from app.db.models import AccessState, User
from app.db.session import get_db_session
from app.modules.access.engine import operations
from app.modules.access.management import apply, portable, snapshot
from app.modules.access.models import Config, Edit, Template
from app.modules.access.preview import simulate
from app.modules.auth.dependencies import get_auth_service, require_roles
from app.modules.auth.service import AuthService
from app.modules.nl2sql.policy_loader import resolve_dataset_bundle
from app.modules.query_guard.contracts import UserSecurityContext
from app.modules.query_guard.errors import QueryGuardError

router = APIRouter(prefix="/access", tags=["access"])
Admin = Annotated[UserSecurityContext, Depends(require_roles("admin"))]
DB = Annotated[AsyncSession, Depends(get_db_session)]


@router.get("")
async def read(ctx: Admin, db: DB) -> dict[str, Any]:
    return await snapshot(db, ctx)


@router.get("/template")
async def export(ctx: Admin, db: DB) -> Template:
    state = await db.get(AccessState, ctx.effective_tenant_id)
    return portable(Config.model_validate(state.config if state else {}))


@router.put("")
async def write(edit: Edit, ctx: Admin, db: DB) -> dict[str, int]:
    try:
        return {"revision": await apply(db, ctx, edit)}
    except (IntegrityError, StaleDataError) as exc:
        await db.rollback()
        raise ConflictError("配置冲突，请刷新后重试") from exc
    except ValueError as exc:
        raise BadRequestError(str(exc)) from exc


@router.get("/preview/{user_id}")
async def preview(
    user_id: UUID,
    ctx: Admin,
    db: DB,
    dataset: UUID | None = None,
    auth: AuthService = Depends(get_auth_service),
) -> dict[str, Any]:
    tenant_id = ctx.effective_tenant_id
    u = await db.scalar(select(User).where(User.id == user_id, User.tenant_id == tenant_id))
    if not u or not u.is_active:
        return dict(reason="账号已停用", operations={}, rows=[])
    target = await auth.security_context(user_id)
    state = await db.get(AccessState, tenant_id)
    cfg = Config.model_validate(state.config if state else {})
    result: dict[str, Any] = dict(
        operations={
            op: [r for r in target.roles if op in operations(cfg, r)]
            for op in target.capabilities or []
        },
        rows=[],
    )
    if not dataset:
        return dict(result, reason="尚未选择已登记的数据集")
    scope = (target.scopes or {}).get(dataset)
    if not scope:
        reason = target.rejected.get(dataset) or (
            "系统管理员无默认业务数据权"
            if "admin" in target.roles
            else "未获得数据集授权，或缺少业务操作权限"
        )
        return dict(result, reason=reason)
    result.update(grants=scope["grants"], bans=scope["bans"])
    try:
        bundle = await resolve_dataset_bundle(db, user_ctx=target, dataset_id=dataset)
    except AppError as exc:
        return dict(result, reason=f"资源不可用（{exc.code}）")
    result["protection"] = [dict(column=c.column_name, action=c.action) for c in bundle.cls_rules]
    result["policies"] = [p.policy_name for p in bundle.rls_rules]
    if scope.get("missing"):
        return dict(result, reason=f"缺少必要属性「{scope['missing']}」，默认拒绝")
    if not {"chat:ask", "explorer:read_registered", "dashboard:read"}.intersection(
        target.capabilities or []
    ):
        return dict(result, reason="没有查看业务记录的操作权限")
    try:
        result.update(await run_in_threadpool(simulate, target, bundle))
    except (duckdb.Error, QueryGuardError, ValueError):
        result["warning"] = "该资源的字段类型或原有策略无法用模拟值演示，请核对授权来源。"
    return result
