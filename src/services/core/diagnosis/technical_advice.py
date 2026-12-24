"""Send a fixed topic id to the isolated reviewer, never logs or user input."""
import asyncio
import json
import logging

from src.services.utils.subscription_policy import strict_mode

_SOCKET = "/run/oisha-self-improve.sock"
_TOPICS = {
    "imports": ("modulenotfound", "importerror"),
    "sqlite": ("database is locked", "sqlite_busy"),
    "quota": ("http 429", "too many requests", "ratelimiterror"),
    "timeout": ("timeout", "timed out"),
    "types": ("typeerror", "attributeerror", "nonetype"),
    "exceptions": ("silent_except",),
}
log = logging.getLogger(__name__)


def _classify(error: str) -> str | None:
    text = error[:1000].lower()
    for topic, markers in _TOPICS.items():
        if any(marker in text for marker in markers):
            return topic
    return None


async def _fetch(topic: str) -> str | None:
    reader, writer = await asyncio.open_unix_connection(_SOCKET, limit=8192)
    try:
        writer.write(topic.encode("ascii") + b"\n")
        await writer.drain()
        response = json.loads(await reader.readline())
    finally:
        writer.close()
        await writer.wait_closed()
    if isinstance(response, str) and 0 < len(response.strip()) <= 600:
        return response.strip()
    return None


async def on_limit(error: str, default: str) -> str:
    topic = _classify(error)
    if not strict_mode() or not topic or not hasattr(asyncio, "open_unix_connection"):
        return default
    try:
        async with asyncio.timeout(65):
            suggestion = await _fetch(topic)
    except (ValueError, OSError, RecursionError, asyncio.IncompleteReadError):
        return default
    if suggestion:
        log.info("Oisha technical suggestion provider=opencode-go topic=%s", topic)
        return f"OpenCode taklifi (tekshirilmagan) — {suggestion}\n{default}"
    return default
