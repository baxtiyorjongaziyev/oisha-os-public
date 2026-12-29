"""Moliyachi tasdiqlagach uch bot tabrigi: tasdiqsiz yoʻq, bir kartaga bir marta."""
import asyncio
from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from src.handlers import sales_payment_congrats as spc
from src.services.core.finance import payment_card, payment_confirm as pc, payment_congrats as pg
from src.services.core.telegram import callback_auth

CHAT, MSG, EPSIGUL = -1009000001001, 900, 7100000006
CARD = """💰 TOʻLOV TASDIQLASH
Sana: 15.12.2026
Summa (soʻm): 6.760.000
Qayerga tushdi: TBC
Mijoz / Loyiha: <Sinov>
Toʻlov turi: Patent
Sotuvchi: Omeganzerin"""


class FakeDb:
    def __init__(self):
        self.state = {}

    async def get_state(self, key):
        return self.state.get(key)

    async def set_state(self, key, value):
        self.state[key] = value


def request():
    return payment_card.parse_request(CARD, date(2026, 12, 22))


@pytest.fixture
def sent(monkeypatch):
    """Yuborilgan sendMessage lar: (token, payload)."""
    calls = []

    async def fake_call(self, method, payload=None):
        if self.token == "BROKEN":
            raise RuntimeError("bot was kicked")
        if method == "sendMessage":
            calls.append((self.token, payload))

    monkeypatch.setattr(pg.TelegramBotAPI10Client, "call", fake_call)
    monkeypatch.setattr(pg, "_bot_token", lambda name: name.upper())
    monkeypatch.setattr(pg, "is_quiet_hours", lambda now=None: False)
    monkeypatch.setattr(pg, "GAP_SECONDS", 0)
    monkeypatch.setattr(callback_auth, "finance_approver_ids", lambda: {EPSIGUL})
    return calls


def test_three_bots_congratulate_once_in_topic(sent):
    db = FakeDb()
    for _ in range(2):
        asyncio.run(pg.congratulate(request(), CHAT, MSG, db=db, thread_id=120))
    assert [token for token, _ in sent] == ["OISHA", "AMINA", "MRJON"]
    for _, payload in sent:
        assert payload["message_thread_id"] == 120
        assert payload["reply_parameters"]["message_id"] == MSG
        assert "6 760 000 soʻm" in payload["text"] and "&lt;Sinov&gt;" in payload["text"]
        assert "tg://user?id=7100000003" in payload["text"]


def test_concurrent_confirmations_send_once(sent):
    db = FakeDb()

    async def both():
        await asyncio.gather(*(pg.congratulate(request(), CHAT, MSG, db=db) for _ in range(2)))

    asyncio.run(both())
    assert len(sent) == 3


def test_one_broken_or_missing_bot_does_not_stop_others(sent, monkeypatch):
    monkeypatch.setattr(pg, "_bot_token", lambda name: {"oisha": "BROKEN", "amina": "", "mrjon": "M"}[name])
    asyncio.run(pg.congratulate(request(), CHAT, MSG, db=FakeDb()))
    assert [token for token, _ in sent] == ["M"]


def test_quiet_hours_send_nothing(sent, monkeypatch):
    monkeypatch.setattr(pg, "is_quiet_hours", lambda: True)
    asyncio.run(pg.congratulate(request(), CHAT, MSG, db=FakeDb()))
    assert sent == []


def test_every_template_formats():
    for templates in pg.TEMPLATES.values():
        for template in templates:
            assert "{" not in template.format(seller="S", what="W")


@pytest.mark.parametrize("text,expected", [
    ("✅✅", True), ("✅", True), ("Tasdiqlandi", True), ("tasdiqlayman ✅", True), ("Tushdi!", True),
    ("tasdiqlanmadi", False), ("tushmadi ✅", False), ("tushdimi?", False), ("Tushdi?", False),
    ("maladess", False), ("", False),
])
def test_approval_text(text, expected):
    assert pg.is_approval(text) is expected


def _press(db, action, sent_result):
    callback = SimpleNamespace(
        data=f"pay:{action}:{CHAT}:{MSG}", answer=AsyncMock(),
        from_user=SimpleNamespace(id=EPSIGUL, username="fin", full_name="F"),
        message=SimpleNamespace(edit_text=AsyncMock(), reply_markup=None, message_thread_id=120),
    )
    with patch.object(pc, "record_payment", sent_result), patch.object(pc, "_sync_pnl", AsyncMock()):
        asyncio.run(pc.handle_payment_callback(callback, db=db))


@pytest.mark.parametrize("action,created,count", [("tbc", True, 3), ("tbc", False, 3), ("no", True, 0)])
def test_button_confirmation_triggers_congrats(sent, action, created, count):
    db = FakeDb()
    db.state[pc.state_key(CHAT, MSG)] = {"status": "pending", "request": request()}
    result = {"id": "rec", "created": created, "project": True, "seller": True}
    _press(db, action, AsyncMock(return_value=result))
    assert len(sent) == count
    assert all(payload["message_thread_id"] == 120 for _, payload in sent)


def test_airtable_failure_sends_no_congrats(sent):
    db = FakeDb()
    db.state[pc.state_key(CHAT, MSG)] = {"status": "pending", "request": request()}
    _press(db, "tbc", AsyncMock(side_effect=RuntimeError("422")))
    assert sent == []


def _reply(db, text="✅✅", user=EPSIGUL, via_bot_message=False, card=CARD):
    original = SimpleNamespace(id=MSG, message=card, get_reply_message=AsyncMock(return_value=None))
    target = original
    if via_bot_message:
        target = SimpleNamespace(id=901, message="💰 Epsigul, toʻlovni tasdiqlaysizmi?",
                                 get_reply_message=AsyncMock(return_value=original))
    event = SimpleNamespace(
        chat_id=CHAT, id=905, sender_id=user, get_reply_message=AsyncMock(return_value=target),
        get_sender=AsyncMock(return_value=SimpleNamespace(bot=False)),
        message=SimpleNamespace(message=text, reply_to=SimpleNamespace(
            forum_topic=True, reply_to_top_id=120, reply_to_msg_id=target.id)),
    )
    ctx = SimpleNamespace(msg_controller=SimpleNamespace(db=db))
    with patch.object(spc, "app_ctx", ctx), \
            patch.object(spc, "get_local_now", return_value=datetime(2026, 12, 22, 14)):
        asyncio.run(spc.sales_payment_congrats_handler(event))


@pytest.mark.parametrize("via_bot_message", [False, True])
def test_accountant_reply_triggers_congrats_on_card(sent, via_bot_message):
    db = FakeDb()
    _reply(db, via_bot_message=via_bot_message)
    _reply(db, via_bot_message=via_bot_message)
    assert len(sent) == 3
    assert {payload["reply_parameters"]["message_id"] for _, payload in sent} == {MSG}


def test_reply_without_approval_rights_or_card_is_silent(sent):
    for options in ({"user": 1}, {"text": "maladess"}, {"card": "Bugun uchrashuv bor"}):
        _reply(FakeDb(), **options)
    assert sent == []


def test_reply_after_rejection_is_silent(sent):
    db = FakeDb()
    db.state[pc.state_key(CHAT, MSG)] = {"status": "rejected", "request": request()}
    _reply(db)
    assert sent == []


def test_night_confirmation_is_congratulated_in_the_morning(sent, monkeypatch):
    db, night = FakeDb(), {"now": True}
    monkeypatch.setattr(pg, "is_quiet_hours", lambda now=None: night["now"])
    for _ in range(2):
        asyncio.run(pg.congratulate(request(), CHAT, MSG, db=db, thread_id=120))
    assert sent == []
    night["now"] = False
    asyncio.run(pg.send_waiting(db, datetime(2026, 12, 23, 8, 59)))
    assert sent == []
    for _ in range(2):
        asyncio.run(pg.send_waiting(db, datetime(2026, 12, 23, 9, 0)))
    assert [token for token, _ in sent] == ["OISHA", "AMINA", "MRJON"]
    assert all(payload["message_thread_id"] == 120 for _, payload in sent)
    assert db.state[pg.WAITING_KEY] == []


def test_finance_loop_sends_waiting_congrats(monkeypatch):
    from src.schedulers.moliya import loop

    waiting, db = AsyncMock(), FakeDb()
    monkeypatch.setattr(loop, "send_waiting", waiting)
    monkeypatch.setattr(loop, "app_ctx", SimpleNamespace(msg_controller=SimpleNamespace(db=db)))
    monkeypatch.setattr(loop, "_review_finance", AsyncMock(side_effect=RuntimeError("Airtable 500")))
    monkeypatch.setattr(loop, "run_once_per_day", AsyncMock())
    monkeypatch.setattr(loop.asyncio, "sleep", AsyncMock(side_effect=[None, asyncio.CancelledError]))
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(loop.moliya_hisobotlari_loop())
    waiting.assert_awaited_once()
    assert waiting.await_args.args[0] is db


def test_waiting_congrats_survives_a_database_error(sent, monkeypatch):
    db, morning = FakeDb(), datetime(2026, 12, 23, 9, 0)
    item = {"request": request(), "chat_id": CHAT, "message_id": MSG, "thread_id": 120}
    db.state[pg.WAITING_KEY] = [item]
    healthy = db.get_state

    async def locked(key):
        if key.startswith("payment_congrats:"):
            raise RuntimeError("database is locked")
        return await healthy(key)

    monkeypatch.setattr(db, "get_state", locked)
    asyncio.run(pg.send_waiting(db, morning))
    assert sent == [] and db.state[pg.WAITING_KEY] == [item]
    monkeypatch.setattr(db, "get_state", healthy)
    asyncio.run(pg.send_waiting(db, morning))
    assert len(sent) == 3 and db.state[pg.WAITING_KEY] == []
