"""Server sozlamalari va maxfiy papkaning shifrlangan nusxasini har kecha Google Driveʼga yuboradi.

Nusxalar ochiq sertifikat (``deploy/keys/config-backup-cert.pem``) bilan shifrlanadi
(CMS, AES-256). Ularni ochadigan yopiq kalit serverda ham, repoda ham yoʻq: u faqat
egasida turadi. Shifrlanmagan nusxa diskka yozilmaydi.

Tiklash: ``docs/CONFIG_BACKUP.md``.
"""
from __future__ import annotations

import io
import os
import tarfile
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from cryptography import x509
from cryptography.hazmat.primitives.ciphers.algorithms import AES256
from cryptography.hazmat.primitives.serialization import Encoding, pkcs7

ROOT = Path(__file__).resolve().parent.parent
CERT_PATH = ROOT / "deploy" / "keys" / "config-backup-cert.pem"
SOURCE_PATH = ROOT / ".env"
PRIVATE_DIR = Path("/home/deploy/.secrets/oisha-private")
EXTRA_NAMES = ("claude_oauth.env", "capi-ingest.conf")  # PRIVATE_DIR yonidagi fayllar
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


def _seal(upload, prefix: str, data: bytes, folder: Path | None, clock) -> str:
    """Shifrlangan nusxani ``upload(path)`` ga beradi va fayl nomini qaytaradi."""
    day = time.strftime("%Y-%m-%d", time.gmtime(clock() + 5 * 3600))
    sealed = encrypt(data, CERT_PATH.read_bytes())
    with TemporaryDirectory(dir=folder or os.environ.get("OISHA_DB_BACKUP_DIR")) as scratch:
        path = Path(scratch) / f"{prefix}{day}{SUFFIX}"
        path.write_bytes(sealed)
        upload(path)
    return path.name


def send(upload, source: Path | None = None, folder: Path | None = None, clock=time.time) -> str:
    """Sozlamalar faylini yuboradi."""
    source = source or SOURCE_PATH
    data = source.read_bytes() if source.is_file() else b""
    if not data.strip():
        raise RuntimeError("sozlamalar fayli topilmadi yoki boʻsh")
    return _seal(upload, PREFIX, data, folder, clock)


def send_private(upload, source: Path | None = None, folder: Path | None = None, clock=time.time) -> str:
    """Maxfiy papka va ``EXTRA_NAMES`` fayllarini xotirada bitta ``tar.gz`` qilib yuboradi.

    Qoʻshimcha fayl yoʻq boʻlsa, qolganlari yuboriladi, soʻng xato koʻtariladi.
    """
    source = source or PRIVATE_DIR
    files = sorted(p for p in source.glob("*") if p.is_file() and not p.is_symlink())
    if not files:
        raise RuntimeError("maxfiy papka topilmadi yoki boʻsh")
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for path in files:
            archive.add(path, arcname=f"{PRIVATE_DIR.name}/{path.name}")
        extras = [source.parent / name for name in EXTRA_NAMES]
        for path in filter(Path.is_file, extras):
            archive.add(path, arcname=path.name)
    name = _seal(upload, PRIVATE_PREFIX, buffer.getvalue(), folder, clock)
    missing = [path.name for path in extras if not path.is_file()]
    if missing:
        raise RuntimeError("zaxiraga kirmadi, serverda topilmadi: " + ", ".join(missing))
    return name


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
