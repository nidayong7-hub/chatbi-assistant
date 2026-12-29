"""Short-lived, tenant- and session-bound aggregate snapshots. Never use persistent ARQ store."""

import asyncio
import hmac
import json
import time
from collections import OrderedDict
from typing import Any
from uuid import UUID

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.config import get_settings


def tenant_prefix(tenant_id: UUID | str) -> str:
    return f"tenant:{tenant_id}:"


def digest(*parts: object, tenant_id: UUID | str | None = None) -> str:
    scoped = (str(tenant_id), *parts) if tenant_id is not None else parts
    raw = json.dumps(scoped, sort_keys=True, default=str, ensure_ascii=False).encode()
    return hmac.digest(get_settings().jwt_secret_key.encode(), raw, "sha256").hex()


def tenant_scoped_key(tenant_id: UUID | str, key: str) -> str:
    prefix = tenant_prefix(tenant_id)
    return key if key.startswith(prefix) else f"{prefix}{key}"


class Temporary:
    def __init__(self, capacity: int = 512):
        self.data: OrderedDict[str, tuple[float, Any]] = OrderedDict()
        self.capacity = capacity

    def put(
        self, key: str, value: Any, ttl: int = 300, *, tenant_id: UUID | str | None = None
    ) -> None:
        scoped_key = tenant_scoped_key(tenant_id, key) if tenant_id is not None else key
        self.data[scoped_key] = (time.monotonic() + ttl, value)
        self.data.move_to_end(scoped_key)
        if len(self.data) > self.capacity:
            self.data.popitem(last=False)

    def get(
        self, key: str, *, consume: bool = False, tenant_id: UUID | str | None = None
    ) -> Any:
        scoped_key = tenant_scoped_key(tenant_id, key) if tenant_id is not None else key
        if scoped_key not in self.data:
            return None
        expires, value = self.data.pop(scoped_key)
        if expires <= time.monotonic():
            return None
        if not consume:
            self.data[scoped_key] = (expires, value)
        return value


handoffs = Temporary()
options = Temporary(4096)
local = Temporary()
locks = [asyncio.Lock() for _ in range(127)]
limits = [asyncio.Semaphore(4) for _ in range(61)]
user_limits = [asyncio.Semaphore(4) for _ in range(127)]
_retry_at = 0.0


def lock_for(tenant_id: UUID | str, key: str) -> asyncio.Lock:
    return locks[hash((str(tenant_id), key)) % len(locks)]


def user_limit_for(tenant_id: UUID | str, user_id: UUID | str) -> asyncio.Semaphore:
    return user_limits[hash((str(tenant_id), str(user_id))) % len(user_limits)]


def datasource_limit_for(tenant_id: UUID | str, datasource_id: UUID | str) -> asyncio.Semaphore:
    return limits[hash((str(tenant_id), str(datasource_id))) % len(limits)]


async def snapshot(
    key: str,
    value: dict[str, Any] | None = None,
    *,
    tenant_id: UUID | str | None = None,
) -> Any:
    global _retry_at
    scoped_key = tenant_scoped_key(tenant_id, key) if tenant_id is not None else key
    url = get_settings().dashboard_redis_url
    if url and time.monotonic() >= _retry_at:
        try:
            async with Redis.from_url(
                url, socket_timeout=0.3, socket_connect_timeout=0.3
            ) as client:
                if value is not None:
                    await client.set(scoped_key, json.dumps(value, allow_nan=False), ex=300)
                    return value
                raw = await client.get(scoped_key)
                return json.loads(raw) if raw else None
        except (RedisError, OSError, ValueError):
            _retry_at = time.monotonic() + 301
            local.data.clear()
    if value is not None:
        local.put(scoped_key, value)
    return local.get(scoped_key)
