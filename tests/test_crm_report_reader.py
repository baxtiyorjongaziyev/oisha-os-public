"""Synthetic report scans. No live amoCRM, Telegram or scheduled jobs."""
import asyncio
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

import pytest

from scripts import crm_mirror_daily_report as daily
from scripts import crm_mirror_reconcile as cli
from src.services.core.crm.parallel import reconcile, runtime, storage
from src.services.core.crm.parallel.remote import AmoRemote, RemoteUnavailable
from tests.test_parallel_crm_reconcile import item, store as store

pytestmark = pytest.mark.asyncio


class Clock:
    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def __call__(self):
        return self.now

    async def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


def response(status=200, retry=None, rows=None, more=False):
    body = {"_embedded": {"contacts": rows or []}}
    if more:
        body["_links"] = {"next": {"href": "https://example.invalid/synthetic"}}
    return SimpleNamespace(status_code=status, json=lambda: body, headers=(
        {"Retry-After": retry} if retry is not None else {}
    ))


def source(*responses):
    client = Mock(base_url="https://example.invalid")
    client._request_with_auth = AsyncMock(side_effect=responses)
    return AmoRemote(client)


def reader(remote, clock, budget=720):
    from src.services.core.crm.parallel.report_reader import ReportReader

    return ReportReader(remote, clock=clock, sleep=clock.sleep, budget=budget)


async def test_scheduled_and_cli_report_are_paced_across_collections(store, monkeypatch):
    await store.set_meta("account", {"id": 42})
    account = response()
    account.json = lambda: {"id": 42}
    remote = source(account, response(204), response(429), response(204))
    writes_before = store.pool.conn.total_changes
    monkeypatch.setattr(runtime, "get_remote", lambda: remote)
    monkeypatch.setattr(storage, "open_store", lambda: store)
    from src.services.core.crm.parallel import report_reader

    clock = Clock()
    original = report_reader.ReportReader
    monkeypatch.setattr(report_reader, "ReportReader", lambda api: original(api, clock=clock, sleep=clock.sleep))
    report = await cli._run(["users", "contacts"])
    assert report["ok"] and daily._run is cli._run
    assert clock.sleeps == pytest.approx([1.15, 1.15, 45])
    assert remote.client._request_with_auth.await_count == 4
    assert store.pool.conn.total_changes == writes_before


async def test_throttle_retries_same_page_with_same_bounds_and_keeps_prior_rows(store):
    clock = Clock()
    await store.upsert("contacts", item(1), 1)
    await store.upsert("contacts", item(2), 1)
    remote = source(response(rows=[item(1)], more=True), response(429, "7"), response(rows=[item(2)]))
    proxy = reader(remote, clock)
    report = await reconcile.reconcile(store, proxy, kinds=["contacts"])
    assert report["ok"] and report["kinds"]["contacts"]["source"] == 2
    calls = remote.client._request_with_auth.await_args_list
    assert len(calls) == 3 and calls[1] == calls[2]
    assert [c.kwargs["params"]["page"] for c in calls] == [1, 2, 2]
    assert clock.sleeps == pytest.approx([1.15, 7])


@pytest.mark.parametrize("header", ["0", "2", "70", None, "date"])
async def test_delay_guidance_never_accelerates_a_retry(header, monkeypatch):
    clock = Clock()
    if header == "date":
        from src.services.core.crm.parallel import remote as adapter

        now = datetime(2026, 12, 20, 5, 0, tzinfo=timezone.utc)
        monkeypatch.setattr(adapter, "time", SimpleNamespace(time=now.timestamp))
        header = format_datetime(now + timedelta(seconds=70), usegmt=True)
    remote = source(response(429, header), response(204))
    assert await reader(remote, clock).page("contacts", 1, 0, 99) == ([], False)
    assert len(clock.sleeps) == 1
    if header and header.endswith("GMT"):
        assert clock.now == 70
    else:
        assert clock.now == max(1.15, 45 if header is None else int(header))


@pytest.mark.parametrize("header", ["999", "900000000000000000000000", "-4", "private header", "1.5"])
async def test_invalid_or_over_budget_wait_stops_remaining_requests(store, header):
    clock = Clock()
    remote = source(response(429, header))
    result = await reconcile.reconcile(store, reader(remote, clock), kinds=["contacts", "tasks"])
    assert not result["ok"] and not clock.sleeps and remote.client._request_with_auth.await_count == 1
    assert all(r["error"] == "amocrm_http_429" and not r["complete"] for r in result["kinds"].values())
    assert "private" not in str(result)
    text = daily.format_plain(result)
    assert "chekladi" in text and "Hammasi joyida" not in text and "429" not in text


async def test_one_cooldown_per_report_even_across_kinds(store):
    clock = Clock()
    remote = source(response(429), response(204), response(429), response(204))
    report = await reconcile.reconcile(store, reader(remote, clock), kinds=["contacts", "leads", "users"])
    assert report["kinds"]["contacts"]["complete"] and not report["ok"]
    assert all(report["kinds"][k]["error"] == "amocrm_http_429" for k in ("leads", "users"))
    assert remote.client._request_with_auth.await_count == 3
    assert clock.sleeps == pytest.approx([45, 1.15])


async def test_budget_preserves_completed_kinds_without_comparing_partial_page(store):
    clock = Clock()
    remote = source(response(204), response(rows=[item(1)], more=True), response(204))
    report = await reconcile.reconcile(store, reader(remote, clock, 2), kinds=["users", "contacts", "leads"])
    assert report["kinds"]["users"]["complete"]
    assert not report["ok"] and remote.client._request_with_auth.await_count == 2
    for name in ("contacts", "leads"):
        assert report["kinds"][name] == {"stage": "remote", "error": "report_time_limit", "complete": False}
    text = daily.format_plain(report)
    assert "vaqt" in text and "Hammasi joyida" not in text


async def test_account_throttle_does_not_start_collection_scan(store, monkeypatch):
    remote = source(response(429, "9999"))
    await store.set_meta("account", {"id": 42})
    monkeypatch.setattr(runtime, "get_remote", lambda: remote)
    monkeypatch.setattr(storage, "open_store", lambda: store)
    report = await cli._run(["contacts"])
    assert report["error"] == "amocrm_http_429" and not report["kinds"] and not report["ok"]
    assert remote.client._request_with_auth.await_count == 1
    assert "chekladi" in daily.format_plain(report)


async def test_no_replay_for_writes_or_unauthorized_request():
    remote = source(response(429, "8"), response(429), response(403))
    for method in ("patch", "post"):
        with pytest.raises(RemoteUnavailable, match="amocrm_http_429"):
            await remote.request(method, "/api/v4/leads")
    clock = Clock()
    with pytest.raises(RemoteUnavailable, match="amocrm_http_403"):
        await reader(remote, clock).page("contacts", 1, 0, 99)
    assert not clock.sleeps and remote.client._request_with_auth.await_count == 3


async def test_cancel_during_cooldown_does_not_repeat_request():
    clock = Clock()
    remote = source(response(429, "7"), response(204))
    clock.sleep = AsyncMock(side_effect=asyncio.CancelledError)
    with pytest.raises(asyncio.CancelledError):
        await reader(remote, clock).page("contacts", 1, 0, 99)
    assert remote.client._request_with_auth.await_count == 1
    assert clock.sleep.await_args_list == [call(7)]


async def test_timeout_during_a_get_stops_further_kinds(store):
    clock = Clock()
    remote = source()
    waiting = asyncio.Event()

    async def slow(*args, **kwargs):
        await waiting.wait()

    remote.client._request_with_auth.side_effect = slow
    result = await reconcile.reconcile(store, reader(remote, clock, 0.02), kinds=["leads", "users"])
    assert remote.client._request_with_auth.await_count == 1
    assert not result["ok"] and not clock.sleeps
    assert all(row["error"] == "report_time_limit" and not row["complete"] for row in result["kinds"].values())


async def test_account_recovers_before_any_pages_and_still_rejects_mismatch(store):
    clock = Clock()
    account = response()
    account.json = lambda: {"id": 17}
    await store.set_meta("account", {"id": 42})
    remote = source(response(429, "3"), account)
    result = await reconcile.reconcile(store, reader(remote, clock), kinds=["leads"])
    assert result["error"] == "account_mismatch" and not result["kinds"]
    assert remote.client._request_with_auth.await_count == 2 and clock.sleeps == [3]
    assert all(call.args[1].endswith("/api/v4/account") for call in remote.client._request_with_auth.await_args_list)


async def test_same_scan_boundary_after_429_and_no_partial_rows_on_second_429(store):
    clock = Clock()
    remote = SimpleNamespace(page=AsyncMock(side_effect=[
        ([item(1)], True), RemoteUnavailable("amocrm_http_429"), RemoteUnavailable("amocrm_http_429"),
    ]))
    result = await reconcile.reconcile(store, reader(remote, clock), kinds=["contacts", "users"], clock=lambda: 77)
    assert [c.args for c in remote.page.await_args_list] == [("contacts", p, 0, 77) for p in (1, 2, 2)]
    assert clock.sleeps == pytest.approx([1.15, 45])
    assert all(not r["complete"] and "source" not in r for r in result["kinds"].values())
