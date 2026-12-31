"""Moliya guruhidagi chek: oʻqish, tasdiq, tuzatish va dublikat himoyasi. Hammasi oʻylab topilgan maʼlumot."""
import asyncio
import io
import json
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.handlers import finance_receipt as fr
from src.services.core.finance import cbu_exchange_rate
from src.services.core.finance import payment_record as pr
from src.services.core.finance.receipts import card, draft as d, flow, ledger, reader
from src.services.core.telegram import callback_auth

GROUP, EPSIGUL, MSG = -1009000001010, 7100000006, 500
TODAY = date(2026, 12, 23)
CAPTION = "#chiqim #TBC\n\nTargetologga to'lov"
RECEIPT = {"is_receipt": True, "status": "success", "amount": 500000, "commission": 0, "total": 500000,
           "currency": "UZS", "date": "2026-12-22", "bank": "TBC Bank", "receipt_no": "1234567890"}
INCOME = """#kirim

📅📅 Sana: 22.12.2026 
💵 Summa (so’m): 6.400.000 sòm
🏦 Qayerga tushdi: P2P
👤 Mijoz / Loyiha: Namuna
🧾 To’lov turi: Patent 
🙋 Sotuvchi: Sotuvchi"""


def build(caption=CAPTION, receipt=RECEIPT, kind=d.OUT):
    return d.build(kind, caption, receipt, TODAY)


# --- qoralama ---

@pytest.mark.parametrize("raw,expected", [
    ("2 758 671,76", 2758671.76), ("6.400.000", 6400000.0), ("1.500 000", 1500000.0), ("1,5 mln", 1500000.0),
    ("500 000 soʻm", 500000.0), ("500000 so'm", 500000.0), ("78\xa0181,57", 78181.57), (871.9, 871.9),
    ("22.12.2026", None), ("Targetga", None), (0, None), (None, None), (True, None), ("", None),
])
def test_number(raw, expected):
    if raw == "22.12.2026":
        assert d._guess_label(raw) == "sana"
    else:
        assert d.number(raw) == expected


def test_outcome_uses_caption_for_purpose_and_receipt_for_money():
    r = build()
    assert (r["amount"], r["date"], r["purpose"]) == (500000.0, "2026-12-22", "Targetologga to'lov")
    assert (r["accounts"], r["category"][0]) == (["tbc"], "Marketing va reklama")
    assert d.missing(r) == []


def test_commission_is_included_because_the_bank_takes_it():
    r = build(receipt={**RECEIPT, "commission": 5000, "total": None})
    assert (r["amount"], r["commission"]) == (505000.0, 5000.0)
    r = build(receipt={**RECEIPT, "total": 16_000_000})  # karta qoldigʻi "jami" deb oʻqilgan
    assert (r["amount"], r["commission"]) == (500000.0, 0.0)


def test_tiyin_is_kept():
    assert build(receipt={**RECEIPT, "amount": 412345.67, "total": None})["amount"] == 412345.67


def test_unread_receipt_asks_instead_of_guessing():
    r = build(receipt=None)
    assert d.missing(r) == ["summa", "sana"]
    text, rows = card.pending(r, MSG)
    assert "Summa, sana aniq emas" in text
    assert [b["callback_data"] for row in rows for b in row] == [f"chek:fix:{MSG}"]


def test_foreign_currency_and_failed_payment_are_flagged():
    r = build(receipt={**RECEIPT, "currency": "USD", "amount": 20, "status": "failed"})
    assert r["amount"] is None and len(r["notes"]) == 2


@pytest.mark.parametrize("bad", ["2027-01-01", "2024-01-01", "axlat", None])
def test_impossible_date_is_not_used(bad):
    assert build(receipt={**RECEIPT, "date": bad})["date"] is None


@pytest.mark.parametrize("paid_on, warned", [("2026-12-20", False), ("2026-12-19", True), (None, False)])
def test_old_date_is_pointed_out_before_confirmation(paid_on, warned):
    notes = build(receipt={**RECEIPT, "date": paid_on})["notes"]
    assert any("kun oldingi" in note for note in notes) is warned


def test_unknown_account_is_chosen_with_a_button():
    r = build(caption="#chiqim\n\nIjaraga to'lov", receipt={**RECEIPT, "bank": "Payme"})
    _, rows = card.pending(r, MSG)
    data = [b["callback_data"] for row in rows for b in row]
    assert data == [f"chek:ok:{MSG}:nbu", f"chek:ok:{MSG}:tbc", f"chek:ok:{MSG}:bank", f"chek:fix:{MSG}"]
    assert r["category"][0] == "Ofis va ijara"


@pytest.mark.parametrize("bank", ["NBU", "Milliy", "Oʻzbekiston Milliy banki", "National Bank of Uzbekistan"])
def test_nbu_names(bank):
    assert build(caption="#chiqim\n\nIjaraga to'lov", receipt={**RECEIPT, "bank": bank})["accounts"][0] == "nbu"


def test_account_seen_only_on_receipt_is_still_chosen_by_accountant():
    r = build(caption="#chiqim\n\nIjaraga to'lov", receipt={**RECEIPT, "bank": "TBC"})
    data = [b["callback_data"] for row in card.pending(r, MSG)[1] for b in row]
    assert data == [f"chek:ok:{MSG}:tbc", f"chek:ok:{MSG}:nbu", f"chek:ok:{MSG}:bank", f"chek:fix:{MSG}"]


def test_caption_and_receipt_accounts_differ():
    r = build(caption="#chiqim #NBU\n\nIjaraga to'lov", receipt={**RECEIPT, "bank": "TBC"})
    assert r["accounts"] == ["nbu"] and r["notes"] == ["Izohda NBU, chekda TBC. Hisobni tekshiring."]
    assert not build(caption="#chiqim #TBC\n\nIjaraga to'lov", receipt={**RECEIPT, "bank": "TBC"})["notes"]


def test_income_caption_fields_and_mismatch_note():
    r = build(INCOME, {**RECEIPT, "amount": 6390000, "total": None}, d.IN)
    assert (r["amount"], r["client"], r["seller"], r["accounts"]) == (6390000.0, "Namuna", "Sotuvchi", ["nbu", "tbc"])
    assert r["category"][0] == "Patentlash xizmati" and "6 400 000" in r["notes"][0]
    assert build(INCOME, None, d.IN)["amount"] == 6400000.0


@pytest.mark.parametrize("purpose,expected", [
    ("Namuna loyihasi patenti uchun davlat bojiga toʻlov", "Patent davlat boji va notarius (chiqim)"),
    ("Daromad solig'iga to'lov", "Soliq va majburiy toʻlovlar"),
    ("770000000 raqamiga oylik abonent toʻlovi", "Dasturiy taʼminot"),
    ("770000000 raqamiga oylik bonent toʻlov", "Dasturiy taʼminot"),
    ("77 000 00 00 raqamiga oylik toʻlov", "Dasturiy taʼminot"),
    ("8600000000000000 raqamiga oylik", "Ish haqi — oklad"),
    ("Xodimga oylik dekabr oyi uchun", "Ish haqi — oklad"),
    ("Xodimga bonus noyabr oyi uchun", "Ish haqi — bonus"),
    ("Sotuv kursiga toʻlov", "Marketing va reklama"),
    ("Teambuilding xarajatlari uchun", "Boshqa xarajat"),
])
def test_categories_follow_accountant_history(purpose, expected):
    assert d.categorize(d.OUT, purpose)[0] == expected


@pytest.mark.parametrize("caption,topic,expected", [
    ("#chiqim. #TBC\n\nchoy", 4, d.OUT), ("#kirm\n", 2, d.IN), ("", 4, d.OUT), ("", 2, d.IN),
    ("#chiqim # TBC", 1517, d.OUT), ("Bu nimalarga toʻlov", 1517, None), ("", 1871, None),
])
def test_kind(caption, topic, expected):
    assert d.kind_of(caption, topic, 2, 4) == expected


# --- tuzatish ---

def test_corrections():
    r, errors = d.correct(build(), "1 200 000,50\n21.12.2026\nNBU\nmaqsad: Ijaraga to'lov", TODAY)
    assert not errors
    assert (r["amount"], r["date"], r["accounts"]) == (1200000.5, "2026-12-21", ["nbu"])
    assert (r["purpose"], r["category"][0]) == ("Ijaraga to'lov", "Ofis va ijara")


def test_labelled_corrections_and_fixed_category():
    r, errors = d.correct(build(), "summa 700 000\nkategoriya: soliq", TODAY)
    assert not errors and r["amount"] == 700000 and r["category"][0] == "Soliq va majburiy toʻlovlar"
    r, _ = d.correct(r, "maqsad: Karta ochish", TODAY)
    assert r["purpose"] == "Karta ochish" and r["category"][0] == "Soliq va majburiy toʻlovlar"


@pytest.mark.parametrize("text", ["sana: ertaga", "summa: koʻp", "kategoriya: qovun", "hisob: Payme", "31.12.2026",
                                  "Voy boʻlmadi 🤦", "Karta ochish uchun toʻlov", "500 000", "400$", "400$ 5000 soʻm",
                                  "400$ 500$", "400 USD 500 USD", "summa: -500 000", "summa: -400$", "400$ emas"])
def test_bad_correction_changes_nothing(text):
    before = build()
    after, errors = d.correct(before, text, TODAY)
    assert errors and after is before


# --- dollar (naqd $400 "400 soʻm" boʻlib yozilgan xatodan) ---

LINK = "https://t.me/c/9000001010/500"
USD_INCOME = """#kirim #naqd

📅 Sana: 22.12.2026
💵 Summa (so’m): 400$
🏦 Qayerga tushdi: Naqd
👤 Mijoz: Namuna
🧾 To’lov turi: Logotip"""


def money_of(r):
    return r["amount"], r["currency"], r["accounts"]


@pytest.mark.parametrize("receipt", [
    None, {**RECEIPT, "amount": 400}, {**RECEIPT, "amount": 400, "currency": "USD"}])
def test_dollar_income_goes_to_the_dollar_cash_account(receipt):
    r = build(USD_INCOME, receipt, d.IN)
    assert money_of(r) == (400.0, "USD", ["usd"])
    assert "$400" in card.summary(r) and "Naqd dollar" in card.summary(r)
    fields = asyncio.run(ledger.build_fields({**r, "date": "2026-12-22", "client": "", "usd_rate": 12071.14}, "usd", "@fin", LINK, "S"))
    assert (fields[pr.TX_AMOUNT], fields[pr.TX_CURRENCY], fields[pr.TX_ACCOUNT]) == (400.0, "USD", ["recseGjV7hF4L1vl7"])


def test_dollar_is_not_written_without_a_rate_or_to_a_sum_account():
    r = build(USD_INCOME, RECEIPT, d.IN)
    with pytest.raises(RuntimeError):
        asyncio.run(ledger.build_fields(r, "usd", "@fin", LINK, "S"))
    with pytest.raises(ValueError):
        asyncio.run(ledger.build_fields({**r, "usd_rate": 1.0}, "naqd", "@fin", LINK, "S"))


@pytest.mark.parametrize("caption", [USD_INCOME.replace("#naqd", "#NBU"), USD_INCOME.replace("#naqd", "").replace("Naqd", "P2P")])
def test_dollar_on_a_card_asks_for_sums(caption):
    r = build(caption, None, d.IN)
    assert r["amount"] is None and "soʻmda qancha" in r["notes"][0] and "usd" not in r["accounts"]


def test_currency_tag_does_not_hide_the_card():
    r = build(USD_INCOME.replace("#naqd", "#NBU #USD"), {**RECEIPT, "amount": 400, "currency": "USD"}, d.IN)
    assert r["amount"] is None and r["accounts"] == ["nbu"]


def test_dollar_expense_keeps_its_commission():
    r = build("#chiqim #naqd\n\nReklama", {**RECEIPT, "amount": 400, "commission": 5, "total": 405, "currency": "USD"})
    assert money_of(r) == (405.0, "USD", ["usd"]) and r["commission"] == 5.0


def test_tiny_sum_income_is_questioned():
    r = build("#kirim #naqd\n\nNamuna", {**RECEIPT, "amount": 400}, d.IN)
    assert d.missing(r) == ["summa"] and "juda kam" in r["notes"][0]
    assert d.correct(r, "400", TODAY)[1] and money_of(d.correct(r, "400$", TODAY)[0]) == (400.0, "USD", ["usd"])


@pytest.mark.parametrize("text", ["400 dollar $", "400 soʻm emas 400$", "Kirim: 400$", "$400", "summa: 400 USD", "400$\nhisob: naqd"])
def test_dollar_correction_is_understood(text):
    old = {**build(USD_INCOME, None, d.IN), "amount": 400.0, "currency": "UZS", "accounts": ["naqd"]}
    r, errors = d.correct(old, text, TODAY)
    assert not errors and money_of(r) == (400.0, "USD", ["usd"]) and r["purpose"] == old["purpose"]
    assert "Summa: 400 soʻm → $400" in d.changes(old, r)


def test_back_to_sums_and_account_change_never_converts_silently():
    r = build(USD_INCOME, None, d.IN)
    assert money_of(d.correct(r, "5 000 000 soʻm", TODAY)[0]) == (5000000.0, "UZS", ["naqd"])
    assert money_of(d.correct(r, "hisob: NBU", TODAY)[0]) == (None, "UZS", ["nbu"])
    assert money_of(d.correct(r, "4 800 000\nNBU", TODAY)[0]) == (4800000.0, "UZS", ["nbu"])


def test_same_number_in_another_currency_is_not_a_duplicate():
    r = build(USD_INCOME, None, d.IN)
    assert ledger.match(r, LINK, [row(400, kind=d.IN)]) is None
    dollars = row(400, kind=d.IN)
    dollars["fields"][pr.TX_CURRENCY] = "USD"
    assert ledger.match(r, LINK, [dollars])["kind"] == "similar"


# --- dublikat ---




def row(amount=500000, day="2026-12-22", note="", kind=d.OUT, name="Chiqim - Targetologga to'lov"):
    return {"id": "recOLD", "fields": {ledger.TX_NAME: name, ledger.TX_DATE: day, ledger.TX_NOTE: note,
                                       pr.TX_TYPE: kind, pr.TX_AMOUNT: amount}}


def test_course_payment_already_in_airtable_is_noticed():
    """Kurs toʻlovi qoʻlda kiritilgan, yozuvda chek raqami yoʻq."""
    course = build("#chiqim\n\nSotuv kursiga toʻlov",
                   {**RECEIPT, "amount": 1450000, "total": None, "date": "2026-12-18", "bank": "NBU"})
    manual = row(1450000, "2026-12-18", "#chiqim\n\nSotuv kursiga toʻlov")
    assert ledger.match(course, LINK, [manual])["kind"] == "similar"
    assert ledger.match(course, LINK, [row(1450000, "2026-12-11")]) is None


@pytest.mark.parametrize("other,expected", [
    (row(note="Chek raqami: 1234567890", day="2026-10-01"), "exact"),
    (row(note="Chek raqami: 1234567890", amount=1), "similar"),
    (row(note=f"x\nManba: {LINK}", amount=1), "exact"),
    (row(note=f"Manba: {LINK}1", amount=1), None),
    (row(amount=500000.6), "similar"),
    (row(day="2026-12-23"), "similar"),
    (row(note="Chek raqami: 999999999"), None),
    (row(kind=d.IN), None),
    (row(amount=500002), None),
])
def test_duplicate_rules(other, expected):
    found = ledger.match(build(), LINK, [other])
    assert (found or {}).get("kind") == expected


def test_bank_fee_with_the_number_of_its_payment_is_not_lost():
    """Bank toʻlov va komissiyaga bitta hujjat raqami beradi. Komissiya jimgina tashlab ketilmaydi."""
    fee = build("#chiqim #bank\n\nBank komissiya", {**RECEIPT, "amount": 1000, "total": 1000})
    payment = row(note="Chek raqami: 1234567890", name="Chiqim - Namuna")
    assert ledger.match(fee, LINK, [payment])["kind"] == "similar"
    entered = {**row(1000, note="Chek raqami: 1234567890"), "id": "recFEE"}
    for rows in ([payment, entered], [entered, payment]):
        assert (ledger.match(fee, LINK, rows)["id"], ledger.match(fee, LINK, rows)["kind"]) == ("recFEE", "exact")
    by_hand = {**row(1000), "id": "recHAND"}
    both = ledger.match(fee, LINK, [payment, by_hand])
    assert (both["id"], both["also"]["id"]) == ("recHAND", "recOLD")
    text, _ = card.pending(fee, MSG, both)
    assert "recHAND" in text and "recOLD" in text


def _cbu(monkeypatch, body):
    urls = []

    def fake(req, timeout):
        urls.append(req.full_url)
        if isinstance(body, Exception):
            raise body
        return io.BytesIO(json.dumps(body).encode())
    monkeypatch.setattr(cbu_exchange_rate.urllib.request, "urlopen", fake)
    return urls


def test_rate_is_official_for_the_payment_day(monkeypatch):
    urls = _cbu(monkeypatch, [{"Rate": "12118.67", "Date": "19.12.2026"}])
    assert cbu_exchange_rate.usd_rate_on("2026-12-20") == 12118.67  # dam olish kuni: oxirgi eʼlon qilingan kurs
    assert urls == ["https://cbu.uz/uz/arkhiv-kursov-valyut/json/USD/2026-12-20/"]


@pytest.mark.parametrize("body", [OSError("tarmoq"), [], [{"Rate": "", "Date": "19.12.2026"}],
                                  [{"Rate": "11000", "Date": "01.10.2026"}], [{"Rate": "12000", "Date": "24.12.2026"}]])
def test_rate_is_never_guessed(monkeypatch, body):
    _cbu(monkeypatch, body)
    assert cbu_exchange_rate.usd_rate_on("2026-12-20") is None


def test_rate_goes_to_airtable_and_gap_is_reported():
    draft = {**build(), "usd_rate": 12071.14}
    assert asyncio.run(ledger.build_fields(draft, "tbc", "@fin", LINK, "S"))[pr.TX_RATE] == 12071.14
    assert "kursi" not in card.written(draft, "tbc", "recX", 500000.0, True, "@fin")
    draft["usd_rate"] = None
    assert pr.TX_RATE not in asyncio.run(ledger.build_fields(draft, "tbc", "@fin", LINK, "S"))
    assert "Dollar kursi" in card.written(draft, "tbc", "recX", 500000.0, True, "@fin")


def test_airtable_fields(monkeypatch):
    fields = asyncio.run(ledger.build_fields(build(), "tbc", "@fin", LINK, "23.12.2026 10:00"))
    assert fields[ledger.TX_NAME] == "🤖 Chiqim - Targetologga to'lov"
    assert (fields[pr.TX_AMOUNT], fields[ledger.TX_DATE]) == (500000.0, "2026-12-22")
    assert fields[pr.TX_ACCOUNT] == ["recq0KsnYhoiDqLIR"] and fields[pr.TX_CATEGORY] == ["recNKIyQ0x3Rn52Vn"]
    note = fields[ledger.TX_NOTE]
    assert "Chek raqami: 1234567890" in note and note.endswith(f"Manba: {LINK}") and "@fin" in note
    links = AsyncMock(return_value=("recPROJECT", "recSELLER"))
    monkeypatch.setattr(pr, "_links", links)
    income = asyncio.run(ledger.build_fields(build(INCOME, RECEIPT, d.IN), "nbu", "@fin", LINK, "S"))
    assert income[ledger.TX_PROJECT] == ["recPROJECT"] and income[pr.TX_SELLER] == ["recSELLER"]


# --- oqim ---

class FakeDb:
    def __init__(self):
        self.state = {}

    async def get_state(self, key, default=None):
        return self.state.get(key, default)

    async def set_state(self, key, value):
        self.state[key] = value


class Chat:
    """Telegram oʻrnida: yuborilgan va tahrirlangan xabarlarni yigʻadi."""

    def __init__(self):
        self.sent, self.edits, self.next_id = [], [], 1000
        self.bot = SimpleNamespace(download=self._download, edit_message_text=AsyncMock())

    async def _download(self, _file_id, destination):
        destination.write(b"jpeg")

    def message(self, message_id=MSG, caption=CAPTION, topic=4, file="F1", text=None, reply=None, user=EPSIGUL, **extra):
        photo = [SimpleNamespace(file_id=file, file_unique_id=file, file_size=10)] if text is None else None

        async def send(body, **kwargs):
            self.next_id += 1
            self.sent.append((self.next_id, body, kwargs.get("reply_markup")))
            return SimpleNamespace(message_id=self.next_id)

        async def edit(body, **kwargs):
            self.edits.append((message_id, body, kwargs.get("reply_markup")))

        return SimpleNamespace(**{
            "chat": SimpleNamespace(id=GROUP), "message_id": message_id, "caption": caption, "text": text,
            "photo": photo, "document": None, "media_group_id": None, "forward_origin": None,
            "message_thread_id": topic, "from_user": SimpleNamespace(id=user, username="fin", full_name="F"),
            "reply_to_message": SimpleNamespace(message_id=reply) if reply else None,
            "bot": self.bot, "reply": send, "edit_text": edit, **extra})


@pytest.fixture
def env(monkeypatch):
    chat, db = Chat(), FakeDb()
    e = SimpleNamespace(chat=chat, db=db, read=AsyncMock(return_value=RECEIPT), dup=AsyncMock(return_value=None),
                        write=AsyncMock(return_value=("recNEW", 500000.0)), attach=AsyncMock(return_value=True),
                        pnl=AsyncMock())
    monkeypatch.setattr(fr.settings, "HISOBCHI_FINANCE_GROUP_ID", GROUP, raising=False)
    for topic in ("HISOBCHI_KIRIM_TOPIC_ID", "HISOBCHI_CHIQIM_TOPIC_ID"):
        monkeypatch.setattr(fr.settings, topic, None, raising=False)
    monkeypatch.setattr(callback_auth, "finance_approver_ids", lambda: {EPSIGUL})
    monkeypatch.setattr(fr, "finance_approver_ids", lambda: {EPSIGUL})
    monkeypatch.setattr(flow, "get_local_now", lambda: __import__("datetime").datetime(2026, 12, 23, 10))
    for module, name, fake in ((reader, "read_receipt", e.read), (ledger, "find_duplicate", e.dup),
                               (ledger, "write", e.write), (ledger, "attach", e.attach), (flow, "_sync_pnl", e.pnl)):
        monkeypatch.setattr(module, name, fake)
    monkeypatch.setattr(flow.cbu_exchange_rate, "usd_rate_on", lambda _day: 12071.14)
    monkeypatch.setattr(flow, "_markup", lambda rows: rows)
    monkeypatch.setattr(flow, "_no_preview", lambda: None)
    monkeypatch.setattr(flow, "_force_reply", lambda: "FORCE")
    return e


def post(e, **kwargs):
    return asyncio.run(fr.handle_receipt(e.chat.message(**kwargs), db=e.db))


def press(e, data, card_id=None, user=EPSIGUL):
    callback = SimpleNamespace(data=data, answer=AsyncMock(), message=e.chat.message(card_id or e.chat.sent[-1][0]),
                               from_user=SimpleNamespace(id=user, username="fin", full_name="F"))
    asyncio.run(flow.handle_callback(callback, db=e.db, chat_id=GROUP))
    return callback


def buttons(markup):
    return [b["callback_data"] for line in markup for b in line]


def test_nothing_is_written_before_confirmation(env):
    assert post(env) == "card"
    env.write.assert_not_awaited()
    assert buttons(env.chat.sent[-1][2]) == ["chek:ok:500:tbc", "chek:fix:500"]


def test_confirm_writes_once_and_attaches(env):
    post(env)
    press(env, "chek:ok:500:tbc")
    press(env, "chek:ok:500:tbc")
    env.write.assert_awaited_once()
    env.attach.assert_awaited_once()
    assert env.write.await_args.args[0]["usd_rate"] == 12071.14
    assert "yozildi" in env.chat.edits[-1][1] and env.chat.edits[-1][2] is None
    assert env.db.state["receipt:-1009000001010:500"]["record_id"] == "recNEW"


def test_duplicate_found_only_at_confirmation_stops_the_write(env):
    post(env)
    env.dup.return_value = {"id": "recOLD", "name": "Chiqim - Kurs", "date": "2026-12-22", "amount": 500000.0, "kind": "similar"}
    press(env, "chek:ok:500:tbc")
    env.write.assert_not_awaited()
    text, markup = env.chat.edits[-1][1:]
    assert "bor boʻlishi mumkin" in text and buttons(markup) == ["chek:new:500:tbc", "chek:no:500", "chek:fix:500"]
    press(env, "chek:no:500")
    assert env.db.state["receipt:-1009000001010:500"]["status"] == "rejected"


def test_accountant_can_say_it_is_another_payment(env):
    env.dup.return_value = {"id": "recOLD", "name": "X", "date": "2026-12-22", "amount": 500000.0, "kind": "similar"}
    post(env)
    press(env, "chek:new:500:tbc")
    env.write.assert_awaited_once()


def test_exact_duplicate_is_never_written(env):
    post(env)
    env.dup.return_value = {"id": "recOLD", "name": "X", "date": "2026-12-22", "amount": 500000.0, "kind": "exact"}
    for action in ("ok", "new"):
        press(env, f"chek:{action}:500:tbc")
    env.write.assert_not_awaited()
    assert "allaqachon bor" in env.chat.edits[-1][1]


def test_same_file_sent_twice_gets_no_second_card(env):
    post(env)
    assert post(env, message_id=501) == "repeated" and "tasdiq kutyapti" in env.chat.sent[-1][1]
    press(env, "chek:ok:500:tbc", card_id=1001)
    assert post(env, message_id=502) == "repeated" and "allaqachon bor" in env.chat.sent[-1][1]
    env.write.assert_awaited_once()


def test_correction_makes_a_new_card_and_retires_the_old_one(env):
    post(env)
    old = env.chat.sent[-1][0]
    press(env, "chek:fix:500")
    prompt = env.chat.sent[-1]
    assert prompt[2] == "FORCE"
    answer = env.chat.message(600, caption=None, text="650 000", reply=prompt[0])
    assert asyncio.run(flow.handle_correction(answer, db=env.db)) == "corrected"
    assert "650 000 soʻm" in env.chat.sent[-1][1]
    env.write.assert_not_awaited()
    stale = press(env, "chek:ok:500:tbc", card_id=old)
    assert stale.answer.await_args.kwargs["show_alert"] is True
    env.write.assert_not_awaited()
    press(env, "chek:ok:500:tbc")
    assert env.write.await_args.args[0]["amount"] == 650000.0


def test_unclear_correction_keeps_the_card(env):
    post(env)
    card_id = env.chat.sent[-1][0]
    answer = env.chat.message(600, caption=None, text="sana: kecha", reply=card_id)
    assert asyncio.run(flow.handle_correction(answer, db=env.db)) == "unclear"
    press(env, "chek:ok:500:tbc", card_id=card_id)
    env.write.assert_awaited_once()


def test_exclamation_is_not_written_as_purpose(env):
    post(env)
    answer = env.chat.message(600, caption=None, text="Voy boʻlmadi 🤦", reply=env.chat.sent[-1][0])
    assert asyncio.run(flow.handle_correction(answer, db=env.db)) == "unclear"
    assert "Tushunmadim" in env.chat.sent[-1][1]
    assert env.db.state["receipt:-1009000001010:500"]["draft"]["purpose"] == "Targetologga to'lov"


def test_airtable_failure_is_not_reported_as_done(env):
    post(env)
    env.write.side_effect = RuntimeError("422")
    press(env, "chek:ok:500:tbc")
    assert "yozib boʻlmadi" in env.chat.edits[-1][1] and "chek:ok:500:tbc" in buttons(env.chat.edits[-1][2])
    env.write.side_effect = None
    press(env, "chek:ok:500:tbc")
    assert env.db.state["receipt:-1009000001010:500"]["status"] == "done"


def test_strangers_and_forged_buttons_are_refused(env):
    post(env)
    for data, user in (("chek:ok:500:tbc", 1), ("chek:ok:500:naqd", EPSIGUL), ("chek:ok:500", EPSIGUL), ("chek:x", EPSIGUL)):
        assert press(env, data, user=user).answer.await_args.kwargs["show_alert"] is True
    env.write.assert_not_awaited()


def test_unattached_file_and_rounded_amount_are_admitted(env):
    env.write.return_value = ("recNEW", 499999.0)
    env.attach.return_value = False
    post(env)
    press(env, "chek:ok:500:tbc")
    assert "tekshiring" in env.chat.edits[-1][1] and "ulanmadi" in env.chat.edits[-1][1]


def test_ordinary_picture_in_topic_is_ignored_silently(env):
    env.read.return_value = {"is_receipt": False}
    assert post(env, caption="") == "not_receipt" and env.chat.sent == []
    assert post(env, message_id=501, file="F2") == "card"  # #chiqim yozilgan: qoʻlda toʻldirish kartasi


def test_candidate_filter(env):
    make = env.chat.message
    assert fr.is_receipt_candidate(make())
    assert fr.is_receipt_candidate(make(caption="", topic=4))
    assert fr.is_receipt_candidate(make(topic=1517))
    assert not fr.is_receipt_candidate(make(topic=1517, forward_origin=object()))
    assert not fr.is_receipt_candidate(make(caption="", topic=1871))
    assert not fr.is_receipt_candidate(make(user=1))
    assert not fr.is_receipt_candidate(make(text="salom"))


def test_album_shares_one_caption(env, monkeypatch):
    monkeypatch.setattr(fr, "ALBUM_WAIT", 0)
    fr.is_receipt_candidate(env.chat.message(media_group_id="A"))
    second = env.chat.message(501, caption=None, file="F2", media_group_id="A")
    assert asyncio.run(fr.handle_receipt(second, db=env.db)) == "card"
    assert "Targetologga" in env.chat.sent[-1][1]


def test_html_is_escaped_and_callback_fits():
    r = {**build(), "purpose": "<b>A&B"}
    text, rows = card.pending(r, 99999999999)
    assert "&lt;b&gt;A&amp;B" in text
    assert all(len(b["callback_data"].encode()) <= 64 for line in rows for b in line)


# --- oʻquvchi ---

def test_reader_answers():
    assert reader.parse_answer('```json\n{"is_receipt": true, "amount": 5}\n```')["amount"] == 5
    for bad in ("", "UNREADABLE", "{x}", '{"amount": 5}', "[]"):
        assert reader.parse_answer(bad) is None


def test_reader_is_told_that_a_date_in_the_purpose_is_not_the_payment_day():
    # 2026-12-29: kesilgan soliq chekida faqat talabnoma sanasi koʻringan va toʻlov sanasi deb olingan.
    rule = reader.PROMPT.split("date: ")[1].split("bank: ")[0]
    assert "talabnomasi" in rule and "toʻlov sanasi emas" in rule and "null" in rule


GOOD = '{"is_receipt": true, "amount": 5000, "date": "2026-12-20"}'
NO_DATE = '{"is_receipt": true, "amount": 5000, "date": null}'
NOT_RECEIPT = '{"is_receipt": false}'


def read_with(monkeypatch, *answers, expected=False):
    """Uch modelning javobi yoki xatosi. Natija: chek va soʻralgan modellar."""
    asked = []

    def fake(name, answer):
        async def call(encoded, mime):
            asked.append(name)
            if isinstance(answer, Exception):
                raise answer
            return answer
        return call

    monkeypatch.setattr(reader, "READERS", {n: fake(n, a) for n, a in zip(("chatgpt", "claude", "gemini"), answers)})
    return asyncio.run(reader.read_receipt(b"x", "image/png", expected=expected)), asked


@pytest.mark.parametrize("first,second,used", [
    (GOOD, GOOD, 1), (RuntimeError("kalit"), GOOD, 2), ("", GOOD, 2), ("oʻqilmadi", GOOD, 2), (NO_DATE, GOOD, 2),
    (NO_DATE, RuntimeError(), 3),
])
def test_next_model_reads_when_one_fails(monkeypatch, first, second, used):
    receipt, asked = read_with(monkeypatch, first, second, GOOD)
    assert receipt["date"] == "2026-12-20" and asked == ["chatgpt", "claude", "gemini"][:used]
    assert receipt["reader"] == asked[-1]


def test_most_complete_answer_when_nobody_reads_everything(monkeypatch):
    receipt, asked = read_with(monkeypatch, NOT_RECEIPT, NO_DATE, "", expected=True)
    assert len(asked) == 3 and receipt["is_receipt"] and receipt["amount"] == 5000
    assert read_with(monkeypatch, "", RuntimeError(), "")[0] is None


def test_other_photos_do_not_cost_three_reads(monkeypatch):
    assert read_with(monkeypatch, NOT_RECEIPT, GOOD, GOOD)[1] == ["chatgpt"]
    assert read_with(monkeypatch, NOT_RECEIPT, GOOD, GOOD, expected=True)[1] == ["chatgpt", "claude"]


def test_claude_daily_limit(monkeypatch):
    from src.services.utils import anthropic_api

    monkeypatch.setattr(anthropic_api, "is_available", lambda: True)
    monkeypatch.setattr(reader, "_claude_day", (reader.time.strftime("%Y-%m-%d", reader.time.gmtime()), 40))
    generate = AsyncMock()
    monkeypatch.setattr(anthropic_api, "generate", generate)
    assert asyncio.run(reader._claude("eA==", "image/png")) == ""
    generate.assert_not_awaited()


def test_lost_tiyin_is_not_an_error():
    r = {**build(), "amount": 583757.93}
    assert "tekshiring" not in card.written(r, "tbc", "rec1", 583758.0, True, "F")
    assert "tekshiring" in card.written(r, "tbc", "rec1", 583700.0, True, "F")


# --- haqiqiy aiogram dispatcher ---

@pytest.mark.parametrize("name", ["_markup", "_no_preview", "_force_reply"])
def test_telegram_objects_are_valid(name):
    args = ([[{"text": "✅", "callback_data": "chek:ok:1:tbc"}]],) if name == "_markup" else ()
    assert getattr(flow, name)(*args).model_dump()


def _photo_update(chat_id, thread_id):
    from aiogram.types import Update

    return Update.model_validate({"update_id": 1, "message": {
        "message_id": MSG, "date": 1798000000, "message_thread_id": thread_id, "is_topic_message": True,
        "chat": {"id": chat_id, "type": "supergroup", "title": "T", "is_forum": True},
        "from": {"id": EPSIGUL, "is_bot": False, "first_name": "F"}, "caption": CAPTION,
        "photo": [{"file_id": "F1", "file_unique_id": "F1", "width": 1, "height": 1, "file_size": 10}]}})


def test_photo_reaches_the_receipt_handler_through_the_full_dispatcher(env, monkeypatch):
    """Davomatning F.photo handleri guruh rasmini yutib yuboradi, chek undan oldin ushlanishi shart."""
    from aiogram import Bot

    from src.services.core.admin_aiogram_dispatcher import build_admin_aiogram_dispatcher

    handled = AsyncMock(return_value="card")
    monkeypatch.setattr(fr, "handle_receipt", handled)
    dispatcher = build_admin_aiogram_dispatcher(
        owner_id=1, get_role=lambda _id: None, get_role_name=lambda role: role, is_admin=lambda _id: True,
        get_today_stats=AsyncMock(return_value={}), cached_crm_audit={}, db=env.db)

    async def feed():
        bot = Bot("42:TEST")
        await dispatcher.feed_update(bot, _photo_update(GROUP, 4))
        await dispatcher.feed_update(bot, _photo_update(-100999, 4))
        await bot.session.close()

    asyncio.run(feed())
    handled.assert_awaited_once()
