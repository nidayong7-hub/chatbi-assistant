"""Password hashing (Argon2id), short-lived Access JWT, and Refresh Token utilities."""

from __future__ import annotations

import hashlib
import hmac
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from app.core.errors import UnauthorizedError

_hasher = PasswordHasher()


def hash_password(plain_password: str) -> str:
    """Hash a plaintext password using Argon2id."""
    return _hasher.hash(plain_password)


def verify_password(plain_password: str, password_hash: str) -> bool:
    """Verify a plaintext password against an Argon2id hash in constant time."""
    try:
        return _hasher.verify(password_hash, plain_password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def password_needs_rehash(password_hash: str) -> bool:
    """Check whether a stored hash should be upgraded to current Argon2 parameters."""
    try:
        return _hasher.check_needs_rehash(password_hash)
    except InvalidHashError:
        return True


@dataclass(frozen=True, slots=True)
class AccessTokenPayload:
    """Verified claims extracted from a short-lived Bearer Access JWT."""

    user_id: uuid.UUID
    roles: tuple[str, ...]
    jti: str
    expires_at: datetime
    sid: uuid.UUID | None = None
    tenant_id: uuid.UUID | None = None


def create_access_token(
    *,
    user_id: uuid.UUID,
    roles: list[str] | tuple[str, ...],
    secret_key: str,
    algorithm: str = "HS256",
    expires_minutes: int = 15,
    sid: uuid.UUID | None = None,
    tenant_id: uuid.UUID | None = None,
) -> tuple[str, int]:
    """Create a signed short-lived Access JWT. Returns (token, expires_in_seconds)."""
    now = datetime.now(tz=UTC)
    expires_in = expires_minutes * 60
    exp = now + timedelta(seconds=expires_in)
    payload: dict[str, Any] = {
        "sub": str(user_id),
        "type": "access",
        "roles": list(roles),
        "jti": uuid.uuid4().hex,
        "iat": int(now.timestamp()),
        "exp": int(exp.timestamp()),
    }
    if sid is not None:
        payload["sid"] = str(sid)
    if tenant_id is not None:
        payload["tid"] = str(tenant_id)
    token = jwt.encode(payload, secret_key, algorithm=algorithm)
    return token, expires_in


def decode_access_token(
    token: str,
    *,
    secret_key: str,
    algorithm: str = "HS256",
) -> AccessTokenPayload:
    """Verify and parse a Bearer Access JWT."""
    try:
        payload = jwt.decode(
            token,
            secret_key,
            algorithms=[algorithm],
            options={"require": ["sub", "type", "exp", "iat", "jti"]},
        )
    except jwt.ExpiredSignatureError as exc:
        raise UnauthorizedError("Access token has expired", code="TOKEN_EXPIRED") from exc
    except jwt.InvalidTokenError as exc:
        raise UnauthorizedError("Invalid access token", code="INVALID_TOKEN") from exc

    if payload.get("type") != "access":
        raise UnauthorizedError("Invalid token type", code="INVALID_TOKEN")

    try:
        user_id = uuid.UUID(str(payload["sub"]))
    except (ValueError, KeyError) as exc:
        raise UnauthorizedError("Invalid token subject", code="INVALID_TOKEN") from exc

    raw_sid = payload.get("sid")
    sid: uuid.UUID | None = None
    if raw_sid is not None:
        try:
            sid = uuid.UUID(str(raw_sid))
        except (ValueError, TypeError) as exc:
            raise UnauthorizedError("Invalid token session id", code="INVALID_TOKEN") from exc

    raw_tid = payload.get("tid")
    tenant_id: uuid.UUID | None = None
    if raw_tid is not None:
        try:
            tenant_id = uuid.UUID(str(raw_tid))
        except (ValueError, TypeError) as exc:
            raise UnauthorizedError("Invalid token tenant id", code="INVALID_TOKEN") from exc

    raw_roles = payload.get("roles", [])
    roles = tuple(str(r) for r in raw_roles) if isinstance(raw_roles, list) else ()
    expires_at = datetime.fromtimestamp(int(payload["exp"]), tz=UTC)
    return AccessTokenPayload(
        user_id=user_id,
        roles=roles,
        jti=str(payload["jti"]),
        expires_at=expires_at,
        sid=sid,
        tenant_id=tenant_id,
    )


def generate_refresh_token() -> str:
    """Generate a high-entropy opaque refresh token for HttpOnly cookies."""
    return secrets.token_urlsafe(48)


def hash_refresh_token(raw_token: str) -> str:
    """Compute SHA-256 hex digest of a refresh token for database storage."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def verify_refresh_token_hash(raw_token: str, stored_hash: str) -> bool:
    """Constant-time comparison between a raw refresh token and stored SHA-256 digest."""
    computed = hash_refresh_token(raw_token)
    return hmac.compare_digest(computed, stored_hash)
