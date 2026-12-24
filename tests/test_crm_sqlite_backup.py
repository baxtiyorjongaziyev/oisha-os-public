from contextlib import closing
from datetime import UTC, datetime
import os
import sqlite3

import pytest

from scripts.crm_sqlite_backup import snapshot


@pytest.mark.skipif(os.name != "posix", reason="Linux systemd directory permissions")
def test_online_snapshot_preserves_previous_copy_if_validation_fails(tmp_path):
    now = datetime.now(UTC)
    source, folder = tmp_path / "synthetic.sqlite", tmp_path / "private"
    with closing(sqlite3.connect(source, isolation_level=None)) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("CREATE TABLE parallel_crm_entities(id INT)")
        db.execute("CREATE TABLE parallel_crm_outbox(id TEXT, state TEXT)")
        db.execute("INSERT INTO parallel_crm_entities VALUES (7)")
        saved = snapshot(source, folder, now)
        db.execute("DELETE FROM parallel_crm_entities")
        with pytest.raises(ValueError, match="Empty mirror"):
            snapshot(source, folder, now)
    assert saved.stat().st_mode & 0o077 == 0
    with closing(sqlite3.connect(saved)) as db:
        assert db.execute("SELECT id FROM parallel_crm_entities").fetchall() == [(7,)]
