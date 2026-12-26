"""Synthetic read-refusal, recovery and admission tests. No live CRM or userbot."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.services.core.crm.parallel import read_guard, runtime, watch
from src.services.core.crm.parallel.read_guard import BACKOFF_SECONDS, ReadsBlocked
from src.services.core.crm.parallel.store import Store

DENIED = "Hrana: Stream error: SQL read operations are forbidden. Reads are blocked. synthetic-private"
OK = [{"readable": 1}]


@pytest.fixture
def mirror(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(read_guard, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setenv("OISHA_CRM_PARALLEL_ENABLED", "1")
    monkeypatch.setenv("OISHA_CRM_PARALLEL_WRITEBACK", "1")
    pool = SimpleNamespace(execute=AsyncMock(return_value=OK), commit=AsyncMock())
    store = Store(pool)
    monkeypatch.setattr(runtime, "_store", store)
    monkeypatch.setattr(runtime, "_initialized", True)
    monkeypatch.setattr(runtime, "_wake", asyncio.Event())
    monkeypatch.setattr(runtime, "_delete_hints", set())
    monkeypatch.setattr(runtime, "_lock", asyncio.Lock())
    return clock, store, pool


@pytest.mark.asyncio
async def test_refusal_before_schema_init_prevents_webhook_storm_and_probes_once_on_recovery(mirror, monkeypatch):
    clock, store, pool = mirror
    monkeypatch.setattr(runtime, "_initialized", False)
    monkeypatch.setattr(store, "init", AsyncMock())
    pool.execute.side_effect = [ValueError(DENIED), OK]
    assert runtime.read_status() == "unknown"
    with pytest.raises(ReadsBlocked) as exc:
        await runtime.get_store()
    assert exc.value.headers["Retry-After"] == str(BACKOFF_SECONDS)
    assert runtime.read_status() == "blocked"
    clock[0] += BACKOFF_SECONDS - 1
    for _ in range(10):
        with pytest.raises(ReadsBlocked) as exc:
            await runtime.get_store()
        assert exc.value.headers["Retry-After"] == "1"
    store.init.assert_not_called()
    pool.execute.assert_awaited_once()
    clock[0] += 1
    stores = await asyncio.gather(*(runtime.get_store() for _ in range(12)))
    assert all(item is store for item in stores)
    assert pool.execute.await_count == 2
    store.init.assert_awaited_once()
    assert runtime.read_status() == "last_probe_ok"


@pytest.mark.asyncio
async def test_block_mid_operation_permits_finalization_but_write_cannot_clear_it(mirror):
    clock, store, pool = mirror
    pool.execute.side_effect = [OK, ValueError(DENIED), [], TimeoutError(), [], OK]
    assert await runtime.get_store() is store
    with pytest.raises(ReadsBlocked):
        await store.meta("sync")
    await store.release("synthetic")
    assert "DELETE FROM parallel_crm_lease" in pool.execute.await_args.args[0]
    assert runtime.read_status() == "blocked"
    for _ in range(2):
        clock[0] += BACKOFF_SECONDS
        with pytest.raises(ReadsBlocked):
            await runtime.get_store()
        with pytest.raises(ReadsBlocked):
            await runtime.get_store()
    assert pool.execute.await_count == 5
    clock[0] += BACKOFF_SECONDS
    assert await runtime.get_store() is store


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [ValueError("database is locked"), RuntimeError("UNIQUE constraint failed"),
                                   TimeoutError("read timeout")])
async def test_ordinary_failures_retain_their_original_type(mirror, error):
    _, store, pool = mirror
    pool.execute.side_effect = [OK, error]
    await runtime.get_store()
    with pytest.raises(type(error)) as caught:
        await store.meta("sync")
    assert caught.value is error
    assert runtime.read_status() == "last_probe_ok"


@pytest.mark.asyncio
async def test_worker_coalesces_wake_without_dropping_delete_hint(mirror, monkeypatch):
    clock, store, pool = mirror
    monkeypatch.setenv("OISHA_CRM_PARALLEL_WORKER", "1")
    pool.execute.side_effect = [ValueError(DENIED), OK]
    monitor = AsyncMock()
    monkeypatch.setattr(watch, "check", monitor)
    resumed = AsyncMock(side_effect=asyncio.CancelledError)
    monkeypatch.setattr(runtime, "run_once", resumed)

    async def pause(seconds):
        assert seconds == BACKOFF_SECONDS
        assert runtime.nudge({"leads": {"delete": []}})
        clock[0] += seconds

    monkeypatch.setattr(runtime.asyncio, "sleep", pause)
    with pytest.raises(asyncio.CancelledError):
        await runtime.worker(interval=60)
    monitor.assert_not_awaited()
    assert "leads" in runtime._delete_hints
    resumed.assert_awaited_once_with()
    assert pool.execute.await_count == 2


def test_registered_console_shows_private_503_without_bypassing_confirmation_or_replaying(mirror, monkeypatch):
    from src.api import security
    from src.api.rbac import Principal, Role
    from src.api.crm import lead_create as crm_lead_create
    from src.api.crm.routes import parallel_crm

    _, _, pool = mirror
    current = Principal("synthetic-owner", Role.OWNER, "session")
    monkeypatch.setattr(security, "authorize_connection", lambda request: current)
    monkeypatch.setattr(crm_lead_create, "_amocrm", Mock(side_effect=AssertionError("no publish")))
    app = FastAPI()
    app.include_router(parallel_crm.router)
    client = TestClient(app, headers={"X-Oisha-CRM": "1", "Origin": "http://testserver"})
    pool.execute.side_effect = [OK, ValueError(DENIED)]
    base = "/api/crm/parallel"
    body = {"phone": "+998000000001", "name": "Synthetic test"}
    for response in (
        client.post(base + "/leads", json={**body, "confirm_separate": True}),
        client.post(base + "/leads", json=body),
        client.post(base + "/phone-check", json=body),
        client.get(base + "/snapshot"),
        client.post(base + "/sync"),
    ):
        assert response.status_code == 503
        assert response.headers["X-Oisha-CRM-Reads"] == "blocked"
        assert response.headers["Cache-Control"] == "no-store"
        assert "synthetic-private" not in response.text
        assert "bloklangan" in response.json()["detail"]
    assert pool.execute.await_count == 2
    assert not runtime._wake.is_set()
    crm_lead_create._amocrm.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("writable", [False, True])
async def test_external_intake_still_requires_a_confirmed_atomic_reservation(mirror, monkeypatch, writable):
    from src.services.core.crm.parallel import intake

    _, store, pool = mirror
    with pytest.raises(ReadsBlocked):
        store.reads.observe_error(ValueError(DENIED))
    create = AsyncMock(return_value=55)
    readback = AsyncMock(return_value={"id": 55})
    monkeypatch.setattr(intake.AmoRemote, "lead", readback)
    payload = {"name": "Synthetic test"}
    with pytest.raises(ReadsBlocked):
        await intake.accept(None, payload, create, manual=True)
    pool.execute.assert_not_called()
    if writable:
        pool.execute.side_effect = [[{"fingerprint": "synthetic"}], [], []]
        assert await intake.accept(None, payload, create) == 55
        create.assert_awaited_once()
        readback.assert_awaited_once_with(55)
        assert "UPDATE parallel_crm_intake" in pool.execute.await_args.args[0]
        assert pool.execute.await_args.args[1][0] == "verified"
    else:
        pool.execute.side_effect = ValueError(DENIED)
        with pytest.raises(ReadsBlocked):
            await intake.accept(None, payload, create)
        create.assert_not_awaited()
        readback.assert_not_awaited()
    assert "INSERT INTO parallel_crm_intake" in pool.execute.await_args_list[0].args[0]
    assert runtime.read_status() == "blocked"
