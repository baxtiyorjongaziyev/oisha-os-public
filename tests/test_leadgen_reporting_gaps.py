"""Synthetic Meta report scenarios, with no access to external APIs."""
import asyncio
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from src.schedulers import leadgen_reconciliation as rec
from src.schedulers import leadgen_status_reporter as report
from src.schedulers import meta_leadgen_scheduler as poll
from src.services.core.instagram import leadgen_delivery, leadgen_watchdog

original_listing = rec._meta_leads


@pytest.fixture
def scenario(monkeypatch, tmp_path):
    path = tmp_path / "synthetic.db"
    monkeypatch.setattr(leadgen_delivery, "_DB_PATH", path)
    with sqlite3.connect(path) as db:
        db.executescript("""
            CREATE TABLE deliveries(leadgen_id TEXT, amocrm_ok INT, sheets_ok INT, telegram_ok INT, updated_at TEXT);
            INSERT INTO deliveries VALUES ('101',1,1,1,'2099-01-01');
            CREATE TABLE meta_phone_holds(leadgen_id TEXT, reason TEXT);
            INSERT INTO meta_phone_holds VALUES ('101','invalid_phone'), ('102','phone_conflict');
            CREATE TABLE meta_phone_gaps(leadgen_id TEXT);
            INSERT INTO meta_phone_gaps VALUES ('103');
            CREATE TABLE capi_lead_queue(leadgen_id TEXT, attempts INT, next_attempt REAL);
            INSERT INTO capi_lead_queue VALUES ('101',3,9999999999), ('100',0,0);
        """)
    db.close()
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    rows = [(str(mid), now - timedelta(hours=1)) for mid in (101, 102, 103)]
    sent = []
    monkeypatch.setattr(rec, "_state", {"last_alert_at": 0.0, "last_missing": 0.0})
    monkeypatch.setattr(rec, "_meta_leads", lambda since: rows)
    monkeypatch.setattr(poll, "_get_page_token", lambda: "synthetic")
    monkeypatch.setattr(leadgen_watchdog, "send_admin_alert", lambda msg, tech: sent.append(msg) or True)
    monkeypatch.setattr(leadgen_watchdog, "_meta_lifetime_leads_count", lambda: None)
    monkeypatch.setattr(report, "_campaign_status", lambda: None)
    monkeypatch.setattr(report, "build_seller_lines", lambda: [])
    monkeypatch.setattr(report, "build_loss_lines", lambda: [])
    return rows, sent, path


def test_phone_review_and_new_delivery_failure_remain_separate(scenario):
    rows, sent, _ = scenario
    assert asyncio.run(rec.reconcile_once()) == 0
    assert "Telefon" in sent[-1] and "102" in sent[-1] and "103" in sent[-1]
    assert "101" not in sent[-1]
    rows.append(("104", rows[0][1]))
    assert asyncio.run(rec.reconcile_once()) == 1
    assert "104" in sent[-1] and "AMOCRM" in sent[-1]
    assert len(sent) == 2


def test_window_expiry_cannot_confirm_recovery(scenario):
    rows, sent, _ = scenario
    rows[:] = [("104", rows[0][1])]
    asyncio.run(rec.reconcile_once())
    rows.clear()
    asyncio.run(rec.reconcile_once())
    assert not any("tiklandi" in msg for msg in sent)
    assert not any("24/7 FAOL" in msg for msg in sent)


def test_report_includes_held_and_all_queued_retries(scenario):
    text = report.build_status_report_text([])
    assert "Telefon raqamini tekshirish kerak: <b>2 ta" in text
    assert "24/7 FAOL" not in text and "yetmayapti" not in text
    assert "CAPI Lead navbati:</b> 2 ta" in text
    assert "qayta urinish: 1 ta" in text
    assert "har 30s" not in text


def test_unavailable_ledger_is_not_created_or_reported_as_green(scenario):
    _, _, path = scenario
    path.unlink()
    text = report.build_status_report_text([])
    assert not path.exists()
    assert "24/7 FAOL" not in text and "tekshirilmadi" in text
    assert "CAPI Lead navbati:</b> 0 ta" not in text


def test_unavailable_form_listing_preserves_alarm(scenario, monkeypatch):
    _, sent, _ = scenario
    asyncio.run(rec.reconcile_once())
    monkeypatch.setattr(rec, "_meta_leads", original_listing)

    def outage(*args):
        raise TimeoutError

    monkeypatch.setattr(poll, "_get_pages", outage)
    with pytest.raises(TimeoutError):
        asyncio.run(rec.reconcile_once())
    assert not any("tiklandi" in msg for msg in sent)


def test_capi_queue_alone_or_unknown_cannot_claim_all_clear(scenario):
    rows, _, path = scenario
    rows[:] = rows[:1]
    text = report.build_status_report_text([])
    assert "CAPI navbatini tekshiring" in text and "24/7 FAOL" not in text
    with sqlite3.connect(path) as db:
        db.execute("DROP TABLE capi_lead_queue")
    db.close()
    text = report.build_status_report_text([])
    assert "CAPI Lead navbati:</b> tekshirilmadi" in text and "24/7 FAOL" not in text
