"""Sales previews run from the production monitor and never go live on their own."""
from datetime import datetime
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.schedulers.background_monitor import BackgroundMonitor
from src.services.core.crm import airtable_payment_sync as sync
from src.services.core.crm import sales_rnp as rnp


def _setup(monkeypatch, rnp_mode="live", sync_mode="live"):
    monkeypatch.setenv("RNP_DAILY_MODE", rnp_mode)
    monkeypatch.setenv("AIRTABLE_AMO_SYNC_MODE", sync_mode)
    runs = AsyncMock(), AsyncMock()
    monkeypatch.setattr(rnp, "run_rnp", runs[0])
    monkeypatch.setattr(sync, "run_payment_sync", runs[1])
    monitor = BackgroundMonitor(msg_controller=MagicMock(), client=None, bot_client=MagicMock())
    monitor._get_amocrm_client = MagicMock(return_value=MagicMock())
    return monitor, *runs


@pytest.mark.asyncio
@pytest.mark.parametrize("hour,expected", [(18, (0, 0)), (19, (1, 0)), (20, (1, 1))])
async def test_previews_follow_their_hours(monkeypatch, hour, expected):
    monitor, run_rnp, run_sync = _setup(monkeypatch)
    await monitor._job_sales_previews(datetime(2026, 12, 30, hour, 5))
    assert (run_rnp.await_count, run_sync.await_count) == expected


@pytest.mark.asyncio
async def test_live_env_is_capped_to_shadow_and_one_failure_keeps_the_other(monkeypatch):
    monitor, run_rnp, run_sync = _setup(monkeypatch)
    run_rnp.side_effect = RuntimeError("down")
    await monitor._job_sales_previews(datetime(2026, 12, 30, 20, 5))
    assert run_rnp.await_args.kwargs == run_sync.await_args.kwargs == {"mode": "shadow"}


@pytest.mark.asyncio
async def test_off_mode_is_respected(monkeypatch):
    monitor, run_rnp, run_sync = _setup(monkeypatch, "off", "off")
    await monitor._job_sales_previews(datetime(2026, 12, 30, 21, 5))
    assert not run_rnp.await_count and not run_sync.await_count
