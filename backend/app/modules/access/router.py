"""Administrative access console API (V3). Preview never opens a business datasource connection."""

from __future__ import annotations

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
from app.db.models import User
from app.db.session import get_db_session
from app.modules.access.engine import SUPER_ADMIN_OPS, TIER_OPS
from app.modules.access.management import apply, snapshot
from app.modules.access.models import Edit
from app.modules.access.preview import simulate
from app.modules.auth.dependencies import get_auth_service, require_operation
from app.modules.auth.service import AuthService
from app.modules.nl2sql.policy_loader import resolve_dataset_bundle
from app.modules.query_guard.contracts import UserSecurityContext
from app.modules.query_guard.errors import QueryGuardError

router = APIRouter(prefix="/access", tags=["access"])
Admin = Annotated[UserSecurityContext, Depends(require_operation("governance:manage"))]
DB = Annotated[AsyncSession, Depends(get_db_session)]


@router.get("")
async def read(ctx: Admin, db: DB) -> dict[str, Any]:
    return await snapshot(db, ctx)


@router.put("")
async def write(edit: Edit, ctx: Admin, db: DB) -> dict[str, int]:
    try:
        return {"revision": await apply(db, ctx, edit)}
    except (IntegrityError, StaleDataError) as exc:
        await db.rollback()
        raise ConflictError("配置冲突，请刷新后重试") from exc
    except ValueError as exc:
        raise BadRequestError(str(exc)) from exc


def _operation_sources(target: UserSecurityContext) -> dict[str, list[str]]:
    tier_label = {
        "admin": "租户管理员",
        "analyst": "分析师",
        "viewer": "普通成员",
    }
    sources: dict[str, list[str]] = {}
    for op in target.capabilities or []:
        src: list[str] = []
        if target.tier and op in TIER_OPS[target.tier]:
            src.append(tier_label[target.tier])
        if op == "results:export" and target.can_export and target.tier != "admin":
            src.extend(target.data_group_names or ["数据权限组"])
        if op in SUPER_ADMIN_OPS and target.is_super_admin:
            src.append("平台超管")
        sources[op] = src or ["系统授权"]
    return sources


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
        return {"reason": "账号已停用", "operations": {}, "rows": []}
    target = await auth.security_context(
        user_id,
        requested_tenant_id=tenant_id if tenant_id != u.tenant_id else None,
    )
    result: dict[str, Any] = {
        "tier": target.tier,
        "can_export": target.can_export,
        "data_groups": list(target.data_groups),
        "data_group_names": list(target.data_group_names),
        "properties": dict(target.properties),
        "operations": _operation_sources(target),
        "rows": [],
    }
    if not dataset:
        return {**result, "reason": "尚未选择已登记的数据集"}
    scope = (target.scopes or {}).get(dataset)
    if not scope:
        reason = target.rejected.get(dataset) or "未加入包含该数据集的数据权限组"
        return {**result, "reason": reason}
    result["row_mode"] = scope.get("row_mode")
    result["grants"] = scope.get("grants", [])
    result["unreviewed_columns"] = scope.get("unreviewed_columns", [])
    result["missing_attrs"] = scope.get("missing_attrs", [])
    result["absent_columns_allowed"] = bool(scope.get("absent_columns_allowed"))
    result["absent_column_blocked"] = bool(scope.get("absent_column_blocked"))
    try:
        bundle = await resolve_dataset_bundle(db, user_ctx=target, dataset_id=dataset)
    except AppError as exc:
        return {**result, "reason": f"资源不可用（{exc.code}）"}
    result["protection"] = [
        {"column": c.column_name, "action": c.action} for c in bundle.cls_rules
    ]
    result["policies"] = [p.policy_name for p in bundle.rls_rules]
    if scope.get("row_mode") == "empty":
        missing = "、".join(scope.get("missing_attrs") or [])
        if missing:
            reason = f"当前成员缺少必要数据标签「{missing}」，按安全兜底返回 0 行"
        elif scope.get("absent_column_blocked"):
            reason = "该表不含过滤字段且数据权限组设为严格拒绝（0 行）"
        else:
            reason = "单表例外或规则限制为 0 行"
        return {**result, "reason": reason}
    if not {"chat:ask", "explorer:read_registered", "dashboard:read"}.intersection(
        target.capabilities or []
    ):
        return {**result, "reason": "没有查看业务记录的操作权限"}
    try:
        result.update(await run_in_threadpool(simulate, target, bundle))
    except (duckdb.Error, QueryGuardError, ValueError):
        result["warning"] = "该资源的字段类型无法用模拟值演示，请核对授权来源。"
    return result
