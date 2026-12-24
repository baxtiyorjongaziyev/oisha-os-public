"""Retry helpers for the Telegram media Drive upload."""
from __future__ import annotations

import socket
import ssl
from typing import Any

UPLOAD_ATTEMPTS = 3


def is_transient(exc: BaseException) -> bool:
    """Network-level failures worth a retry: stale TLS socket, reset, timeout, DNS."""
    if isinstance(exc, (ssl.SSLError, ConnectionError, TimeoutError, socket.gaierror)):
        return True
    # httplib2.ServerNotFoundError (temporary DNS failure) without importing httplib2.
    return type(exc).__name__ == "ServerNotFoundError"


def find_existing(service: Any, name: str, folder: str) -> str | None:
    """ID of a file already named `name` in `folder`.

    A create can commit on Drive even when its response is lost, so a retry
    checks first to avoid uploading a duplicate.
    """
    safe = name.replace("\\", "\\\\").replace("'", "\'")
    resp = (
        service.files()
        .list(
            q=f"name = '{safe}' and '{folder}' in parents and trashed = false",
            fields="files(id)",
            pageSize=1,
            supportsAllDrives=True,
            includeItemsFromAllDrives=True,
        )
        .execute()
    )
    files = resp.get("files") or []
    return files[0]["id"] if files else None
