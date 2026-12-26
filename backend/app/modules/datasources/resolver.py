"""Read-only connector dependency shared by chat and metric trials."""

from collections.abc import Callable

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.db.models.datasources import DataSource
from app.db.session import get_db_session
from app.modules.datasources.connectors.base import DataSourceConnector
from app.modules.datasources.repository import DatasourceRepository
from app.modules.datasources.service import DatasourceService

ConnectorResolver = Callable[[DataSource], DataSourceConnector]


def get_connector_resolver(
    session: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
) -> ConnectorResolver:
    ds_service = DatasourceService(DatasourceRepository(session), settings)

    def _resolve(ds: DataSource) -> DataSourceConnector:
        return ds_service.build_connector_for(ds)

    return _resolve
