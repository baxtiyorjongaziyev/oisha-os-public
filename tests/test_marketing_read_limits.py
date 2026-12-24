"""Synthetic CRM responses only. No customer records or external events."""
import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import requests

from src.services.core.marketing import attribution_store as store, attribution_sync as sync, tez_sync
from src.services.core.marketing.marketing_reads import MarketingReads, ReadPaused, retry_seconds


def reply(status=200, **payload):
    return SimpleNamespace(status_code=status, json=lambda: payload, headers={})


@pytest.fixture
def fake(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "_DB_PATH", tmp_path / "synthetic.db")
    monkeypatch.setattr(sync, "_notify_capi", AsyncMock(return_value=True))
    return SimpleNamespace(base_url="https://synthetic.invalid", _request_with_auth=AsyncMock())


def seed(count):
    for key in range(1, count + 1):
        store.save_attribution(str(key), key, "", "", "", "", "2026-12-19")


@pytest.mark.asyncio
async def test_three_queries_cover_117_open_leads_then_skip_recent_rows(fake):
    seed(117)

    async def batch(fn, url, **kwargs):
        assert fn is requests.get and url.endswith("/leads")
        ids = [v for k, v in kwargs["params"] if k == "filter[id][]"]
        return reply(_embedded={"leads": [{"id": i, "price": 7, "status_id": 111} for i in reversed(ids)]})

    fake._request_with_auth.side_effect = batch
    read = MarketingReads(fake)
    result = await sync.sync_attribution_revenue(read, days=10000, fresh_seconds=900)
    assert (result.checked, result.updated, result.failed) == (117, 117, 0)
    assert fake._request_with_auth.await_count == 3
    assert (await sync.sync_attribution_revenue(read, days=10000, fresh_seconds=900)).checked == 0
    assert sync._notify_capi.await_count == 117
    assert len(store.pending_revenue_sync(days=10000)) == 117


@pytest.mark.asyncio
async def test_429_retries_only_failed_read(fake, monkeypatch):
    seed(1)
    first = reply(429)
    first.headers = {"Retry-After": "120"}
    fake._request_with_auth.side_effect = [first, reply(_embedded={"leads": [{"id": 1, "status_id": 142}]})]
    waits = AsyncMock()
    monkeypatch.setattr(MarketingReads, "_wait", waits)
    result = await sync.sync_attribution_revenue(MarketingReads(fake), days=10000)
    assert result.updated == 1
    assert fake._request_with_auth.await_count == 2
    sync._notify_capi.assert_awaited_once()
    assert any(call.args[0] >= 119 for call in waits.await_args_list)


@pytest.mark.asyncio
async def test_foreign_id_does_not_trigger_attribution_or_conversion(fake):
    seed(1)
    fake._request_with_auth.return_value = reply(_embedded={"leads": [{"id": 777, "status_id": 142}]})
    with pytest.raises(ReadPaused):
        await sync.sync_attribution_revenue(MarketingReads(fake), days=10000)
    assert len(store.pending_revenue_sync(days=10000)) == 1
    sync._notify_capi.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("where", ["user", "events", "lead"])
async def test_denial_never_completes_a_sale_or_continues_batch(fake, where):
    seed(2)
    lead = {"id": 1, "status_id": 142, "responsible_user_id": 4, "created_at": int(time.time())}
    sequence = [reply(_embedded={"leads": [lead]}), reply(id=4, name="synthetic")]
    fake._request_with_auth.side_effect = sequence[:{"lead": 0, "user": 1, "events": 2}[where]] + [reply(401)]
    with pytest.raises(ReadPaused):
        await sync.sync_attribution_revenue(MarketingReads(fake), days=10000)
    assert len(store.pending_revenue_sync(days=10000)) == 2
    sync._notify_capi.assert_not_awaited()


@pytest.mark.asyncio
async def test_persistent_429_suspends_following_process_and_tez_contacts(fake, monkeypatch):
    fake._request_with_auth.return_value = reply(429)
    monkeypatch.setattr(MarketingReads, "_wait", AsyncMock())
    for _ in range(2):
        with pytest.raises(ReadPaused):
            await tez_sync.fetch(MarketingReads(fake), "contacts/9")
    assert fake._request_with_auth.await_count == 3


def test_backlog_precedes_recent_and_null_dates_are_not_lost(fake):
    seed(3)
    store.update_revenue("1", 10, None, "2000-01-01")
    store.update_revenue("2", 10, None, "invalid")
    assert {r["lead_id"] for r in store.pending_revenue_sync(10000, 2, 30)} == {2, 3}


def test_retry_after_values():
    assert retry_seconds("bad", 1) >= 30
    assert retry_seconds("180", 1) >= 180
    assert retry_seconds("Sun, 20 Dec 2099 00:00:00 GMT", 2) > 3600


@pytest.mark.asyncio
async def test_missing_batch_member_needs_exact_singleton(fake):
    seed(2)
    fake._request_with_auth.side_effect = [
        reply(_embedded={"leads": [{"id": 1, "status_id": 111}]}),
        reply(id=777, status_id=142),
    ]
    result = await sync.sync_attribution_revenue(MarketingReads(fake), days=10000)
    assert result.checked == 2 and result.updated == result.failed == 1
    sync._notify_capi.assert_awaited_once_with(1, 111, None, "1")
    assert [r["lead_id"] for r in store.pending_revenue_sync(10000, 2, 900)] == [2]


@pytest.mark.asyncio
async def test_scheduler_never_runs_outcomes_after_a_blocked_revenue_read(fake, monkeypatch):
    from src.schedulers import marketing_attribution_scheduler as scheduler
    from src.services.core.instagram import leadgen_router

    seed(1)
    with store._connection() as db:
        db.execute("UPDATE lead_attribution SET created_at=datetime('now')")
    fake._request_with_auth.return_value = reply(429)
    monkeypatch.setattr(MarketingReads, "_wait", AsyncMock())
    monkeypatch.setattr(leadgen_router, "_amocrm_instance", lambda: fake)
    outcomes = AsyncMock()
    monkeypatch.setattr(tez_sync, "sync", outcomes)
    await scheduler._sync_crm()
    outcomes.assert_not_awaited()
    sync._notify_capi.assert_not_awaited()
    assert fake._request_with_auth.await_count == 3


@pytest.mark.asyncio
async def test_shutdown_during_cooldown_prevents_another_read(fake):
    from src.bootstrap.orchestration.drain import _drain_tasks
    started = asyncio.Event()

    async def throttled(*args, **kwargs):
        started.set()
        return reply(429)

    fake._request_with_auth.side_effect = throttled
    task = asyncio.create_task(
        tez_sync.fetch(MarketingReads(fake), "account"), name="marketing_attribution_loop",
    )
    try:
        await asyncio.wait_for(started.wait(), 3)
        assert not await _drain_tasks([task], 3)
        assert task.cancelled()
        assert fake._request_with_auth.await_count == 1
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [200, 429])
async def test_empty_batches_and_long_cooldowns_do_not_amplify_reads(fake, status, monkeypatch):
    seed(5)
    response = reply(status)
    response.headers = {"Retry-After": "3600"}
    fake._request_with_auth.return_value = response
    monkeypatch.setattr(MarketingReads, "_wait", AsyncMock())
    with pytest.raises(ReadPaused):
        await sync.sync_attribution_revenue(MarketingReads(fake), days=10000)
    assert fake._request_with_auth.await_count == 1
    sync._notify_capi.assert_not_awaited()


@pytest.mark.asyncio
async def test_empty_first_page_does_not_block_next_forty_or_trigger_individual_reads(fake):
    seed(41)
    last = store.pending_revenue_sync(10000)[-1]["lead_id"]
    fake._request_with_auth.side_effect = [
        reply(204), reply(_embedded={"leads": [{"id": last, "status_id": 111}]}),
    ]
    result = await sync.sync_attribution_revenue(MarketingReads(fake), days=10000)
    assert (result.checked, result.updated, result.failed) == (41, 1, 40)
    assert fake._request_with_auth.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("renewed,second", [(True, 200), (True, 401), (False, 200)])
async def test_401_renews_at_most_once_without_replaying_a_delivery(fake, monkeypatch, renewed, second):
    from unittest.mock import Mock

    seed(1)
    fake.refresh_token = Mock(return_value=renewed)
    fake._request_with_auth.side_effect = [
        reply(401), reply(second, _embedded={"leads": [{"id": 1, "status_id": 142}]}),
    ]
    monkeypatch.setattr(MarketingReads, "_wait", AsyncMock())
    read = MarketingReads(fake)
    if renewed and second == 200:
        assert (await sync.sync_attribution_revenue(read, days=10000)).updated == 1
        sync._notify_capi.assert_awaited_once()
    else:
        with pytest.raises(ReadPaused):
            await sync.sync_attribution_revenue(read, days=10000)
        sync._notify_capi.assert_not_awaited()
    assert read.requests == 1 + int(renewed)
    fake.refresh_token.assert_called_once_with()


@pytest.mark.asyncio
async def test_two_hundred_missing_leads_rotate_without_fabricating_revenue_sync(fake, monkeypatch):
    seed(201)
    untouched = store.pending_revenue_sync(10000, 201)[-1]["lead_id"]
    monkeypatch.setattr(MarketingReads, "_wait", AsyncMock())
    fake._request_with_auth.side_effect = [reply(204)] * 5 + [
        reply(_embedded={"leads": [{"id": untouched, "status_id": 111}]}),
    ]
    first = await sync.sync_attribution_revenue(MarketingReads(fake), days=10000)
    assert first.failed == first.checked == 200
    assert store.pending_revenue_sync(10000, 1)[0]["lead_id"] == untouched
    with store._connection() as db:
        assert db.execute("SELECT count(revenue_synced_at) FROM lead_attribution").fetchone()[0] == 0
    second = await sync.sync_attribution_revenue(MarketingReads(fake), days=10000, limit=1)
    assert second.updated == second.checked == 1
    sync._notify_capi.assert_awaited_once()


def test_clock_rounding_does_not_reschedule_fresh_rows_or_hide_large_clock_skew(fake):
    seed(2)
    with store._connection() as db:
        db.execute("UPDATE lead_attribution SET revenue_synced_at=strftime('%Y-%m-%dT%H:%M:%fZ', 'now', "
                   "CASE lead_id WHEN 1 THEN '+0.5 seconds' ELSE '+1 day' END)")
    assert [r["lead_id"] for r in store.pending_revenue_sync(10000, 2, 900)] == [2]
