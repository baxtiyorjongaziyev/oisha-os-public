"""A person answers from the CRM: the automatic agent must not write to that client at the same time."""
import asyncio
import time
from collections import defaultdict

HOLD_SECONDS = 15 * 60
_until: dict[int, float] = {}
_locks: "defaultdict[int, asyncio.Lock]" = defaultdict(asyncio.Lock)


def lock(chat_id) -> asyncio.Lock:
    """Held by whoever is sending to this client, person or agent."""
    return _locks[int(chat_id)]


def release(chat_id, before) -> None:
    """The person's message did not go out: put back what ``hold`` returned."""
    _until[int(chat_id)] = before


def hold(chat_id) -> float:
    # In memory is enough: after a restart the agent sees the person's message in the Telegram history.
    now = time.monotonic()
    for old in [key for key, until in _until.items() if until <= now]:
        del _until[old]
    before = _until.get(int(chat_id), 0)
    _until[int(chat_id)] = now + HOLD_SECONDS
    return before


def active(chat_id) -> bool:
    return _until.get(int(chat_id), 0) > time.monotonic()
