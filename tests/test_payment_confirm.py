"""Toʻlovni bot tugmasi bilan tasdiqlash va Airtableʼga yozish."""
import asyncio
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from src.services.core.finance import payment_card, payment_confirm as pc, payment_record as pr
from src.services.core.telegram import callback_auth

CHAT, MSG, EPSIGUL = -1009000001001, 900, 7100000006
TODAY = date(2026, 12, 22)
CARD = """💰 TO’LOV TASDIQLASH

📅 Sana: 15.12.2026 
💵 Summa (so’m): 6.760.000 sòm
🏦 Qayerga tushdi: P2P
👤 Mijoz / Loyiha: Taft
🧾 To’lov turi: Patent 
🙋 Sotuvchi: Omeganzerin
📎 Chek: Tasdiqlang @jb_moliya
Mijoz orqali kelgan mijoz
5mln xizmatimiz
1.760.000 davlat boji"""


class FakeDb:
    def __init__(self):
        self.state = {}

    async def get_state(self, key):
        return self.state.get(key)

    async def set_state(self, key, value):
        self.state[key] = value


def request(text=CARD):
    return payment_card.parse_request(text, TODAY)


def test_real_card_is_parsed():
    r = request()
    assert (r["amount"], r["duty"], r["date"]) == (6760000, 1760000, "2026-12-15")
    assert (r["client"], r["seller"], r["accounts"]) == ("Taft", "Omeganzerin", ["nbu", "tbc"])
    assert r["category"][0] == "Patentlash xizmati"


@pytest.mark.parametrize("raw,expected", [
    ("18892785,27 sòm", 18892785), ("1.500 000", 1500000), ("9 000 000  (50%)", 9000000),
    ("1,5 mln", 1500000), ("5mln", 5000000), ("880.000", 880000), ("1 320 000 so'm tushdi", 1320000),
    ("12", None), ("yoʻq", None),
])
def test_amounts(raw, expected):
    assert request(CARD.replace("6.760.000 sòm", raw))["amount"] == expected


def test_duty_variants_and_impossible_duty():
    assert request(CARD.replace("1.760.000 davlat boji", "Davlat boji: 1 760 000"))["duty"] == 1760000
    assert request(CARD.replace("1.760.000 davlat boji", "99.000.000 davlat boji"))["duty"] is None


def test_accounts_and_currency():
    assert request(CARD.replace("P2P", "TBC P2P"))["accounts"] == ["tbc"]
    assert request(CARD.replace("P2P", "Firmadan toʻlov"))["accounts"] == ["bank"]
    usd = request(CARD.replace("6.760.000 sòm", "$500").replace("P2P", "Naqd"))
    assert (usd["amount"], usd["currency"], usd["accounts"]) == (500, "USD", ["usd"])


@pytest.mark.parametrize("bad", ["15.12.2025", "25.12.2026", "32.12.2026", ""])
def test_unclear_date_gets_no_buttons(bad):
    text, buttons = pc.request_message(request(CARD.replace("15.12.2026", bad)), CHAT, MSG)
    assert buttons is None and "sana aniq emas" in text


def test_message_escapes_html_and_callback_fits_limit():
    text, buttons = pc.request_message(request(CARD.replace("Taft", "<b>A&B")), CHAT, 99999999)
    assert "&lt;b&gt;A&amp;B" in text
    data = [row[0]["callback_data"] for row in buttons["inline_keyboard"]]
    assert [d.split(":")[1] for d in data] == ["nbu", "tbc", "no"]
    assert all(len(d.encode()) <= 64 for d in data)


def _press(db, action="nbu", user=EPSIGUL, **record):
    callback = SimpleNamespace(
        data=f"pay:{action}:{CHAT}:{MSG}", answer=AsyncMock(),
        from_user=SimpleNamespace(id=user, username="fin", full_name="F"),
        message=SimpleNamespace(edit_text=AsyncMock(), reply_markup="BUTTONS"),
    )
    write = AsyncMock(**(record or {"return_value": {"id": "recNEW", "created": True, "project": False, "seller": True}}))
    with patch.object(callback_auth, "finance_approver_ids", return_value={EPSIGUL}), \
            patch.object(pc, "record_payment", write), patch.object(pc, "_sync_pnl", AsyncMock()), \
            patch.object(pc, "congratulate", AsyncMock()):
        asyncio.run(pc.handle_payment_callback(callback, db=db))
    return callback, write


@pytest.fixture
def db():
    d = FakeDb()
    d.state[pc.state_key(CHAT, MSG)] = {"status": "pending", "request": request()}
    return d


def test_confirm_writes_once(db):
    callback, write = _press(db, "tbc")
    assert write.await_args.args[1] == "tbc"
    text = callback.message.edit_text.await_args.args[0]
    assert "Airtableʼga kiritildi" in text and "loyiha topilmadi" in text
    assert db.state[pc.state_key(CHAT, MSG)]["record_id"] == "recNEW"
    _, again = _press(db, "tbc")
    again.assert_not_awaited()


def test_reject_writes_nothing(db):
    callback, write = _press(db, "no")
    write.assert_not_awaited()
    assert "yozilmadi" in callback.message.edit_text.await_args.args[0]


def test_stranger_and_forged_account_are_refused(db):
    for kwargs in ({"user": 1}, {"action": "bank"}):
        callback, write = _press(db, **kwargs)
        write.assert_not_awaited()
        assert callback.answer.await_args.kwargs["show_alert"] is True
    assert db.state[pc.state_key(CHAT, MSG)]["status"] == "pending"


def test_airtable_failure_is_not_reported_as_done(db):
    callback, _ = _press(db, side_effect=RuntimeError("422"))
    assert "yozib boʻlmadi" in callback.message.edit_text.await_args.args[0]
    assert callback.message.edit_text.await_args.kwargs["reply_markup"] == "BUTTONS"
    assert db.state[pc.state_key(CHAT, MSG)]["status"] == "pending"


def _row(name="", note="", amount=6760000):
    return {"id": "recOLD", "fields": {pr.TX_NAME: name, pr.TX_NOTE: note, pr.TX_AMOUNT: amount}}


def test_find_existing():
    link = pc.message_link(CHAT, MSG)
    assert link == "https://t.me/c/9000001001/900"
    r = request()
    assert pr.find_existing(r, link, [_row(name="Kirim - Taft patent")]) == "recOLD"
    assert pr.find_existing(r, link, [_row(note=f"Manba: {link}", amount=1)]) == "recOLD"
    assert pr.find_existing(r, link, [_row(note=f"Manba: {link}1")]) is None
    assert pr.find_existing(r, link, [_row(name="Kirim - Dempin patent")]) is None
    assert pr.find_existing(r, link, [_row(name="Kirim - Taft logo", amount=5)]) is None


def test_match_project_only_when_unique():
    rows = [{"id": "a", "fields": {pr.PROJ_NAME: "Taft - Patent"}}, {"id": "b", "fields": {pr.PROJ_NAME: "Taftish"}}]
    assert pr.match_project("Taft", rows) == "a"
    assert pr.match_project("Taft", rows + [{"id": "c", "fields": {pr.PROJ_NAME: "taft logo"}}]) is None


def test_record_fields():
    with patch.object(pr, "_links", AsyncMock(return_value=(None, "recSELLER"))), \
            patch.object(pr.cbu_exchange_rate, "usd_rate_on", return_value=12198.58) as rate_on:
        f = asyncio.run(pr.build_fields(request(), "nbu", "@fin", "LINK", "22.12.2026 14:00"))
    rate_on.assert_called_once_with("2026-12-15")
    assert f[pr.TX_RATE] == 12198.58
    assert f[pr.TX_NAME] == "🤖 Kirim - Taft Patent" and f[pr.TX_AI_MARK] == pr.AI_ADDED
    assert (f[pr.TX_AMOUNT], f[pr.TX_DUTY], f[pr.TX_DATE]) == (6760000, 1760000, "2026-12-15")
    assert f[pr.TX_ACCOUNT] == ["recNtlN2Sj7LDtkMG"] and f[pr.TX_SELLER] == ["recSELLER"]
    assert pr.TX_PROJECT not in f and "@fin" in f[pr.TX_NOTE]


def test_usd_never_uses_fallback_rate():
    usd = request(CARD.replace("6.760.000 sòm", "$500"))
    with patch.object(pr, "_links", AsyncMock(return_value=(None, None))), \
            patch.object(pr.cbu_exchange_rate, "get_live_usd_rate", return_value=11850.0), \
            patch.object(pr.cbu_exchange_rate, "_cached_rate", None), pytest.raises(RuntimeError):
        asyncio.run(pr.build_fields(usd, "usd", "@fin", "L", "S"))
