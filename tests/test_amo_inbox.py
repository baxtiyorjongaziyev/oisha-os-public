import sqlite3

from deploy.amo_inbox import receiver


def test_retry_and_deduplicate(tmp_path, monkeypatch):
    monkeypatch.setattr(receiver, "DB", tmp_path / "test.db")
    receiver.initialize()
    for _ in range(2):
        receiver.enqueue(receiver.PATHS[0], "application/x-www-form-urlencoded", b"synthetic=1")
    monkeypatch.setattr(receiver, "forward", lambda *args: 503)
    assert not receiver.drain_one()
    with sqlite3.connect(receiver.DB) as conn:
        assert conn.execute("SELECT status,payload FROM inbox").fetchall() == [(503, b"synthetic=1")]
        conn.execute("UPDATE inbox SET retry=0")
    receiver.initialize()
    monkeypatch.setattr(receiver, "forward", lambda *args: 200)
    assert receiver.drain_one()
    assert not receiver.drain_one()
    with sqlite3.connect(receiver.DB) as conn:
        assert conn.execute("SELECT status,payload FROM inbox").fetchall() == [(200, None)]
