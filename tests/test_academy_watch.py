import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.schedulers import academy_watch
from src.schedulers.academy_watch import cycle, interval
from src.services.core.academy_delivery.policy import ZONE, Journal

DAY = datetime(2026, 12, 30, 0, tzinfo=ZONE)


def test_only_known_course_publish_windows_are_valid(monkeypatch):
    config = MagicMock()
    config.is_symlink.return_value = False
    config.stat.return_value.st_mode = 0o600
    monkeypatch.setattr(academy_watch, "CONFIG", config)
    course = {"channel": -1, "title": "Example", "archive": False, "videos": [{}] * 64}
    for mode in ("overnight", "handoff_1025"):
        config.read_text.return_value = json.dumps(dict(course, mode=mode))
        assert academy_watch._settings()["mode"] == mode
    for mode in ("handoff", "HANDOFF_1025", True, None):
        config.read_text.return_value = json.dumps(dict(course, mode=mode))
        with pytest.raises(ValueError):
            academy_watch._settings()


def test_polling_accounts_for_work_before_handoff():
    started = DAY.replace(hour=10, minute=24, second=34).astimezone(UTC)
    done = started + timedelta(seconds=6.5)
    assert academy_watch.wake_delay(started, done, 90) == 19.5
    assert academy_watch.wake_delay(started, done, 18) == 18
    late = started + timedelta(seconds=27)
    assert academy_watch.wake_delay(started, late, 90) == 0
    assert academy_watch.wake_delay(late, late, 90) == 90


def test_watch_covers_delivery_and_last_day_grace_but_expires():
    assert interval(DAY.replace(hour=8, minute=59)) <= 60
    assert interval(DAY.replace(hour=9, minute=8)) <= 120
    assert interval(DAY.replace(hour=10, minute=15)) <= 120
    assert interval(DAY.replace(hour=0, minute=5)) <= 120
    assert interval(DAY.replace(hour=2)) >= 600
    assert 0 < interval(datetime(2027, 3, 1, 0, 5, tzinfo=ZONE)) <= 120
    assert interval(datetime(2027, 3, 1, 9, 0, tzinfo=ZONE)) == 0


def test_second_wakeup_is_aligned_to_1030_local_time():
    start = DAY.replace(hour=10, minute=29, second=19).astimezone(UTC)
    assert academy_watch.wake_delay(start, start + timedelta(seconds=2), 90) == 39
    assert academy_watch.wake_delay(start, start + timedelta(seconds=48), 90) == 0
    at_audit = start + timedelta(seconds=41)
    assert academy_watch.wake_delay(at_audit, at_audit, 90) == 90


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
