"""amoCRM webhook wakes the read-only mirror. Synthetic payloads only."""
import asyncio

import pytest

from src.services.core.crm.parallel import runtime


@pytest.fixture
def mirror_on(monkeypatch):
    monkeypatch.setenv("OISHA_CRM_PARALLEL_ENABLED", "1")
    monkeypatch.delenv("OISHA_CRM_PARALLEL_WORKER", raising=False)
    # A fresh event per test: an asyncio.Event binds to the loop that waits on it.
    monkeypatch.setattr(runtime, "_wake", asyncio.Event())


def test_nudge_wakes_only_for_crm_entities(mirror_on):
    assert runtime.nudge({"leads[status][0][id]": "101"}) is True
    assert runtime._wake.is_set()
    runtime._wake.clear()
    assert runtime.nudge({"notes[add][0][element_id]": "101"}) is True
    runtime._wake.clear()
    assert runtime.nudge({"account[id]": "1", "unsorted[add][0][uid]": "x"}) is True
    runtime._wake.clear()
    assert runtime.nudge({"account[id]": "1"}) is False
    assert runtime.nudge("not a dict") is False
    assert not runtime._wake.is_set()


def test_nudge_does_nothing_while_mirror_is_off(monkeypatch):
    monkeypatch.setenv("OISHA_CRM_PARALLEL_ENABLED", "0")
    monkeypatch.setattr(runtime, "_wake", asyncio.Event())
    assert runtime.nudge({"leads[update][0][id]": "101"}) is False
    assert not runtime._wake.is_set()


def test_wake_delay_is_bounded(monkeypatch):
    monkeypatch.delenv("OISHA_CRM_PARALLEL_WAKE_DELAY_SEC", raising=False)
    assert runtime.wake_delay_seconds() == 10
    monkeypatch.setenv("OISHA_CRM_PARALLEL_WAKE_DELAY_SEC", "0")
    assert runtime.wake_delay_seconds() == 1
    monkeypatch.setenv("OISHA_CRM_PARALLEL_WAKE_DELAY_SEC", "9999")
    assert runtime.wake_delay_seconds() == 120


@pytest.mark.asyncio
async def test_event_during_a_pull_is_not_lost(mirror_on, monkeypatch):
    runs = []

    async def fake_store():
        return None

    async def fake_run():
        runs.append(1)
        if len(runs) == 1:
            runtime.wake()  # a webhook lands while the first pull runs
        await asyncio.sleep(0)

    monkeypatch.setattr(runtime, "get_store", fake_store)
    monkeypatch.setattr(runtime, "run_once", fake_run)
    task = asyncio.create_task(runtime.worker(interval=3600, delay=0))
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert len(runs) == 2  # woken run, then idle until the long interval


def test_amocrm_webhook_route_nudges_mirror(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from src.api.routes import amocrm_integration as amo

    seen = []
    monkeypatch.setattr(runtime, "nudge", lambda data: seen.append(data) or True)
    monkeypatch.setattr(amo, "_is_authorized_amocrm_webhook", lambda request: True)

    async def no_process(data):
        return None
    monkeypatch.setattr(amo, "_process_amocrm_event", no_process)
    app = FastAPI()
    app.include_router(amo.router)
    response = TestClient(app).post("/webhook/amocrm", data={"leads[update][0][id]": "101"})
    assert response.status_code == 200
    assert seen == [{"leads[update][0][id]": "101"}]


def test_deletion_hints_store_only_known_kinds(mirror_on, monkeypatch):
    hints = set()
    monkeypatch.setattr(runtime, "_delete_hints", hints)
    runtime.nudge({"task[delete][0][id]": "synthetic", "contacts": {"delete": []},
                   "leads[update][0][id]": "delete", "unsorted[delete]": "synthetic"})
    assert hints == {"tasks", "contacts"}


@pytest.mark.asyncio
@pytest.mark.parametrize("body, status", [
    ([], 400), ({}, 400), (ValueError("synthetic-private"), 400),
    (TimeoutError("synthetic-private"), 503),
])
async def test_failed_webhook_is_not_acknowledged(monkeypatch, caplog, body, status):
    from src.api.routes import amocrm_integration as route

    class Request:
        headers = {"content-type": "application/json"}

        async def json(self):
            if isinstance(body, Exception):
                raise body
            return body

    monkeypatch.setattr(route, "_is_authorized_amocrm_webhook", lambda request: True)
    response = await route.amocrm_webhook(Request())
    assert response.status_code == status
    assert "synthetic-private" not in caplog.text
    assert b"synthetic-private" not in response.body
    if status == 503:
        assert "read: TimeoutError" in caplog.text


@pytest.mark.asyncio
async def test_valid_form_still_queues_one_event(monkeypatch, mirror_on):
    from src.api.routes import amocrm_integration as route

    payload = {"leads[status][0][id]": "101"}
    received = []

    class Request:
        headers = {}

        async def form(self):
            return payload

    async def capture(event):
        received.append(event)

    monkeypatch.setattr(route, "_is_authorized_amocrm_webhook", lambda request: True)
    monkeypatch.setattr(route, "_process_amocrm_event", capture)
    assert (await route.amocrm_webhook(Request()))["status"] == "ok"
    await asyncio.sleep(0)
    assert received == [payload]
    assert runtime._wake.is_set()


@pytest.mark.asyncio
@pytest.mark.parametrize("signed", [True, False])
async def test_disconnect_never_replays_a_partial_event(monkeypatch, mirror_on, signed):
    from unittest.mock import AsyncMock
    from src.api.routes import amocrm_integration as route

    class Request:
        headers = {}
        query_params = {"token": "synthetic"}

        async def form(self):
            raise route.ClientDisconnect()

    process = AsyncMock()
    monkeypatch.setattr(route, "_process_amocrm_event", process)
    monkeypatch.setattr(route, "_amocrm_webhook_secret_configured",
                        lambda: "synthetic" if signed else None)
    monkeypatch.setattr(runtime, "_disconnect_retry_at", 0.0)
    assert (await route.amocrm_webhook(Request())).status_code == 503
    assert runtime._wake.is_set() is signed
    runtime._wake.clear()
    assert (await route.amocrm_webhook(Request())).status_code == 503
    assert not runtime._wake.is_set()
    process.assert_not_called()


def test_disconnect_recovery_respects_worker_and_pending_wake(monkeypatch, mirror_on):
    monkeypatch.setattr(runtime, "_disconnect_retry_at", 0.0)
    monkeypatch.setenv("OISHA_CRM_PARALLEL_WORKER", "0")
    assert not runtime.wake_after_disconnect()
    monkeypatch.setenv("OISHA_CRM_PARALLEL_WORKER", "1")
    runtime.wake()
    assert not runtime.wake_after_disconnect()
    runtime._wake.clear()
    assert runtime.wake_after_disconnect()


@pytest.mark.parametrize("result", [
    {"state": "partial", "outbox_errors": 1, "pending_scans": ["notes"]},
    {"state": "partial", "untrusted_scans": ["notes"], "pending_scans": ["tasks"]},
    {"state": "partial"}, {"state": "unavailable"}, {"state": "busy"}, None,
])
def test_no_accelerated_retry_after_failures(result):
    assert not runtime._resume_scan(result, True)


@pytest.mark.asyncio
async def test_worker_resumes_read_only_then_catches_up_once(mirror_on, monkeypatch):
    from unittest.mock import AsyncMock
    from src.services.core.crm.parallel import watch

    calls, waits = [], []

    async def run(*, pull_only=False):
        calls.append(pull_only)
        if len(calls) == 1:
            return {"state": "partial", "pending_scans": ["notes"]}
        return {"state": "ready"}

    async def wait(awaitable, timeout):
        awaitable.close()
        waits.append(timeout)
        if len(waits) == 3:
            raise asyncio.CancelledError
        raise TimeoutError

    monkeypatch.setattr(runtime, "get_store", AsyncMock(return_value=None))
    monkeypatch.setattr(runtime, "run_once", run)
    monkeypatch.setattr(watch, "check", AsyncMock())
    monkeypatch.setattr(asyncio, "wait_for", wait)
    with pytest.raises(asyncio.CancelledError):
        await runtime.worker(interval=900)
    assert calls == [False, True, True]
    assert waits[:2] == [60, 60]
    assert 890 < waits[2] <= 900


@pytest.mark.asyncio
@pytest.mark.parametrize("error,stage,failures,extra", [
    ("database_connection", "leads", 0, True),
    ("database_pool", "bind", 0, True),
    ("network_timeout", "notes", 0, True),
    ("amocrm_http_503", "contacts", 0, True),
    ("amocrm_http_401", "bind", 0, False),
    ("amocrm_http_403", "bind", 0, False),
    ("amocrm_http_429", "tasks", 0, False),
    ("amocrm_invalid_collection", "notes", 0, False),
    ("runtime_error", "leads", 0, False),
    ("database_pool", "outbox", 0, False),
    ("amocrm_http_503", "notes", 1, False),
])
async def test_one_inbound_attempt_for_transient_failure_only(mirror_on, monkeypatch, error, stage, failures, extra):
    from unittest.mock import AsyncMock
    from src.services.core.crm.parallel import watch
    waits = []
    run = AsyncMock(return_value={"state": "unavailable", "error": error,
                                  "stage": stage, "outbox_errors": failures})

    async def wait(awaitable, timeout):
        awaitable.close()
        waits.append(timeout)
        if len(waits) == 2 or timeout > 60:
            raise asyncio.CancelledError
        raise TimeoutError

    monkeypatch.setattr(runtime, "get_store", AsyncMock(return_value=None))
    monkeypatch.setattr(runtime, "run_once", run)
    monkeypatch.setattr(watch, "check", AsyncMock())
    monkeypatch.setattr(asyncio, "wait_for", wait)
    with pytest.raises(asyncio.CancelledError):
        await runtime.worker(interval=900)
    assert [call.kwargs.get("pull_only", False) for call in run.await_args_list] == (
        [False, True] if extra else [False])
    assert waits[:-1] == ([60] if extra else [])
    assert 890 < waits[-1] <= 900


@pytest.mark.asyncio
@pytest.mark.parametrize("interval", [60, 900])
async def test_recovery_yields_to_normal_tick_or_new_event(mirror_on, monkeypatch, interval):
    from unittest.mock import AsyncMock
    from src.services.core.crm.parallel import watch
    waits = []
    run = AsyncMock(side_effect=[
        {"state": "unavailable", "stage": "bind", "error": "network_connection", "outbox_errors": 0},
        {"state": "ready"},
    ])

    async def wait(awaitable, timeout):
        awaitable.close()
        waits.append(timeout)
        if len(waits) == 2:
            raise asyncio.CancelledError
        if interval == 60:
            raise TimeoutError
        runtime.wake()

    monkeypatch.setattr(runtime, "get_store", AsyncMock(return_value=None))
    monkeypatch.setattr(runtime, "run_once", run)
    monkeypatch.setattr(watch, "check", AsyncMock())
    monkeypatch.setattr(asyncio, "wait_for", wait)
    with pytest.raises(asyncio.CancelledError):
        await runtime.worker(interval=interval, delay=0)
    assert 59 < waits[0] <= 60
    assert all(not call.kwargs.get("pull_only") for call in run.await_args_list)
