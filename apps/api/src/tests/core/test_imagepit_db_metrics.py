import asyncio
from contextlib import aclosing
import logging
from types import SimpleNamespace

import pytest
from sqlalchemy import exc as sa_exc
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from starlette.requests import Request

from src.core.events import imagepit_db_metrics


@pytest.mark.asyncio
async def test_measured_pool_records_real_acquisition_and_timeout(caplog):
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        poolclass=imagepit_db_metrics.MeasuredAsyncPool,
        pool_size=1,
        max_overflow=0,
        pool_timeout=0.02,
    )
    caplog.set_level(logging.INFO, logger="uvicorn.error")
    try:
        async with engine.connect():
            pass
        assert "db_acquire" not in caplog.text

        marker = imagepit_db_metrics.load_trial.set(
            ("wave-1", "POST:/{assignment_uuid}/submissions")
        )
        try:
            async with engine.connect():
                with pytest.raises(sa_exc.TimeoutError):
                    await engine.connect()
        finally:
            imagepit_db_metrics.load_trial.reset(marker)
        events = [
            record.message
            for record in caplog.records
            if record.message.startswith("db_acquire ")
        ]
        assert len(events) == 2
        assert "run=wave-1 route=POST:/{assignment_uuid}/submissions result=ok" in events[0]
        assert "result=pool_timeout" in events[1]
        assert float(events[1].split(" ms=")[1].split()[0]) >= 15
    finally:
        await engine.dispose()


async def test_measured_pool_logs_connection_errors(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(imagepit_db_metrics, "measure_db_acquisition", True)
    engine_kwargs = {}
    imagepit_db_metrics.configure_db_metrics_pool(engine_kwargs)
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'absent' / 'db.sqlite'}", **engine_kwargs)
    caplog.set_level(logging.INFO, logger="uvicorn.error")
    marker = imagepit_db_metrics.load_trial.set(("wave-2", "GET:/courses"))
    try:
        assert isinstance(engine.pool, imagepit_db_metrics.MeasuredAsyncPool)
        with pytest.raises(sa_exc.OperationalError, match="unable to open database file"):
            await engine.connect()
        assert "run=wave-2 route=GET:/courses result=connection_error" in caplog.text
        assert engine.pool.checkedout() == 0
    finally:
        imagepit_db_metrics.load_trial.reset(marker)
        await engine.dispose()


async def test_measured_session_can_be_finalized_in_another_task(monkeypatch, engine):
    monkeypatch.setattr(imagepit_db_metrics, "measure_db_acquisition", True)
    request = Request({"type": "http", "method": "GET", "headers": []})
    sessions = imagepit_db_metrics.open_measured_db_session(async_sessionmaker(engine), request)
    # When a dependency is interrupted, the loop finalizes its inner
    # async generator in a separate task, with a different Context.
    previous = imagepit_db_metrics.load_trial.get()
    await asyncio.create_task(anext(sessions))
    await sessions.aclose()
    assert imagepit_db_metrics.load_trial.get() == previous


@pytest.mark.parametrize(("run_header", "expected_run"), [
    ("wave-3", "wave-3"),
    ("invalid/run", "background"),
])
async def test_measured_session_sets_and_restores_request_context(monkeypatch, engine, run_header, expected_run):
    monkeypatch.setattr(imagepit_db_metrics, "measure_db_acquisition", True)
    request = Request({
        "type": "http",
        "method": "POST",
        "route": SimpleNamespace(path="/{course_uuid}/assignments"),
        "headers": [(b"x-learnhouse-load-run", run_header.encode())],
    })
    marker = imagepit_db_metrics.load_trial.set(("outer", "GET:/"))
    try:
        sessions = imagepit_db_metrics.open_measured_db_session(async_sessionmaker(engine), request)
        async with aclosing(sessions):
            session = await anext(sessions)
            assert imagepit_db_metrics.load_trial.get() == (expected_run, "POST:/{course_uuid}/assignments")
            assert await session.scalar(text("SELECT 1")) == 1
        assert imagepit_db_metrics.load_trial.get() == ("outer", "GET:/")
    finally:
        imagepit_db_metrics.load_trial.reset(marker)
