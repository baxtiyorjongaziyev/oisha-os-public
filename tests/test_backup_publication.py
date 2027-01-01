"""PR154 regressions. All keys, credentials, archives and Drive objects are synthetic."""
from __future__ import annotations

import multiprocessing
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import pkcs7

from scripts import (
    backup_archive,
    backup_auth,
    backup_lock,
    backup_restore,
    config_backup,
    db_backup,
)
from tests.test_backup_safety import (
    DAY,
    _capture,
)
from tests.test_backup_safety import setup as _shared_setup
from tests.test_db_backup import FakeDrive, _live

setup = _shared_setup


def test_config_backup_restores_through_same_signature_gate(setup, tmp_path):
    _, public, pair = setup
    source = tmp_path / "synthetic-settings"
    source.write_bytes(b"SYNTHETIC_CONFIG=example\n")
    captured = {}
    name = config_backup.send(lambda p: captured.update({p.name: p.read_bytes()}), source, tmp_path, clock=lambda: 0)
    archive = tmp_path / name
    archive.write_bytes(captured[name])
    output = tmp_path / "config-restore"
    backup_restore.restore(archive, public, lambda b: pkcs7.pkcs7_decrypt_der(b, *pair, []), output)
    assert (output / "settings.env").read_bytes() == source.read_bytes()


def test_real_openssl_cli_roundtrip_is_offline(setup, tmp_path):
    source, public, (_, recipient) = setup
    _, envelope = _capture(source, tmp_path)
    archive = tmp_path / DAY
    archive.write_bytes(envelope)
    verify = tmp_path / "synthetic-verify.pem"
    verify.write_bytes(public)
    recipient_file = tmp_path / "synthetic-recipient.pem"
    recipient_file.write_bytes(recipient.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    recipient_file.chmod(0o600)
    output = tmp_path / "cli-restore"
    result = subprocess.run(
        [sys.executable, "-m", "scripts.backup_restore", "--input", str(archive), "--verify-key", str(verify),
         "--decrypt-key", str(recipient_file), "--output", str(output)],
        capture_output=True, timeout=15, check=False,
        env={**os.environ, "PYTHONPATH": str(config_backup.ROOT)},
    )
    assert result.returncode == 0, result.stderr.decode()
    assert (output / "api.conf").read_bytes() == b"SYNTHETIC_API=value\n"


@pytest.mark.parametrize("prefix", ["oisha-config-", "oisha-private-"])
def test_encrypted_retention_never_trashes_existing_copies(setup, tmp_path, prefix):
    drive = FakeDrive()
    for day in range(1, 10):
        path = tmp_path / f"{prefix}2026-12-{day:02d}.p7m"
        path.write_bytes(f"synthetic envelope {day}".encode())
        db_backup.drive_upload(drive, path, "SYNTHETIC_ROOT", keep=2)
    assert len(_live(drive)) == 9
    assert not any(f["trashed"] for f in drive._files.items.values())


def test_encrypted_same_day_retry_and_collision_preserve_original(setup, tmp_path):
    drive = FakeDrive()
    path = tmp_path / DAY
    path.write_bytes(b"synthetic envelope one")
    first = db_backup.drive_upload(drive, path, "SYNTHETIC_ROOT")
    assert db_backup.drive_upload(drive, path, "SYNTHETIC_ROOT") == first
    path.write_bytes(b"synthetic envelope two")
    with pytest.raises(RuntimeError, match="already exists"):
        db_backup.drive_upload(drive, path, "SYNTHETIC_ROOT")
    assert _live(drive) == [DAY]
    assert drive._files.n == 2
    assert not any(f["trashed"] for f in drive._files.items.values())


def test_same_size_without_checksum_never_authorizes_encrypted_replacement(setup, tmp_path):
    drive = FakeDrive()
    path = tmp_path / DAY
    path.write_bytes(b"synthetic envelope")
    first = db_backup.drive_upload(drive, path, "SYNTHETIC_ROOT")
    drive._files.items[first].pop("sha256Checksum")
    with pytest.raises(RuntimeError, match="already exists"):
        db_backup.drive_upload(drive, path, "SYNTHETIC_ROOT")
    assert not any(f["trashed"] for f in drive._files.items.values())


def test_failed_encrypted_upload_never_prunes_previous_backup(setup, tmp_path):
    drive = FakeDrive()
    old = tmp_path / "oisha-private-1969-12-31.p7m"
    old.write_bytes(b"previous synthetic envelope")
    db_backup.drive_upload(drive, old, "SYNTHETIC_ROOT", keep=1)
    path = tmp_path / DAY
    path.write_bytes(b"new synthetic envelope")
    drive._files.corrupt = True
    with pytest.raises(RuntimeError, match="mos kelmadi"):
        db_backup.drive_upload(drive, path, "SYNTHETIC_ROOT", keep=1)
    assert old.name in _live(drive)
    assert not any(f["trashed"] for f in drive._files.items.values())


def test_overlapping_uploads_do_not_create_same_day_duplicates(setup, tmp_path):
    drive = FakeDrive()
    path = tmp_path / DAY
    path.write_bytes(b"same synthetic envelope")
    original = drive._files.create

    def slow_create(*args, **kwargs):
        time.sleep(0.02)
        return original(*args, **kwargs)

    drive._files.create = slow_create
    with ThreadPoolExecutor(max_workers=4) as pool:
        ids = list(pool.map(lambda _: db_backup.drive_upload(drive, path, "SYNTHETIC_ROOT"), range(4)))
    assert len(set(ids)) == 1
    assert _live(drive) == [DAY]
    assert drive._files.n == 2


def _wait_lock(name, shared, entered, release):
    with backup_lock.locked(name, shared=shared):
        entered.set()
        assert release.wait(5)


def test_writer_and_reader_locks_coordinate_across_processes(setup):
    ctx = multiprocessing.get_context("fork")
    writer_entered, reader_entered, release_writer, release_reader = (ctx.Event() for _ in range(4))
    writer = ctx.Process(target=_wait_lock, args=(".private-snapshot.lock", False, writer_entered, release_writer))
    reader = ctx.Process(target=_wait_lock, args=(".private-snapshot.lock", True, reader_entered, release_reader))
    try:
        writer.start()
        assert writer_entered.wait(5)
        reader.start()
        assert not reader_entered.wait(0.1)
        release_writer.set()
        assert reader_entered.wait(5)
        release_reader.set()
        writer.join(5)
        reader.join(5)
        assert writer.exitcode == reader.exitcode == 0
    finally:
        release_writer.set()
        release_reader.set()
        for process in (writer, reader):
            if process.pid and process.is_alive():
                process.terminate()
                process.join(5)


def test_agent_map_links_to_operational_backup_policy():
    root = Path(__file__).resolve().parents[1]
    if not (root / "AGENTS.md").exists():
        root = Path.cwd()
    agent_map = (root / "AGENTS.md").read_text()
    assert "docs/CONFIG_BACKUP.md" in agent_map
    assert "**Zaxira (2027-01-01):**" not in agent_map


def test_drive_lock_serializes_separate_processes(setup, monkeypatch):
    from scripts import backup_drive

    ctx = multiprocessing.get_context("fork")
    active, peak = ctx.Value("i", 0), ctx.Value("i", 0)
    ready = ctx.Event()

    def observe(*args):
        with active.get_lock():
            active.value += 1
            peak.value = max(peak.value, active.value)
        time.sleep(0.03)
        with active.get_lock():
            active.value -= 1
        return "synthetic-id"

    def worker():
        assert ready.wait(5)
        assert backup_drive.upload(None, Path("synthetic"), "synthetic-root") == "synthetic-id"

    monkeypatch.setattr(backup_drive, "_upload", observe)
    workers = [ctx.Process(target=worker) for _ in range(3)]
    try:
        for process in workers:
            process.start()
        ready.set()
        for process in workers:
            process.join(5)
        assert [process.exitcode for process in workers] == [0, 0, 0]
        assert peak.value == 1 and active.value == 0
    finally:
        for process in workers:
            if process.pid and process.is_alive():
                process.terminate()
                process.join(5)


@pytest.mark.parametrize("kind", ["directory-link", "file-link", "public-directory", "public-file"])
def test_unsafe_lock_paths_are_rejected(setup, tmp_path, kind):
    folder = Path(os.environ["OISHA_DB_BACKUP_DIR"])
    folder.mkdir(mode=0o700)
    path = folder / ".drive-upload.lock"
    if kind == "directory-link":
        folder.rmdir()
        folder.symlink_to(tmp_path, target_is_directory=True)
    elif kind == "file-link":
        path.symlink_to(tmp_path / "untouched")
    elif kind == "public-directory":
        folder.chmod(0o755)
    else:
        path.write_bytes(b"synthetic lock")
        path.chmod(0o644)
    with pytest.raises((RuntimeError, OSError)), backup_lock.locked(".drive-upload.lock"):
        pytest.fail("unsafe lock must not be acquired")
    assert not (tmp_path / "untouched").exists()


@pytest.mark.parametrize("kind", ["regular-source", "private-file"])
def test_expected_source_and_subtree_must_be_directories(setup, tmp_path, kind):
    source, _, _ = setup
    if kind == "regular-source":
        source = tmp_path / "file-source"
        source.write_bytes(b"synthetic")
    else:
        source = tmp_path / "other-source"
        source.mkdir()
        (source / "oisha-private").write_bytes(b"synthetic")
    with pytest.raises(RuntimeError):
        config_backup.send_private(lambda _: pytest.fail("must not upload"), source, tmp_path)


def test_restore_refuses_symlink_parent(setup, tmp_path):
    source, public, pair = setup
    _, envelope = _capture(source, tmp_path)
    archive = tmp_path / DAY
    archive.write_bytes(envelope)
    alias = tmp_path / "alias"
    alias.symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(OSError):
        backup_restore.restore(archive, public, lambda b: pkcs7.pkcs7_decrypt_der(b, *pair, []), alias / "new")
    assert not (tmp_path / "new").exists()


def test_wrong_recipient_key_cannot_create_restored_files(setup, tmp_path):
    source, public, (cert, _) = setup
    _, envelope = _capture(source, tmp_path)
    archive = tmp_path / DAY
    archive.write_bytes(envelope)
    wrong = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    with pytest.raises(ValueError):
        backup_restore.restore(archive, public, lambda b: pkcs7.pkcs7_decrypt_der(b, cert, wrong, []), tmp_path / "new")
    assert not (tmp_path / "new").exists()


def test_authentication_enforces_envelope_size_limit(setup, tmp_path, monkeypatch):
    source, public, _ = setup
    _, envelope = _capture(source, tmp_path)
    monkeypatch.setattr(backup_auth, "MAX_ENVELOPE", 10)
    with pytest.raises(ValueError, match="too large"):
        backup_auth.verify(envelope, public, DAY)


def test_oversized_settings_are_not_uploaded(setup, tmp_path, monkeypatch):
    source = tmp_path / "synthetic-settings"
    source.write_bytes(b"synthetic oversized config")
    monkeypatch.setattr(backup_archive, "MAX_BYTES", 3)
    with pytest.raises(RuntimeError, match="too large"):
        config_backup.send(lambda _: pytest.fail("must not upload"), source, tmp_path)


def test_signer_refuses_unrestorable_envelope_size(setup, monkeypatch):
    monkeypatch.setattr(backup_auth, "MAX_ENVELOPE", 10)
    with pytest.raises(ValueError, match="too large"):
        backup_auth.sign(b"synthetic ciphertext", DAY)


@pytest.mark.parametrize("kind", ["input-outside", "output-outside", "parent-traversal", "output-symlink"])
def test_restore_paths_are_confined_to_offline_workspace(setup, tmp_path, tmp_path_factory, kind):
    source, public, _pair = setup
    _, envelope = _capture(source, tmp_path)
    archive = tmp_path / DAY
    archive.write_bytes(envelope)
    outside = tmp_path_factory.mktemp("outside-restore-workspace")
    output = tmp_path / "new"
    if kind == "input-outside":
        archive = outside / DAY
        archive.write_bytes(envelope)
    elif kind == "output-outside":
        output = outside / "new"
    elif kind == "parent-traversal":
        output = tmp_path / ".." / "escape"
    else:
        output.symlink_to(tmp_path / "symlink-target")
    with pytest.raises(ValueError):
        backup_restore.restore(archive, public, lambda _: pytest.fail("decrypt must not run"), output)
    assert not (outside / "new").exists()
    assert not (tmp_path / "symlink-target").exists()


def test_conflicting_same_name_copy_rejects_even_with_a_match(setup, tmp_path):
    drive = FakeDrive()
    path = tmp_path / DAY
    path.write_bytes(b"synthetic envelope")
    fid = db_backup.drive_upload(drive, path, "ROOT")
    bad = dict(drive._files.items[fid])
    bad.pop("id")
    bad["sha256Checksum"] = "conflicting"
    drive._files._new(bad)
    with pytest.raises(RuntimeError, match="already exists"):
        db_backup.drive_upload(drive, path, "ROOT")
    assert not any(f["trashed"] for f in drive._files.items.values())


def test_new_same_day_generations_are_both_retained(setup, tmp_path, monkeypatch):
    source, _, _ = setup
    ids = iter(["1" * 32, "2" * 32])
    monkeypatch.setattr(config_backup, "generation_id", lambda: next(ids))
    drive = FakeDrive()
    upload = lambda path: db_backup.drive_upload(drive, path, "ROOT")
    first = config_backup.send_private(upload, source, tmp_path, clock=lambda: 0)
    (source / "api.conf").write_bytes(b"synthetic next generation")
    second = config_backup.send_private(upload, source, tmp_path, clock=lambda: 0)
    assert first != second and _live(drive) == sorted([first, second])


def test_settings_changed_during_read_are_not_signed(setup, tmp_path, monkeypatch):
    from contextlib import contextmanager

    source = tmp_path / "synthetic-settings"
    source.write_bytes(b"SYNTHETIC_CONFIG=first")
    original = Path.open

    @contextmanager
    def changing_open(path, *args, **kwargs):
        with original(path, *args, **kwargs) as handle:
            if path != source:
                yield handle
                return

            class Reader:
                def fileno(self):
                    return handle.fileno()

                def read(self, size):
                    data = handle.read(size)
                    with original(source, "wb") as writer:
                        writer.write(b"SYNTHETIC_CONFIG=second")
                    return data

            yield Reader()

    monkeypatch.setattr(Path, "open", changing_open)
    with pytest.raises(RuntimeError, match="changed"):
        config_backup.send(lambda _: pytest.fail("must not upload"), source, tmp_path)
