"""FastAPI HTTP router for /api/v1/auth."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Request, Response

from app.core.config import Settings, get_settings
from app.modules.auth.dependencies import get_auth_service, get_current_user_context
from app.modules.auth.schemas import (
    ChangePasswordRequest,
    LoginRequest,
    LogoutResponse,
    MyPermissionsResponse,
    TokenResponse,
    UserProfile,
)
from app.modules.auth.service import AuthService
from app.modules.query_guard.contracts import UserSecurityContext

router = APIRouter(prefix="/auth", tags=["auth"])


def _set_refresh_cookie(response: Response, token: str, settings: Settings) -> None:
    response.set_cookie(
        key=settings.refresh_cookie_name,
        value=token,
        max_age=settings.refresh_token_expire_days * 86400,
        httponly=True,
        secure=settings.refresh_cookie_secure,
        samesite=settings.refresh_cookie_samesite,
        path=settings.refresh_cookie_path,
        domain=settings.refresh_cookie_domain,
    )


def _clear_refresh_cookie(response: Response, settings: Settings) -> None:
    response.delete_cookie(
        key=settings.refresh_cookie_name,
        httponly=True,
        secure=settings.refresh_cookie_secure,
        samesite=settings.refresh_cookie_samesite,
        path=settings.refresh_cookie_path,
        domain=settings.refresh_cookie_domain,
    )


@router.post("/login", response_model=TokenResponse)
async def login(
    payload: LoginRequest,
    response: Response,
    service: AuthService = Depends(get_auth_service),
    settings: Settings = Depends(get_settings),
) -> TokenResponse:
    result = await service.login(username=payload.username, password=payload.password)
    _set_refresh_cookie(response, result.refresh_token, settings)
    return result.response


@router.post("/refresh", response_model=TokenResponse)
async def refresh(
    request: Request,
    response: Response,
    service: AuthService = Depends(get_auth_service),
    settings: Settings = Depends(get_settings),
) -> TokenResponse:
    raw_cookie = request.cookies.get(settings.refresh_cookie_name)
    result = await service.refresh(raw_refresh_token=raw_cookie)
    _set_refresh_cookie(response, result.refresh_token, settings)
    return result.response


@router.post("/logout", response_model=LogoutResponse)
async def logout(
    request: Request,
    response: Response,
    service: AuthService = Depends(get_auth_service),
    settings: Settings = Depends(get_settings),
) -> LogoutResponse:
    raw_cookie = request.cookies.get(settings.refresh_cookie_name)
    sid: uuid.UUID | None = None
    auth_header = request.headers.get("authorization", "")
    if auth_header.lower().startswith("bearer "):
        token_str = auth_header[7:].strip()
        try:
            from app.core.security import decode_access_token

            claims = decode_access_token(
                token_str,
                secret_key=settings.jwt_secret_key,
                algorithm=settings.jwt_algorithm,
            )
            sid = claims.sid
        except Exception:
            sid = None
    await service.logout(raw_refresh_token=raw_cookie, sid=sid)
    _clear_refresh_cookie(response, settings)
    return LogoutResponse(ok=True)


@router.get("/me", response_model=UserProfile)
async def me(
    ctx: UserSecurityContext = Depends(get_current_user_context),
    service: AuthService = Depends(get_auth_service),
) -> UserProfile:
    return await service.get_profile(ctx.user_id, effective_tenant_id=ctx.effective_tenant_id)


@router.get("/me/permissions", response_model=MyPermissionsResponse)
async def my_permissions(
    ctx: UserSecurityContext = Depends(get_current_user_context),
    service: AuthService = Depends(get_auth_service),
) -> MyPermissionsResponse:
    return await service.get_my_permissions(
        ctx.user_id,
        effective_tenant_id=ctx.effective_tenant_id,
    )


@router.post("/change-password", response_model=TokenResponse)
async def change_password(
    payload: ChangePasswordRequest,
    response: Response,
    ctx: UserSecurityContext = Depends(get_current_user_context),
    service: AuthService = Depends(get_auth_service),
    settings: Settings = Depends(get_settings),
) -> TokenResponse:
    result = await service.change_password(
        user_id=ctx.user_id,
        current_password=payload.current_password,
        new_password=payload.new_password,
    )
    _set_refresh_cookie(response, result.refresh_token, settings)
    return result.response
