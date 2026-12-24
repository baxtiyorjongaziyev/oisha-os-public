"""Probe a synthetic database without contacting the remote provider."""
from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import aiosqlite
import pytest

from src.api.routes import health
from src.services.core.crm.parallel import runtime


@pytest.fixture
def backend(monkeypatch):
    expected = SimpleNamespace(TURSO_DATABASE_URL="https://db.invalid", TURSO_AUTH_TOKEN="synthetic")
    monkeypatch.setattr(health, "settings", expected)
    db = SimpleNamespace(get_connection=AsyncMock())
    monkeypatch.setattr(health.api_state, "db_instance", db)
    return expected, db


@pytest.mark.asyncio
@pytest.mark.parametrize("strict", ["0", "1"])
async def test_real_sqlite_fallback_is_not_a_successful_remote_read(backend, monkeypatch, strict):
    _, db = backend
    monkeypatch.setenv("READYZ_STRICT_DEPS", strict)
    async with aiosqlite.connect(":memory:") as local:
        db.get_connection.return_value = local
        result, problem = await health._probe_database()
    assert (result, problem) == ("sqlite_fallback", "database_sqlite_fallback")
    response = health._build_readiness_response({"database": result}, [problem], datetime.now(UTC))
    body = json.loads(response.body)
    assert response.status_code == 200 and body["status"] == "degraded"
    assert body["degraded"] == [problem] and not body["blocking"]
    assert "db.invalid" not in response.body.decode() and "synthetic" not in response.body.decode()
    db.get_connection.assert_awaited_once_with()


@pytest.mark.asyncio
@pytest.mark.parametrize("missing", ["TURSO_DATABASE_URL", "TURSO_AUTH_TOKEN"])
async def test_deliberate_local_mode_is_healthy(backend, missing):
    expected, db = backend
    setattr(expected, missing, "")
    async with aiosqlite.connect(":memory:") as local:
        db.get_connection.return_value = local
        assert await health._probe_database() == ("ok", None)


@pytest.mark.asyncio
async def test_failure_on_fallback_remains_blocking(backend):
    _, db = backend
    async with aiosqlite.connect(":memory:") as local:
        db.get_connection.return_value = local
    result, problem = await health._probe_database()
    assert problem == "database_unavailable"
    readiness = health._build_readiness_response({"database": result}, [problem], datetime.now(UTC))
    assert readiness.status_code == 503
    db.get_connection.side_effect = asyncio.TimeoutError
    assert await health._probe_database() == ("timeout", "database_timeout")


@pytest.mark.asyncio
async def test_mirror_and_application_have_independent_read_statuses(backend, monkeypatch):
    _, db = backend
    monkeypatch.setattr(health, "add_meta_health", lambda *args, **kwargs: None)
    monkeypatch.setattr(health, "_probe_userbot", AsyncMock(return_value=("ok", None)))
    monkeypatch.setattr(health, "_probe_amocrm", AsyncMock(return_value=("ok", None, None)))
    monkeypatch.setattr(runtime, "read_status", lambda: "last_probe_ok")
    monkeypatch.setattr(runtime, "storage_status", lambda: "local_mirror")
    async with aiosqlite.connect(":memory:") as local:
        db.get_connection.return_value = local
        body = json.loads((await health.production_readiness_probe()).body)
        assert body["checks"]["oisha_crm_reads"] == "last_probe_ok"
        assert body["checks"]["oisha_crm_storage"] == "local_mirror"
        assert "database_sqlite_fallback" in body["degraded"]
        assert "crm_reads_blocked" not in body["problems"]

        monkeypatch.setattr(runtime, "read_status", lambda: "blocked")
        body = json.loads((await health.production_readiness_probe()).body)
        assert {"database_sqlite_fallback", "crm_reads_blocked"} <= set(body["degraded"])

    db.get_connection.return_value = SimpleNamespace(execute=AsyncMock())
    body = json.loads((await health.production_readiness_probe()).body)
    assert body["checks"]["database"] == "ok"
    assert "database_sqlite_fallback" not in body["problems"]
    assert "crm_reads_blocked" in body["degraded"]
    db.get_connection.return_value.execute.assert_awaited_once_with("SELECT 1")


def test_mirror_backend_telemetry_never_initializes_or_queries_storage(monkeypatch, tmp_path):
    from src.database_pool import db_pool

    def unexpected():
        raise AssertionError("A status read cannot open storage")

    monkeypatch.setattr(runtime, "open_store", unexpected)
    monkeypatch.setattr(runtime, "_store", None)
    monkeypatch.setenv("OISHA_CRM_PARALLEL_ENABLED", "1")
    assert runtime.storage_status() == "unknown"
    monkeypatch.setattr(runtime, "_store", SimpleNamespace(pool=object()))
    assert runtime.storage_status() == "unknown"
    monkeypatch.setattr(runtime, "_store", SimpleNamespace(pool=db_pool))
    assert runtime.storage_status() == "shared_pool"
    path = tmp_path / "empty.synthetic"
    path.touch()
    monkeypatch.setattr(runtime, "_store", SimpleNamespace(pool=runtime.SQLiteMirror(path)))
    assert runtime.storage_status() == "local_mirror"
    assert not path.read_bytes()
    monkeypatch.setenv("OISHA_CRM_PARALLEL_ENABLED", "0")
    assert runtime.storage_status() == "disabled"
