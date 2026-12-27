"""Read-only sales snapshots use synthetic, disposable SQLite databases."""
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from src.services.call_analytics import hourly_roster as roster
from src.services.core.crm import staff_changes
from src.services.core.crm.staff_changes import StaffChangesUnavailable


@pytest.fixture()
def blocked(tmp_path, monkeypatch):
    path = tmp_path / "roster.db"
    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
    staff_changes.record_leave(str(path), slug="sigmona", name="Removed")
    staff_changes.record_hire(str(path), slug="sample", name="Synthetic", role="seller", title="Test")
    original = roster.team_roster.find_staff
    copies = []

    def lookup(identifier, db_path=None):
        if db_path is None:
            reason = sqlite3.OperationalError("unable to open database file")
            reason.sqlite_errorcode = sqlite3.SQLITE_CANTOPEN
            raise StaffChangesUnavailable("read only") from reason
        copies.append(Path(db_path))
        return original(identifier, db_path=db_path)

    monkeypatch.setattr(roster.team_roster, "DEFAULT_DB_PATH", str(path))
    monkeypatch.setattr(roster.team_roster, "find_staff", lookup)
    monkeypatch.setattr(roster, "_read_only_mount", lambda _: True)
    return path, copies


def test_normal_lookup_skips_snapshot(monkeypatch):
    monkeypatch.setattr(roster, "_snapshot", lambda *_: pytest.fail("unexpected snapshot"))
    monkeypatch.setattr(roster.team_roster, "find_staff", lambda identifier: identifier)
    assert roster.find_staff("sample") == "sample"


def test_clean_wal_keeps_hires_and_leavers_and_removes_copy(blocked):
    source, copies = blocked
    before = source.read_bytes()
    assert roster.find_staff("sigmona") is None
    assert roster.find_staff("sample").name == "Synthetic"
    assert len(copies) == 2
    assert all(not p.parent.exists() for p in copies)
    assert source.read_bytes() == before
    assert list(source.parent.iterdir()) == [source]


def test_live_uncheckpointed_change_is_never_ignored(blocked):
    source, copies = blocked
    with closing(sqlite3.connect(source)) as conn:
        conn.execute("UPDATE team_staff_changes SET action='left' WHERE slug='sample'")
        conn.commit()
        assert Path(str(source) + "-wal").stat().st_size > 0
        with pytest.raises(StaffChangesUnavailable):
            roster.find_staff("sample")
    assert not copies


@pytest.mark.parametrize("suffix", ["-journal", "-wal", "-shm", ""])
def test_change_during_copy_fails_closed(blocked, monkeypatch, suffix):
    source, copies = blocked
    original = roster.shutil.copyfileobj

    def racing_copy(reader, writer):
        original(reader, writer)
        with Path(str(source) + suffix).open("ab") as changed:
            changed.write(b"changed")

    monkeypatch.setattr(roster.shutil, "copyfileobj", racing_copy)
    with pytest.raises(StaffChangesUnavailable):
        roster.find_staff("sample")
    assert not copies


def test_writable_mount_never_falls_back(blocked, monkeypatch):
    monkeypatch.setattr(roster, "_read_only_mount", lambda _: False)
    with pytest.raises(StaffChangesUnavailable, match="read only"):
        roster.find_staff("sample")
    assert not blocked[1]


def test_other_failures_stay_closed(monkeypatch):
    def broken(_):
        raise StaffChangesUnavailable("failure") from sqlite3.DatabaseError("corrupt")

    monkeypatch.setattr(roster.team_roster, "find_staff", broken)
    with pytest.raises(StaffChangesUnavailable, match="failure"):
        roster.find_staff("sample")


def test_inconsistent_snapshot_fails_closed(blocked):
    source, copies = blocked
    with source.open("r+b") as stream:
        stream.truncate(100)
    with pytest.raises(StaffChangesUnavailable):
        roster.find_staff("sample")
    assert not copies
