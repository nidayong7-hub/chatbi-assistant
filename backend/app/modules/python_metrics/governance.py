"""Server-side trial receipts and review lifecycle, separate from editable metadata."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import BadRequestError
from app.db.base import utc_now
from app.db.models.semantic import Dataset, Metric, MetricTrial
from app.modules.python_metrics.config import PythonConfig


def check_columns(code: str, config: PythonConfig, columns: list[dict[str, Any]]) -> None:
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", code) or not set(config.dependencies) <= {
        c.get("name") for c in columns
    }:
        raise BadRequestError("请检查指标编码和依赖物理列", code="PYTHON_COLUMNS")


def fingerprint(ds: Dataset, config: PythonConfig) -> str:
    data = [str(ds.datasource_id), ds.source_schema, ds.source_table, config.model_dump()]
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


async def require_trial(
    session: AsyncSession, ds: Dataset, code: str, config: PythonConfig
) -> None:
    check_columns(code, config, ds.columns_json)
    receipt = await session.get(MetricTrial, (ds.id, code))
    if not receipt or receipt.fingerprint != fingerprint(ds, config):
        raise BadRequestError("认证前须使用当前配置成功试跑", code="PYTHON_TRIAL_REQUIRED")


async def revoke_trial(session: AsyncSession, ds: Dataset, code: str) -> None:
    # Trials can precede creation, so receipts have no metric FK to cascade on deletion.
    await session.execute(
        delete(MetricTrial).where(MetricTrial.dataset_id == ds.id, MetricTrial.code == code)
    )


def snapshot(m: Metric) -> None:
    if m.status != "certified":
        return
    m.history_json = [
        *(m.history_json or []),
        {
            "saved_at": utc_now().isoformat(),
            "version": m.version,
            "name": m.name,
            "status": m.status,
            "compute_mode": m.compute_mode,
            "expression_sql": m.expression_sql,
            "python_config": m.python_config,
            "description": m.description,
            "unit": m.unit,
        },
    ]
    m.status = "draft"
