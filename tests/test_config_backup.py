"""Sozlamalar faylining shifrlangan zaxirasi: faqat yopiq kalit bilan ochiladi."""
import datetime as dt
import io
import sys
import tarfile
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import pkcs7
from cryptography.x509.oid import NameOID

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from scripts import backup_auth, config_backup, db_backup
from tests.test_db_backup import FakeDrive, _live


def unseal(envelope, name):
    public = backup_auth.signing_key().public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    return backup_auth.verify(envelope, public, name)


@pytest.fixture(autouse=True)
def isolated_backup_folder(tmp_path, monkeypatch):
    monkeypatch.setenv("OISHA_DB_BACKUP_DIR", str(tmp_path / "backup-work"))


SAMPLE = b"DEMO_NAME=qiymat\r\nDEMO_OTHER=o\xca\xbbzbek\n"


@pytest.fixture
def pair(tmp_path, monkeypatch):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "test")])
    now = dt.datetime.now(dt.UTC)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(1).not_valid_before(now).not_valid_after(now + dt.timedelta(days=1))
            .sign(key, hashes.SHA256()))
    path = tmp_path / "cert.pem"
    path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    monkeypatch.setattr(config_backup, "CERT_PATH", path)
    monkeypatch.setattr(config_backup, "generation_id", lambda: "0" * 32)
    signing = Ed25519PrivateKey.generate()
    monkeypatch.setattr(backup_auth, "signing_key", lambda: signing)
    monkeypatch.setenv("OISHA_BACKUP_WRITERS_LOCKED", "1")
    return cert, key


def test_sealed_copy_opens_only_with_private_key(tmp_path, pair):
    source = tmp_path / "settings"
    source.write_bytes(SAMPLE)
    seen = {}
    name = config_backup.send(lambda p: seen.update({p.name: p.read_bytes()}), source, tmp_path, clock=lambda: 0)
    assert name == "oisha-config-1970-01-01-00000000000000000000000000000000.p7m"
    assert b"DEMO_NAME" not in seen[name] and b"qiymat" not in seen[name]
    assert pkcs7.pkcs7_decrypt_der(unseal(seen[name], name), *pair, []) == SAMPLE
    assert not list(tmp_path.rglob("*.p7m"))


@pytest.mark.parametrize("content", [None, b"", b" \n"])
def test_missing_or_empty_file_is_an_error(tmp_path, pair, content):
    source = tmp_path / "settings"
    if content is not None:
        source.write_bytes(content)
    with pytest.raises(RuntimeError, match="topilmadi yoki boʻsh"):
        config_backup.send(lambda p: pytest.fail("yuklanmasligi kerak"), source, tmp_path)


def test_committed_certificate_is_public_and_usable():
    pem = (config_backup.ROOT / "deploy" / "keys" / "config-backup-cert.pem").read_bytes()
    assert b"PRIVATE" not in pem
    assert SAMPLE not in config_backup.encrypt(SAMPLE, pem)


def test_drive_keeps_database_and_config_copies_apart(tmp_path):
    drive = FakeDrive()
    for day in range(1, 5):
        for name in (f"oisha-db-2026-12-0{day}.sqlite.gz", f"oisha-config-2026-12-0{day}.p7m"):
            (tmp_path / name).write_bytes(name.encode())
            db_backup.drive_upload(drive, tmp_path / name, "ROOT", keep=2)
    assert _live(drive) == [
        "oisha-config-2026-12-01.p7m", "oisha-config-2026-12-02.p7m",
        "oisha-config-2026-12-03.p7m", "oisha-config-2026-12-04.p7m",
        "oisha-db-2026-12-03.sqlite.gz", "oisha-db-2026-12-04.sqlite.gz",
    ]


def test_config_failure_alerts_without_leaking(monkeypatch):
    sent = []
    monkeypatch.setenv("GDRIVE_OFFLOAD_FOLDER_ID", "ROOT")
    monkeypatch.setattr(db_backup, "_send", sent.append)
    monkeypatch.setattr(config_backup, "send_all", lambda upload: (_ for _ in ()).throw(ValueError("SECRET-123")))
    assert db_backup.backup_config() is False
    assert len(sent) == 1 and "ValueError" in sent[0] and "SECRET-123" not in sent[0]


def test_config_copy_still_runs_when_database_copy_fails(monkeypatch):
    calls = []
    monkeypatch.setattr(db_backup, "backup_database", lambda: False)
    monkeypatch.setattr(db_backup, "backup_config", lambda: calls.append(1) or True)
    assert db_backup.main() == 1
    assert calls == [1]


def test_private_folder_is_sealed_as_one_archive(tmp_path, pair):
    source = tmp_path / "private"
    source.mkdir()
    (source / "a.conf").write_bytes(b'{"demo": 1}')
    (source / "b.env").write_bytes(b"[]")
    seen = {}
    name = config_backup.send_private(
        lambda p: seen.update({p.name: p.read_bytes()}), source, tmp_path, clock=lambda: 0)
    assert name == "oisha-private-1970-01-01-00000000000000000000000000000000.p7m"
    plain = pkcs7.pkcs7_decrypt_der(unseal(seen[name], name), *pair, [])
    with tarfile.open(fileobj=io.BytesIO(plain)) as archive:
        assert {m.name: archive.extractfile(m).read() for m in archive} == {"a.conf": b'{"demo": 1}', "b.env": b"[]"}


def test_missing_private_folder_is_an_error(tmp_path, pair):
    with pytest.raises(RuntimeError, match="maxfiy papka"):
        config_backup.send_private(lambda p: pytest.fail("yuklanmasligi kerak"), tmp_path / "yoq", tmp_path)


def test_one_failed_copy_does_not_stop_the_other(monkeypatch):
    done = []
    monkeypatch.setattr(config_backup, "send", lambda upload: (_ for _ in ()).throw(RuntimeError("birinchi")))
    monkeypatch.setattr(config_backup, "send_private", lambda upload: done.append(1) or "x")
    with pytest.raises(RuntimeError, match="birinchi"):
        config_backup.send_all(None)
    assert done == [1]
