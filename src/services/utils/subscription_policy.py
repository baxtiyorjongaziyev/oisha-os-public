"""Account and spend checks for Oisha background Codex calls."""
import asyncio
import json
import os
import tempfile
import time
from pathlib import Path

_expiry = 0.0
_reason = "unverified"


class SubscriptionUnavailable(Exception):
    """The caller must pause this task without trying a metered provider."""

    def __init__(self, reason: str = "unavailable"):
        self.reason = reason
        super().__init__(reason)


def strict_mode() -> bool:
    return os.getenv("OISHA_SUBSCRIPTION_ONLY") == "1"


def _verdict(account: dict, limits: dict) -> str:
    plan = account.get("planType")
    if (account.get("type") != "chatgpt" or plan not in ("prolite", "pro", "plus")
            or limits.get("limitId") != "codex" or limits.get("planType") != plan):
        return "unverified"
    credits = limits.get("credits")
    if (not isinstance(credits, dict) or credits.get("hasCredits") is not False
            or credits.get("unlimited") is not False or credits.get("balance") != "0"):
        return "billing"
    if limits.get("rateLimitReachedType"):
        return "limit"
    windows = [limits.get("primary")]
    if limits.get("secondary") is not None:
        windows.append(limits["secondary"])
    for window in windows:
        used = window.get("usedPercent") if isinstance(window, dict) else None
        if type(used) is not int or not 0 <= used <= 100:
            return "unverified"
        if used == 100:
            return "limit"
    return "ready"


async def _exchange(proc) -> str:
    init = {"clientInfo": {"name": "oisha_limits", "title": "Oisha limits", "version": "1.0"}}
    rows = [
        {"method": "initialize", "id": 0, "params": init},
        {"method": "initialized", "params": {}},
        {"method": "account/rateLimits/read", "id": 1, "params": {}},
        {"method": "account/read", "id": 2, "params": {"refreshToken": False}},
    ]
    for obj in rows:
        proc.stdin.write(json.dumps(obj).encode() + b"\n")
    await proc.stdin.drain()
    results = {}
    while len(results) < 2:
        line = await proc.stdout.readline()
        if not line:
            return "unverified"
        item = json.loads(line)
        if not isinstance(item, dict) or item.get("id") not in (1, 2):
            continue
        if not isinstance(item.get("result"), dict):
            return "unverified"
        results[item["id"]] = item["result"]
    account, limits = results[2].get("account"), results[1].get("rateLimits")
    if not isinstance(account, dict) or not isinstance(limits, dict):
        return "unverified"
    return _verdict(account, limits)


async def probe(cli: Path) -> str:
    """Only read metadata. Never emit account data or start a model turn."""
    with tempfile.TemporaryDirectory(prefix="oisha-limits-") as folder:
        proc = await asyncio.create_subprocess_exec(
            str(cli), "app-server", "--listen", "stdio://",
            cwd=folder, env={"HOME": "/home/deploy", "PATH": "/usr/bin:/bin"},
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, limit=1024 * 1024,
        )
        try:
            async with asyncio.timeout(12):
                return await _exchange(proc)
        finally:
            proc.stdin.close()
            if proc.returncode is None:
                try:
                    async with asyncio.timeout(1):
                        await proc.wait()
                except TimeoutError:
                    proc.kill()
                    await proc.wait()


def pause_for_limit() -> None:
    global _expiry, _reason
    _reason, _expiry = "limit", time.monotonic() + 300


async def require_subscription(cli: Path) -> None:
    # Serialized by astra_background._SLOT. Recheck after a failure or reset.
    global _expiry, _reason
    if time.monotonic() >= _expiry:
        try:
            _reason = await probe(cli)
        except (ValueError, TypeError, OSError, RuntimeError, RecursionError):
            _reason = "unverified"
        _expiry = time.monotonic() + (300 if _reason == "limit" else 45)
    if _reason != "ready":
        raise SubscriptionUnavailable(_reason)
