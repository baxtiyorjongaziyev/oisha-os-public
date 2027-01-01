"""Server sozlamalari faylining shifrlangan nusxasini har kecha Google Driveʼga yuboradi.

Fayl ochiq sertifikat (``deploy/keys/config-backup-cert.pem``) bilan shifrlanadi
(CMS, AES-256). Uni ochadigan yopiq kalit serverda ham, repoda ham yoʻq: u faqat
egasida turadi. Shifrlanmagan nusxa diskka yozilmaydi.

Tiklash: ``docs/CONFIG_BACKUP.md``.
"""
from __future__ import annotations

import os
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from cryptography import x509
from cryptography.hazmat.primitives.ciphers.algorithms import AES256
from cryptography.hazmat.primitives.serialization import Encoding, pkcs7

ROOT = Path(__file__).resolve().parent.parent
CERT_PATH = ROOT / "deploy" / "keys" / "config-backup-cert.pem"
SOURCE_PATH = ROOT / ".env"
PREFIX = "oisha-config-"
SUFFIX = ".p7m"


def encrypt(data: bytes, cert_pem: bytes) -> bytes:
    return (
        pkcs7.PKCS7EnvelopeBuilder()
        .set_data(data)
        .set_content_encryption_algorithm(AES256)
        .add_recipient(x509.load_pem_x509_certificate(cert_pem))
        .encrypt(Encoding.DER, [pkcs7.PKCS7Options.Binary])
    )


def send(upload, source: Path | None = None, folder: Path | None = None, clock=time.time) -> str:
    """Shifrlangan nusxani ``upload(path)`` ga beradi va fayl nomini qaytaradi."""
    source = source or SOURCE_PATH
    data = source.read_bytes() if source.is_file() else b""
    if not data.strip():
        raise RuntimeError("sozlamalar fayli topilmadi yoki boʻsh")
    day = time.strftime("%Y-%m-%d", time.gmtime(clock() + 5 * 3600))
    sealed = encrypt(data, CERT_PATH.read_bytes())
    with TemporaryDirectory(dir=folder or os.environ.get("OISHA_DB_BACKUP_DIR")) as scratch:
        path = Path(scratch) / f"{PREFIX}{day}{SUFFIX}"
        path.write_bytes(sealed)
        upload(path)
    return path.name
