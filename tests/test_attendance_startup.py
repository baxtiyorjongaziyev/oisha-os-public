"""Attendance init must not keep the API port closed (nginx 502 on every deploy)."""
import asyncio
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from src.api.routes import attendance_routes as routes
from src.services.api_server import core


@pytest.fixture
def startup(monkeypatch):
    from src.services.core.instagram import config_guard
    monkeypatch.setattr(config_guard, "check_meta_config", lambda: None)
    monkeypatch.setattr(core, "mark_heartbeat", lambda *args: None)
    monkeypatch.setattr(core, "add_activity", lambda *args: None)
    monkeypatch.setattr(routes, "_schema_ready", False)
    monkeypatch.setattr(routes, "_schema_retry_at", 0.0)
    monkeypatch.setattr(routes, "_schema_lock", asyncio.Lock())
    db = AsyncMock()
    monkeypatch.setattr(routes, "_db", lambda: db)
    bootstrap = AsyncMock()
    monkeypatch.setattr(routes.bootstrap, "run", bootstrap)
    return db, bootstrap


def test_serves_while_init_runs_and_requests_wait_for_it(startup, monkeypatch):
    db, bootstrap = startup

    async def scenario():
        gate = asyncio.Event()

        async def slow_init(_db):
            await gate.wait()

        init = AsyncMock(side_effect=slow_init)
        monkeypatch.setattr(routes, "init_attendance_tables", init)
        async with asyncio.timeout(5):
            async with core.lifespan(core.app):
                request = asyncio.create_task(routes._ready_db())
                await asyncio.sleep(0.01)
                init.assert_awaited_once()
                assert not request.done()
                gate.set()
                assert await request is db
                init.assert_awaited_once()
                bootstrap.assert_awaited_once_with(db)

    asyncio.run(scenario())


def test_schema_failure_keeps_api_up_and_is_retried_after_cooldown(startup, monkeypatch):
    db, bootstrap = startup
    db.execute.side_effect = RuntimeError("synthetic schema failure")

    async def scenario():
        async with core.lifespan(core.app):
            await asyncio.sleep(0.01)
            assert routes._schema_ready is False
            bootstrap.assert_not_awaited()
            db.execute.side_effect = None
            attempts = db.execute.await_count
            with pytest.raises(HTTPException) as exc:
                await routes._ready_db()
            assert exc.value.status_code == 503
            assert db.execute.await_count == attempts
            monkeypatch.setattr(routes, "_schema_retry_at", 0.0)
            assert await routes._ready_db() is db
            assert routes._schema_ready is True

    asyncio.run(scenario())


def test_shutdown_cancels_unfinished_init(startup, monkeypatch):
    async def scenario():
        monkeypatch.setattr(routes, "init_attendance_tables", lambda _db: asyncio.Event().wait())
        async with asyncio.timeout(5):
            async with core.lifespan(core.app):
                await asyncio.sleep(0.01)
        assert routes._schema_ready is False

    asyncio.run(scenario())


def test_webhooks_get_503_until_boot_is_wired(monkeypatch):
    client = TestClient(core.app, raise_server_exceptions=False)  # no "with": lifespan is not needed here
    monkeypatch.setattr(core.api_state, "booting", True)
    for path in ("/webhook/amocrm", "/api/instagram/webhook", "/telephony/webhook/utel", "/payme"):
        response = client.post(path)
        assert (response.status_code, response.json()) == (503, {"detail": "starting"}), path
    assert "starting" not in client.get("/healthz").text
    monkeypatch.setattr(core.api_state, "booting", False)
    assert "starting" not in client.post("/payme").text
