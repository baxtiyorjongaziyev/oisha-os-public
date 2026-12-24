"""Synthetic Telegram identities only. No messaging, login or CRM access."""
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest
from telethon.errors import ChannelPrivateError, FloodWaitError, UsernameInvalidError, UsernameNotOccupiedError

from src.schedulers import channel_scout_scheduler as scheduler
from src.services.core import channel_scout as scout
from src.services.core import channel_scout_retry as retry


@pytest.fixture
def survey(tmp_path, monkeypatch):
    monkeypatch.setattr(retry, "_PATH", tmp_path / "synthetic.sqlite")
    monkeypatch.setattr(scout, "TARGET_CHANNELS", {"example": {"priority": 1, "category": "test"}})
    clock = NS(time=lambda: 100)
    monkeypatch.setattr(retry, "time", clock)
    return AsyncMock(), clock


def wrapped_unoccupied():
    # Telethon wraps UsernameNotOccupiedError in ValueError for get_entity(handle).
    missing = ValueError("private description")
    missing.__cause__ = UsernameNotOccupiedError(request=None)
    return missing


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [UsernameInvalidError(request=None), wrapped_unoccupied()])
async def test_confirmed_invalid_retried_after_cooldown(survey, caplog, error):
    client, clock = survey
    client.get_entity.side_effect = [
        error, NS(broadcast=True, username="Example", title="Synthetic"),
    ]
    client.get_messages.return_value = []
    with caplog.at_level("INFO"):
        await scheduler.survey_channels(client)
        clock.time = lambda: 100 + 12 * 3600
        await scheduler.survey_channels(client)
        client.get_entity.assert_awaited_once()
        client.get_messages.assert_not_awaited()
        assert "invalid=1" in caplog.text and "deferred=1" in caplog.text
        assert "example" not in caplog.text and "private description" not in caplog.text
        clock.time = lambda: 100 + 24 * 3600
        await scheduler.survey_channels(client)
    assert "public=example" in caplog.text
    client.get_messages.assert_awaited_once()
    client.send_message.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("value,reason", [
    (ChannelPrivateError(request=None), "restricted=1"),
    (NS(broadcast=False, username="private_user"), "restricted=1"),
    (NS(broadcast=True, username=None), "restricted=1"),
    (NS(broadcast=True, username="changed"), "restricted=1"),
    (ValueError("private description"), "unresolved=1"),
    (TimeoutError("private description"), "network=1"),
])
async def test_other_misses_are_counted_but_not_quarantined(survey, caplog, value, reason):
    client, _ = survey
    client.get_entity.side_effect = [value, value]
    with caplog.at_level("INFO"):
        await scheduler.survey_channels(client)
        await scheduler.survey_channels(client)
    assert reason in caplog.text and "unavailable=1" in caplog.text
    assert not any(word in caplog.text for word in ("private_user", "private description", "example"))
    assert client.get_entity.await_count == 2
    client.get_messages.assert_not_awaited()
    assert not retry._PATH.exists()


@pytest.mark.asyncio
async def test_posts_timeout_never_becomes_a_zero_or_invalid(survey, caplog):
    client, _ = survey
    client.get_entity.return_value = NS(broadcast=True, username="example", title="Synthetic")
    client.get_messages.side_effect = [TimeoutError(), FloodWaitError(request=None, capture=150)]
    with caplog.at_level("INFO"):
        await scheduler.survey_channels(client)
        with pytest.raises(FloodWaitError):
            await scheduler.survey_channels(client)
    assert "scanned=0 unavailable=1" in caplog.text and "network=1" in caplog.text
    assert "posts=" not in caplog.text
    assert not retry._PATH.exists()


@pytest.mark.asyncio
async def test_valid_alias_and_corrupt_cache_do_not_block_public_metrics(survey, caplog):
    client, _ = survey
    retry._PATH.write_bytes(b"synthetic invalid cache")
    client.get_entity.return_value = NS(
        broadcast=True, username="canonical", title="Synthetic",
        usernames=[NS(active=True, username="EXAMPLE")],
    )
    client.get_messages.return_value = []
    with caplog.at_level("INFO"):
        await scheduler.survey_channels(client)
    client.get_messages.assert_awaited_once()
    assert "scanned=1 unavailable=0" in caplog.text
    client.send_message.assert_not_called()
