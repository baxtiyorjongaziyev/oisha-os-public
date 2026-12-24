"""Allowed remote MCP OAuth clients and browser origins (Claude, ChatGPT, Gemini)."""

from __future__ import annotations

from typing import Optional
from urllib.parse import urlsplit

CLAUDE_CALLBACKS = {
    "https://claude.ai/api/mcp/auth_callback",
    "https://claude.com/api/mcp/auth_callback",
}
CHATGPT_EXACT_CALLBACK = "https://chatgpt.com/connector_platform_oauth_redirect"
CHATGPT_PREFIX = "/connector/oauth/"
GOOGLE_CALLBACK_HOSTS = {
    "oauth-redirect.googleusercontent.com",
    "oauth-redirect-sandbox.googleusercontent.com",
    "oauth-redirect-test.googleusercontent.com",
}


def allowed_origins(public_host: str) -> list[str]:
    """Trusted browser origins for MCP DNS rebinding protection."""
    return [
        f"https://{public_host}",
        "https://claude.ai",
        "https://claude.com",
        "https://chatgpt.com",
        "https://gemini.google.com",
        "http://127.0.0.1:*",
    ]


def callback_platform(uri: str) -> Optional[str]:
    """Return the trusted client platform name for a redirect URI, or None."""
    raw = str(uri or "").strip()
    if not raw or any(ch.isspace() for ch in raw):
        return None
    parts = urlsplit(raw)
    if parts.scheme != "https" or parts.fragment or parts.username or parts.password:
        return None
    if raw in CLAUDE_CALLBACKS:
        return "Claude"
    if parts.netloc == "chatgpt.com" and not parts.query:
        if raw == CHATGPT_EXACT_CALLBACK:
            return "ChatGPT"
        suffix = parts.path[len(CHATGPT_PREFIX):] if parts.path.startswith(CHATGPT_PREFIX) else ""
        if suffix and ".." not in parts.path and "/" not in suffix:
            return "ChatGPT"
    if (
        parts.netloc in GOOGLE_CALLBACK_HOSTS
        and parts.path.startswith(("/r/", "/a/"))
        and len(parts.path) > 3
        and ".." not in parts.path
    ):
        return "Gemini"
    return None


def valid_callback(uri: str) -> bool:
    """True when ``uri`` belongs to an explicitly allowed MCP OAuth client."""
    return callback_platform(uri) is not None
