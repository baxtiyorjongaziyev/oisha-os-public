import asyncio
from datetime import datetime
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest

from src.handlers import non_crm_payment_intake, sales_payment_congrats as spc, sales_won_check

CASH_CARD = """💰 TO'LOV TASDIQLASH

📅 Sana: 07.11.2026
💵 Summa (so'm): 6.760.000
👤 Mijoz / Loyiha:Sinov loyihasi
🧾 To'lov turi: Naqd
🙋 Sotuvchi: Kappanboy
📎 Chek: Tasdiqlang @sinov_moliyachi"""


class FakeDb:
    def __init__(self):
        self.state = {}

    async def get_state(self, key):
        return self.state.get(key)

    async def set_state(self, key, value):
        self.state[key] = value


def _run(text=CASH_CARD, *, bot_sender=False, prior=None, quiet=False, repeat=False, no_db=False):
    db = FakeDb()
    key = "sales_payment_congrats:-1001234500010:77"
    if prior:
        db.state[key] = prior
    bot = SimpleNamespace(send_message=AsyncMock())
    userbot = SimpleNamespace(send_message=AsyncMock())
    crm = SimpleNamespace(amocrm=AsyncMock())
    ctx = SimpleNamespace(client=userbot, msg_controller=SimpleNamespace(db=None if no_db else db, crm=crm))
    event = SimpleNamespace(
        message=SimpleNamespace(message=text), chat_id=-1001234500010, id=77,
        get_sender=AsyncMock(return_value=SimpleNamespace(bot=bot_sender)),
    )
    # Guard against the previous intake path and both auxiliary bot routes.
    with ExitStack() as stack:
        stack.enter_context(patch.object(spc, "app_ctx", ctx))
        stack.enter_context(patch.object(spc, "is_quiet_hours", return_value=quiet))
        stack.enter_context(patch.object(spc, "get_local_now", return_value=datetime(2026, 11, 8, 12)))
        stack.enter_context(patch.object(spc, "_send_as_oisha", bot.send_message))
        stack.enter_context(patch("httpx.AsyncClient", side_effect=AssertionError("unexpected network call")))
        won = stack.enter_context(patch.object(sales_won_check, "schedule_won_check"))
        intake = stack.enter_context(patch.object(non_crm_payment_intake, "handle_non_crm_client_info_reply"))
        asyncio.run(spc.sales_payment_congrats_handler(event))
        if repeat:
            asyncio.run(spc.sales_payment_congrats_handler(event))
        won.assert_not_called()
        intake.assert_not_awaited()
        userbot.send_message.assert_not_awaited()
        assert crm.amocrm.mock_calls == []
    return bot, db.state.get(key)


def test_seller_card_is_pending_not_confirmation():
    bot, state = _run(repeat=True)
    bot.send_message.assert_awaited_once()
    chat_id, reply_to, text = bot.send_message.await_args.args
    assert (chat_id, reply_to) == (-1001234500010, 77)
    assert "tasdiqlaysizmi?" in text and "tg://user?id=7100000006" in text
    rows = bot.send_message.await_args.kwargs["reply_markup"]["inline_keyboard"]
    assert [r[0]["callback_data"].split(":")[1] for r in rows] == ["naqd", "no"]
    assert state == "pending_verification"


def test_existing_old_state_not_replayed():
    bot, state = _run(prior="sent")
    bot.send_message.assert_not_awaited()
    assert state == "sent"


def test_non_cards_bots_quiet_hours_and_db_failure_are_silent():
    for options in (
        {"text": "Bugun 3 ta uchrashuv boʻldi"},
        {"text": "✅✅"},
        {"bot_sender": True},
        {"quiet": True},
        {"no_db": True},
    ):
        bot, state = _run(**options)
        bot.send_message.assert_not_awaited()
        assert state is None


def test_parses_real_card_variants():
    card = spc.parse_payment_card(CASH_CARD)
    assert card["amount"] == "6.760.000 soʻm"
    assert card["project"] == "Sinov loyihasi"
    assert card["seller"] == "Kappanboy"
    curly = spc.parse_payment_card("TOʻLOV TASDIQLASH\nSumma (soʻm): 880.000\nMijoz / Loyiha: USTARA")
    assert curly["amount"] == "880.000 soʻm"
    assert spc.parse_payment_card("Bugun 5 mln toʻlov keldi") is None
    assert spc.parse_payment_card("💰 TO'LOV TASDIQLASH\n💵 Summa (so'm):\n🙋 Sotuvchi:") is None


def _bot_api(payload):
    client = SimpleNamespace(post=AsyncMock(return_value=SimpleNamespace(json=lambda: payload)))
    ctx = AsyncMock()
    ctx.__aenter__.return_value = client
    return client, patch.object(spc.httpx, "AsyncClient", return_value=ctx)


def test_send_uses_bot_api_in_same_topic():
    client, patched = _bot_api({"ok": True, "result": {"message_id": 5}})
    with patched:
        assert asyncio.run(spc._send_as_oisha(-100, 7, "x", thread_id=115)) == 5
    body = client.post.await_args.kwargs["json"]
    assert body["message_thread_id"] == 115 and body["reply_parameters"]["message_id"] == 7


def test_bot_failure_never_falls_back_to_owner_account():
    user_client = SimpleNamespace(send_message=AsyncMock())
    _, patched = _bot_api({"ok": False, "description": "bot was kicked"})
    with patched, patch.object(spc, "app_ctx", SimpleNamespace(client=user_client)):
        with pytest.raises(RuntimeError):
            asyncio.run(spc._send_as_oisha(-100, 7, "x"))
    user_client.send_message.assert_not_awaited()


NO_CLIENT = CASH_CARD.replace("Sinov loyihasi", "")


async def _deliver(db, bot, handler, text):
    event = SimpleNamespace(
        message=SimpleNamespace(message=text), chat_id=-1001234500010, id=77,
        get_sender=AsyncMock(return_value=SimpleNamespace(bot=False)),
    )
    ctx = SimpleNamespace(msg_controller=SimpleNamespace(db=db))
    with patch.object(spc, "app_ctx", ctx), patch.object(spc, "is_quiet_hours", return_value=False), \
            patch.object(spc, "get_local_now", return_value=datetime(2026, 11, 8, 12)), \
            patch.object(spc, "_send_as_oisha", bot):
        await handler(event)


def test_refused_card_fixed_in_place_goes_to_accountant():
    db, bot = FakeDb(), AsyncMock()

    async def scenario():
        await _deliver(db, bot, spc.sales_payment_congrats_handler, NO_CLIENT)
        assert "mijoz aniq emas" in bot.await_args.args[2]
        assert bot.await_args.kwargs["reply_markup"] is None
        edited = spc.sales_payment_card_edited_handler
        await _deliver(db, bot, edited, NO_CLIENT + "\nManba: target")
        assert bot.await_count == 1  # hali toʻliq emas: takroriy eʼtiroz yozilmaydi
        await asyncio.gather(*(_deliver(db, bot, edited, CASH_CARD) for _ in range(2)))
        await _deliver(db, bot, edited, CASH_CARD)

    asyncio.run(scenario())
    assert bot.await_count == 2
    assert "tasdiqlaysizmi?" in bot.await_args.args[2] and bot.await_args.kwargs["reply_markup"]
    assert db.state["payment_request:-1001234500010:77"]["request"]["client"] == "Sinov loyihasi"


@pytest.mark.parametrize("prior", [None, "pending_verification", "sent"])
def test_edit_of_any_other_card_is_silent(prior):
    """Telegram reaksiya va eski karta tahririni ham shu hodisa bilan yuboradi."""
    db, bot = FakeDb(), AsyncMock()
    if prior:
        db.state["sales_payment_congrats:-1001234500010:77"] = prior
    before = dict(db.state)
    asyncio.run(_deliver(db, bot, spc.sales_payment_card_edited_handler, CASH_CARD))
    bot.assert_not_awaited()
    assert db.state == before


def test_sales_group_edits_are_listened_to():
    from telethon import events

    from src.bootstrap.orchestration import events as wiring

    client = SimpleNamespace(add_event_handler=Mock())
    with patch.object(wiring.settings, "CRM_SALES_REPORT_GROUP_ID", -1001234500010):
        wiring.register_event_handlers(client, None, SimpleNamespace(backend="aiogram"), None, None, None, None)
    builders = [call.args[1] for call in client.add_event_handler.call_args_list
                if call.args[0] is spc.sales_payment_card_edited_handler]
    assert len(builders) == 1 and isinstance(builders[0], events.MessageEdited)
