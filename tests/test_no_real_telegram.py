"""Testlar haqiqiy Telegramga chiqa olmasligi kerak (2026-12-22: guruhga soxta tabriklar ketgan)."""
import asyncio

import httpx
import pytest

from src.services.core.telegram.ai_features.bot_api_client import TelegramBotAPI10Client


def test_bot_api_is_unreachable_from_tests():
    with pytest.raises(httpx.ConnectError, match="testlarda yopilgan"):
        asyncio.run(TelegramBotAPI10Client("1:FAKE").call("getMe"))


def test_sync_http_is_blocked_too():
    with pytest.raises(httpx.ConnectError, match="testlarda yopilgan"):
        httpx.get("https://api.telegram.org/")
