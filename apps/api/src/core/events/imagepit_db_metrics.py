"""IMAGEPIT: 負荷計測用の DB 接続取得時間計測（CORE-233）。

上流の core/events/database.py から分離し、上流更新時の衝突箇所を最小化する。
"""

import asyncio
from contextvars import ContextVar
import logging
import os
import time
from typing import Any, AsyncIterator

from fastapi import Request
from sqlalchemy import exc as sa_exc
from sqlalchemy.pool import AsyncAdaptedQueuePool
from sqlmodel.ext.asyncio.session import AsyncSession

measure_db_acquisition = os.getenv("LEARNHOUSE_MEASURE_DB_ACQUIRE") == "1"
load_trial: ContextVar[tuple[str, str] | None] = ContextVar("db_load_trial", default=None)
_acquisition_logger = logging.getLogger("uvicorn.error")


class MeasuredAsyncPool(AsyncAdaptedQueuePool):
    def connect(self):
        trial = load_trial.get()
        if trial is None:
            return super().connect()
        started = time.perf_counter()
        outcome = "ok"
        try:
            return super().connect()
        except sa_exc.TimeoutError:
            outcome = "pool_timeout"
            raise
        except BaseException:
            outcome = "connection_error"
            raise
        finally:
            run, route = trial
            _acquisition_logger.info(
                "db_acquire run=%s route=%s result=%s ms=%.3f checked_out=%d",
                run,
                route,
                outcome,
                (time.perf_counter() - started) * 1000,
                self.checkedout(),
            )


def configure_db_metrics_pool(engine_kwargs: dict[str, Any]) -> None:
    if measure_db_acquisition:
        engine_kwargs["poolclass"] = MeasuredAsyncPool


async def open_measured_db_session(
    session_factory: Any,
    request: Request | None,
) -> AsyncIterator[AsyncSession]:
    if not measure_db_acquisition or request is None:
        async with session_factory() as session:
            yield session
        return

    run = request.headers.get("x-learnhouse-load-run", "")
    route = getattr(request.scope.get("route"), "path", "")
    if not (1 <= len(run) <= 48 and run.isascii() and run.replace("-", "").isalnum()):
        run = "background"
    owner = asyncio.current_task()
    marker = load_trial.set((run, f"{request.method}:{route}"))
    try:
        async with session_factory() as session:
            yield session
    finally:
        # On early exit the event loop may close this generator in a new
        # task. A ContextVar token belongs only to the original context.
        if asyncio.current_task() is owner:
            load_trial.reset(marker)
