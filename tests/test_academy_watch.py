from datetime import datetime, timedelta
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock, MagicMock

from src.schedulers.academy_watch import cycle, interval
from src.services.core.academy_delivery.policy import ZONE, Journal

DAY = datetime(2026, 12, 30, 0, tzinfo=ZONE)


def test_watch_covers_delivery_and_last_day_grace_but_expires():
    assert interval(DAY.replace(hour=8, minute=59)) <= 60
    assert interval(DAY.replace(hour=9, minute=8)) <= 120
    assert interval(DAY.replace(hour=10, minute=15)) <= 120
    assert interval(DAY.replace(hour=0, minute=5)) <= 120
    assert interval(DAY.replace(hour=2)) >= 600
    assert 0 < interval(datetime(2027, 3, 1, 0, 5, tzinfo=ZONE)) <= 120
    assert interval(datetime(2027, 3, 1, 9, 0, tzinfo=ZONE)) == 0


def test_reconcile_only_due_lesson_before_next_delivery(tmp_path):
    import asyncio

    async def go():
        calls = []
        ch = AsyncMock()
        ch.snapshot.return_value = ([Obj(id=1)], [])
        rows = [{"day": i} for i in range(1, 65)]
        with Journal(tmp_path / "watch.sqlite") as db:
            runner = MagicMock(channel=ch, journal=db, video_cache={})
            runner.check = AsyncMock(return_value=("ok", "ok", "ok"))
            for clock in [DAY.replace(hour=10), DAY + timedelta(days=1, minutes=4),
                          DAY + timedelta(days=1, hours=9, minutes=15)]:
                runner.clock.return_value = clock
                await cycle(runner, rows, {"archive": False})
                calls.append(runner.check.await_args.args[0]["day"])
            assert calls == [4, 4, 5]
            ch.save_video.assert_not_awaited()

    asyncio.run(go())
