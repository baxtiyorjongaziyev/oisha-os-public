"""PR154 regressions. All keys, credentials, archives and Drive objects are synthetic."""
from __future__ import annotations

import datetime as dt
import gzip
import io
import json
import multiprocessing
import os
import subprocess
import sys
import tarfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ed25519, rsa
from cryptography.hazmat.primitives.serialization import pkcs7
from cryptography.x509.oid import NameOID

from scripts import (
    backup_archive,
    backup_auth,
    backup_lock,
    backup_restore,
    config_backup,
    db_backup,
)
from tests.test_db_backup import FakeDrive, _live

DAY = "oisha-private-1970-01-01.p7m"


@pytest.fixture
def setup(tmp_path, monkeypatch):
    """Generate disposable signer/recipient keys; never read a production key."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OISHA_DB_BACKUP_DIR", str(tmp_path / "work"))
    monkeypatch.setenv("OISHA_BACKUP_WRITERS_LOCKED", "1")
    signer = ed25519.Ed25519PrivateKey.generate()
    signing_path = tmp_path / "synthetic-signing.pem"
    signing_path.write_bytes(signer.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    signing_path.chmod(0o600)
    monkeypatch.setenv("OISHA_BACKUP_SIGNING_KEY_FILE", str(signing_path))
    public = signer.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    recipient = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "synthetic-recipient")])
    now = dt.datetime.now(dt.UTC)
    cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject).public_key(recipient.public_key())
            .serial_number(2).not_valid_before(now).not_valid_after(now + dt.timedelta(days=1))
            .sign(recipient, hashes.SHA256()))
    certificate = tmp_path / "synthetic-public.pem"
    certificate.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    monkeypatch.setattr(config_backup, "CERT_PATH", certificate)
    source = tmp_path / "synthetic-secrets"
    (source / "oisha-private" / "nested").mkdir(parents=True)
    (source / "oisha-private" / "empty").mkdir()
    (source / "oisha-private" / "nested" / ".demo.json").write_bytes(b'{"synthetic":true}')
    (source / "api.conf").write_bytes(b"SYNTHETIC_API=value\n")
    (source / "claude_oauth.env").write_bytes(b"SYNTHETIC_OAUTH=value\n")
    (source / "do-not-copy.pem").write_bytes(b"synthetic excluded key")
    (source / "unrelated.json").write_bytes(b"synthetic excluded file")
    return source, public, (cert, recipient)


def _capture(source, tmp_path):
    seen = {}

    def upload(path):
        assert path.stat().st_mode & 0o077 == 0
        assert not list(path.parent.glob("*.tar.gz"))
        seen[path.name] = path.read_bytes()

    name = config_backup.send_private(upload, source, tmp_path, clock=lambda: 0)
    return name, seen[name]


def _tar(entries):
    target = io.BytesIO()
    with tarfile.open(fileobj=target, mode="w:gz") as archive:
        for name, kind, value in entries:
            member = tarfile.TarInfo(name)
            member.type = kind
            if kind == tarfile.REGTYPE:
                member.size = len(value)
                archive.addfile(member, io.BytesIO(value))
            else:
                member.linkname = value.decode()
                archive.addfile(member)
    return target.getvalue()


def test_deployed_layout_nested_paths_and_offline_restore(setup, tmp_path, monkeypatch):
    source, public, pair = setup
    monkeypatch.setattr(config_backup, "PRIVATE_DIR", source)
    name, envelope = _capture(None, tmp_path)
    assert name == DAY
    assert b"SYNTHETIC_API" not in envelope and b"synthetic excluded key" not in envelope
    ciphertext = backup_auth.verify(envelope, public, DAY)
    data = pkcs7.pkcs7_decrypt_der(ciphertext, *pair, [])
    files, directories = backup_archive.unpack(data)
    assert files == {"api.conf": b"SYNTHETIC_API=value\n", "claude_oauth.env": b"SYNTHETIC_OAUTH=value\n",
                     "oisha-private/nested/.demo.json": b'{"synthetic":true}'}
    assert "oisha-private/empty" in directories
    archive = tmp_path / name
    archive.write_bytes(envelope)
    output = tmp_path / "isolated-restore"
    backup_restore.restore(archive, public, lambda sealed: pkcs7.pkcs7_decrypt_der(sealed, *pair, []), output)
    assert {str(p.relative_to(output)): p.read_bytes() for p in output.rglob("*") if p.is_file()} == files
    assert all(p.stat().st_mode & 0o077 == 0 for p in [output, *output.rglob("*")])


def test_root_credentials_work_without_private_subdirectory(setup, tmp_path):
    source, public, pair = setup
    (source / "oisha-private/nested/.demo.json").unlink()
    (source / "oisha-private/nested").rmdir()
    (source / "oisha-private/empty").rmdir()
    (source / "oisha-private").rmdir()
    _, envelope = _capture(source, tmp_path)
    contents, _ = backup_archive.unpack(pkcs7.pkcs7_decrypt_der(backup_auth.verify(envelope, public, DAY), *pair, []))
    assert set(contents) == {"api.conf", "claude_oauth.env"}


@pytest.mark.parametrize("kind", ["file-link", "directory-link", "source-link", "ancestor-link", "hardlink", "fifo"])
def test_links_and_special_files_never_reach_upload(setup, tmp_path, kind):
    source, _, _ = setup
    outside = tmp_path / "outside"
    outside.write_bytes(b"synthetic outside secret")
    if kind == "file-link":
        (source / "linked.env").symlink_to(outside)
    elif kind == "directory-link":
        (source / "oisha-private/linked").symlink_to(tmp_path, target_is_directory=True)
    elif kind == "source-link":
        alias = tmp_path / "alias"
        alias.symlink_to(source, target_is_directory=True)
        source = alias
    elif kind == "ancestor-link":
        alias = tmp_path / "alias"
        alias.symlink_to(tmp_path, target_is_directory=True)
        source = alias / source.name
    elif kind == "hardlink":
        os.link(outside, source / "linked.env")
    else:
        os.mkfifo(source / "pipe.conf")
    with pytest.raises(RuntimeError):
        config_backup.send_private(lambda _: pytest.fail("must not upload"), source, tmp_path)
    assert outside.read_bytes() == b"synthetic outside secret"


@pytest.mark.parametrize("change", ["replace", "add", "delete", "directory-swap", "rewrite"])
def test_rotation_during_snapshot_is_rejected(setup, tmp_path, monkeypatch, change):
    source, _, _ = setup
    original = backup_archive._read
    changed = False

    def mutate(fd, name, expected):
        nonlocal changed
        content = original(fd, name, expected)
        if not changed:
            changed = True
            target = source / "api.conf"
            if change == "replace":
                new = source / "new"
                new.write_bytes(b"next synthetic generation")
                new.replace(target)
            elif change == "add":
                (source / "new.env").write_bytes(b"new synthetic generation")
            elif change == "delete":
                target.unlink()
            elif change == "directory-swap":
                (source / "oisha-private").rename(source / "old-private")
                (source / "oisha-private").symlink_to(source / "old-private", target_is_directory=True)
            else:
                meta = target.stat()
                target.write_bytes(b"x" * meta.st_size)
                os.utime(target, ns=(meta.st_atime_ns, meta.st_mtime_ns))
        return content

    monkeypatch.setattr(backup_archive, "_read", mutate)
    with pytest.raises(RuntimeError):
        config_backup.send_private(lambda _: pytest.fail("mixed generation must not upload"), source, tmp_path)


@pytest.mark.parametrize("limit", ["MAX_BYTES", "MAX_FILES"])
def test_snapshot_size_and_entry_limits_fail_closed(setup, tmp_path, monkeypatch, limit):
    source, _, _ = setup
    monkeypatch.setattr(backup_archive, limit, 1)
    with pytest.raises(RuntimeError):
        config_backup.send_private(lambda _: pytest.fail("must not upload"), source, tmp_path)


def test_writer_coordination_must_be_explicit(setup, tmp_path, monkeypatch):
    source, _, _ = setup
    monkeypatch.delenv("OISHA_BACKUP_WRITERS_LOCKED")
    with pytest.raises(RuntimeError, match="coordination"):
        config_backup.send_private(lambda _: pytest.fail("must not upload"), source, tmp_path)


@pytest.mark.parametrize("problem", ["missing", "public-permissions", "symlink", "wrong-type"])
def test_signer_configuration_fails_without_upload(setup, tmp_path, monkeypatch, problem):
    source, _, _ = setup
    path = Path(os.environ["OISHA_BACKUP_SIGNING_KEY_FILE"])
    if problem == "missing":
        monkeypatch.delenv("OISHA_BACKUP_SIGNING_KEY_FILE")
    elif problem == "public-permissions":
        path.chmod(0o644)
    elif problem == "symlink":
        alias = tmp_path / "signer-link"
        alias.symlink_to(path)
        monkeypatch.setenv("OISHA_BACKUP_SIGNING_KEY_FILE", str(alias))
    else:
        path.write_bytes(rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    with pytest.raises((RuntimeError, OSError, TypeError)):
        config_backup.send_private(lambda _: pytest.fail("must not upload"), source, tmp_path)


@pytest.mark.parametrize("tamper", ["ciphertext", "signature", "name", "version", "unsigned", "legacy", "wrong-key"])
def test_authentication_precedes_decryption_and_extraction(setup, tmp_path, tamper):
    source, public, _ = setup
    _, envelope = _capture(source, tmp_path)
    body = json.loads(envelope)
    if tamper == "ciphertext":
        body["payload"] = "AAAA"
    elif tamper == "signature":
        body["signature"] = "AAAA"
    elif tamper == "name":
        body["name"] = "oisha-private-1970-01-02.p7m"
    elif tamper == "version":
        body["version"] = "untrusted-version"
    elif tamper == "unsigned":
        body.pop("signature")
    elif tamper == "legacy":
        body = "legacy CMS is not authenticated"
    else:
        public = ed25519.Ed25519PrivateKey.generate().public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    archive = tmp_path / DAY
    archive.write_bytes(json.dumps(body).encode())
    output = tmp_path / "must-not-exist"
    with pytest.raises((ValueError, InvalidSignature)):
        backup_restore.restore(archive, public, lambda _: pytest.fail("decrypt must not run"), output)
    assert not output.exists()


@pytest.mark.parametrize("entry", [
    ("../escape.env", tarfile.REGTYPE, b"x"),
    ("/absolute.env", tarfile.REGTYPE, b"x"),
    ("oisha-private/../escape", tarfile.REGTYPE, b"x"),
    ("oisha-private\\escape.env", tarfile.REGTYPE, b"x"),
    ("oisha-private/C:escape", tarfile.REGTYPE, b"x"),
    ("./api.conf", tarfile.REGTYPE, b"x"),
    ("unknown.pem", tarfile.REGTYPE, b"x"),
    ("oisha-private/link", tarfile.SYMTYPE, b"../../outside"),
    ("oisha-private/hard", tarfile.LNKTYPE, b"../../outside"),
    ("oisha-private/fifo", tarfile.FIFOTYPE, b""),
])
def test_unsafe_tar_members_are_rejected_before_writes(setup, tmp_path, entry):
    _, public, _ = setup
    archive = tmp_path / DAY
    archive.write_bytes(backup_auth.sign(b"synthetic CMS", DAY))
    output = tmp_path / "must-not-exist"
    with pytest.raises(ValueError):
        backup_restore.restore(archive, public, lambda _: _tar([entry]), output)
    assert not output.exists()


@pytest.mark.parametrize("entries", [
    [("api.conf", tarfile.REGTYPE, b"one"), ("api.conf", tarfile.REGTYPE, b"two")],
    [("oisha-private/a", tarfile.REGTYPE, b"x"), ("oisha-private/a/b", tarfile.REGTYPE, b"y")],
])
def test_duplicate_and_conflicting_paths_fail(entries):
    with pytest.raises(ValueError):
        backup_archive.unpack(_tar(entries))


def test_truncated_gzip_and_expansion_limit_are_rejected(setup, tmp_path, monkeypatch):
    _, public, _ = setup
    archive = tmp_path / DAY
    archive.write_bytes(backup_auth.sign(b"synthetic CMS", DAY))
    data = _tar([("api.conf", tarfile.REGTYPE, b"data")])
    with pytest.raises((EOFError, OSError)):
        backup_restore.restore(archive, public, lambda _: data[:-6], tmp_path / "truncated")
    monkeypatch.setattr(backup_archive, "MAX_TAR_BYTES", 10)
    with pytest.raises(ValueError, match="too large"):
        backup_archive.unpack(gzip.compress(b"x" * 100))
    assert not (tmp_path / "truncated").exists()


def test_restore_refuses_existing_destination(setup, tmp_path):
    source, public, pair = setup
    _, envelope = _capture(source, tmp_path)
    archive = tmp_path / DAY
    archive.write_bytes(envelope)
    output = tmp_path / "existing"
    output.mkdir()
    (output / "marker").write_bytes(b"must remain")
    with pytest.raises(FileExistsError):
        backup_restore.restore(archive, public, lambda b: pkcs7.pkcs7_decrypt_der(b, *pair, []), output)
    assert list(output.iterdir()) == [output / "marker"]
    assert (output / "marker").read_bytes() == b"must remain"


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
