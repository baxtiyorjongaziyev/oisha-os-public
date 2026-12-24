"""Isolated late Meta redeliveries. Every external transport is disabled."""
import sqlite3
from contextlib import closing
from unittest.mock import AsyncMock, Mock

import pytest

from src.services.core.instagram import leadgen_delivery as delivery
from src.services.core.instagram import leadgen_dedup as dedup
from src.services.core.instagram import leadgen_router as router
from src.services.core.instagram import leadgen_receipts as receipts
from src.services.core.leads import hunter_retry

MID = "0099880011"


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    path = tmp_path / "leadgen_delivery.db"
    monkeypatch.setattr(delivery, "_DB_PATH", path)
    monkeypatch.setattr(dedup, "_DEDUP_FILE", tmp_path / "processed.json")
    monkeypatch.setattr(dedup, "_CACHE", None)
    delivery.get_crm_checkpoint(MID)
    with closing(sqlite3.connect(path)) as db:
        db.execute("""CREATE TABLE deliveries_archive (
            leadgen_id TEXT PRIMARY KEY, lead_id INTEGER, amocrm_ok INTEGER, sheets_ok INTEGER,
            telegram_ok INTEGER, destination TEXT, retries INTEGER, last_error TEXT,
            updated_at TEXT, archived_at TEXT)""")

    def forbidden(*args, **kwargs):
        pytest.fail("duplicate reached claim, remote lookup, channel send or checkpoint")

    for name in ("try_claim_leadgen", "_fetch_leadgen_payload", "_amocrm_instance", "save_attribution",
                 "save_crm_checkpoint", "record_delivery_status", "_notify_telegram", "append_lead_to_sheet"):
        monkeypatch.setattr(router, name, forbidden)
    monkeypatch.setattr(router.leadgen_capi, "schedule_lead_event", forbidden)
    return path


def _archived(path, *, key=MID, lead=101, crm=1, sheets=1, telegram=1):
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("""INSERT INTO deliveries_archive
           VALUES (?,?,?,?,?,'inhouse',10,'private error',datetime('now','-63 days'),CURRENT_TIMESTAMP)""",
                   (key, lead, crm, sheets, telegram))


@pytest.mark.parametrize("force", [False, True])
@pytest.mark.parametrize("done", [0, 1])
@pytest.mark.asyncio
async def test_cold_replay_never_reopens_archived_channels_or_active_capi(ledger, force, done):
    _archived(ledger, telegram=done)
    assert delivery.get_crm_checkpoint(MID) is None  # operator CAPI lookup remains active-only
    assert delivery.get_leadgen_id_by_lead_id(101) is None
    assert delivery.is_delivery_complete(MID) is bool(done)
    assert dedup.is_leadgen_processed(MID) is bool(done)
    assert hunter_retry._local_delivery({"source": "meta_lead_ads", "external_id": "leadgen:" + MID})
    assert not hunter_retry._local_delivery({"source": "meta_lead_ads", "external_id": "leadgen:" + MID[2:]})
    before = ledger.read_bytes()
    result = await router.route_leadgen_event({"leadgen_id": MID}, "synthetic", force=force)
    assert result["skipped"] and result["lead_id"] == 101
    assert not result.get("telegram_notified") and not result.get("sheets_appended")
    assert not delivery.get_pending_deliveries()
    assert dedup.is_leadgen_processed(MID) is bool(done)
    assert ledger.read_bytes() == before


@pytest.mark.parametrize("failure", ["no_crm", "zero", "malformed", "two_ids", "receipt_conflict"])
@pytest.mark.asyncio
async def test_disputed_event_stays_unclaimed_and_never_reports_success(ledger, failure, monkeypatch):
    _archived(ledger, crm=int(failure != "no_crm"), lead={"zero": 0, "malformed": "x"}.get(failure, 101))
    if failure == "two_ids":
        delivery.save_crm_checkpoint(MID, 222)
        assert not delivery.get_pending_deliveries()
    if failure == "receipt_conflict":
        receipts.advance(MID, None, "deal_ok", 12, 223)
    assert not delivery.is_delivery_complete(MID)
    result = await router.route_leadgen_event({"leadgen_id": MID}, "synthetic", force=True)
    assert result["skipped"] and not result["ok"] and result["reason"] == "delivery_review"
    assert not dedup.is_leadgen_processed(MID)
    row = {"id": 3, "source": "meta_lead_ads", "external_id": "leadgen:" + MID}
    monkeypatch.setattr(hunter_retry, "pending_rows", AsyncMock(return_value=[row]))
    claim = AsyncMock()
    monkeypatch.setattr(hunter_retry, "claim_retry", claim)
    await hunter_retry.retry_rows(object(), 2, {})
    claim.assert_not_awaited()


@pytest.mark.parametrize("force", [False, True])
@pytest.mark.parametrize("archived", [True, False])
@pytest.mark.asyncio
async def test_checkpoint_during_fetch_wins_before_writes(ledger, monkeypatch, force, archived):
    def fetched(*args):
        if archived:
            _archived(ledger)
        else:
            delivery.save_crm_checkpoint(MID, 101)
        return {"field_data": [{"name": "phone_number", "values": ["+998900000000"]}]}

    monkeypatch.setattr(router, "try_claim_leadgen", lambda *_: True)
    monkeypatch.setattr(router, "_fetch_leadgen_payload", fetched)
    monkeypatch.setattr(router, "resolve_ad_name", lambda *_: "")
    monkeypatch.setattr(router, "_amocrm_instance", lambda: Mock())
    monkeypatch.setattr("src.services.core.instagram.leadgen_quota.submit_meta",
                        AsyncMock(side_effect=AssertionError("unexpected write")))
    result = await router.route_leadgen_event({"leadgen_id": MID}, "synthetic", force=force)
    assert result["skipped"] and result["lead_id"] == 101


def test_conflicting_reservation_never_queues_notifications(ledger):
    delivery.save_crm_checkpoint(MID, 101)
    receipts.advance(MID, None, "note_post", 45, 102)
    delivery.save_crm_checkpoint("9876", 333)
    assert [row["lead_id"] for row in delivery.get_pending_deliveries(limit=1)] == [333]


def test_archive_collision_preserves_both_rows_and_skips_conflicts_before_watchdog_limit(ledger, monkeypatch):
    import dotenv

    monkeypatch.setattr(dotenv, "load_dotenv", lambda: False)
    from scripts import archive_old_leads as maint

    monkeypatch.setattr(maint, "DATA_DIR", ledger.parent)
    _archived(ledger)
    delivery.save_crm_checkpoint(MID, 222)
    delivery.save_crm_checkpoint("9876", 333)
    assert [row["lead_id"] for row in delivery.get_pending_deliveries(limit=1)] == [333]
    with closing(sqlite3.connect(ledger)) as db, db:
        db.execute("UPDATE deliveries SET retries=10, updated_at='2001-01-01'")
    assert maint.archive_leadgen_deliveries()[0] == 1
    with closing(sqlite3.connect(ledger)) as db:
        assert db.execute("SELECT lead_id FROM deliveries WHERE leadgen_id=?", (MID,)).fetchone() == (222,)
        assert db.execute("SELECT lead_id FROM deliveries_archive WHERE leadgen_id=?", (MID,)).fetchone() == (101,)
        assert db.execute("SELECT lead_id FROM deliveries_archive WHERE leadgen_id='9876'").fetchone() == (333,)
