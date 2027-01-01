"""Server sozlamalari va maxfiy papkaning shifrlangan nusxasini har kecha Google Driveʼga yuboradi.

Nusxalar ochiq sertifikat (``deploy/keys/config-backup-cert.pem``) bilan shifrlanadi
(CMS, AES-256). Ularni ochadigan yopiq kalit serverda ham, repoda ham yoʻq: u faqat
egasida turadi. Shifrlanmagan nusxa diskka yozilmaydi.

Tiklash: ``docs/CONFIG_BACKUP.md``.
"""
from __future__ import annotations

import os
import time
import uuid
from pathlib import Path
from tempfile import TemporaryDirectory

from cryptography import x509
from cryptography.hazmat.primitives.ciphers.algorithms import AES256
from cryptography.hazmat.primitives.serialization import Encoding, pkcs7

ROOT = Path(__file__).resolve().parent.parent
CERT_PATH = ROOT / "deploy" / "keys" / "config-backup-cert.pem"
SOURCE_PATH = ROOT / ".env"
PRIVATE_DIR = Path("/home/deploy/.secrets")
PREFIX = "oisha-config-"
PRIVATE_PREFIX = "oisha-private-"
SUFFIX = ".p7m"


def encrypt(data: bytes, cert_pem: bytes) -> bytes:
    return (
        pkcs7.PKCS7EnvelopeBuilder()
        .set_data(data)
        .set_content_encryption_algorithm(AES256)
        .add_recipient(x509.load_pem_x509_certificate(cert_pem))
        .encrypt(Encoding.DER, [pkcs7.PKCS7Options.Binary])
    )


def generation_id() -> str:
    return uuid.uuid4().hex


def _seal(upload, prefix: str, data: bytes, folder: Path | None, clock) -> str:
    """Shifrlangan nusxani ``upload(path)`` ga beradi va fayl nomini qaytaradi."""
    day = time.strftime("%Y-%m-%d", time.gmtime(clock() + 5 * 3600))
    from scripts import backup_auth

    name = f"{prefix}{day}-{generation_id()}{SUFFIX}"
    sealed = backup_auth.sign(encrypt(data, CERT_PATH.read_bytes()), name)
    with TemporaryDirectory(dir=folder or os.environ.get("OISHA_DB_BACKUP_DIR")) as scratch:
        path = Path(scratch) / name
        # Scratch is 0700; the envelope itself is private as well.
        path.write_bytes(sealed)
        path.chmod(0o600)
        upload(path)
    return path.name


def send(upload, source: Path | None = None, folder: Path | None = None, clock=time.time) -> str:
    """Sozlamalar faylini yuboradi."""
    from scripts.backup_archive import MAX_BYTES

    source = source or SOURCE_PATH
    data = b""
    if source.is_file():
        with source.open("rb") as handle:
            before = os.fstat(handle.fileno())
            data = handle.read(MAX_BYTES + 1)
            after = os.fstat(handle.fileno())
        from scripts.backup_archive import _fingerprint

        if _fingerprint(before) != _fingerprint(after) or _fingerprint(after) != _fingerprint(source.stat()):
            raise RuntimeError("settings changed during snapshot")
    if len(data) > MAX_BYTES:
        raise RuntimeError("settings backup is too large")
    if not data.strip():
        raise RuntimeError("sozlamalar fayli topilmadi yoki boʻsh")
    return _seal(upload, PREFIX, data, folder, clock)


def send_private(upload, source: Path | None = None, folder: Path | None = None, clock=time.time) -> str:
    """Maxfiy papkadagi fayllarni xotirada bitta ``tar.gz`` qilib yuboradi."""
    from scripts.backup_archive import build
    from scripts.backup_lock import locked

    if os.environ.get("OISHA_BACKUP_WRITERS_LOCKED") != "1":
        raise RuntimeError("private snapshot writer coordination is not configured")
    with locked(".private-snapshot.lock", shared=True):
        data = build(source or PRIVATE_DIR)
    return _seal(upload, PRIVATE_PREFIX, data, folder, clock)


def send_all(upload) -> str:
    """Ikkala nusxani yuboradi: biri xato bersa ham, ikkinchisi yuboriladi."""
    names, error = [], None
    for job in (send, send_private):
        try:
            names.append(job(upload))
        except Exception as exc:  # noqa: BLE001 - re-raised below after both jobs ran
            error = error or exc
    if error:
        raise error
    return ", ".join(names)
