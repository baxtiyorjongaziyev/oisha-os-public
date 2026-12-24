"""Synthetic quota checkpoints. No network or production ledger."""
import asyncio
from unittest.mock import AsyncMock

import pytest
import requests

from src.services.core.instagram import leadgen_capi as capi
from src.services.core.instagram import leadgen_capi_outbox as outbox
from src.services.core.instagram import leadgen_delivery as delivery
from src.services.core.instagram import leadgen_receipts as receipts
from src.services.core.marketing import meta_capi as sender
from src.services.core.marketing import meta_capi_store as store

real_post = sender._post_events


@pytest.fixture
def calls(tmp_path, monkeypatch):
    monkeypatch.setattr(delivery, "_DB_PATH", tmp_path / "synthetic.db")
    monkeypatch.setattr(sender, "_config", lambda: dict(
        enabled=True, token="synthetic", dataset_id="test", test_code="", version="test",
    ))
    monkeypatch.setattr(store, "claim_event", AsyncMock(side_effect=ValueError("reads are blocked")))
    posted = []
    monkeypatch.setattr(sender, "_post_events", lambda cfg, event:
                        posted.append(event) or {"ok": True, "response": {"events_received": 1}})
    return posted


def fresh():
    receipts.advance("123", None, "note_post", 5, 77)
    delivery.save_crm_checkpoint("123", 77, queue_capi=True, event_time=1700000000)


@pytest.mark.asyncio
async def test_console_combines_quota_and_main_history_without_duplicate_leads(calls, monkeypatch):
    from src.services.core.marketing import capi_platform as platform

    monkeypatch.setattr(platform.store, "events", AsyncMock(return_value=[]))
    monkeypatch.setattr(store, "ensure_table", AsyncMock())
    legacy = dict(leadgen_id="123", amo_lead_id=77, event_name="Lead", status="failed",
                  updated_at="2022-01-01T00:00:00+00:00", sent_at=None)
    pool = AsyncMock()
    pool.execute.return_value = [legacy, dict(legacy, event_name="Purchase")]
    monkeypatch.setattr(store, "_pool", lambda: pool)
    assert len((await platform.snapshot())["crm_events"]) == 2
    fresh()
    pending, purchase = (await platform.snapshot())["crm_events"]
    assert pending["status"] == "queued" and pending["sent_at"] is None
    assert pending["manual_retry"] is False
    assert purchase["event_name"] == "Purchase"
    await capi._deliver("123", 77, "", "")
    sent, purchase = (await platform.snapshot())["crm_events"]
    assert sent["status"] == "sent" and sent["sent_at"] == sent["updated_at"]
    assert sent["amo_lead_id"] == 77 and sent["leadgen_id"] == "123"
    assert len(calls) == 1
    pool.execute.return_value = [dict(legacy, leadgen_id=str(i)) for i in range(200, 300)]
    items = (await platform.snapshot())["crm_events"]
    assert len(items) == 100 and items[0] == sent


@pytest.mark.asyncio
async def test_quota_delivery_survives_restart_and_concurrent_retries(calls):
    fresh()
    await asyncio.gather(*(capi._deliver("123", 77, "", "") for _ in range(2)))
    assert len(calls) == 1
    assert calls[0]["event_time"] == 1700000000
    assert calls[0]["event_id"] == "crm-123-Lead"
    assert not outbox.pending()
    assert await store.get_event_status("123", "Lead") == "sent"
    outbox.enqueue("123", 77)
    await capi._deliver("123", 77, "", "")
    assert len(calls) == 1
    assert not outbox.pending()
    store.claim_event.assert_not_awaited()


@pytest.mark.asyncio
async def test_legacy_row_or_mismatched_receipt_cannot_change_owner(calls):
    outbox.enqueue("123", 77)
    fresh()
    await capi._deliver("123", 77, "", "")
    receipts.advance("124", None, "note_post", 5, 80)
    store.claim_event.side_effect = None
    store.claim_event.return_value = True
    delivery.save_crm_checkpoint("124", 79, queue_capi=True, event_time=1700000000)
    await capi._deliver("124", 79, "", "")
    assert not calls
    assert store.claim_event.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["lead_id=99", "contact_id='broken'"])
async def test_changed_receipt_blocks_already_registered_intent(calls, change):
    fresh()
    with delivery._connection() as db:
        db.execute("UPDATE meta_crm_receipts SET " + change)
    await capi._deliver("123", 77, "", "")
    assert not calls
    store.claim_event.assert_not_awaited()


@pytest.mark.asyncio
async def test_wrong_target_and_uncertain_response_never_repost(calls, monkeypatch):
    fresh()
    await capi._deliver("123", 78, "", "")
    assert not calls
    monkeypatch.setattr(sender, "_post_events", lambda cfg, event:
                        calls.append(event) or {"ok": True, "response": {"events_received": True}})
    await capi._deliver("123", 77, "", "")
    await capi._deliver("123", 77, "", "")
    assert len(calls) == 1
    assert await store.get_event_status("123", "Lead") != "sent"
    with delivery._connection() as db:
        assert db.execute("SELECT COUNT(*) FROM capi_lead_queue").fetchone()[0] == 1


@pytest.mark.asyncio
async def test_definite_rejection_can_retry_on_the_same_event(calls, monkeypatch):
    fresh()
    good = sender._post_events
    monkeypatch.setattr(sender, "_post_events", lambda *_: {"ok": False, "error": "HTTP 429"})
    await capi._deliver("123", 77, "", "")
    assert await store.get_event_status("123", "Lead") == "failed"
    monkeypatch.setattr(sender, "_post_events", good)
    await capi._deliver("123", 77, "", "")
    assert len(calls) == 1
    assert not outbox.pending()


@pytest.mark.asyncio
async def test_remote_scan_cooldown_does_not_suspend_local_recovery(calls, monkeypatch):
    monkeypatch.setattr(capi, "_scan_after", 0.0)
    scan = AsyncMock(side_effect=ValueError("SQL read operations are forbidden"))
    monkeypatch.setattr(capi, "_legacy_failed_events", scan)
    await capi._recover()
    fresh()
    await capi._recover()
    await asyncio.gather(*capi._in_flight.values())
    assert scan.await_count == 1
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_transport_timeout_is_held_without_another_post(calls, monkeypatch):
    from src.schedulers import leadgen_report_data
    from src.services.core.instagram import leadgen_watchdog

    fresh()
    monkeypatch.setattr(sender, "_post_events", real_post)
    monkeypatch.setattr(leadgen_watchdog, "_meta_lifetime_leads_count", lambda: None)

    def timeout(*args, **kwargs):
        calls.append("synthetic timeout")
        raise requests.Timeout()

    monkeypatch.setattr(requests, "post", timeout)
    await capi._deliver("123", 77, "", "")
    await capi._deliver("123", 77, "", "")
    assert calls == ["synthetic timeout"]
    assert await store.get_event_status("123", "Lead") == "uncertain"
    with delivery._connection() as db:
        db.execute("UPDATE capi_lead_queue SET next_attempt=0")
    assert not outbox.pending()
    queue = leadgen_report_data.audit_leadgen_health()["capi_queue"]
    assert queue == (1, 0, 1)
    assert "tekshirish kerak" in leadgen_report_data.queue_line(queue)
