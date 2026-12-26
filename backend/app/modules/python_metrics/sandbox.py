"""Bounded, JSON-only IPC. Never propagate child exceptions, stderr, or input values."""

from __future__ import annotations

import asyncio
import json
import sys
from contextlib import suppress
from decimal import Decimal
from pathlib import Path
from typing import Any

import psutil

from app.core.errors import BadRequestError
from app.modules.python_metrics.config import PythonConfig, checked_source


def scalar(x: Any) -> Any:
    return float(x) if isinstance(x, Decimal) else str(x)


async def run_python(
    config: PythonConfig,
    groups: list[str],
    columns: list[str],
    rows: list[list[Any]],
    *,
    timeout_seconds: float = 5,
) -> list[list[Any]]:
    if len(rows) > config.max_input_rows:
        raise BadRequestError("Python 指标输入超限，请缩小筛选范围", code="PYTHON_ROW_LIMIT")
    payload = json.dumps(
        dict(
            source=checked_source(config.code, config.scope),
            scope=config.scope,
            groups=groups,
            columns=columns,
            rows=rows,
        ),
        default=scalar,
        allow_nan=False,
    ).encode()
    if len(payload) > 32 * 1024**2:
        raise BadRequestError("Python 输入超过 32 MiB", code="PYTHON_SIZE_LIMIT")
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-I",
        "-B",
        str(Path(__file__).with_name("worker.py")),
        cwd="/",
        env={
            "OPENBLAS_NUM_THREADS": "1",
            "OMP_NUM_THREADS": "1",
            "VECLIB_MAXIMUM_THREADS": "1",
            "MKL_NUM_THREADS": "1",
        },
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    io = asyncio.create_task(proc.communicate(payload))
    try:
        async with asyncio.timeout(timeout_seconds):
            # Darwin does not enforce RLIMIT_AS. Watch resident memory on both platforms.
            while not io.done():
                await asyncio.wait({io}, timeout=0.025)
                try:
                    rss = psutil.Process(proc.pid).memory_info().rss
                except psutil.NoSuchProcess:
                    break
                if rss > 512 * 1024**2:
                    raise BadRequestError("Python 内存超限", code="PYTHON_MEMORY_LIMIT")
            output, _ = await io
    except TimeoutError as exc:
        raise BadRequestError("Python 计算超时", code="PYTHON_TIMEOUT") from exc
    finally:
        if proc.returncode is None:
            with suppress(ProcessLookupError):
                proc.kill()
        await asyncio.gather(io, return_exceptions=True)
        await proc.wait()
    if proc.returncode == 2:
        raise BadRequestError("操作系统隔离不可用，已阻断计算", code="PYTHON_ISOLATION")
    if proc.returncode:
        raise BadRequestError("Python 计算失败，请检查输入和返回格式", code="PYTHON_COMPUTE_FAILED")
    return [[*(rows[i][: len(groups)] if groups else []), v] for i, v in json.loads(output)]
