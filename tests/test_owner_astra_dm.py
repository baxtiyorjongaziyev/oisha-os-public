import asyncio
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

from src.handlers.team_dm_reply import _owner_reply, _owner_text
from src.services.core import sales_reminders


def _msg(text):
    return NS(text=text, from_user=NS(id=42, first_name="Test", is_bot=False),
              chat=NS(id=42, type="private"), message_id=8, message_thread_id=7,
              reply_to_message=None, answer=AsyncMock())


def test_private_owner_topic_routes():
    msg = _msg("1 minutdan keyin eslat")
    assert _owner_text(msg, 42)
    assert not _owner_text(msg, 43)
    assert not _owner_text(_msg("/search"), 42)
    assert not _owner_text(_msg("+998901234567"), 42)
    with patch.object(sales_reminders, "save_reminders", AsyncMock()) as save:
        asyncio.run(_owner_reply(msg))
        assert save.await_args.kwargs["thread_id"] == 7
        assert save.await_args.kwargs["message_id"] == 8
        msg.answer.assert_awaited_once()


def test_private_owner_astra():
    msg = _msg("15+17?")
    with patch("src.services.core.jamoa_ritm.astra.generate_answer", AsyncMock(return_value="32")) as ai:
        asyncio.run(_owner_reply(msg))
        ai.assert_awaited_once()
        assert msg.answer.await_args.args[0] == "32"
