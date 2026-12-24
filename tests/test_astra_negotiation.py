"""Synthetic negotiation and permission checks."""
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.services.core.business_reply import negotiation, context, media
from src.services.core.telegram_mcp import astra_review, policy


def message(i, chat=88):
    return SimpleNamespace(id=i, chat_id=chat, date=datetime.now(timezone.utc), out=False,
                           message="logo", file=SimpleNamespace(mime_type="audio/ogg", size=10),
                           download_media=AsyncMock(return_value=b"example"))


@pytest.mark.asyncio
async def test_history_is_scoped(monkeypatch):
    items = [message(3), message(2), message(1, 99), message(4)]
    items[0].ttl_period = 1
    ctx = context.ClientContext(chat_id=88, history_verified=True)
    ctx.attachments = negotiation.candidates(items, 88, 4)
    model = AsyncMock(return_value="synthetic logo brief")
    monkeypatch.setattr(media, "gemini", model)
    assert not await negotiation.history(ctx, "hello")
    assert "synthetic" in await negotiation.history(ctx, "logo")
    items[1].download_media.assert_awaited_once_with(file=bytes)
    for i in (0, 2, 3):
        items[i].download_media.assert_not_called()


@pytest.mark.asyncio
async def test_enrollment(monkeypatch, tmp_path):
    path = tmp_path / "chats.json"
    monkeypatch.setattr(astra_review, "ENROLLED", path)
    client = AsyncMock()
    await astra_review.review(client, 88)
    client.get_entity.assert_not_awaited()
    path.write_text("[88]")
    client.get_entity.return_value = SimpleNamespace(id=88, bot=False, phone=None, username=None)
    client.get_messages.return_value = [message(1)]
    monkeypatch.setattr(media, "gemini", AsyncMock(return_value="synthetic review"))
    assert "synthetic review" in await astra_review.review(client, 88)
    assert policy.classify_tool("astra_sales_review", {"readOnlyHint": True}).automatic
    assert not policy.classify_tool("download_media", {}).automatic
