"""Synthetic inputs only. Real isolated SQLite and a fake Graph endpoint."""
import asyncio
import sqlite3
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, Mock

import pytest

from src.services.core.instagram import leadgen_capi as worker
from src.services.core.instagram import leadgen_delivery as delivery
from src.services.core.marketing import capi_platform as platform
from src.services.core.marketing import meta_capi as sender
from src.services.core.marketing import meta_capi_store as store
from src.services.core.marketing.capi_platform_schema import Conversion
from tests.test_capi_platform import payload


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(delivery, "_DB_PATH", tmp_path / "delivery.db")
    blocked = AsyncMock(side_effect=ValueError("SQL read operations are forbidden"))
    monkeypatch.setattr("src.database_pool.db_pool.execute", blocked)
    cfg = {"enabled": True, "dataset_id": "synthetic", "token": "synthetic", "test_code": "mock", "version": "v21.0"}
    post = Mock(return_value={"ok": True, "response": {"events_received": 1}})
    monkeypatch.setattr(sender, "_config", lambda: dict(cfg))
    monkeypatch.setattr(sender, "_post_events", post)
    yield cfg, post
    blocked.assert_not_called()


@pytest.mark.asyncio
async def test_crm_and_site_independent_of_turso(isolated):
    _, post = isolated
    event = Conversion(**payload())
    assert (await platform.accept(event))["status"] == "queued"
    assert (await platform.dispatch_due())[0]["status"] == "sent"
    assert not await platform.dispatch_due()
    for name in ("Purchase", "QualifiedLead"):
        r = await asyncio.gather(*(sender.send_crm_event("123", name, value=1) for _ in range(3)))
        assert sum(x.status == "sent" for x in r) == 1
        assert await store.get_event_status("123", name) == "sent"
    assert post.call_count == 3
    assert len((await platform.snapshot())["crm_events"]) == 2


@pytest.mark.asyncio
async def test_existing_pending_is_not_a_sent_duplicate(isolated):
    assert await store.claim_event("123", "Purchase")
    r = await sender.send_crm_event("123", "Purchase", value=25)
    assert not r.success and r.status == "pending"
    isolated[1].assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [True, 1.0, None, 0, "1"])
async def test_only_exact_graph_ack_completes_intent(isolated, count):
    _, post = isolated
    post.return_value = {"ok": True, "response": {"events_received": count}}
    delivery.save_crm_checkpoint("123", 77, queue_capi=True)
    await worker._deliver("123", 77, "", "")
    with sqlite3.connect(delivery._DB_PATH) as db:
        assert db.execute("SELECT attempts FROM capi_lead_queue").fetchall() == [(1,)]
    assert await store.get_event_status("123", "Lead") == "failed"


@pytest.mark.asyncio
async def test_lead_retry_uses_original_time_and_matching_target(isolated):
    cfg, post = isolated
    created = datetime.now(UTC) - timedelta(hours=3)
    delivery.save_crm_checkpoint("123", 77, queue_capi=True, event_time=int(created.timestamp()))
    cfg["test_code"] = ""
    await worker._deliver("123", 77, "", "")
    cfg.update(test_code="mock", dataset_id="different")
    await worker._deliver("123", 77, "", "")
    post.assert_not_called()
    cfg["dataset_id"] = "synthetic"
    await worker._deliver("123", 77, "", "")
    assert post.call_count == 1
    event = post.call_args.args[1]
    assert event["event_time"] == int(created.timestamp())
    assert event["event_id"] == "crm-123-Lead"
    with sqlite3.connect(delivery._DB_PATH) as db:
        assert not db.execute("SELECT * FROM capi_lead_queue").fetchall()
    assert (await sender.send_crm_event("123", "Lead", 77)).status == "duplicate"
    assert not (await sender.send_crm_event("123", "Lead", 88)).success
    cfg["test_code"] = ""
    assert not (await sender.send_crm_event("123", "Lead", 77)).success
    post.assert_called_once()


@pytest.mark.asyncio
async def test_retry_qualified_and_purchase_after_transport_failure(isolated):
    _, post = isolated
    post.side_effect = TimeoutError
    r = await sender.send_crm_event("123", "Purchase", value=25, source="amocrm_status")
    assert r.status == "failed"
    original = post.call_args.args[1]
    post.side_effect = None
    await sender.retry_outcomes()
    assert post.call_count == 1
    with sqlite3.connect(delivery._DB_PATH) as db:
        db.execute("UPDATE capi_events SET next_attempt='2000'")
    await sender.retry_outcomes()
    await sender.retry_outcomes()
    assert post.call_count == 2
    assert original == post.call_args.args[1]
    assert await store.get_event_status("123", "Purchase") == "sent"


@pytest.mark.asyncio
async def test_stale_worker_cannot_overwrite_acceptance(isolated):
    cfg, _ = isolated
    original = await store.reserve("123", "Lead", 77, "leadgen_router", cfg)
    with sqlite3.connect(delivery._DB_PATH) as db:
        db.execute("UPDATE capi_events SET updated_at='2000'")
    assert (await sender.send_crm_event("123", "Lead", 77)).status == "sent"
    assert not await store.mark_result("123", "Lead", False, claim=original)
    assert await store.get_event_status("123", "Lead") == "sent"


@pytest.mark.asyncio
async def test_website_throttle_keeps_event_for_retry(isolated):
    _, post = isolated
    post.return_value = {"ok": False, "error": "HTTP 429"}
    await platform.accept(Conversion(**payload()))
    assert (await platform.dispatch_due())[0]["status"] == "failed"
    assert not await platform.dispatch_due()
    with sqlite3.connect(delivery._DB_PATH) as db:
        db.execute("UPDATE capi_platform_events SET next_attempt_at='2000'")
    post.return_value = {"ok": True, "response": {"events_received": 1}}
    assert (await platform.dispatch_due())[0]["status"] == "sent"
    assert post.call_args_list[0] == post.call_args_list[1]


@pytest.mark.asyncio
async def test_no_crm_replay_via_website(isolated):
    event = Conversion(**payload(source="crm", leadgen_id="123", event_id="crm-123-Lead"))
    with pytest.raises(ValueError, match="use_crm_sender"):
        await platform.accept(event)
    isolated[1].assert_not_called()


@pytest.mark.asyncio
async def test_unbound_lead_is_held_and_missing_history_fails_closed(isolated, monkeypatch):
    from src.services.core.marketing import capi_ledger

    _, post = isolated
    delivery.save_crm_checkpoint("123", 77, queue_capi=True)
    await worker._deliver("123", 77, "", "")
    await platform.accept(Conversion(**payload()))
    await platform.dispatch_due()
    monkeypatch.setattr(capi_ledger, "protected", lambda: True)
    monkeypatch.setattr(capi_ledger.os, "getuid", lambda: delivery._DB_PATH.stat().st_uid, raising=False)
    delivery._DB_PATH.chmod(0o600)
    if delivery._DB_PATH.stat().st_mode & 0o077:
        pytest.skip("POSIX permission check")
    post.reset_mock()
    assert not (await sender.send_crm_event("456", "Lead", 78)).success
    post.assert_not_called()
    with sqlite3.connect(delivery._DB_PATH) as db:
        db.execute("DELETE FROM capi_events")
    with pytest.raises(OSError, match="history missing"):
        await sender.send_crm_event("456", "QualifiedLead", 78)
    post.assert_not_called()


@pytest.mark.asyncio
async def test_old_lead_is_not_given_a_new_timestamp(isolated):
    created = datetime.now(UTC) - timedelta(days=8)
    delivery.save_crm_checkpoint("123", 77, queue_capi=True, event_time=int(created.timestamp()))
    await worker._deliver("123", 77, "", "")
    assert await store.get_event_status("123", "Lead") == "expired"
    isolated[1].assert_not_called()


@pytest.mark.asyncio
async def test_verified_quota_lead_pins_mode_and_shows_once_in_console(isolated):
    from src.services.core.instagram import leadgen_receipts

    cfg, post = isolated
    leadgen_receipts.advance("123", None, "note_post", 5, 77)
    at = int(datetime.now(UTC).timestamp())
    delivery.save_crm_checkpoint("123", 77, queue_capi=True, event_time=at)
    cfg.update(test_code="")
    assert (await sender.send_crm_event("123", "Lead", 77)).status == "held"
    cfg.update(dataset_id="other", test_code="mock")
    await worker._deliver("123", 77, "", "")
    post.assert_not_called()
    cfg.update(dataset_id="synthetic")
    await worker._deliver("123", 77, "", "")
    await worker._deliver("123", 77, "", "")
    post.assert_called_once()
    assert post.call_args.args[1]["event_time"] == at
    assert post.call_args.args[0]["single_attempt"]
    rows = (await platform.snapshot())["crm_events"]
    assert len(rows) == 1 and rows[0]["status"] == "sent"
    assert rows[0]["amo_lead_id"] == 77 and rows[0]["sent_at"]
    with sqlite3.connect(delivery._DB_PATH) as db:
        assert not db.execute("SELECT * FROM capi_events").fetchall()


@pytest.mark.asyncio
async def test_unassigned_historical_purchase_is_terminal_without_replay(isolated):
    await store.ensure_table()
    with sqlite3.connect(delivery._DB_PATH) as db:
        db.execute("INSERT INTO capi_events(leadgen_id,event_name,amo_lead_id,status,updated_at,sent_at)"
                   " VALUES ('123','Purchase',77,'sent','2026-01-01','2026-01-01')")
    result = await sender.send_crm_event("123", "Purchase", 77, value=25)
    assert result.status == "duplicate" and result.reason == "historical_sent"
    assert not (await sender.send_crm_event("123", "Purchase", 88, value=25)).success
    isolated[1].assert_not_called()
