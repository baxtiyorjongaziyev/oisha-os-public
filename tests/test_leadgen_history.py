"""Synthetic ledgers only. Never start the poller or write to any external channel."""
import sqlite3
from contextlib import closing
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from src.schedulers import leadgen_reconciliation
from src.services.core.instagram import leadgen_delivery as delivery
from src.services.core.instagram import leadgen_history as history
from src.services.core.instagram import leadgen_receipts as receipts
from src.services.core.instagram import leadgen_router
from src.services.core.leads import hunter_retry


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    source = tmp_path / "protected #1" / "leadgen_delivery.db"
    monkeypatch.setattr(delivery, "_DB_PATH", source)
    delivery.save_crm_checkpoint("0901", 101, queue_capi=True)
    receipts.advance("0902", None, "ready")
    with closing(sqlite3.connect(source)) as db, db:
        db.execute("CREATE TABLE deliveries_archive AS SELECT * FROM deliveries WHERE 0")
    monkeypatch.setattr(history, "PRODUCTION", source)
    return source


def test_location_and_first_boot_remain_independent(tmp_path, monkeypatch):
    assert history.PRODUCTION == Path("/home/deploy/oisha-os/data/leadgen_delivery.db")
    source = tmp_path / "fresh" / "test.db"
    monkeypatch.setattr(delivery, "_DB_PATH", source)
    assert delivery.get_crm_checkpoint("0901") is None
    delivery.save_crm_checkpoint("0901", 101)
    assert delivery.get_crm_checkpoint("0901") == 101


def test_known_ledger_can_resume_and_accept_archive_moves(ledger):
    assert delivery.get_crm_checkpoint("0901") == 101
    assert leadgen_reconciliation._delivered_ids() == ["0901"]
    with closing(sqlite3.connect(ledger)) as db, db:
        db.execute("INSERT INTO deliveries_archive SELECT * FROM deliveries")
        db.execute("DELETE FROM deliveries")
        db.execute("DELETE FROM capi_lead_queue")
    assert receipts.receipt("0902")[0] == "ready"
    delivery.save_crm_checkpoint("0903", 105)
    assert delivery.get_crm_checkpoint("0903") == 105


@pytest.mark.parametrize("damage", [
    "missing", "zero", "invalid", "unrelated", "DROP TABLE deliveries",
    "DROP TABLE deliveries_archive", "DROP TABLE meta_crm_receipts", "DROP TABLE leadgen_claims",
    "DELETE FROM deliveries", "DELETE FROM meta_crm_receipts",
    "ALTER TABLE deliveries RENAME COLUMN amocrm_ok TO removed",
    "ALTER TABLE deliveries RENAME COLUMN telegram_ok TO removed",
    "ALTER TABLE deliveries RENAME COLUMN sheets_ok TO removed",
    "ALTER TABLE meta_crm_receipts RENAME COLUMN updated_at TO removed",
    "ALTER TABLE leadgen_routing_state RENAME COLUMN updated_at TO removed",
])
def test_guard_runs_before_any_schema_creation_or_migration(ledger, damage):
    if damage == "missing":
        ledger.unlink()
    elif damage == "zero":
        ledger.write_bytes(b"")
    elif damage == "invalid":
        ledger.write_bytes(b"not a database")
    elif damage == "unrelated":
        ledger.unlink()
        with closing(sqlite3.connect(ledger)) as db:
            db.execute("CREATE TABLE unrelated (id INTEGER)")
    else:
        with closing(sqlite3.connect(ledger)) as db, db:
            db.execute(damage)
    before = ledger.read_bytes() if ledger.exists() else None
    for operation in (
        lambda: delivery.get_crm_checkpoint("0901"),
        lambda: delivery.save_crm_checkpoint("0902", 105),
        lambda: receipts.advance("0904", None, "ready"),
        lambda: delivery.try_claim_leadgen("0905"),
        leadgen_reconciliation._delivered_ids,
    ):
        with pytest.raises(history.LedgerUnavailable):
            operation()
    assert (ledger.read_bytes() if ledger.exists() else None) == before


def test_loss_between_observation_and_open_does_not_recreate_the_ledger(ledger, monkeypatch):
    connect = sqlite3.connect

    def disappear(*args, **kwargs):
        ledger.unlink()
        return connect(*args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", disappear)
    with pytest.raises(history.LedgerUnavailable):
        delivery.get_crm_checkpoint("0901")
    assert not ledger.exists()


def test_read_only_reconciliation_never_initializes_a_database(tmp_path, monkeypatch):
    path = tmp_path / "absent.db"
    monkeypatch.setattr(delivery, "_DB_PATH", path)
    with pytest.raises((OSError, sqlite3.Error)):
        leadgen_reconciliation._delivered_ids()
    assert not path.exists()


@pytest.mark.parametrize("force", [False, True])
@pytest.mark.asyncio
async def test_router_stops_before_claim_fetch_or_send_on_loss(ledger, monkeypatch, force):
    ledger.unlink()

    def unexpected(*args, **kwargs):
        pytest.fail("external channel or claim reached")

    for name in ("_fetch_leadgen_payload", "_amocrm_instance", "try_claim_leadgen", "mark_leadgen_processed"):
        monkeypatch.setattr(leadgen_router, name, unexpected)
    with pytest.raises(history.LedgerUnavailable):
        await leadgen_router._route_leadgen_event({"leadgen_id": "0901"}, None, force)
    assert not ledger.exists()


@pytest.mark.asyncio
async def test_missing_ledger_does_not_acknowledge_meta_or_cancel_other_retries(ledger, monkeypatch):
    ledger.unlink()
    rows = [
        {"id": 907, "external_id": "leadgen:0901", "source": "meta_lead_ads", "attempts": 1},
        {"id": 908, "external_id": "synthetic", "source": "inbound", "attempts": hunter_retry.MAX_ATTEMPTS},
    ]
    writer = object()
    monkeypatch.setattr(hunter_retry, "pending_rows", AsyncMock(return_value=rows))
    claim = AsyncMock(return_value=True)
    monkeypatch.setattr(hunter_retry, "claim_retry", claim)
    send = AsyncMock()
    monkeypatch.setattr(hunter_retry, "submit_checked", send)
    result = await hunter_retry.retry_rows(writer, 3, {"failed": 0})
    claim.assert_awaited_once_with(writer, 908, hunter_retry.FAILED)
    assert result == {"failed": 1} and not ledger.exists()
    send.assert_not_awaited()


@pytest.mark.asyncio
async def test_blocked_meta_page_does_not_starve_other_sources(ledger, monkeypatch):
    ledger.unlink()
    send = AsyncMock()
    monkeypatch.setattr(hunter_retry, "submit_checked", send)
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        db.execute("""CREATE TABLE hunter_candidates (
            id INTEGER PRIMARY KEY, external_id TEXT, source TEXT, state TEXT, changed_at INTEGER, attempts INTEGER)""")
        for idx in range(6):
            db.execute("INSERT INTO hunter_candidates VALUES(?,?,?,'pending',1,?)",
                       (idx + 1, "leadgen:" + str(idx), "meta_lead_ads" if idx < 3 else "inbound",
                        hunter_retry.MAX_ATTEMPTS))

        class Writer:
            async def _sql(self, query, params):
                return db.execute(query, params).fetchall()

        result = await hunter_retry.retry_rows(Writer(), 2, {"failed": 0})
        assert result == {"failed": 2}
        assert [r[0] for r in db.execute("SELECT id FROM hunter_candidates WHERE state='pending' ORDER BY id")] == [
            1, 2, 3, 6,
        ]
    send.assert_not_awaited()


def test_reject_symlinked_ledger_without_changing_the_target(ledger, tmp_path):
    other = tmp_path / "real.sqlite"
    ledger.rename(other)
    try:
        ledger.symlink_to(other)
    except OSError:
        pytest.skip("symlinks unavailable")
    before = other.read_bytes()
    with pytest.raises(history.LedgerUnavailable):
        delivery.save_crm_checkpoint("0902", 123)
    assert other.read_bytes() == before


def test_no_recreation_on_existing_file_maintenance_race(ledger, monkeypatch):
    import dotenv

    monkeypatch.setattr(dotenv, "load_dotenv", lambda *args, **kwargs: False)
    from scripts import archive_old_leads as archive
    from scripts import instagram_budget_review as review

    monkeypatch.setattr(archive, "DATA_DIR", ledger.parent)
    monkeypatch.setattr(review, "DATA_DIR", ledger.parent)
    assert review.get_source_balance()["total"] == 1
    assert archive.archive_leadgen_deliveries() == (0, 0)
    connect = sqlite3.connect
    original = ledger.read_bytes()

    def disappear(*args, **kwargs):
        ledger.unlink(missing_ok=True)
        return connect(*args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", disappear)
    for read in (review.get_source_balance, archive.archive_leadgen_deliveries):
        ledger.write_bytes(original)
        with pytest.raises(sqlite3.OperationalError):
            read()
        assert not ledger.exists()
    ledger.write_bytes(original)
    assert archive.vacuum_databases()[0]["status"] != "OK"
    assert not ledger.exists()
    with pytest.raises((OSError, sqlite3.OperationalError)):
        review.get_source_balance()
