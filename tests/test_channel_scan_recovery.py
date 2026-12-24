"""Synthetic public channel scans, with no Telegram or CRM connection."""
import asyncio
from datetime import datetime
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest

from src.schedulers import channel_scout_scheduler as scheduler
from src.services.core.channel_scout import ChannelScout


@pytest.mark.asyncio
async def test_scheduled_survey_does_not_need_crm_or_start_lead_delivery(monkeypatch, caplog):
    client = AsyncMock()
    client.get_entity.return_value = NS(title="Synthetic", username="demo", broadcast=True,
                                       participants_count=None)
    client.get_messages.return_value = [NS(reactions=NS(results=[NS(count=6), NS(count=2)]), forwards=0)]
    monkeypatch.setattr(scheduler, "app_ctx", NS(client=client))
    monkeypatch.setattr(scheduler, "get_local_now", lambda: datetime(2026, 12, 20, 14, 0))
    monkeypatch.setattr("src.services.core.channel_scout.TARGET_CHANNELS",
                        {"demo": {"category": "Synthetic", "priority": 1}})
    extract = AsyncMock()
    monkeypatch.setattr(ChannelScout, "extract_leads_from_channel", extract)
    sleep = AsyncMock(side_effect=[None, None, asyncio.CancelledError])
    monkeypatch.setattr(scheduler, "asyncio", NS(sleep=sleep))
    with caplog.at_level("INFO"), pytest.raises(asyncio.CancelledError):
        await scheduler.channel_scout_loop()
    client.get_messages.assert_awaited_once_with(client.get_entity.return_value, limit=50)
    client.send_message.assert_not_called()
    extract.assert_not_called()
    assert "scanned=1 unavailable=0" in caplog.text
    assert "public=demo members=None posts=1 engagement=8.0" in caplog.text


@pytest.mark.asyncio
async def test_personal_accounts_are_not_channels():
    client = AsyncMock()
    client.get_entity.return_value = NS(title="Synthetic", username="demo", broadcast=False)
    assert not await ChannelScout(client).analyze_channel("demo")
    client.get_messages.assert_not_called()


@pytest.mark.asyncio
async def test_unavailable_channel_does_not_block_other_channels():
    client = AsyncMock()
    client.get_entity.side_effect = [ValueError("synthetic missing"),
                                     NS(title="Synthetic", username="demo", broadcast=True,
                                        participants_count=None)]
    client.get_messages.return_value = []
    scout = ChannelScout(client)
    scout.channels = {k: {"category": "Synthetic", "priority": 1} for k in ("gone", "demo")}
    result = await scout.scan_all_channels()
    assert list(result) == ["demo"]
    assert result["demo"]["members"] is None


@pytest.mark.asyncio
async def test_stop_when_telegram_asks_for_backoff():
    from telethon.errors import FloodWaitError

    client = AsyncMock()
    client.get_entity.side_effect = FloodWaitError(request=None, capture=150)
    scout = ChannelScout(client)
    scout.channels = {k: {"category": "Synthetic", "priority": 1} for k in ("a", "b")}
    with pytest.raises(FloodWaitError):
        await scout.scan_all_channels()
    client.get_entity.assert_awaited_once()
