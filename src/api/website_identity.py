"""Check the dedicated production website bearer only on the storage action route."""
from __future__ import annotations

import hashlib
import hmac
import re
from pathlib import Path

from starlette.requests import HTTPConnection

from src.api.rbac import Permission, Principal, Role

_ROUTE = "/api/website/storage"
_VERIFIER = Path("/etc/oisha/website-storage.sha256")


def website_principal(connection: HTTPConnection) -> Principal | None:
    scope = connection.scope
    if scope.get("type") != "http" or scope.get("method") != "POST" or scope.get("path") != _ROUTE:
        return None
    authorization = connection.headers.get("authorization", "")
    if not re.fullmatch(r"Bearer jbweb_[A-Za-z0-9_-]{64}", authorization):
        return None
    try:
        if _VERIFIER.is_symlink():
            return None
        expected = _VERIFIER.read_bytes().strip()
    except OSError:
        return None
    actual = hashlib.sha256(authorization[7:].encode("ascii")).hexdigest().encode("ascii")
    if not hmac.compare_digest(actual, expected):
        return None
    return Principal(
        subject="jonbranding-web", role=Role.SERVICE, auth_type="bearer",
        scopes=frozenset({Permission.WEBSITE_STORAGE.value}), path_prefix=_ROUTE,
    )
