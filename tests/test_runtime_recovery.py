"""Synthetic scheduled idle intervals must not hold up in-flight work."""
import asyncio

import pytest

from src.bootstrap.orchestration import drain, schedulers


@pytest.mark.asyncio
async def test_only_cancel_idle_schedulers():
    async def between_runs():
        await asyncio.sleep(120)

    async def in_progress():
        await event.wait()

    event = asyncio.Event()
    idle = schedulers._spawn(between_runs(), "synthetic_poll")
    busy = schedulers._spawn(in_progress(), "synthetic_handler")
    handler = asyncio.create_task(between_runs(), name="ordinary_request")
    tasks = {idle, busy, handler}
    try:
        await asyncio.sleep(0)
        await drain._stop_idle_schedules(tasks)
        assert idle.cancelled()
        assert not busy.done() and not handler.done()
    finally:
        event.set()
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.asyncio
async def test_known_service_sleepers_and_rop_slots_stop_without_cancelling_handlers():
    from src.schedulers.rop_scheduler import morning_loop

    async def worker():
        await asyncio.sleep(120)

    async def send():
        await asyncio.sleep(120)

    async def team_negotiation_loop():
        await send()

    idle = asyncio.create_task(worker(), name="capi-platform")
    slot = asyncio.create_task(morning_loop(None), name="rop_morning_loop")
    active = asyncio.create_task(team_negotiation_loop(), name="team_negotiation_loop")
    other = asyncio.create_task(worker(), name="unrelated")
    tasks = [idle, slot, active, other]
    try:
        await asyncio.sleep(0)
        await drain._stop_idle_schedules(tasks)
        assert idle.done() and slot.done()
        assert not active.done() and not other.done()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.asyncio
async def test_only_wake_waits_are_idle():
    async def work():
        await asyncio.sleep(120)

    async def worker(event):
        await asyncio.wait_for(event.wait(), 120)

    async def sales_reminder_loop():
        await asyncio.wait_for(work(), 120)

    idle = asyncio.create_task(worker(asyncio.Event()), name="parallel-crm")
    busy = asyncio.create_task(sales_reminder_loop(), name="sales_reminder_loop")
    unrelated = asyncio.create_task(asyncio.Event().wait())
    tasks = [idle, busy, unrelated]
    try:
        await asyncio.sleep(0)
        await drain._stop_idle_schedules(tasks)
        assert idle.done()
        assert not busy.done() and not unrelated.done()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.asyncio
async def test_rescan_lets_in_flight_work_finish_then_stops_next_idle_period():
    started, finished = asyncio.Event(), asyncio.Event()

    async def run_cycle():
        await started.wait()
        finished.set()
        await asyncio.sleep(120)

    scheduled = schedulers._spawn(run_cycle(), "synthetic_job")
    request = asyncio.create_task(asyncio.Event().wait())
    try:
        await asyncio.sleep(0)
        asyncio.get_running_loop().call_later(0.02, started.set)
        pending = await drain._drain_tasks([scheduled, request], 0.65)
        assert pending == {request}
        assert finished.is_set() and scheduled.done()
        assert not request.done()
    finally:
        scheduled.cancel()
        request.cancel()
        await asyncio.gather(scheduled, request, return_exceptions=True)


@pytest.mark.asyncio
async def test_stop_polling_keeps_bot_transport_open_for_handlers():
    from unittest.mock import AsyncMock

    from src.services.core.telegram.aiogram_head import AiogramBotHead

    stopped = asyncio.Event()
    bot = AsyncMock()
    dispatcher = AsyncMock()
    head = AiogramBotHead(bot=bot, dispatcher=dispatcher)
    started = asyncio.Event()

    async def consume(*args, **kwargs):
        started.set()
        await stopped.wait()

    dispatcher.start_polling.side_effect = consume
    head.start()
    await asyncio.wait_for(started.wait(), 2)
    dispatcher.stop_polling.side_effect = stopped.set
    try:
        await drain._pause_ingress(head)
        await asyncio.sleep(0)
        dispatcher.stop_polling.assert_awaited_once()
        bot.session.close.assert_not_awaited()
        await head.stop()
        bot.session.close.assert_awaited_once()
    finally:
        stopped.set()
        if head.running:
            await head.stop()


@pytest.mark.asyncio
async def test_pause_failure_does_not_prevent_graceful_shutdown():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    stop = AsyncMock(side_effect=RuntimeError("synthetic startup race"))
    head = SimpleNamespace(running=True, dispatcher=SimpleNamespace(stop_polling=stop))
    await drain._pause_ingress(head)
    stop.assert_awaited_once()
    await drain._pause_ingress(None)
    await drain._pause_ingress(SimpleNamespace(running=False))
