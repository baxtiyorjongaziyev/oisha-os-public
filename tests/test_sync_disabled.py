"""Synthetic community scheduler tests with no real adapters or clients."""
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest

from src.schedulers import community_sync_scheduler as scheduler
from src.services.core.community_sync import wiring


@pytest.fixture
def mock_wiring(monkeypatch):
    fake = NS(store=Mock(return_value=NS(ensure_schema=AsyncMock())), adapters=Mock(return_value=[]),
              runner=AsyncMock(return_value={"status": "dry_run"}))
    monkeypatch.setattr(wiring, "settings", NS())
    monkeypatch.setattr(wiring, "SyncStore", fake.store)
    monkeypatch.setattr(wiring, "_adapters", fake.adapters)
    monkeypatch.setattr(wiring, "run_once", fake.runner)
    return fake


@pytest.mark.asyncio
async def test_disabled_stops_before_registration_and_dependencies(monkeypatch, mock_wiring, caplog):
    monkeypatch.setenv("COMMUNITY_SYNC_ENABLED", "0")
    bot = Mock()
    ctx = NS(client=object(), bot_client=bot)
    scheduler.register(NS(bot_client=None))
    scheduler.register(ctx)
    monkeypatch.setattr(scheduler, "asyncio", NS(sleep=AsyncMock(side_effect=AssertionError("loop started"))))
    await scheduler.community_sync_loop(ctx)
    wiring.register_callbacks(bot, ctx)
    assert not wiring.build_deps(ctx).adapters
    assert await wiring.scheduled_job(ctx, dry_run=False) == {"status": "disabled"}
    assert "COMMUNITY_SYNC" not in caplog.text
    mock_wiring.store.assert_not_called()
    mock_wiring.adapters.assert_not_called()
    mock_wiring.runner.assert_not_awaited()
    bot.on.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("dry", [None, True, False])
async def test_enabled_routes_as_before(monkeypatch, mock_wiring, dry):
    monkeypatch.setenv("COMMUNITY_SYNC_ENABLED", "yes")
    monkeypatch.delenv("COMMUNITY_SYNC_DRY_RUN", raising=False)
    bot = Mock()
    ctx = NS(client=object(), bot_client=bot)
    scheduler.register(ctx)
    bot.on.assert_called_once()
    await wiring.scheduled_job(ctx, dry_run=dry)
    mock_wiring.adapters.assert_called_once()
    mock_wiring.store.return_value.ensure_schema.assert_awaited_once()
    mock_wiring.runner.assert_awaited_once()
    assert mock_wiring.runner.await_args.kwargs["dry_run"] is dry
    deps = mock_wiring.runner.await_args.args[0]
    assert deps.enabled and deps.dry_run
