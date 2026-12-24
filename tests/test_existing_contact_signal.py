from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.handlers.msg_pipeline import existing_contact_signal as sig

pytestmark = pytest.mark.asyncio
SENDER = SimpleNamespace(id=501, username="mijoz")


async def _run(monkeypatch, *, lead_id=None, note_result=True, blocked=False, find_error=None):
    crm = MagicMock()
    crm.add_lead_note.return_value = note_result
    crm.create_lead = AsyncMock()
    bot = SimpleNamespace(send_message=AsyncMock())
    ai = AsyncMock(
        return_value={"has_signal": True, "summary": "Narx kelishildi", "suggested_action": "Shartnoma"}
    )
    monkeypatch.setattr(sig, "_PENDING_SIGNALS", {})
    monkeypatch.setattr(sig, "_ask_ai_for_signal", ai)
    monkeypatch.setattr(sig, "_is_blocked", AsyncMock(return_value=blocked))
    monkeypatch.setattr(sig, "_find_open_deal", AsyncMock(return_value=lead_id, side_effect=find_error))
    await sig.process_existing_contact_signal(
        None, sender=SENDER, message_text="Kelishdik", sender_name="Mijoz",
        msg_controller=SimpleNamespace(crm=SimpleNamespace(amocrm=crm), db=None), bot_runtime=bot,
    )
    return crm, bot, ai


async def test_open_deal_gets_note_without_approval(monkeypatch):
    crm, bot, _ = await _run(monkeypatch, lead_id=77)
    assert crm.add_lead_note.call_args.args[0] == 77
    assert "Narx kelishildi" in crm.add_lead_note.call_args.args[1]
    assert bot.send_message.await_args.kwargs["buttons"] is None
    assert "✅ Bitim #77" in bot.send_message.await_args.args[1]
    crm.create_lead.assert_not_awaited()
    assert sig._PENDING_SIGNALS == {}


async def test_failed_note_is_reported_and_offers_no_second_deal(monkeypatch):
    _, bot, _ = await _run(monkeypatch, lead_id=77, note_result=False)
    assert "yozilmadi" in bot.send_message.await_args.args[1]
    assert bot.send_message.await_args.kwargs["buttons"] is None


@pytest.mark.parametrize("error", [None, RuntimeError("crm down")])
async def test_without_deal_nothing_is_written_until_button(monkeypatch, error):
    crm, bot, _ = await _run(monkeypatch, find_error=error)
    crm.add_lead_note.assert_not_called()
    crm.create_lead.assert_not_awaited()
    assert bot.send_message.await_args.kwargs["buttons"]
    assert 501 in sig._PENDING_SIGNALS


async def test_private_contact_is_ignored_before_ai(monkeypatch):
    crm, bot, ai = await _run(monkeypatch, lead_id=77, blocked=True)
    ai.assert_not_awaited()
    bot.send_message.assert_not_awaited()
    crm.add_lead_note.assert_not_called()


async def test_privacy_check_failure_blocks(monkeypatch):
    from src.services.core.crm.phone_hunter import dm_hook

    monkeypatch.setattr(dm_hook, "_is_blocked_sender", AsyncMock(side_effect=RuntimeError("down")))
    assert await sig._is_blocked(SENDER, "Mijoz", None) is True


async def test_deal_lookup_never_matches_by_name(monkeypatch):
    from src.services.core.crm.phone_hunter import amo_binder

    finder = AsyncMock(return_value=(9, None, {}))
    monkeypatch.setattr(amo_binder, "find_sender_open_deal", finder)
    assert await sig._find_open_deal(SENDER, object()) == 9
    assert "sender_name" not in finder.await_args.kwargs
