"""Short-lived, session-bound aggregate snapshots. Never use the persistent ARQ store."""

import asyncio
import hmac
import json
import time
from collections import OrderedDict
from typing import Any

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.config import get_settings


def digest(*parts: object) -> str:
    raw = json.dumps(parts, sort_keys=True, default=str, ensure_ascii=False).encode()
    return hmac.digest(get_settings().jwt_secret_key.encode(), raw, "sha256").hex()


class Temporary:
    def __init__(self, capacity: int = 512):
        self.data: OrderedDict[str, tuple[float, Any]] = OrderedDict()
        self.capacity = capacity

    def put(self, key: str, value: Any, ttl: int = 300) -> None:
        self.data[key] = (time.monotonic() + ttl, value)
        self.data.move_to_end(key)
        if len(self.data) > self.capacity:
            self.data.popitem(last=False)

    def get(self, key: str, *, consume: bool = False) -> Any:
        if key not in self.data:
            return None
        expires, value = self.data.pop(key)
        if expires <= time.monotonic():
            return None
        if not consume:
            self.data[key] = (expires, value)
        return value


handoffs = Temporary()
options = Temporary(4096)
local = Temporary()
locks = [asyncio.Lock() for _ in range(127)]
limits = [asyncio.Semaphore(4) for _ in range(61)]
user_limits = [asyncio.Semaphore(4) for _ in range(127)]
_retry_at = 0.0


async def snapshot(key: str, value: dict[str, Any] | None = None) -> Any:
    global _retry_at
    url = get_settings().dashboard_redis_url
    if url and time.monotonic() >= _retry_at:
        try:
            async with Redis.from_url(
                url, socket_timeout=0.3, socket_connect_timeout=0.3
            ) as client:
                if value is not None:
                    await client.set(key, json.dumps(value, allow_nan=False), ex=300)
                    return value
                raw = await client.get(key)
                return json.loads(raw) if raw else None
        except (RedisError, OSError, ValueError):
            _retry_at = time.monotonic() + 301
            local.data.clear()
    if value is not None:
        local.put(key, value)
    return local.get(key)
