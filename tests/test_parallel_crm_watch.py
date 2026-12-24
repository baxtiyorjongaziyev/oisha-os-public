"""Nusxa yangilanmay qolsa egasiga bitta ogohlantirish, tiklanganda bitta xabar."""
import asyncio

import pytest

from src.services.core.crm.parallel import watch
from src.services.core.crm.parallel.store import Store
from tests.test_parallel_crm import SQLitePool


@pytest.fixture
def store():
    pool = SQLitePool()
    result = Store(pool)
    asyncio.run(result.init())
    yield result
    pool.conn.close()


class Sender:
    def __init__(self, ok=True):
        self.sent, self.ok = [], ok

    async def __call__(self, text):
        self.sent.append(text)
        return self.ok


def awake():
    return False


@pytest.mark.asyncio
async def test_fresh_mirror_sends_nothing(store):
    sender = Sender()
    await store.set_meta("sync", {"state": "ready", "checked_at": 1000})
    assert await watch.check(store, clock=lambda: 1500, sender=sender, quiet=awake) == "ok"
    assert sender.sent == []


@pytest.mark.asyncio
async def test_stale_mirror_alerts_once_then_recovers_once(store):
    sender = Sender()
    await store.set_meta("sync", {"state": "ready", "checked_at": 1000})
    await watch.check(store, clock=lambda: 1000, sender=sender, quiet=awake)
    await store.set_meta("sync", {"state": "unavailable", "checked_at": 5000})
    assert await watch.check(store, clock=lambda: 5000, sender=sender, quiet=awake) == "alerted"
    assert await watch.check(store, clock=lambda: 6000, sender=sender, quiet=awake) == "ok"
    assert len(sender.sent) == 1
    assert "yangilanmayapti" in sender.sent[0] and "Sinxronlash tugamadi" in sender.sent[0]
    assert "amoCRM javob bermayapti" not in sender.sent[0]

    await store.set_meta("sync", {"state": "ready", "checked_at": 7000})
    assert await watch.check(store, clock=lambda: 7000, sender=sender, quiet=awake) == "recovered"
    assert await watch.check(store, clock=lambda: 7100, sender=sender, quiet=awake) == "ok"
    assert len(sender.sent) == 2 and "yana yangilanyapti" in sender.sent[1]


@pytest.mark.asyncio
async def test_partial_backfill_counts_as_alive(store):
    sender = Sender()
    await store.set_meta("sync", {"state": "partial", "checked_at": 5000})
    await store.set_meta("watch_started", 0)
    assert await watch.check(store, clock=lambda: 5100, sender=sender, quiet=awake) == "ok"


@pytest.mark.asyncio
async def test_quiet_hours_wait_until_morning(store):
    sender = Sender()
    await store.set_meta("watch_started", 0)
    assert await watch.check(store, clock=lambda: 9000, sender=sender, quiet=lambda: True) == "waiting"
    assert sender.sent == []
    assert await watch.check(store, clock=lambda: 9100, sender=sender, quiet=awake) == "alerted"


@pytest.mark.asyncio
async def test_failed_send_is_retried_next_time(store):
    await store.set_meta("watch_started", 0)
    assert await watch.check(store, clock=lambda: 9000, sender=Sender(ok=False), quiet=awake) == "waiting"
    assert await watch.check(store, clock=lambda: 9100, sender=Sender(), quiet=awake) == "alerted"
