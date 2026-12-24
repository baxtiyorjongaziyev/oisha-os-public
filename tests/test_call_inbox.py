import sqlite3

import pytest

from deploy.telephony.inbox import enqueue


def test_synthetic_call_events(tmp_path):
    db = tmp_path / "test.db"
    meta = dict(account_id=1, user_id=1, action="call.start")
    event = dict(client_number="synthetic", event_pbx_call_id=1, direction=0)
    body = dict(webhook=meta, event=event)
    assert enqueue(db, body)
    assert not enqueue(db, body)
    meta["action"] = "call.finish"
    with pytest.raises(KeyError):
        enqueue(db, body)
    event.update(db_call_id=2, answered="0", duration=0)
    assert enqueue(db, body)
    assert not enqueue(db, body)
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT count(*) FROM inbox WHERE state='pending'").fetchone() == (2,)
