"""Synthetic active-channel snapshots. No transport calls or live writes."""
import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime

import pytest

from src.services.core.instagram import leadgen_delivery
from tests.test_parallel_crm_delivery_links import add, deal, read, unavailable
from tests.test_parallel_crm_delivery_links import enable as enable
from tests.test_parallel_crm_meta_review import panel as panel


def channel(panel, n, tg, sheets, retries=0, *, status=1, matched=True, stamp=None):
    mid = str(69000000000000000 + n)
    add(panel, mid, 73000 + n, stamp=stamp, status=status)
    if matched:
        deal(panel, 73000 + n, mid, status_id=142)
    with closing(sqlite3.connect(panel.local)) as db, db:
        db.execute("""UPDATE deliveries SET telegram_ok=?, sheets_ok=?, retries=?,
                       destination='private synthetic' WHERE leadgen_id=?""", [tg, sheets, retries, mid])


def test_counts_are_per_active_record_not_delivery_claims(panel, monkeypatch):
    old = panel.now - 90000
    recent = panel.now - 120
    channel(panel, 1, 1, 1, 12, status=0)
    channel(panel, 2, 1, 0, 9, stamp=datetime.fromtimestamp(old, UTC).isoformat())
    channel(panel, 3, 0, 1, 10)
    channel(panel, 4, 0, 0, 11, matched=False)
    channel(panel, 5, 0, 1, None, status=0)
    channel(panel, 6, 1, 1, 10)
    channel(panel, 7, None, 1, 10)
    with closing(sqlite3.connect(panel.local)) as db, db:
        db.execute("CREATE TABLE deliveries_archive AS SELECT * FROM deliveries")
        db.execute("UPDATE deliveries_archive SET telegram_ok=0, sheets_ok=0")
        db.execute("INSERT INTO deliveries_archive(leadgen_id,lead_id,amocrm_ok,sheets_ok,telegram_ok) "
                   "VALUES('1234',73002,1,0,1)")
    before = panel.local.read_bytes()
    monkeypatch.setattr(leadgen_delivery, "_connection", lambda: pytest.fail("No writer connection"))
    report = read(panel)
    assert report["total"] == 7
    assert report["channels"] == {
        "both": 2, "sheets_only": 2, "telegram_only": 1, "neither": 1, "unknown": 1,
        "at_limit": 2, "history_paused": 0, "retry_unknown": 1, "retry_limit": 10, "matched_gaps": 2,
        "oldest_update": old, "latest_update": recent,
    }
    assert panel.local.read_bytes() == before
    for text in ["private", "690000000000000", "73001", "destination", "last_error"]:
        assert text not in json.dumps(report)


@pytest.mark.parametrize("flag", [None, "unknown", -1, 2, 0.25])
def test_unusable_acknowledgement_is_unknown_even_if_other_flag_is_valid(panel, flag):
    channel(panel, 1, 0, flag, 11)
    channel(panel, 2, flag, 1, 11)
    result = read(panel)["channels"]
    assert result["unknown"] == 2
    assert result["both"] == result["at_limit"] == result["matched_gaps"] == 0
    assert result["oldest_update"] is result["latest_update"] is None


@pytest.mark.parametrize("retries", [None, -1, "error", 9.5])
def test_invalid_retry_counts_do_not_change_channel_or_crm_flags(panel, retries):
    channel(panel, 1, 1, 0, retries)
    result = read(panel)["channels"]
    assert result["at_limit"] == 0
    assert result["retry_unknown"] == result["matched_gaps"] == result["telegram_only"] == 1


def test_limit_agrees_with_queue_boundary_without_claiming_retry_eligibility(panel):
    for n in [0, 9, 10, 11]:
        channel(panel, n, 0, 1, n)
    assert sorted(row["retries"] for row in leadgen_delivery.get_pending_deliveries()) == [0, 9]
    assert read(panel)["channels"]["at_limit"] == 2


@pytest.mark.parametrize("stamp", ["bad", "2026-10-24", "1970-01-01T00:00:00Z", "2099-01-01T01:02:03"])
def test_bad_timestamp_does_not_fabricate_a_range(panel, stamp):
    channel(panel, 1, 0, 1, 10)
    channel(panel, 2, 0, 0, 11, stamp=stamp)
    channels = read(panel)["channels"]
    assert channels["at_limit"] == 2
    assert channels["oldest_update"] is channels["latest_update"] is None


def test_historical_suppression_is_not_a_failed_retry_or_a_send(panel):
    for n in range(1, 4):
        channel(panel, n, 0, 1, 10)
    channel(panel, 4, 0, 1, 9)
    channel(panel, 5, 1, 0, 10)
    channel(panel, 6, 1, 1, 10)
    channel(panel, 7, 0, 1, 10, status=0)
    with closing(sqlite3.connect(panel.local)) as db, db:
        db.execute("UPDATE deliveries SET last_error='historical_oct24_skipped'")
        db.execute("UPDATE deliveries SET last_error='historical_oct24_skipped private' WHERE lead_id=73002")
        db.execute("UPDATE deliveries SET last_error='HISTORICAL_OCT24_SKIPPED' WHERE lead_id=73003")
    before = panel.local.read_bytes()
    channels = read(panel)["channels"]
    assert channels["history_paused"] == 1
    assert channels["sheets_only"] == 5 and channels["telegram_only"] == 1
    assert channels["both"] == 1 and channels["at_limit"] == 4
    assert "oct24" not in json.dumps(channels)
    assert panel.local.read_bytes() == before


@pytest.mark.parametrize("change", [
    "telegram_ok=1", "sheets_ok=1", "retries=10", "last_error='historical_oct24_skipped'",
])
def test_channel_change_during_snapshot_rejects_the_comparison(panel, monkeypatch, change):
    channel(panel, 1, 0, 0, 9)
    original = panel.store.sql

    async def mutate(query, params=None):
        rows = await original(query, params)
        if "parallel_crm_entities" in query:
            with closing(sqlite3.connect(panel.local)) as db, db:
                db.execute("UPDATE deliveries SET " + change)
        return rows

    monkeypatch.setattr(panel.store, "sql", mutate)
    unavailable(panel)


def test_no_active_receipts_gives_no_exception_dates(panel):
    channels = read(panel)["channels"]
    assert channels["oldest_update"] is channels["latest_update"] is None
    assert channels["both"] == channels["unknown"] == channels["at_limit"] == 0
