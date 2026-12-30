"""Oʻz hisoblarimiz orasidagi oʻtkazma cheki. Hammasi oʻylab topilgan maʼlumot.

2026-12-30: firma hisobidan korporativ kartaga oʻtgan pul "Boshqa xarajat" deb chiqqan, moliyachining "Tranzaksiya"
javobi tushunilmagan va bot egasining moliyachiga yozgan gapiga "Tushunmadim" deb javob bergan.
"""
import asyncio
from types import SimpleNamespace

import pytest

from src.handlers import finance_receipt as fr
from src.services.core.finance import payment_record as pr
from src.services.core.finance.receipts import card, draft as d, flow, ledger, reader, transfer
from tests.test_finance_receipt import LINK, MSG, RECEIPT, TODAY, build, buttons, env, post, press, row  # noqa: F401

CAPTION = "#tranzaksiya #bank\n\nBank hisob raqamidan korporativ karta tranzaksiya qilindi"
OWN = {**RECEIPT, "own_transfer": True}


def sides(r):
    return r["kind"], r["accounts"], r.get("to")


def moved(caption=CAPTION, receipt=OWN):
    return build(caption, receipt, d.kind_of(caption, 4, 2, 4))


# --- tanish ---

@pytest.mark.parametrize("caption,topic,expected", [
    (CAPTION, 4, d.MOVE), ("#transfer #NBU", 1517, d.MOVE), ("#oʻtkazma #NBU", 2, d.MOVE),
    ("#chiqim #TBC\n\nTranzaksiya komissiyasi", 4, d.OUT), ("Xodimga tranzaksiya qilindi", 4, d.OUT),
])
def test_only_the_tag_makes_it_a_transfer(caption, topic, expected):
    assert d.kind_of(caption, topic, 2, 4) == expected


def test_bank_to_corporate_card_is_not_an_expense():
    r = moved()
    assert sides(r) == (d.MOVE, ["bank"], "korp") and r["amount"] == 500000.0 and d.missing(r) == []
    text, rows = card.pending(r, MSG)
    assert "Firma hisobi" in text and "Korporativ karta" in text
    assert "Boshqa xarajat" not in text and "Chiqim" not in text
    assert buttons(rows) == [f"chek:ok:{MSG}:bank", f"chek:fix:{MSG}"]


@pytest.mark.parametrize("caption,expected", [
    ("#transfer\n\nNBU dan TBC ga", (["nbu"], "tbc")),
    ("#transfer\n\nTBCʼga NBUʼdan oʻtkazildi", (["nbu"], "tbc")),
    ("#transfer #TBC\n\nNBUdan TBC kartaga", (["nbu"], "tbc")),
    ("#transfer #NBU #TBC", (["nbu"], "tbc")),
    ("#transfer #TBC korporativ kartaga", (["tbc"], "korp")),
])
def test_both_sides_are_read_from_the_caption(caption, expected):
    assert sides(moved(caption))[1:] == expected


def test_unknown_side_is_asked_not_guessed():
    r = moved("#transfer #NBU\n\nReklama uchun ajratildi")
    assert sides(r) == (d.MOVE, ["nbu"], None) and d.missing(r) == ["qabul qiluvchi hisob"]
    assert buttons(card.pending(r, MSG)[1]) == [f"chek:fix:{MSG}"]
    r, errors = d.correct(r, "TBC", TODAY)
    assert not errors and sides(r) == (d.MOVE, ["nbu"], "tbc")
    r = moved("#transfer\n\nkorporativ kartaga")
    assert r["to"] == "korp" and len(r["accounts"]) > 1 and "korp" not in r["accounts"]


def test_receipt_between_our_own_accounts_is_noticed():
    assert build("Reklama uchun", OWN)["kind"] == d.MOVE  # belgi yoʻq: chekdagi dalil yetarli
    tagged = build("#chiqim #NBU\n\nReklama uchun", OWN)  # moliyachi belgisi ustun, lekin ogohlantiriladi
    assert tagged["kind"] == d.OUT and any("transfer" in note for note in tagged["notes"])
    for unsure in (None, False, "true"):
        assert build("Reklama uchun", {**RECEIPT, "own_transfer": unsure})["kind"] == d.OUT
    assert '"own_transfer"' in reader.PROMPT


# --- tuzatish ---

@pytest.mark.parametrize("text", ["Tranzaksiya", "transfer", "Ichki oʻtkazma", "turi: transfer", "kategoriya: tranzaksiya"])
def test_one_word_turns_an_expense_into_a_transfer(text):
    old = build(CAPTION.replace("#tranzaksiya", "#chiqim"), RECEIPT)
    assert old["category"][0] == "Boshqa xarajat"
    r, errors = d.correct(old, text, TODAY)
    assert not errors and sides(r) == (d.MOVE, ["bank"], "korp") and r["category"] == list(transfer.CATEGORY)
    assert "Turi: Chiqim → Oʻtkazma" in d.changes(old, r)


@pytest.mark.parametrize("text", ["transfer: bankdan korporativ kartaga", "bank → korporativ karta", "firma -> korporativ",
                                  "Bank hisob raqamidan korporativ kartaga"])
def test_route_can_be_written_in_words(text):
    r, errors = d.correct(build(), text, TODAY)
    assert not errors and sides(r) == (d.MOVE, ["bank"], "korp")


def test_draft_saved_before_this_version_is_converted():
    old = {k: v for k, v in build(CAPTION, RECEIPT).items() if k not in ("to", "fee")}
    assert sides(d.correct(old, "Tranzaksiya", TODAY)[0]) == (d.MOVE, ["bank"], "korp")


@pytest.mark.parametrize("text", ["Tranzaksiya foizi uchun", "NBU TBC", "transfer: NBU dan NBU ga", "hisob: TBC",
                                  "kategoriya: ijara", "transfer: naqd dollardan TBC ga"])
def test_unclear_words_change_nothing(text):
    before = moved()
    after, errors = d.correct(before, text, TODAY)
    assert errors and after is before


def test_back_to_expense():
    r, errors = d.correct(moved(), "turi: chiqim\nmaqsad: Ijaraga toʻlov", TODAY)
    assert not errors and sides(r) == (d.OUT, ["bank"], None) and r["category"][0] == "Ofis va ijara"


def test_bank_fee_is_kept_apart_from_the_moved_money():
    fee = {**OWN, "commission": 5000, "total": 505000}
    r = moved(receipt=fee)
    assert (r["amount"], r["commission"], r["fee"]) == (500000.0, 0.0, 5000.0)
    assert "5 000" in card.summary(r)
    back, _ = d.correct(r, "chiqim", TODAY)
    assert (back["amount"], back["commission"], back["fee"]) == (505000.0, 5000.0, 0.0)
    r, _ = d.correct(build(receipt=fee), "transfer: TBC dan NBU ga", TODAY)
    assert (r["amount"], r["fee"]) == (500000.0, 5000.0)


def test_corporate_card_expense():
    r = build("#chiqim #korporativ\n\nIjaraga toʻlov", RECEIPT)
    assert sides(r) == (d.OUT, ["korp"], None)
    assert d.correct(build(), "hisob: korporativ karta", TODAY)[0]["accounts"] == ["korp"]


# --- Airtable ---

def fields_of(r, account="bank"):
    return asyncio.run(ledger.build_fields({**r, "usd_rate": 12071.14}, account, "@fin", LINK, "S"))


def test_airtable_row_has_both_accounts():
    f = fields_of(moved())
    assert (f[pr.TX_TYPE], f[pr.TX_AMOUNT]) == ("Transfer", 500000.0)
    assert (f[pr.TX_ACCOUNT], f[ledger.TX_TO]) == (["recHVOcCQkisfitiD"], ["rec2nqxFmK0Iu0eB8"])
    assert f[pr.TX_CATEGORY] == ["recgofXUz0f90TCBZ"] and f[ledger.TX_NATURE] == "Ichki transfer"
    assert f[ledger.TX_NAME].startswith("🤖 Transfer - Firma hisobi → Korporativ karta")
    assert ledger.TX_TO not in fields_of(build(), "tbc")


@pytest.mark.parametrize("to", [None, "bank", "usd"])
def test_half_a_transfer_is_never_written(to):
    with pytest.raises(ValueError):
        fields_of({**moved(), "to": to})


def test_transfer_already_booked_as_an_expense_is_noticed():
    r = {**moved(), "receipt_no": ""}
    assert ledger.match(r, LINK, [row(kind=d.OUT)])["kind"] == "similar"
    assert ledger.match(r, LINK, [row(kind=d.MOVE)])["kind"] == "similar"
    assert ledger.match(r, LINK, [row(kind=d.IN)]) is None
    assert ledger.match(build(), LINK, [row(kind=d.MOVE)]) is None  # oʻtkazib, keyin shu pulni toʻlash odatiy hol


# --- oqim ---

def answer(e, text, reply, **extra):
    message = e.chat.message(600, caption=None, text=text, reply=reply, **extra)
    return asyncio.run(flow.handle_correction(message, db=e.db))


def test_whole_story(env):  # noqa: F811
    assert post(env, caption=CAPTION.replace("#tranzaksiya", "#chiqim")) == "card"
    assert answer(env, "Tranzaksiya", env.chat.sent[-1][0]) == "corrected"
    env.write.assert_not_awaited()
    press(env, "chek:ok:500:bank")
    written = env.write.await_args.args
    assert sides(written[0]) == (d.MOVE, ["bank"], "korp") and written[1] == "bank"
    assert "kunlik hisobot" in env.chat.edits[-1][1].lower()


def test_tagged_photo_outside_the_topic_is_a_candidate(env):  # noqa: F811
    assert fr.is_receipt_candidate(env.chat.message(caption=CAPTION, topic=1517))


@pytest.mark.parametrize("text,extra", [
    ("@moliyachi bu ichki oʻtkazma boʻlsa, xarajat deb tasdiqlamang.\nIkkala hisobni tekshiring.", {}),
    ("Bu ichki oʻtkazma, tekshiring", {"entities": [SimpleNamespace(type="text_mention")]}),
])
def test_talk_addressed_to_a_colleague_is_left_alone(env, text, extra):  # noqa: F811
    post(env)
    card_id, before = env.chat.sent[-1][0], len(env.chat.sent)
    assert answer(env, text, card_id, **extra) == "to_person"
    assert len(env.chat.sent) == before
    assert answer(env, "maqsad: @moliyachi ga toʻlov", card_id) == "corrected"


def test_calling_the_bot_itself_still_gets_an_answer(env):  # noqa: F811
    post(env)
    message = env.chat.message(600, caption=None, text="@oisha_bot nima gap", reply=env.chat.sent[-1][0])
    message.reply_to_message.from_user = SimpleNamespace(username="oisha_bot")
    assert asyncio.run(flow.handle_correction(message, db=env.db)) == "unclear"


@pytest.mark.parametrize("caption", [
    "#transfer #TBC\nNBU → TBC", "#transfer #TBC\nNBU -> TBC karta", "#transfer #NBU\nNBU → TBC", "#transfer\nNBU => TBC",
])
def test_arrow_states_the_direction_whichever_account_is_tagged(caption):
    draft = d.build(d.MOVE, caption, dict(RECEIPT), TODAY)
    assert (draft["accounts"], draft["to"]) == (["nbu"], "tbc")


def test_arrow_in_a_correction_reverses_a_wrong_direction():
    draft = d.build(d.MOVE, "#transfer #TBC\nTBC → NBU", dict(RECEIPT), TODAY)
    fixed, errors = d.correct(draft, "NBU → TBC", TODAY)
    assert not errors and (fixed["accounts"], fixed["to"]) == (["nbu"], "tbc")


@pytest.mark.parametrize("caption,own", [("#transfer #bank", False), ("", True)])
def test_dollar_receipt_with_a_fee_still_gets_a_card(caption, own):
    receipt = {**RECEIPT, "amount": 400, "commission": 5, "total": 405, "currency": "USD", "bank": "TBC", "own_transfer": own}
    draft = d.build(d.MOVE if caption else d.OUT, caption, receipt, TODAY)
    assert draft["kind"] == d.MOVE and not draft["amount"]
    assert "summa" in d.missing(draft)
    assert not draft["commission"] and not draft["fee"]  # oʻqilmagan summaning komissiyasi koʻrsatilmaydi
