"""ARQ jobs re-check the scheduling user's current permissions on every execution."""

import uuid
from typing import Any

from arq.connections import RedisSettings

from app.core.config import get_settings
from app.db.session import get_session_factory
from app.modules.auth.dependencies import get_auth_service
from app.modules.datasources.resolver import get_connector_resolver
from app.modules.semantic.sync import sync_values


async def sync_dimension_values(
    ctx: dict[str, Any],
    dimension_id: str,
    user_id: str,
    tenant_id: str | None = None,
) -> dict[str, Any]:
    async with get_session_factory()() as session:
        settings = get_settings()
        req_tenant_id = uuid.UUID(tenant_id) if tenant_id else None
        user = await get_auth_service(session, settings).security_context(
            uuid.UUID(user_id),
            requested_tenant_id=req_tenant_id,
        )
        result = await sync_values(
            session, uuid.UUID(dimension_id), user, get_connector_resolver(session, settings)
        )
        return result.model_dump(mode="json", exclude={"sample"})


class WorkerSettings:
    functions = [sync_dimension_values]
    queue_name = get_settings().arq_queue_name
    redis_settings = RedisSettings.from_dsn(get_settings().redis_url)
