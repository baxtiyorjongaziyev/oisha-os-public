"""Oisha mijozni menejergacha yoki uchrashuvgacha olib boradi, kelishuv sotuvchiga yetib boradi."""
import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from src.services.core.business_reply import automatic, filters, handler, handoff, llm, pricing, promises
from src.services.core.business_reply import context as ctx_mod
from src.services.core.business_reply.context import ClientContext
from tests.test_business_reply import _FakeBot, _message, wired  # noqa: F401
from tests.test_business_reply_handoff import pool, sent  # noqa: F401
from tests.test_business_reply_pricing import _FakeAmo

DEAL = "uchrashuv, payshanba 24.12 15:00, logo"
YES = "Kelishdik, payshanba, 24-dekabr soat 15:00 da uchrashamiz. Manzil: U-Enter, Shahrisabz koʻchasi 25."


@pytest.fixture(params=["0", "1"], ids=["oddiy", "savdo rejimi"])
def live(request, wired, pool, sent, monkeypatch):  # noqa: F811
    """Ikkala yuborish yoʻli ham bir xil ishlashi shart."""
    async def _no_files(*_a):
        return ""

    amo = _FakeAmo()
    monkeypatch.setenv("OISHA_INBOUND_NEGOTIATION", request.param)
    monkeypatch.setattr(handler.negotiation, "history", _no_files)
    monkeypatch.setattr("src.services.api_server.helpers._get_amocrm_instance", lambda: amo)
    wired["ctx"].lead_ids = [555]
    wired.update(amo=amo, group=sent, pool=pool)
    return wired


async def _say(live, text, answer, **extra):
    live["draft"] = answer if isinstance(answer, llm.Draft) else llm.Draft(text=answer, provider="anthropic", **extra)
    bot = _FakeBot()
    result = await handler.process_business_message(_message(text), client=bot, mode="live")
    return result, [p["text"] for _, p in bot.calls if p["chat_id"] == 77], [p["text"] for _, p in bot.calls if p["chat_id"] == 42]


def test_agreement_marker_is_parsed_and_hidden_from_the_client():
    draft = llm.parse(f"KELISHDI: {DEAL}\n{YES}", "anthropic")
    assert draft.agreed == DEAL and draft.text == YES
    assert not draft.owner_reason and not draft.follow_up


@pytest.mark.asyncio
@pytest.mark.parametrize("text, answer", [
    ("Logo narxi qancha?", "Logo 8 mln soʻm, yarmi boshida, yarmi natijani tasdiqlaganingizdan keyin. Qaysi soha uchun kerak?"),
    ("Logo uchun chegirma bormi?", "100% oldindan toʻlasangiz 5% chegirma bor. Shunday qulaymi?"),
    ("Logo arzonroq boʻlmaydimi?", "Logo 8 mln, ikkiga boʻlib toʻlaysiz. Nom ham kerakmi?"),
    ("Logoga shartnoma tuzasizlarmi?", "Ha, shartnoma tuzamiz. Payshanba 11:00 yoki 15:00 da ofisga kela olasizmi?"),
    ("Сколько стоит логотип?", "Логотип 8 млн сум, оплата 50/50. Для какого бизнеса?"),
])
async def test_strong_model_answers_price_and_objections_itself(live, text, answer):
    result, client, _ = await _say(live, text, answer)
    assert result == {"status": "sent", "provider": "anthropic"}
    assert client == [answer]


@pytest.mark.asyncio
async def test_agreement_reaches_seller_owner_and_crm(live):
    result, client, owner = await _say(live, "Ha, payshanba 15:00 boʻladi", YES, agreed=DEAL)
    assert result["status"] == "sent" and result["agreed"] == DEAL
    assert client == [YES]
    assert DEAL in owner[0] and "vazifa ochildi (bitim #555)" in owner[0]
    assert live["amo"].tasks[0][0] == 555 and DEAL in live["amo"].tasks[0][1]

    await handoff.announce_due(now=datetime.now(timezone.utc) + timedelta(minutes=6))
    card = live["group"][-1][1]
    assert "Mijoz rozi" in card["text"] and DEAL in card["text"] and card["reply_markup"]


@pytest.mark.asyncio
async def test_agreement_card_survives_oishas_next_answer_but_not_a_human_one(live, monkeypatch):
    async def _mirrored(*_a):
        return True  # Oishaning oʻz javobi ham yozishmada «javob berilgan» boʻlib koʻrinadi

    monkeypatch.setattr(handoff.sales_wait, "answered", _mirrored)
    await _say(live, "Ha, payshanba 15:00 boʻladi", YES, agreed=DEAL)
    await _say(live, "Logo uchun nima olib kelay?", "Namunalaringiz boʻlsa olib keling.")
    row = await handoff.active_for_chat(77)
    assert row["state"] == "pending" and DEAL in row["reason"]
    await handoff.announce_due(now=datetime.now(timezone.utc) + timedelta(minutes=6))
    assert (await handoff.active_for_chat(77))["state"] == "open"
    await handoff.on_outgoing_message(77)
    assert await handoff.active_for_chat(77) is None


@pytest.mark.asyncio
async def test_new_time_replaces_the_old_agreement(live):
    await _say(live, "Ha, payshanba 15:00 boʻladi", YES, agreed=DEAL)
    await _say(live, "Seshanbaga oʻtkazsak-chi, logo uchun", "Kelishdik, seshanba, 29-dekabr soat 11:00.", agreed="uchrashuv, seshanba 11:00")
    rows = await live["pool"].execute("SELECT state, reason FROM biz_handoffs ORDER BY id", [])
    assert [r["state"] for r in rows] == ["done", "pending"] and "seshanba" in rows[1]["reason"]


@pytest.mark.asyncio
async def test_promise_to_find_out_is_sent_and_kept_for_the_seller(live):
    result, client, owner = await _say(
        live, "Logoni uch oyga boʻlib toʻlasam boʻladimi?", "Buni aniqlab aytaman.", follow_up="uch oyga boʻlib toʻlash")
    assert result["follow_up"] and client == ["Buni aniqlab aytaman."] and "uch oyga" in owner[0]
    assert "uch oyga" in (await handoff.active_for_chat(77))["reason"]


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["Logo uchun pulni toʻladim, tekshiring", "Logo yoqmadi, pulni qaytaring"])
async def test_money_disputes_stay_with_people(live, text):
    _, client, _ = await _say(live, text, "Pulingizni olamiz.", owner_reason="toʻlov masalasi")
    assert client == []


async def _announce(live):
    """Muddati kelgan kartalar guruhga chiqadi; oxirgi yuborilgan karta matni."""
    await handoff.announce_due(now=datetime.now(timezone.utc) + timedelta(minutes=6))
    cards = [payload["text"] for method, payload in live["group"] if method == "sendMessage"]
    return cards[-1] if cards else ""


BAD = [
    "Mayli, logoni 6 mln ga qilamiz.", "Mayli, logoni 5 mln ga qilib beramiz.", "Logo 6-8 mln.", "Logo 99 mln.", "Logo 26 mln boʻladi.",
    "Logo 6 000 000 soʻm.", "Logo 6000000 soʻm.", "Logo olti million.", "Logotip 600 dollar.", "Logo 500 у.е.", "Логотип сделаем за 6 млн.",
    "Brendbukni 8 mln ga qilamiz.", "PREMIUM paketni 48 mln qilamiz.", "PREMIUM paketni 20 mln ga beramiz.",
    "Sizga 20% chegirma.", "Sizga 50% chegirma qilamiz.", "Скидка 10% для вас.", "30/70 qilamiz.", "Ha, uch oyga boʻlib toʻlasangiz boʻladi.",
    "10 kunda tayyor qilamiz.", "Логони 10 кунда тайёр қиламиз.", "Ikki haftada tayyor.", "Сделаем за неделю.", "Готово в течение 5 дней.",
    "Ready in 5 days.", "Natijaga kafolat beramiz.", "100% kafolat bor.", "Karta: 8600 1234 5678 9012",
]


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", BAD)
async def test_invented_price_discount_or_deadline_never_reaches_the_client(live, answer):
    _, client, _ = await _say(live, "Logo kerak edi", answer)
    assert client == []


def test_every_official_price_passes_the_guard():
    for line in pricing.price_list().splitlines():
        assert not promises.overpromise(line), line


@pytest.mark.parametrize("text", [
    "Uch taʼmga qadoq 20 mln.", "Nom va logo 18 mln.", "STANDART paket 20 mln, alohida olsangiz 23 mln.", "Logo 8 mln, nom 10 mln, ikkalasi 18 mln.",
    "Tekshiruv 880 ming, ikki klassga 1320 ming.", "Raqamim +998 90 123 45 67", "Raqamingiz 900001022 ekan", "24-dekabr soat 15:00 da kutaman.",
    "10 ming dona qadoq uchun ham dizayn narxi 12 mln.", "Uchrashuvni 2 kundan keyin qilsak boʻladimi?", "5 kun oldin bitta namuna yuborgandim.",
    "Narx soʻmda, dollarda emas.", "Yarmi boshida, yarmi natijadan keyin, yaʼni 50/50.", "100% oldindan toʻlasangiz 5% chegirma bor.",
    "Uch oyga boʻlib toʻlash yoʻq, faqat ikkiga boʻlinadi.", "Uch oyga boʻlib toʻlashni aniqlab aytaman.", "Kafolat bera olmaymiz.",
])
def test_normal_answers_pass_the_guard(text):
    assert not promises.overpromise(text)


def test_total_is_checked_against_the_services_in_the_chat():
    history = ["Mijoz: Firma uslubi va brendbuk kerak", "Men: Tushunarli"]
    assert not promises.overpromise("Hammasi birga 42 mln boʻladi.", "Jami qancha?", history)
    assert promises.overpromise("Hammasi birga 30 mln boʻladi.", "Jami qancha?", history)
    assert promises.overpromise("Logoni 10 mln ga qilamiz.", "Logo-chi?", ["Mijoz: nom ham kerak"])


@pytest.mark.parametrize("text, incoming", [
    ("Три вкуса выйдут в 20 млн сум: 12 млн за первый и по 4 млн за каждый следующий. Логотип и название у вас уже есть?",
     "Сколько стоит дизайн упаковки для трёх вкусов?"),
    ("Bitta taʼmga 12 mln boʻladi, logongiz tayyormi?", "Qadoq dizayni qancha?"),
])
def test_question_about_another_service_does_not_block_the_right_price(text, incoming):
    assert not promises.overpromise(text, incoming)
    assert promises.overpromise(text.replace("12", "9"), incoming)


def test_price_inside_a_question_is_still_checked():
    assert promises.overpromise("Logoni 10 mln ga qilamizmi?", "Logo kerak")
    assert promises.overpromise("12 mln boʻladi, logo kerakmi?", "Logo qancha?")


@pytest.mark.asyncio
@pytest.mark.parametrize("raw", [
    f"KUZAT: uch oyga boʻlib toʻlash\nKELISHDI: {DEAL}\n{YES}", f"**KELISHDI: {DEAL}**\n{YES}", f"{YES}\nKELISHDI : {DEAL}",
])
async def test_marker_lines_never_reach_the_client_in_any_order(live, raw):
    result, client, owner = await _say(live, "Ha, payshanba 15:00 boʻladi", llm.parse(raw, "anthropic"))
    assert client == [YES] and result["agreed"] == DEAL and DEAL in owner[0]
    if "KUZAT" in raw:
        assert "uch oyga" in owner[0] and "uch oyga" in (await handoff.active_for_chat(77))["reason"]


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", ["", "Kelishdik, logo 3 mln.", "Kelishdik. KELISHDI: logo"])
async def test_agreement_survives_when_the_confirmation_cannot_be_sent(live, answer):
    _, client, owner = await _say(live, "Ha, payshanba 15:00 boʻladi", answer, agreed=DEAL)
    assert client == [] and any(DEAL in text for text in owner)
    card = await _announce(live)
    assert "Mijoz rozi" in card and DEAL in card and "oʻzingiz yozing" in card


@pytest.mark.asyncio
async def test_agreement_about_a_personal_brand_still_reaches_the_seller(live):
    await _say(live, "Ha, kelaman", YES, agreed="uchrashuv, payshanba 15:00, shaxsiy brend logosi")
    assert "shaxsiy brend" in await _announce(live)


@pytest.mark.asyncio
@pytest.mark.parametrize("extra", [{"follow_up": "toʻyga borish"}, {"agreed": "shanba kuni toʻy"}])
async def test_talk_with_a_friend_is_never_posted_to_the_sales_group(live, extra):
    live["ctx"].lead_ids = []
    await _say(live, "Ertaga Dilshodning toʻyiga borasanmi?", "Buni aniqlab aytaman.", **extra)
    assert await _announce(live) == "" and await handoff.active_for_chat(77) is None


@pytest.mark.asyncio
async def test_open_card_is_posted_again_when_the_client_needs_a_person(live):
    await _say(live, "Ha, payshanba 15:00 boʻladi", YES, agreed=DEAL)
    await _announce(live)
    await _say(live, "Logo uchun pulni toʻladim, chekni tekshiring", "Rahmat.", owner_reason="toʻlov")
    card = await _announce(live)
    assert "chekni tekshiring" in card and DEAL in card
    assert sum(method == "sendMessage" for method, _ in live["group"]) == 2
    assert any(method == "editMessageText" and "yangidan chiqadi" in payload["text"] for method, payload in live["group"])


@pytest.mark.asyncio
async def test_cancelled_meeting_is_not_announced(live):
    await _say(live, "Ha, payshanba 15:00 boʻladi", YES, agreed=DEAL)
    result, client, owner = await _say(live, "Uzr, logo kerak emas, kela olmayman", "Mayli, xabar berganingiz uchun rahmat.", cancelled="payshanbagi uchrashuv")
    assert result["cancelled"] and len(client) == 1 and "voz kechdi" in owner[0]
    assert await _announce(live) == ""


@pytest.mark.asyncio
async def test_request_for_another_day_shows_on_the_agreement_card(live):
    await _say(live, "Ha, payshanba 15:00 boʻladi", YES, agreed=DEAL)
    await _say(live, "Logo boʻyicha chorshanba kelsam-chi?", "Buni aniqlab aytaman.", follow_up="chorshanba soʻradi")
    card = await _announce(live)
    assert DEAL in card and "chorshanba soʻradi" in card


@pytest.mark.asyncio
@pytest.mark.parametrize("last, queued", [("Payshanba 15:00 qulaymi?", True), ("Kelishdik, kutaman.", False)])
async def test_short_yes_to_our_question_is_answered(live, monkeypatch, last, queued):
    assert filters.skip_reason(_message("Ha")) == "short_ack"
    seen = []

    async def _run(message):
        seen.append(message["text"])

    async def _no_client(_owner):
        return None

    handler._seen.clear()
    ctx_mod._MEMORY.pop(77, None)
    monkeypatch.setenv("MRJON_BUSINESS_MODE", "live")
    monkeypatch.setattr(ctx_mod, "_owner_client", _no_client)
    monkeypatch.setattr(handler, "_run_safely", _run)
    ctx_mod.record_message(77, "Men", last, 1)
    result = await handler.handle_business_message(_message("Ha"))
    await asyncio.gather(*handler._tasks)
    assert bool(result.get("queued")) is queued and seen == (["Ha"] if queued else [])


def test_meeting_details_are_not_a_postponed_answer():
    assert not pricing.is_deferral("Давайте уточним детали на встрече, во вторник в 11:00 удобно?")
    assert pricing.is_deferral("Уточню и напишу вам.")


def test_catalog_answers_the_price_when_no_model_works():
    assert "8 mln" in automatic.response("Logo narxi qancha?", None)
    assert automatic.response("Logo kerak", None) is None


def test_model_knows_today_the_office_and_the_goal():
    block, rules = ClientContext(chat_id=1).to_prompt(), llm.system_prompt()
    today = datetime.now(timezone(timedelta(hours=5))).strftime("%d.%m.%Y")
    assert today in block
    assert "KELISHDI:" in rules and "U-Enter" in rules and "uchrashuv" in rules


def test_confirmation_wording_is_understood_by_the_calendar():
    """Koʻrsatmadagi tasdiq jumlasi taqvimga uchrashuv boʻlib tushishi shart."""
    from src.services.core.meetings.invite_workflow import confirmed_meeting
    from src.services.core.meetings.models import TZ, ContextMessage

    assert YES in llm.STYLE_RULES
    now = datetime(2026, 12, 23, 11, 0, tzinfo=TZ)
    chat = [ContextMessage("Ha, payshanba 15:00 boʻladi", False, created_at=now), ContextMessage(YES, True, created_at=now)]
    meeting = confirmed_meeting(chat, now, "Aziz")
    assert meeting and meeting.start_time == datetime(2026, 12, 24, 15, 0, tzinfo=TZ) and "Shahrisabz" in meeting.location


@pytest.mark.asyncio
@pytest.mark.parametrize("agreed", ["menejerga; nom; 10 mln; +998901234567", "menejerga; paket; 20 mln"])
async def test_client_handed_to_the_manager_always_gets_a_card(live, agreed):
    live["ctx"].lead_ids = []
    await _say(live, "Roziman, boshlaymiz", "Zoʻr, davomini menejerimiz siz bilan kelishib oladi.", agreed=agreed)
    assert agreed in await _announce(live)
