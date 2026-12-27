"""Pydantic schemas for authentication endpoints."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class LoginRequest(BaseModel):
    """Credentials payload for password login."""

    model_config = ConfigDict(extra="forbid")

    username: str = Field(min_length=1, max_length=255, description="Username or email address")
    password: str = Field(min_length=1, max_length=256, repr=False)


class UserProfile(BaseModel):
    """Public user profile returned by /auth/me and /auth/login (never exposes password hash)."""

    id: uuid.UUID
    email: str
    username: str
    display_name: str
    is_active: bool
    roles: list[str] = Field(default_factory=list)
    attributes_json: dict[str, Any] = Field(default_factory=dict)
    allowed_domain_ids: list[uuid.UUID] = Field(default_factory=list)
    allowed_domain_codes: list[str] = Field(default_factory=list)
    capabilities: list[str] = Field(default_factory=list)
    last_login_at: datetime | None = None


class TokenResponse(BaseModel):
    """Short-lived access token response. Refresh token is delivered solely via HttpOnly cookie."""

    access_token: str = Field(repr=False)
    token_type: str = "bearer"  # noqa: S105
    expires_in: int
    user: UserProfile


class LogoutResponse(BaseModel):
    """Logout acknowledgement."""

    ok: bool = True
