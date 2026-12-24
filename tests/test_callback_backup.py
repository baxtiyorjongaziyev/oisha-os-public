"""Only isolated, synthetic callback journals. No live CRM connection or delivery."""
import os
import sqlite3
import stat
import sys
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from scripts import callback_backup as backup
from src.services.core.leads import callback_receipts as receipts

NOW = datetime(2026, 12, 20, 0, 10, tzinfo=UTC)
PHONE = "+998000000001"


def test_history_contract_matches_the_standalone_command():
    assert receipts._BACKUP_FOLDER == backup.FOLDER
    assert receipts._BACKUP_NAME.pattern == backup.NAME.pattern
    assert receipts._DB_PATH == backup.SOURCE


@pytest.fixture
def paths(monkeypatch, tmp_path):
    source, folder = tmp_path / "synthetic.db", tmp_path / "backups"
    monkeypatch.setattr(receipts, "_DB_PATH", source)
    monkeypatch.setattr(backup, "SOURCE", source)
    monkeypatch.setattr(backup, "FOLDER", folder)
    monkeypatch.setattr(receipts, "_BACKUP_FOLDER", folder)
    return source, folder


def _latest(folder):
    return max(folder.glob("callbacks-*.sqlite"))


def test_journal_initialization_does_not_require_the_scripts_package(paths, monkeypatch):
    source, folder = paths
    monkeypatch.setitem(sys.modules, "scripts", None)
    assert receipts.review() is None
    receipts.receive("Synthetic", PHONE, {}, local_only=True)
    assert backup.snapshot(source, folder, NOW) == "verified"
    source.unlink()
    with pytest.raises(OSError, match="prior receipt history"):
        receipts.review()
    with pytest.raises(OSError, match="prior receipt history"):
        receipts.receive("Synthetic", PHONE, {}, local_only=True)
    assert not source.exists()


def test_missing_before_first_receipt_is_not_a_verified_backup(paths, capsys):
    source, folder = paths
    assert backup.main() == 0
    assert "uninitialized" in capsys.readouterr().out
    assert not source.exists() and not list(folder.iterdir())


def test_private_copy_restores_owner_view_without_replaying_or_exposing_names(paths, monkeypatch, capsys):
    source, folder = paths
    receipts.receive("Synthetic", PHONE, {}, local_only=True)
    receipts.receive("Another", PHONE, {}, local_only=True)
    key = receipts.receive("Redacted", "+998000000002", {})
    receipts.record_result(key, {"lead_id": 9, "task": True})
    receipts.receive("Pending", "+998000000003", {})
    assert backup.main() == 0
    output = capsys.readouterr()
    assert output.out.strip() == "callback backup: verified" and not output.err
    archive = _latest(folder)
    if os.name == "posix":
        assert stat.S_IMODE(archive.stat().st_mode) == 0o600
        assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    source.unlink()
    monkeypatch.setattr(receipts, "_DB_PATH", archive)
    items = receipts.review()["items"]
    assert [i["state"] for i in items] == ["pending", "overlap", "received"]
    assert [i["name"] for i in items] == ["Pending", "Another", "Synthetic"]
    with closing(backup._reader(archive)) as db:
        assert db.execute("SELECT name,phone FROM callbacks WHERE state='confirmed'").fetchone() == (None, None)
    assert not source.exists()


def test_repeat_replaces_one_day_only_and_prunes_only_recognised_files(paths, monkeypatch):
    source, folder = paths
    monkeypatch.setattr(backup, "KEEP", 2)
    receipts.receive("Synthetic", PHONE, {}, local_only=True)
    assert backup.snapshot(source, folder, NOW) == "verified"
    first = _latest(folder)
    other = folder / "callbacks-inventory.sqlite"
    other.write_bytes(b"not ours")
    receipts.receive("Another", PHONE, {}, local_only=True)
    assert backup.snapshot(source, folder, NOW + timedelta(minutes=15)) == "verified"
    assert backup._validate(first) == 2
    for day in (1, 2):
        assert backup.snapshot(source, folder, NOW + timedelta(days=day)) == "verified"
    assert not first.exists() and other.read_bytes() == b"not ours"
    assert len(list(folder.iterdir())) == 3
    with pytest.raises(ValueError, match="clock"):
        backup.snapshot(source, folder, NOW)


@pytest.mark.parametrize("damage", ["missing", "corrupt", "rewound", "invalid", "unrelated", "write_error"])
def test_last_good_snapshot_survives_unavailable_or_damaged_source(paths, damage, monkeypatch, capsys):
    source, folder = paths
    receipts.receive("Synthetic", PHONE, {}, local_only=True)
    receipts.receive("Another", PHONE, {}, local_only=True)
    assert backup.main() == 0
    capsys.readouterr()
    archive = _latest(folder)
    before = archive.read_bytes()
    if damage in {"missing", "rewound", "corrupt", "unrelated"}:
        source.unlink()
    if damage == "rewound":
        # Simulate an externally restored older database. Intake now refuses to
        # silently recreate a lost journal if an archive already exists.
        with closing(sqlite3.connect(source)) as db:
            db.execute(receipts._SCHEMA)
        receipts.receive("New file", PHONE, {}, local_only=True)
    if damage == "corrupt":
        source.write_bytes(b"invalid db")
        source.chmod(0o600)
    if damage == "invalid":
        with closing(sqlite3.connect(source)) as db, db:
            db.execute("UPDATE callbacks SET phone=NULL")
    if damage == "unrelated":
        with closing(sqlite3.connect(source)) as db:
            db.execute("CREATE TABLE unrelated(x)")
        source.chmod(0o600)
    if damage == "write_error":
        def fail(*args):
            raise OSError("Sensitive synthetic detail " + PHONE)
        monkeypatch.setattr(backup.os, "replace", fail)
    assert backup.main() == 1
    output = capsys.readouterr()
    assert "failed" in output.err and PHONE not in output.err and not output.out
    assert list(folder.iterdir()) == [archive]
    assert archive.read_bytes() == before and backup._validate(archive) == 2


@pytest.mark.skipif(os.name != "posix", reason="Linux service permissions")
def test_public_or_redirected_paths_are_rejected(paths, tmp_path):
    source, folder = paths
    receipts.receive("Synthetic", PHONE, {}, local_only=True)
    folder.mkdir(mode=0o755)
    folder.chmod(0o755)
    with pytest.raises(PermissionError):
        backup.snapshot(source, folder, NOW)
    folder.chmod(0o700)
    link = tmp_path / "redirect"
    link.symlink_to(source)
    with pytest.raises(ValueError):
        backup.snapshot(link, folder, NOW)
    target = folder / "callbacks-2026-12-20.sqlite"
    target.symlink_to(source)
    with pytest.raises(ValueError):
        backup.snapshot(source, folder, NOW)
    assert target.is_symlink()
    assert receipts.review()["items"][0]["phone"] == PHONE


@pytest.mark.parametrize("journal", ["DELETE", "WAL"])
def test_uncommitted_changes_never_reach_snapshot(paths, journal):
    source, folder = paths
    receipts.receive("Synthetic", PHONE, {}, local_only=True)
    with closing(sqlite3.connect(source)) as writer:
        writer.execute("PRAGMA journal_mode=WAL" if journal == "WAL" else "PRAGMA journal_mode=DELETE")
        writer.execute("BEGIN IMMEDIATE")
        writer.execute("UPDATE callbacks SET name='Uncommitted'")
        backup.snapshot(source, folder, NOW)
        writer.rollback()
    assert list(folder.iterdir()) == [_latest(folder)]
    with closing(backup._reader(_latest(folder))) as db:
        assert db.execute("SELECT name FROM callbacks").fetchone()[0] == "Synthetic"


def test_callback_timer_has_no_remote_access_or_turso_dependency():
    svc = Path("deploy/systemd/oisha-callback-backup.service").read_text(encoding="utf-8")
    timer = Path("deploy/systemd/oisha-callback-backup.timer").read_text(encoding="utf-8")
    workflow = Path(".github/workflows/hetzner-deploy.yml").read_text(encoding="utf-8")
    assert "EnvironmentFile" not in svc and "PrivateNetwork=true" in svc
    assert "User=deploy" in svc and "UMask=0077" in svc
    assert "ReadWritePaths=" + str(backup.FOLDER.as_posix()) in svc
    assert "scripts/callback_backup.py" in svc and "db_backup.py" not in svc
    assert "Persistent=true" in timer and "*:00/15:00 UTC" in timer
    assert "systemctl enable --now oisha-callback-backup.timer" in workflow
    assert "systemctl start --no-block oisha-callback-backup.service" in workflow
