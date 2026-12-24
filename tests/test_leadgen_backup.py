"""Only synthetic delivery databases and private scratch snapshots."""
import os
import shutil
import sqlite3
import stat
import subprocess
import sys
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from scripts import leadgen_backup as backup
from src.services.core.instagram import leadgen_delivery as delivery
from src.services.core.instagram import leadgen_receipts as receipts

NOW = datetime(2026, 12, 20, 1, 10, tzinfo=UTC)
EVENT = "0099001"
NEXT = "99001"
ROOT = Path(__file__).resolve().parents[1]


def test_production_paths_and_deploy_contract():
    assert backup.SOURCE == delivery._DB_PATH
    assert backup.FOLDER == Path("/home/deploy/oisha-backups/leadgen")
    system = ROOT / "deploy/systemd"
    unit = (system / "oisha-leadgen-backup.service").read_text()
    timer = (system / "oisha-leadgen-backup.timer").read_text()
    deploy = (ROOT / ".github/workflows/hetzner-deploy.yml").read_text(encoding="utf-8")
    assert "ExecStart=/usr/bin/python3 -I -B scripts/leadgen_backup.py" in unit
    assert "ProtectHome=read-only" in unit and "PrivateNetwork=true" in unit
    assert "UMask=0077" in unit and "ProtectSystem=strict" in unit
    assert [s for s in unit.splitlines() if s.startswith("ReadWritePaths=")] == [f"ReadWritePaths={backup.FOLDER.as_posix()}"]
    assert "Persistent=true" in timer and "OnCalendar=*-*-* *:05/15:00 UTC" in timer
    assert f"install -d -o deploy -g deploy -m 0700 {backup.FOLDER.as_posix()}" in deploy
    assert "sudo systemctl enable --now oisha-leadgen-backup.timer" in deploy
    assert "sudo systemctl start --no-block oisha-leadgen-backup.service" in deploy


@pytest.fixture
def paths(tmp_path, monkeypatch):
    source = tmp_path / "synthetic data" / "leadgen #1.db"
    folder = tmp_path / "backups"
    monkeypatch.setattr(delivery, "_DB_PATH", source)
    monkeypatch.setattr(backup, "SOURCE", source)
    monkeypatch.setattr(backup, "FOLDER", folder)
    return source, folder


def _seed():
    delivery.save_crm_checkpoint(EVENT, 99, queue_capi=True)
    receipts.advance(NEXT, None, "deal_post", 811, 991)


def _copy(paths, now=NOW):
    assert backup.snapshot(*paths, now) == "verified"
    return max(paths[1].glob("leadgen-*.sqlite"))


def _execute(path, sql, params=()):
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(sql, params)


def _archive(db):
    db.execute("""CREATE TABLE deliveries_archive(
        leadgen_id TEXT PRIMARY KEY,lead_id INTEGER,amocrm_ok INTEGER,sheets_ok INTEGER,
        telegram_ok INTEGER,destination TEXT,retries INTEGER,last_error TEXT,updated_at TEXT,archived_at TEXT)""")
    db.execute("""INSERT INTO deliveries_archive
        SELECT leadgen_id,lead_id,amocrm_ok,sheets_ok,telegram_ok,destination,retries,last_error,updated_at,
        CURRENT_TIMESTAMP FROM deliveries""")
    db.execute("DELETE FROM deliveries")


def test_restore_standalone_snapshot_of_committed_wal_without_writing_source(paths, tmp_path):
    source, folder = paths
    _seed()
    with closing(sqlite3.connect(source)) as db:
        assert db.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
        db.execute("UPDATE deliveries SET retries=4")
        db.commit()
        db.execute("UPDATE deliveries SET retries=5")
        before = source.read_bytes()
        copied = _copy(paths)
        assert source.read_bytes() == before
        assert db.execute("SELECT retries FROM deliveries").fetchone() == (5,)
    assert copied.name == "leadgen-2026-12-20.sqlite"
    assert list(folder.iterdir()) == [copied]
    if os.name == "posix":
        assert stat.S_IMODE(folder.stat().st_mode) == 0o700
        assert stat.S_IMODE(copied.stat().st_mode) == 0o600
    target = tmp_path / "offline-restore.db"
    shutil.copyfile(copied, target)
    with closing(sqlite3.connect(target)) as check:
        assert check.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert check.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
        assert check.execute("SELECT leadgen_id,retries FROM deliveries").fetchall() == [(EVENT, 4)]
        assert check.execute("SELECT leadgen_id FROM capi_lead_queue").fetchall() == [(EVENT,)]
        assert check.execute("SELECT leadgen_id,phase FROM meta_crm_receipts").fetchall() == [(NEXT, "deal_post")]


def test_allow_lazy_schema_archive_retry_and_transient_queue_cleanup(paths):
    source, _ = paths
    delivery.save_crm_checkpoint(EVENT, 77)
    _copy(paths)
    _seed()
    _execute(source, "INSERT INTO leadgen_claims VALUES (?,?,?)", (EVENT, "time", 1))
    _copy(paths)
    with closing(sqlite3.connect(source)) as db, db:
        _archive(db)
        db.execute("DELETE FROM leadgen_claims")
        db.execute("DELETE FROM capi_lead_queue")
    receipts.advance(NEXT, "deal_post", "contact_ok")
    latest = _copy(paths)
    assert len(list(paths[1].iterdir())) == 1
    with closing(sqlite3.connect(latest)) as check:
        assert check.execute("SELECT leadgen_id FROM deliveries_archive").fetchone() == (EVENT,)
        assert check.execute("SELECT phase FROM meta_crm_receipts").fetchone() == ("contact_ok",)
    _execute(source, "DELETE FROM deliveries_archive")
    with pytest.raises(ValueError):
        _copy(paths)


@pytest.mark.parametrize("damage", [
    "UPDATE deliveries SET leadgen_id='99001'",
    "UPDATE meta_crm_receipts SET leadgen_id='0099001'",
    "UPDATE meta_crm_receipts SET contact_id=NULL",
    "UPDATE meta_crm_receipts SET lead_id=NULL",
    "UPDATE meta_crm_receipts SET lead_id=0",
    "UPDATE meta_crm_receipts SET lead_id=-9",
    "UPDATE meta_crm_receipts SET contact_id='bad'",
    "UPDATE meta_crm_receipts SET phase=''",
    "DROP TABLE meta_crm_receipts",
    "DROP TABLE capi_lead_queue",
    "DROP TABLE leadgen_claims",
    "ALTER TABLE deliveries RENAME COLUMN retries TO unavailable",
    "CREATE TABLE deliveries_archive (leadgen_id TEXT PRIMARY KEY)",
    "UPDATE deliveries SET leadgen_id=''",
])
def test_corrupt_or_regressed_sources_never_replace_or_prune(paths, damage):
    _seed()
    source, folder = paths
    existing = _copy(paths)
    before = existing.read_bytes()
    _execute(source, damage)
    with pytest.raises(ValueError):
        _copy(paths)
    assert existing.read_bytes() == before and list(folder.iterdir()) == [existing]


@pytest.mark.parametrize("damage", ["missing", "empty", "garbage", "unrelated", "missing_after_backup"])
def test_unusable_sources_do_not_create_a_database_or_expose_payload(paths, damage, capsys):
    source, folder = paths
    source.parent.mkdir()
    if damage == "missing_after_backup":
        _seed()
        existing = _copy(paths)
        source.unlink()
    elif damage == "empty":
        source.touch()
    elif damage == "garbage":
        source.write_bytes(b"synthetic confidential content")
    elif damage == "unrelated":
        _execute(source, "CREATE TABLE confidential (value TEXT)")
    before = source.read_bytes() if source.exists() else None
    assert backup.main() == 1
    captured = capsys.readouterr()
    assert not captured.out and "failed" in captured.err
    assert all(x not in captured.err for x in (EVENT, NEXT, "confidential", str(source)))
    assert (source.read_bytes() if source.exists() else None) == before
    assert list(folder.glob("*")) == ([existing] if damage == "missing_after_backup" else [])


@pytest.mark.parametrize("suffix", ["-wal", "-shm", "-journal"])
def test_foreign_sidecars_prevent_publication_even_on_a_new_date(paths, suffix):
    _seed()
    previous = _copy(paths)
    before = previous.read_bytes()
    next_file = paths[1] / "leadgen-2026-12-21.sqlite"
    sidecar = Path(str(next_file) + suffix)
    sidecar.write_bytes(b"synthetic stale data")
    with pytest.raises(ValueError):
        _copy(paths, NOW + timedelta(days=1))
    assert not next_file.exists() and sidecar.read_bytes() == b"synthetic stale data"
    assert previous.read_bytes() == before


def test_corrupt_history_is_never_silently_replaced(paths):
    _seed()
    earlier = _copy(paths)
    earlier.write_bytes(b"synthetic damaged previous snapshot")
    with pytest.raises(sqlite3.DatabaseError):
        _copy(paths)
    assert earlier.read_bytes() == b"synthetic damaged previous snapshot"


def test_utc_rotation_clock_rollback_and_interrupted_publication(paths, monkeypatch):
    _seed()
    _, folder = paths
    _copy(paths)
    sibling = folder / "notes.txt"
    sibling.write_text("keep")
    for d in range(1, backup.KEEP + 1):
        _copy(paths, NOW + timedelta(days=d))
    assert len(list(folder.glob("*.sqlite"))) == backup.KEEP == 14
    assert not (folder / "leadgen-2026-12-20.sqlite").exists()
    assert sibling.read_text() == "keep"
    with pytest.raises(ValueError):
        _copy(paths, NOW)
    before = {p.name: p.read_bytes() for p in folder.iterdir()}

    def interrupt(*args):
        raise OSError("simulated interruption")

    monkeypatch.setattr(backup.os, "replace", interrupt)
    with pytest.raises(OSError):
        _copy(paths, NOW + timedelta(days=21))
    assert before == {p.name: p.read_bytes() for p in folder.iterdir()}


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions, links and directory lock")
@pytest.mark.parametrize("problem", ["source_link", "source_write", "dir_link", "public_dir", "public_backup",
                                      "linked_backup", "history_link", "concurrent"])
def test_unsafe_paths_and_concurrent_runs_fail_closed(paths, problem, tmp_path):
    import fcntl

    source, folder = paths
    _seed()
    source.chmod(0o664)  # The deployed writer uses its own private group.
    prior = _copy(paths)
    if problem == "source_link":
        source.rename(tmp_path / "original")
        source.symlink_to(tmp_path / "original")
    if problem == "source_write":
        source.chmod(0o666)
    if problem == "dir_link":
        folder.rename(tmp_path / "history")
        folder.symlink_to(tmp_path / "history", target_is_directory=True)
    if problem == "public_dir":
        folder.chmod(0o755)
    if problem == "public_backup":
        prior.chmod(0o644)
    if problem == "linked_backup":
        os.link(prior, folder / "alias")
    if problem == "history_link":
        prior.unlink()
        prior.symlink_to(source)
    before = prior.read_bytes()
    handle = os.open(folder, os.O_RDONLY)
    try:
        if problem == "concurrent":
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises((OSError, ValueError)):
            _copy(paths)
        assert prior.read_bytes() == before
    finally:
        os.close(handle)


def test_standalone_system_command_without_app_imports(paths, tmp_path):
    _seed()
    source, _ = paths
    script = tmp_path / "scripts" / "leadgen_backup.py"
    script.parent.mkdir()
    folder = tmp_path / "isolated"
    code = (ROOT / "scripts/leadgen_backup.py").read_text(encoding="utf-8")
    marker = 'Path("/home/deploy/oisha-backups/leadgen")'
    assert code.count(marker) == 1
    code = code.replace(marker, f"Path({str(folder)!r})")
    assert "/home/deploy/oisha-backups" not in code
    script.write_text(code, encoding="utf-8")
    (tmp_path / "data").mkdir()
    shutil.copyfile(source, tmp_path / "data" / "leadgen_delivery.db")
    result = subprocess.run([sys.executable, "-I", "-B", str(script)], capture_output=True, timeout=10)
    assert result.returncode == 0 and b"verified" in result.stdout
    assert EVENT.encode() not in result.stdout and not result.stderr
    assert len(list(folder.glob("leadgen-*.sqlite"))) == 1
