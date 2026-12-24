"""amoCRM readiness probe must not wait behind a busy shared thread pool."""
import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

import src.services.core.crm.amocrm.auth as auth_mod


@pytest.mark.asyncio
async def test_probe_runs_while_default_pool_is_blocked():
    loop = asyncio.get_running_loop()
    busy = ThreadPoolExecutor(max_workers=1)
    loop.set_default_executor(busy)
    release = threading.Event()
    blocker = loop.run_in_executor(None, release.wait)  # fills the shared pool
    try:
        result = await asyncio.wait_for(
            loop.run_in_executor(auth_mod._PROBE_EXECUTOR, lambda: True), timeout=2)
        assert result is True
        # the same call through the shared pool would still be queued
        queued = loop.run_in_executor(None, lambda: True)
        await asyncio.sleep(0.2)
        assert not queued.done()
    finally:
        release.set()
        await blocker


def test_probe_timeout_fits_inside_readiness_ceiling():
    connect, read = auth_mod.PROBE_TIMEOUT
    assert connect + read < 8.0


@pytest.mark.asyncio
async def test_cancelled_waiter_does_not_duplicate_or_cache_live_probe():
    started = asyncio.Event()
    release = threading.Event()
    loop = asyncio.get_running_loop()

    class Client(auth_mod.AmoCRMAuthMixin):
        calls = 0

        def _check_connection_sync(self):
            self.calls += 1
            loop.call_soon_threadsafe(started.set)
            release.wait(timeout=5)
            return self.calls == 1

    client = Client()
    first = asyncio.create_task(client.check_connection())
    try:
        await asyncio.wait_for(started.wait(), 2)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        second = asyncio.create_task(client.check_connection())
        await asyncio.sleep(0)
    finally:
        release.set()
    assert await second
    assert client.calls == 1
    assert not await client.check_connection()
    assert client.calls == 2
