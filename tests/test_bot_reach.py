import os

import pytest


pytestmark = pytest.mark.skipif(
    os.getenv("RUN_LIVE_TESTS") != "1",
    reason="Live Telegram reach test reads the owner chat; set RUN_LIVE_TESTS=1 to run intentionally.",
)


async def test_bot_reach_live():
    from telegram import Bot

    token = os.getenv("BOT_TOKEN")
    assert token, "BOT_TOKEN is required for live Telegram reach test"

    owner_id = int(os.getenv("LIVE_TEST_OWNER_ID") or os.getenv("OWNER_ID") or "0")
    assert owner_id, "Configure OWNER_ID or LIVE_TEST_OWNER_ID"
    async with Bot(token=token) as bot:
        chat = await bot.get_chat(owner_id)
    assert chat.id == owner_id
