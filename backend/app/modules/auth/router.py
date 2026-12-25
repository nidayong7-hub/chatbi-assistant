"""FastAPI HTTP router for /api/v1/auth."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request, Response

from app.core.config import Settings, get_settings
from app.modules.auth.dependencies import get_auth_service, get_current_user_context
from app.modules.auth.schemas import LoginRequest, LogoutResponse, TokenResponse, UserProfile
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
    await service.logout(raw_refresh_token=raw_cookie)
    _clear_refresh_cookie(response, settings)
    return LogoutResponse(ok=True)


@router.get("/me", response_model=UserProfile)
async def me(
    ctx: UserSecurityContext = Depends(get_current_user_context),
    service: AuthService = Depends(get_auth_service),
) -> UserProfile:
    return await service.get_profile(ctx.user_id)
