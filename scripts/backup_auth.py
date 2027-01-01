"""Versioned signatures over CMS ciphertext using an independent Ed25519 key.

The recipient's decryption key is never needed here. Verification keys must be
obtained outside Drive; a key embedded in the backup is never trusted.
"""
from __future__ import annotations

import base64
import json
import os
import re
import stat

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

VERSION = "oisha-backup-v1"
DOMAIN = b"oisha-backup-v1\x00"
MAX_ENVELOPE = 192 * 1024 * 1024
NAME = re.compile(r"oisha-(?:config|private)-\d{4}-\d{2}-\d{2}(?:-[0-9a-f]{32})?\.p7m\Z")


def _canonical(body: dict) -> bytes:
    return DOMAIN + json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def signing_key() -> Ed25519PrivateKey:
    path = os.environ.get("OISHA_BACKUP_SIGNING_KEY_FILE", "")
    if not path:
        raise RuntimeError("backup signing key is not configured")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as handle:
        meta = os.fstat(handle.fileno())
        if not stat.S_ISREG(meta.st_mode) or meta.st_uid != os.getuid() or meta.st_nlink != 1 or meta.st_mode & 0o077:
            raise RuntimeError("backup signing key permissions are unsafe")
        key = serialization.load_pem_private_key(handle.read(65536), password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise TypeError("backup signing key must be Ed25519")
    return key


def sign(ciphertext: bytes, name: str) -> bytes:
    if not NAME.fullmatch(name):
        raise ValueError("invalid backup name")
    body = {"version": VERSION, "name": name, "payload": base64.b64encode(ciphertext).decode("ascii")}
    body["signature"] = base64.b64encode(signing_key().sign(_canonical(body))).decode("ascii")
    envelope = json.dumps(body, sort_keys=True, separators=(",", ":")).encode("ascii")
    if len(envelope) > MAX_ENVELOPE:
        raise ValueError("backup envelope is too large")
    return envelope


def verify(envelope: bytes, trusted_public_pem: bytes, expected_name: str) -> bytes:
    """Return CMS bytes only after checking the externally pinned public key."""
    if len(envelope) > MAX_ENVELOPE:
        raise ValueError("backup envelope is too large")
    body = json.loads(envelope)
    if not isinstance(body, dict) or set(body) != {"version", "name", "payload", "signature"}:
        raise ValueError("unsigned or unknown backup format")
    if body["version"] != VERSION or body["name"] != expected_name or not NAME.fullmatch(expected_name):
        raise ValueError("backup version or name does not match")
    signature = base64.b64decode(body.pop("signature"), validate=True)
    key = serialization.load_pem_public_key(trusted_public_pem)
    if not isinstance(key, Ed25519PublicKey):
        raise TypeError("backup verification key must be Ed25519")
    key.verify(signature, _canonical(body))
    return base64.b64decode(body["payload"], validate=True)
