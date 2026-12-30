"""Group reports go out on their own, once a day, and retry when nothing was sent."""
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.schedulers.background_monitor import BackgroundMonitor
from src.schedulers.bg_monitor import group_reports as gr


class _Db:
    def __init__(self):
        self.claims = set()

    async def claim_job_run(self, job, day):
        if (job, day) in self.claims:
            return False
        self.claims.add((job, day))
        return True

    async def release_job_run(self, job, day):
        self.claims.discard((job, day))


@pytest.fixture
def senders(monkeypatch):
    period, calls = AsyncMock(return_value=True), AsyncMock(return_value=True)
    monkeypatch.setattr(gr, "_send_period", period)
    monkeypatch.setattr(gr, "_send_seller_calls", calls)
    return period, calls


@pytest.mark.asyncio
@pytest.mark.parametrize("now,periods,calls", [
    (datetime(2027, 1, 4, 9, 7), ["weekly"], 0),
    (datetime(2027, 1, 1, 9, 7), ["monthly"], 0),
    (datetime(2027, 2, 1, 9, 7), ["weekly", "monthly"], 0),
    (datetime(2026, 12, 30, 9, 7), [], 0),
    (datetime(2026, 12, 30, 19, 4), [], 0),
    (datetime(2026, 12, 30, 19, 9), [], 1),
    (datetime(2027, 1, 3, 19, 9), [], 0),
])
async def test_each_report_has_its_own_slot_and_goes_once(senders, now, periods, calls):
    db = _Db()
    await gr.run_group_reports(now, MagicMock(), db)
    assert senders[1].await_count == calls
    await gr.run_group_reports(now, MagicMock(), db)
    assert [c.args[0] for c in senders[0].await_args_list] == periods


@pytest.mark.asyncio
async def test_unsent_report_is_retried_and_does_not_block_others(senders):
    senders[0].side_effect = [RuntimeError("down"), False, True, True]
    db, now = _Db(), datetime(2027, 2, 1, 9, 7)
    await gr.run_group_reports(now, MagicMock(), db)
    assert not db.claims
    await gr.run_group_reports(now, MagicMock(), db)
    assert len(db.claims) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("fetch_ok", [True, False])
async def test_period_report_uses_previous_period_and_skips_partial_data(monkeypatch, fetch_ok):
    from src.schedulers.main_loop import periodic_reports as pr

    build = AsyncMock(return_value=SimpleNamespace(fetch_ok=fetch_ok, telegram_text="matn"))
    monkeypatch.setattr(pr, "_default_period_reporter", lambda: SimpleNamespace(build=build))
    monkeypatch.setattr(gr, "settings", SimpleNamespace(CRM_SALES_REPORT_GROUP_ID=5, CRM_SALES_REPORT_TOPIC_ID=7))
    bot = MagicMock(send_message=AsyncMock())
    assert await gr._send_period("monthly", datetime(2027, 1, 1, 9, 7), bot) is fetch_ok
    assert build.await_args.args[1].strftime("%Y-%m") == "2026-12"
    assert bot.send_message.await_count == int(fetch_ok)


@pytest.mark.asyncio
@pytest.mark.parametrize("minute,expected", [(7, 1), (25, 0)])
async def test_daily_report_is_not_lost_when_the_cycle_misses_minute_zero(minute, expected):
    monitor = BackgroundMonitor(msg_controller=None, client=None)
    for name in [n for n in dir(monitor) if n.startswith("_job_")]:
        setattr(monitor, name, AsyncMock())
    await monitor._run_daytime_jobs(datetime(2026, 12, 30, 18, minute))
    assert monitor._job_daily_report.await_count == expected


@pytest.mark.asyncio
async def test_only_the_seller_whose_report_failed_is_retried(monkeypatch):
    from src.schedulers import remote_staff_checkin_scheduler as staff
    from src.schedulers import seller_daily_calls_report as calls

    monkeypatch.setenv("SELLER_DAILY_CALLS_REPORT_ENABLED", "1")
    monkeypatch.setattr(staff, "get_reps", lambda: [{"key": "a"}, {"key": "b"}])
    send = AsyncMock(side_effect=[1, 0, 1])
    monkeypatch.setattr(calls, "send_seller_daily_call_reports", send)
    db, now = _Db(), datetime(2026, 12, 30, 19, 9)
    for _ in range(3):
        await gr.run_group_reports(now, MagicMock(), db)
    assert [c.kwargs["reps"][0]["key"] for c in send.await_args_list] == ["a", "b", "b"]
