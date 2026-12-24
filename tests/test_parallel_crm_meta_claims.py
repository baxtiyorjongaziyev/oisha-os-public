"""Synthetic, local-only Meta claim and contact checks."""
import asyncio
import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from scripts import leadgen_backup as backup
from src.api.rbac import Principal, Role
from src.services.core.instagram import leadgen_delivery as delivery
from src.services.core.instagram import leadgen_quota as quota
from src.services.core.instagram import leadgen_receipts as journal
from src.services.core.leads import hunter_retry
from tests.test_parallel_crm_meta_review import BASE, MID, NEXT, _check, _hunter, _snapshot
from tests.test_parallel_crm_meta_review import panel as panel


def _claim(panel, mid=MID, lag=90, *, utc_offset=None):
    tz = None if utc_offset is None else timezone(timedelta(hours=utc_offset))
    dt = datetime.fromtimestamp(panel.now - lag, tz).isoformat()
    with closing(sqlite3.connect(panel.local)) as db, db:
        db.execute(
            "INSERT INTO leadgen_claims VALUES(?,?,?) ON CONFLICT(leadgen_id) DO UPDATE SET claimed_at=excluded.claimed_at",
            (mid, dt, 9555688),
        )


def _blocked():
    pool = SimpleNamespace(execute=AsyncMock(side_effect=ValueError("SQL read operations are forbidden")))
    return SimpleNamespace(pool=pool, amocrm=Mock(), init=AsyncMock(), submit=AsyncMock())


def _candidate(phone):
    return SimpleNamespace(external_id="leadgen:" + MID, phone=phone, name="Synthetic Name", note="private content")


def _invalid(writer, phone="1"):
    result = asyncio.run(quota.submit_meta(writer, _candidate(phone)))
    assert not result.ok and result.error == "no_contact_channel"
    writer.submit.assert_not_awaited()
    assert not writer.amocrm.mock_calls


@pytest.mark.parametrize("utc_offset", [None, 5, -4])
def test_claim_time_is_last_attempt_not_arrival_or_error(panel, utc_offset):
    _claim(panel, lag=91000, utc_offset=utc_offset)
    original = panel.local.read_bytes()
    snap = _snapshot(panel)
    assert snap["meta_delivery_older"] == {"claimed": 1}
    result = _check(panel)
    assert result["items"] == [{"receipt": "C-1", "reason": "claimed", "first_seen": None,
                                "updated_at": panel.now - 91000, "deals": 0}]
    assert "9555688" not in json.dumps(result) and panel.local.read_bytes() == original
    _claim(panel, lag=0, utc_offset=utc_offset)
    assert _snapshot(panel)["meta_delivery_24h"] == {"claimed": 1}
    latest = _check(panel)
    assert not latest["fresh"] and latest["items"][0]["deals"] is None
    assert latest["items"][0]["receipt"] == "C-1"


def test_one_claim_each_with_hunter_down_and_no_stale_success(panel, monkeypatch):
    _claim(panel)
    _claim(panel, "0" + MID)
    _claim(panel, NEXT)
    delivery.save_crm_checkpoint(NEXT, 17)
    monkeypatch.setattr(panel.hunter.pool, "execute", AsyncMock(side_effect=ValueError("reads are blocked")))
    result = _check(panel)
    assert result["missing"] == "hunter"
    assert [r["reason"] for r in result["items"]] == ["claimed", "claimed"]
    assert _snapshot(panel)["meta_delivery_24h"] == {"claimed": 2}


def test_hunter_and_reservations_outrank_claims_and_archive_suppresses(panel):
    _claim(panel)
    _claim(panel, NEXT)
    _hunter(panel, MID, "failed", age=3600)
    journal.advance(NEXT, None, "contact_post")
    assert _snapshot(panel)["meta_delivery_24h"] == {"failed": 1, "pending": 1}
    _hunter(panel, MID, "sent", 99)
    delivery.save_crm_checkpoint(NEXT, 74)
    with closing(sqlite3.connect(panel.local)) as db, db:
        db.execute("CREATE TABLE deliveries_archive AS SELECT * FROM deliveries")
        db.execute("DELETE FROM deliveries")
    assert not _check(panel)["items"]
    _hunter(panel, NEXT, "duplicate", 80)
    assert _snapshot(panel)["meta_delivery_24h"] == {"conflict": 1}


def test_incomplete_claim_journal_cannot_signal_all_clear(panel):
    _claim(panel)
    with closing(sqlite3.connect(panel.local)) as db, db:
        db.execute("UPDATE leadgen_claims SET claimed_at='invalid'")
    assert _check(panel)["missing"] == "local"


def test_seller_cannot_see_claims_or_contact_observations(panel):
    _claim(panel)
    _invalid(_blocked())
    panel.who[0] = Principal("seller", Role.SELLER, "session")
    assert panel.client.get(BASE + "/meta-receipts").status_code == 403
    assert not any(k.startswith("meta_delivery") for k in _snapshot(panel))


@pytest.mark.parametrize("phone", [None, "1", "bad-phone"])
def test_phone_gap_is_durable_but_never_a_delivery_or_a_retry_claim(panel, phone):
    writer = _blocked()
    _claim(panel)
    _invalid(writer, phone)
    _invalid(writer, phone)
    assert journal.receipt(MID) is None
    assert delivery.get_crm_checkpoint(MID) is None
    assert not hunter_retry._local_delivery({"external_id": "leadgen:" + MID, "source": "meta_lead_ads"})
    assert _snapshot(panel)["meta_delivery_24h"] == {"missing_phone": 1}
    with closing(sqlite3.connect(panel.local)) as db, db:
        assert [r[1] for r in db.execute("PRAGMA table_info(meta_phone_gaps)")] == [
            "leadgen_id", "first_seen", "last_seen",
        ]
        assert db.execute("SELECT COUNT(*) FROM meta_phone_gaps").fetchone()[0] == 1
        db.execute("DELETE FROM leadgen_claims")
    result = _check(panel)
    assert len(result["items"]) == 1 and result["items"][0]["reason"] == "missing_phone"
    assert result["items"][0]["receipt"].startswith("P-")
    writer.pool.execute = AsyncMock()
    corrected = _candidate("+998900000000")
    assert asyncio.run(quota.submit_meta(writer, corrected)) is writer.submit.return_value
    writer.submit.assert_awaited_once_with(corrected)
    _hunter(panel, MID, "duplicate", 101)
    assert not _check(panel)["items"]


def test_excluded_and_in_flight_submissions_do_not_become_bad_phones(panel, monkeypatch):
    monkeypatch.setattr(quota, "is_excluded_phone", lambda *_: True)
    _invalid(_blocked(), "+998900000000")
    assert _check(panel)["items"] == []
    journal.advance(MID, None, "deal_post", 19)
    _invalid(_blocked())
    assert _snapshot(panel)["meta_delivery_24h"] == {"pending": 1}
    assert journal.receipt(MID)[0] == "deal_post"


def test_gap_is_superseded_by_newer_evidence_and_not_by_a_claim(panel):
    _invalid(_blocked())
    with closing(sqlite3.connect(panel.local)) as db, db:
        db.execute("UPDATE meta_phone_gaps SET first_seen=?,last_seen=?", (panel.now - 500, panel.now - 300))
    _claim(panel, lag=10)
    assert _check(panel)["items"][0]["reason"] == "missing_phone"
    assert _check(panel)["items"][0]["observed_at"] == panel.now - 300
    _hunter(panel, MID, "failed", age=100)
    assert _check(panel)["items"][0]["reason"] == "failed"
    assert _snapshot(panel)["meta_delivery_oldest_at"] == panel.now - 500
    delivery.save_crm_checkpoint(MID, 66)
    assert _check(panel)["items"] == []


def test_no_external_action_or_secrets_if_local_diagnostic_write_fails(panel, monkeypatch, caplog):
    _claim(panel)
    monkeypatch.setattr(journal, "record_missing_phone", Mock(side_effect=sqlite3.OperationalError("synthetic secret")))
    _invalid(_blocked())
    assert "synthetic secret" not in caplog.text
    assert _check(panel)["items"][0]["reason"] == "claimed"


def test_snapshot_retains_phone_observations_and_rejects_evidence_loss(panel, tmp_path):
    now = datetime.now(UTC)
    folder = tmp_path / "private"
    assert backup.snapshot(panel.local, folder, now) == "verified"
    _invalid(_blocked())
    assert backup.snapshot(panel.local, folder, now) == "verified"
    snapshot = next(folder.glob("leadgen-*.sqlite"))
    before = snapshot.read_bytes()
    with closing(sqlite3.connect(panel.local)) as db, db:
        db.execute("UPDATE meta_phone_gaps SET leadgen_id=?", (NEXT,))
    with pytest.raises(ValueError):
        backup.snapshot(panel.local, folder, now)
    assert snapshot.read_bytes() == before


def test_early_gap_stays_in_oldest_page_after_later_reservation(panel):
    _invalid(_blocked())
    with closing(sqlite3.connect(panel.local)) as db, db:
        db.execute("UPDATE meta_phone_gaps SET first_seen=?,last_seen=?", (panel.now - 172800, panel.now - 200))
    journal.advance(MID, None, "contact_post")
    for i in range(51):
        _claim(panel, str(90000 + i))
    result = _check(panel)
    first = result["items"][0]
    assert result["more"] and len(result["items"]) == 50
    assert first["reason"] == "pending" and first["first_seen"] == panel.now - 172800
    assert _snapshot(panel)["meta_delivery_24h"] == {"claimed": 51, "pending": 1}


def test_later_detection_cannot_roll_back_in_backup(panel, tmp_path):
    _invalid(_blocked())
    with closing(sqlite3.connect(panel.local)) as db, db:
        db.execute("UPDATE meta_phone_gaps SET first_seen=?,last_seen=?", (panel.now - 99, panel.now))
    folder = tmp_path / "private"
    assert backup.snapshot(panel.local, folder, datetime.now(UTC)) == "verified"
    with closing(sqlite3.connect(panel.local)) as db, db:
        db.execute("UPDATE meta_phone_gaps SET last_seen=?", (panel.now - 20,))
    with pytest.raises(ValueError):
        backup.snapshot(panel.local, folder, datetime.now(UTC))


@pytest.mark.parametrize("target", [0, -12, "bad", 777])
def test_archived_unconfirmed_delivery_is_never_presented_as_success(panel, target):
    with closing(sqlite3.connect(panel.local)) as db, db:
        db.execute("CREATE TABLE deliveries_archive AS SELECT * FROM deliveries")
        db.execute("ALTER TABLE deliveries_archive ADD COLUMN archived_at TEXT")
        db.execute("""INSERT INTO deliveries_archive(leadgen_id,lead_id,amocrm_ok,updated_at,archived_at)
            VALUES(?,?,?,'',datetime('now','-2 days'))""", (MID, target, int(target != 777)))
    result = _check(panel)
    assert result["items"][0]["reason"] == "archive_review"
    assert result["items"][0]["receipt"].startswith("A-")
    assert _snapshot(panel)["meta_delivery_older"] == {"archive_review": 1}
    _hunter(panel, MID, "sent", 101)
    assert _check(panel)["items"][0]["reason"] == "archive_review"
