"""The owner panel must run from BackgroundMonitor, the loop production uses."""
from datetime import datetime
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.schedulers.background_monitor import BackgroundMonitor
from src.services.core import owner_panel as op


def _monitor():
    monitor = BackgroundMonitor(msg_controller=MagicMock(), client=None, bot_client=MagicMock())
    monitor._get_amocrm_client = MagicMock(return_value=MagicMock())
    return monitor


@pytest.mark.asyncio
@pytest.mark.parametrize("hour,calls", [(19, 0), (20, 1), (22, 1)])
async def test_panel_job_runs_only_after_panel_hour(monkeypatch, hour, calls):
    run = AsyncMock()
    monkeypatch.setattr(op, "run_panel", run)
    await _monitor()._job_owner_panel(datetime(2026, 12, 30, hour, 5))
    assert run.await_count == calls


@pytest.mark.asyncio
async def test_monitor_cycle_reaches_panel_job(monkeypatch):
    class Stop(BaseException):
        pass

    monitor = _monitor()
    monitor._run_daytime_jobs = AsyncMock()
    monitor._job_call_quality_daily = AsyncMock()
    monitor._job_owner_panel = AsyncMock(side_effect=Stop)
    monkeypatch.setattr("src.time_utils.get_local_now", lambda: datetime(2026, 12, 30, 20, 7))
    monkeypatch.setattr("src.time_utils.is_quiet_hours", lambda now: False)
    with pytest.raises(Stop):
        await monitor.run()


@pytest.mark.asyncio
async def test_failed_collect_releases_the_day(monkeypatch):
    db = MagicMock(claim_job_run=AsyncMock(return_value=True), release_job_run=AsyncMock())
    monkeypatch.setattr(op, "collect", AsyncMock(side_effect=RuntimeError("down")))
    with pytest.raises(RuntimeError):
        await op.run_panel(MagicMock(), db, None, datetime(2026, 12, 30, 20, 5), mode="live")
    db.release_job_run.assert_awaited_once_with("owner_panel", "2026-12-30")
