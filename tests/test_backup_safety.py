"""PR154 regressions. All keys, credentials, archives and Drive objects are synthetic."""
from __future__ import annotations

import datetime as dt
import gzip
import io
import json
import os
import tarfile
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
    backup_restore,
    config_backup,
)

DAY = "oisha-private-1970-01-01-00000000000000000000000000000000.p7m"


@pytest.fixture
def setup(tmp_path, monkeypatch):
    """Generate disposable signer/recipient keys; never read a production key."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OISHA_DB_BACKUP_DIR", str(tmp_path / "work"))
    monkeypatch.setenv("OISHA_BACKUP_WRITERS_LOCKED", "1")
    monkeypatch.setattr(config_backup, "generation_id", lambda: "0" * 32)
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



def test_archive_entry_limit_excludes_synthetic_root(tmp_path, monkeypatch):
    source = tmp_path / "synthetic-source"
    source.mkdir()
    monkeypatch.setattr(backup_archive, "MAX_FILES", 3)
    for i in range(3):
        (source / f"{i}.env").write_bytes(b"synthetic")
    assert len(backup_archive.unpack(backup_archive.build(source))[0]) == 3
    (source / "extra.env").write_bytes(b"synthetic")
    with pytest.raises(RuntimeError, match="too many"):
        backup_archive.build(source)


@pytest.mark.parametrize("name", ["bad:env.conf", "bad\\env.conf"])
def test_invalid_archive_names_fail_before_file_reads(setup, monkeypatch, name):
    source, _, _ = setup
    (source / name).write_bytes(b"synthetic")
    monkeypatch.setattr(backup_archive, "_read", lambda *args: pytest.fail("must reject during enumeration"))
    with pytest.raises(RuntimeError, match="constraints"):
        backup_archive.build(source)


def test_long_paths_are_rejected_before_building_archive(setup):
    source, _, _ = setup
    parent = source / "oisha-private" / ("a" * 200) / ("b" * 200) / ("c" * 200)
    parent.mkdir(parents=True)
    (parent / "sample.json").write_bytes(b"synthetic")
    with pytest.raises(RuntimeError, match="constraints"):
        backup_archive.build(source)
