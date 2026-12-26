"""Mijoz egasining shaxsiy chatida Oishaning kayfiyatini soʻrasa: GIF ketadi, qoralama emas."""
from unittest.mock import AsyncMock

import pytest

from src.services.core import oisha_mood as om
from src.services.core.business_reply import handler, mood

CONNECTION = {"user": {"id": 42}, "rights": {"can_reply": True}}


def _message(text="Oisha, kayfiyating qanday?"):
    return {"business_connection_id": "conn-x", "message_id": 10, "from": {"id": 77}, "chat": {"id": 77}, "text": text}


@pytest.fixture
def gif(monkeypatch, tmp_path):
    sent = AsyncMock(return_value=True)
    store = om.MoodStore(tmp_path / "mood.db")
    store.record(om.SAD)
    monkeypatch.setattr(om, "MoodStore", lambda: store)
    monkeypatch.setattr(om, "send_with_mood", sent)
    monkeypatch.setattr(handler, "_kill_switch_pulled", AsyncMock(return_value=False))
    monkeypatch.setattr(handler, "_personal_contact_reason", AsyncMock(return_value=""))
    return sent


@pytest.mark.asyncio
async def test_client_gets_the_gif_through_the_business_chat(gif):
    assert await mood.answer(_message(), CONNECTION)
    args, kwargs = gif.await_args
    assert args[0] in om.MOODS and args[0] != om.SAD and args[1] == 77 and args[2].startswith("Bu Oisha")
    assert kwargs["business_connection_id"] == "conn-x" and kwargs["asked"]


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["kayfiyating qanday?", "Logotip qachon tayyor?", "Oisha, narxi qancha?"])
async def test_other_messages_take_the_usual_path(gif, text):
    assert not await mood.answer(_message(text), CONNECTION)
    gif.assert_not_awaited()


@pytest.mark.asyncio
async def test_pause_personal_folder_and_missing_right_stop_it(gif, monkeypatch):
    assert not await mood.answer(_message(), {"user": {"id": 42}})
    monkeypatch.setattr(handler, "_personal_contact_reason", AsyncMock(return_value="shaxsiy papkadagi kontakt"))
    assert not await mood.answer(_message(), CONNECTION)
    monkeypatch.setattr(handler, "_kill_switch_pulled", AsyncMock(return_value=True))
    assert not await mood.answer(_message(), CONNECTION)
    gif.assert_not_awaited()


@pytest.mark.asyncio
async def test_unknown_delivery_is_not_answered_twice(gif):
    gif.side_effect = om.MoodDeliveryUnknown("ReadTimeout")
    assert await mood.answer(_message(), CONNECTION)


@pytest.mark.asyncio
async def test_webhook_stops_after_the_gif(gif, monkeypatch):
    from src.api.routes.state import api_state

    monkeypatch.setenv("MRJON_BUSINESS_MODE", "draft")
    monkeypatch.setattr("src.settings.settings.OWNER_ID", 42, raising=False)
    monkeypatch.setitem(api_state.business_connections, "conn-x", CONNECTION)
    handler._seen.clear()
    assert await handler.handle_business_message(_message()) == {"handled": True, "reason": "mood"}
    gif.assert_awaited_once()
