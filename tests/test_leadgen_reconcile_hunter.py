"""Hunter-confirmed Meta leads are not reported as missing. Synthetic local SQLite only."""
import datetime
import sqlite3
from contextlib import closing

from src import local_storage
from src.schedulers import leadgen_reconciliation as rec


def _hunter_db(path):
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("""CREATE TABLE hunter_candidates (id INTEGER PRIMARY KEY, source TEXT, external_id TEXT,
                      state TEXT, lead_id INTEGER)""")
        db.executemany("INSERT INTO hunter_candidates(source,external_id,state,lead_id) VALUES(?,?,?,?)", [
            ("meta_lead_ads", "leadgen:111", "sent", 501),
            ("meta_lead_ads", "leadgen:222", "duplicate", 502),
            ("meta_lead_ads", "leadgen:333", "failed", None),
            ("meta_lead_ads", "leadgen:444", "review", None),
            ("telegram_dm", "leadgen:555", "sent", 503),
            ("meta_lead_ads", "leadgen:666", "sent", None),
        ])


def test_sent_and_duplicate_hunter_rows_count_as_delivered(tmp_path, monkeypatch):
    path = tmp_path / "main.sqlite"
    _hunter_db(path)
    monkeypatch.setattr(local_storage, "configured_path", lambda: path)
    monkeypatch.setattr(rec, "_delivered_ids", lambda: ["777"])
    assert sorted(rec._confirmed_ids()) == ["111", "222", "777"]
    now = datetime.datetime(2026, 12, 22, 16, 0)
    old = now - datetime.timedelta(hours=2)
    meta = [(mid, old) for mid in ("111", "222", "333", "444", "777")]
    monkeypatch.setattr(rec, "_phone_issues", lambda: {})
    missing, held, _ = rec.classify(meta, rec._confirmed_ids(), now)
    assert sorted(m for m, _ in missing) == ["333", "444"] and not held


def test_missing_or_broken_shared_db_keeps_old_behaviour(tmp_path, monkeypatch):
    monkeypatch.setattr(rec, "_delivered_ids", lambda: ["777"])
    monkeypatch.setattr(local_storage, "configured_path", lambda: None)
    assert rec._confirmed_ids() == ["777"]
    broken = tmp_path / "broken.sqlite"
    broken.write_bytes(b"not a database")
    monkeypatch.setattr(local_storage, "configured_path", lambda: broken)
    assert rec._confirmed_ids() == ["777"]
