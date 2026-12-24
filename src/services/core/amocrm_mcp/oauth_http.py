"""ASGI bearer and legacy secret-path guards for remote MCP connectors."""

from __future__ import annotations

import hmac
from typing import Any


class BearerAuth:
    """ASGI guard: ``Authorization: Bearer <secret>`` or ``/k/<secret>/mcp`` path.

    The path form exists for clients that cannot send custom headers
    (claude.ai custom connectors). nginx must not log those URLs.
    """

    def __init__(self, app: Any, secret: str) -> None:
        if len(secret) < 32:
            raise RuntimeError("AMOCRM_MCP_TOKEN must be at least 32 characters")
        self.app = app
        self._secret = secret.encode()

    def _ok(self, candidate: str) -> bool:
        return hmac.compare_digest(candidate.encode(), self._secret)

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        path = scope.get("path", "")
        if path == "/healthz":
            return await _plain(send, 200, b"ok")
        authorized = False
        if path.startswith("/k/"):
            parts = path.split("/", 3)
            if len(parts) == 4 and self._ok(parts[2]) and parts[3] == "mcp":
                scope = dict(scope, path="/mcp", raw_path=b"/mcp", oisha_auth="path")
                authorized = True
        else:
            headers = dict(scope.get("headers") or [])
            auth = headers.get(b"authorization", b"").decode("latin-1")
            if auth.lower().startswith("bearer ") and self._ok(auth[7:].strip()):
                scope = dict(scope, oisha_auth="header")
                authorized = True
        if not authorized:
            return await _plain(send, 401, b"unauthorized")
        await self.app(scope, receive, send)


class SecretPath:
    """ASGI wrapper: /healthz, and the legacy /k/<secret>/mcp path as a bearer token."""

    def __init__(self, app: Any, secret: str) -> None:
        self.app = app
        self._secret = secret.encode()

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] == "http":
            path = scope.get("path", "")
            if path == "/healthz":
                return await _plain(send, 200, b"ok")
            if path.startswith("/k/"):
                parts = path.split("/", 3)
                if not (len(parts) == 4 and parts[3] == "mcp" and len(self._secret) >= 32
                        and hmac.compare_digest(parts[2].encode(), self._secret)):
                    return await _plain(send, 401, b"unauthorized")
                headers = [(k, v) for k, v in scope.get("headers") or [] if k != b"authorization"]
                headers.append((b"authorization", b"Bearer " + self._secret))
                scope = dict(scope, path="/mcp", raw_path=b"/mcp", headers=headers,
                             oisha_auth="path")
        await self.app(scope, receive, send)


async def _plain(send: Any, status: int, body: bytes) -> None:
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"text/plain"), (b"cache-control", b"no-store")]})
    await send({"type": "http.response.body", "body": body})
