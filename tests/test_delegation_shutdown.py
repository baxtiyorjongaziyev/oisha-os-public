"""Isolated shutdown tests. All reminders are synthetic and no network calls are made."""
import asyncio
from unittest.mock import Mock

import pytest

from src.handlers import delegation


def lifecycle():
    dp = Mock()
    delegation.register(dp, lambda uid: False)
    return dp.startup.register.call_args.args[0], dp.shutdown.register.call_args.args[0]


@pytest.mark.asyncio
async def test_shutdown_preserves_an_active_reminder_batch(monkeypatch):
    from src.bootstrap.orchestration.drain import _drain_tasks

    entered, release = asyncio.Event(), asyncio.Event()
    delivered = []
    batches = Mock(return_value=[Mock(uid=uid, text=lambda: "synthetic", receipts=lambda: []) for uid in (1, 2)])

    async def notify(bot, uid, body, admin, **_):
        entered.set()
        await release.wait()
        delivered.append(uid)

    monkeypatch.setattr(delegation, "alerts", batches)
    monkeypatch.setattr(delegation, "notify", notify)
    start, stop = lifecycle()
    before = asyncio.all_tasks()
    await start(object())
    await asyncio.wait_for(entered.wait(), 2)
    active = asyncio.all_tasks() - before
    try:
        await asyncio.wait_for(stop(), 2)
        release.set()
        assert not await _drain_tasks(active, 4)
        assert delivered == [1, 2]
        batches.assert_called_once_with()
    finally:
        release.set()
        for job in active:
            job.cancel()
        await asyncio.gather(*active, return_exceptions=True)


@pytest.mark.asyncio
async def test_shutdown_wakes_a_sleeping_monitor_and_allows_restart(monkeypatch):
    batches = Mock(return_value=[])
    monkeypatch.setattr(delegation, "alerts", batches)
    start, stop = lifecycle()
    for cycle in (1, 2):
        before = asyncio.all_tasks()
        await start(object())
        await start(object())
        for _ in range(100):
            if batches.call_count == cycle:
                break
            await asyncio.sleep(0.01)
        assert batches.call_count == cycle
        active = asyncio.all_tasks() - before
        await stop()
        _, pending = await asyncio.wait(active, timeout=1)
        assert not pending
