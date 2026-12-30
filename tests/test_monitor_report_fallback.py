"""A failed bot send must fall back to the owner, not disappear."""
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.schedulers.background_monitor import BackgroundMonitor


@pytest.mark.asyncio
@pytest.mark.parametrize("job,method", [
    ("_job_daily_report", "get_daily_efficiency_report"),
    ("_job_stagnation_alert", "get_stagnant_leads_alert"),
])
async def test_failed_send_falls_back_to_owner(job, method):
    reporter = SimpleNamespace(**{method: AsyncMock(return_value="matn")})
    settings = SimpleNamespace(HISOBCHI_FINANCE_GROUP_ID=1, HISOBCHI_PNL_TOPIC_ID=None,
                               STAGNATION_GROUP_ID=1, STAGNATION_TOPIC_ID=None)
    bot = MagicMock(send_message=AsyncMock(side_effect=RuntimeError("down")))
    monitor = BackgroundMonitor(msg_controller=SimpleNamespace(enterprise_reporter=reporter),
                                client=None, bot_client=bot, settings=settings)
    monitor._notify_admin = AsyncMock()
    await getattr(monitor, job)(datetime(2026, 12, 30, 18, 0))
    monitor._notify_admin.assert_awaited_once()
