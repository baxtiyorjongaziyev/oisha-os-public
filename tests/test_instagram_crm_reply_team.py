"""Directʼda Oisha javob bera olmasa yoki odam kerak boʻlsa, mijoz jimgina qolib ketmaydi. Tarmoqqa chiqilmaydi."""
import time
from unittest.mock import AsyncMock

import pytest

from src.services.core.amocrm_mcp.client import AmoReadError
from src.services.core.crm.amocrm_pipeline_config import SALES_CLOSING_STATUS_ID, SALES_UNSORTED_STATUS_ID
from src.services.core.instagram import crm_inbox, crm_reply, direct_intake, dm_manager
from src.services.core.instagram.astra_sales import Unusable
from tests.test_instagram_crm_reply import ASK, LEAD, TAG, crm, deal, message, state  # noqa: F401

PERSON = ' [LEAD_DATA: {"service_request": false, "serious": true, "odam": "shikoyat"}]'
JOKE = ' [LEAD_DATA: {"service_request": false, "serious": false}]'


def notes(crm):  # noqa: F811
    return [call[0][0] for call in crm.team.call_args_list]


def later(monkeypatch, seconds):
    """Vaqt oldinga suriladi, navbatdagi urinishlar ochiladi."""
    now = time.time() + seconds
    monkeypatch.setattr(crm_reply.time, "time", lambda: now)
    crm_reply._retry_at.clear()


@pytest.mark.asyncio
async def test_amocrm_that_keeps_failing_ends_with_a_person(crm, monkeypatch):  # noqa: F811
    message("Logo qancha?")
    crm.fail_write = True
    await crm_reply.run_once(crm)
    assert notes(crm) == []
    later(monkeypatch, 1900)
    for _ in range(2):
        await crm_reply.run_once(crm)
    assert len(notes(crm)) == 1 and "amoCRM yubormadi" in notes(crm)[0] and "Logo qancha?" in notes(crm)[0]
    assert crm.runs == [] and state() == ["ushlandi"]


@pytest.mark.asyncio
async def test_missing_bot_does_not_leave_clients_waiting(crm, monkeypatch):  # noqa: F811
    crm.names["items"] = "Boshqa nom"
    message("Logo qancha?")
    await crm_reply.run_once(crm)
    later(monkeypatch, 1900)
    await crm_reply.run_once(crm)
    assert len(notes(crm)) == 1 and "ishlamayapti" in notes(crm)[0]
    crm.model.assert_not_awaited()


@pytest.mark.asyncio
async def test_phone_reaches_the_seller_once_even_if_sending_fails(crm, monkeypatch):  # noqa: F811
    monkeypatch.setattr(direct_intake.DirectIntake, "_save", AsyncMock(return_value=True))
    message("90 123 45 67")
    crm.model.return_value = "Rahmat! Jamoamiz qoʻngʻiroq qiladi." + TAG
    crm.fail_write = True
    await crm_reply.run_once(crm)
    assert crm.runs == [] and crm.ready.call_count == 1 and crm.ready.call_args.kwargs == {"ready": True}
    crm.fail_write = False
    crm_reply._retry_at.clear()
    assert await crm_reply.run_once(crm) == 1
    assert crm.ready.call_count == 1 and notes(crm) == []


@pytest.mark.asyncio
async def test_new_client_without_a_deal_yet_is_checked_again_soon(crm, monkeypatch):  # noqa: F811
    crm.deals.clear()
    message("Logo qancha?", entity_type="", entity_id="")
    assert await crm_reply.run_once(crm) == 0 and state() == []
    assert 0 < crm_reply._retry_at["m1"] - time.monotonic() <= 60
    crm.deals[LEAD] = crm.lead
    crm_reply._retry_at.clear()
    assert await crm_reply.run_once(crm) == 1
    crm.deals.clear()
    message("Logo kerak", uid="m9", chat="chat-9", ago=1900, entity_type="", entity_id="")
    await crm_reply.run_once(crm)
    assert len(notes(crm)) == 1 and "bitim ochilmagan" in notes(crm)[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("stage,accepted", [(SALES_UNSORTED_STATUS_ID, 1), (1, 0)])
async def test_unsorted_deal_is_accepted_before_the_bot_runs(crm, stage, accepted):  # noqa: F811
    """Yangi mijozning bitimi «Неразобранное»da turadi, bot u yerga yoza olmaydi. Boshqa bosqichga tegilmaydi."""
    crm.lead["status_id"] = stage
    crm.deals = {77: deal(77), LEAD: crm.lead}  # roʻyxatda boshqa mijozning soʻrovi birinchi turadi
    message("Logo qancha?")
    assert await crm_reply.run_once(crm) == 1
    assert crm.accepted == [f"uid-{LEAD}"] * accepted and (crm.runs, crm.lost) == ([ASK], [])
    message("Patent kerak", uid="m9", chat="chat-9")
    assert await crm_reply.run_once(crm) == 1 and len(crm.accepted) == accepted


@pytest.mark.asyncio
@pytest.mark.parametrize("taken_by_a_seller", [True, False])
async def test_bot_never_runs_for_a_deal_that_stays_unsorted(crm, taken_by_a_seller):  # noqa: F811
    crm.lead["status_id"], original = SALES_UNSORTED_STATUS_ID, crm.get

    async def get(path, params=None):
        if path != "/api/v4/leads/unsorted":
            return await original(path, params)
        crm.lead["status_id"] = 1 if taken_by_a_seller else SALES_UNSORTED_STATUS_ID
        return {"_page": 1, "_links": {}, "_embedded": {"unsorted": []}}

    crm.get = get
    message("Logo qancha?")
    assert await crm_reply.run_once(crm) == taken_by_a_seller
    assert crm.accepted == [] and (crm.runs, crm.lost) == ([ASK] * taken_by_a_seller, [])


@pytest.mark.asyncio
async def test_failed_acceptance_is_tried_again_and_nothing_is_sent(crm):  # noqa: F811
    crm.lead["status_id"], accept = SALES_UNSORTED_STATUS_ID, crm.accept
    crm.accept = AsyncMock(side_effect=AmoReadError("amoCRM HTTP 500", 500))
    message("Logo qancha?")
    assert not await crm_reply.run_once(crm) and crm.runs == [] and crm.field == ""
    crm.accept = accept
    crm_reply._retry_at.clear()
    assert await crm_reply.run_once(crm) == 1 and crm.runs == [ASK]


@pytest.mark.asyncio
async def test_returning_client_is_answered_in_the_open_deal(crm):  # noqa: F811
    """Eski bitim yopilgan, hodisa esa hali shuni koʻrsatyapti."""
    crm.lead["status_id"] = 143
    crm.deals[77] = deal(77)
    message("Yana logo kerak edi")
    assert await crm_reply.run_once(crm) == 1


@pytest.mark.asyncio
async def test_closing_deal_is_answered_by_the_seller(crm):  # noqa: F811
    """Sotuvchi maxsus narx aytgan boʻlishi mumkin: roʻyxatdagi narx unga zid chiqadi."""
    crm.lead["status_id"] = SALES_CLOSING_STATUS_ID
    message("Narxi qancha edi?")
    assert await crm_reply.run_once(crm) == 0
    crm.model.assert_not_awaited()
    assert len(notes(crm)) == 1 and "kelishuv bosqichida" in notes(crm)[0]


@pytest.mark.asyncio
async def test_deal_tagged_as_not_a_client_is_left_alone(crm):  # noqa: F811
    crm.lead["_embedded"]["tags"] = [{"name": "Mijoz emas"}]
    message("Qalaysiz?")
    assert await crm_reply.run_once(crm) == 0
    crm.model.assert_not_awaited()
    assert notes(crm) == []


@pytest.mark.asyncio
async def test_silent_skip_does_not_swallow_the_next_alert(crm):  # noqa: F811
    crm.lead["status_id"] = 142
    message("Rahmat", ago=400)
    await crm_reply.run_once(crm)
    assert state() == ["ushlandi"]
    crm.lead["status_id"] = 1
    crm.model.return_value = "Uzr." + PERSON
    message("Logoyim qani?", uid="m2", ago=25)
    await crm_reply.run_once(crm)
    assert len(notes(crm)) == 1 and "shikoyat" in notes(crm)[0]


@pytest.mark.asyncio
async def test_joke_or_spam_is_neither_answered_nor_reported(crm):  # noqa: F811
    message("Obunachi koʻpaytirib beramiz")
    crm.model.return_value = "Rahmat, kerak emas." + JOKE
    assert await crm_reply.run_once(crm) == 0 and crm.runs == [] and notes(crm) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("text,extra", [("Bot yozyaptimi?", ', "odam": "botmi deb soʻradi"'), ("90 123 45 67", "")])
async def test_not_serious_mark_never_hides_a_person_or_a_number(crm, text, extra):  # noqa: F811
    """Model «jiddiy emas» deb yanglishsa ham, odam kerak boʻlgan yoki raqam bergan mijoz jimgina tushib qolmaydi."""
    message(text)
    crm.model.return_value = 'Uzr. [LEAD_DATA: {"service_request": false, "serious": false' + extra + '}]'
    assert await crm_reply.run_once(crm) == 0
    assert len(notes(crm)) == 1 and text in notes(crm)[0]


@pytest.mark.asyncio
async def test_client_who_asks_for_a_person_gets_an_answer_and_a_person(crm):  # noqa: F811
    message("Jonli odam bilan gaplashsam boʻladimi?")
    crm.model.return_value = ('Boʻladi, jamoamizdan yozishadi. [LEAD_DATA: {"service_request": true, "serious": true, '
                              '"odam": "odam soʻradi"}]')
    assert await crm_reply.run_once(crm) == 1
    assert len(crm.runs) == 1 and len(notes(crm)) == 1 and "odam soʻradi" in notes(crm)[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("text,told", [("Ertaga 11 da telefon qiling", 1), ("Rahmat", 0)])
async def test_call_time_after_the_number_reaches_the_seller(crm, text, told):  # noqa: F811
    message("Raqamim 90 123 45 67", ago=90)
    message("Rahmat! Qoʻngʻiroq qilamiz.", uid="out-1", ago=60, side="outgoing_message")
    message(text, uid="m2", ago=1000)
    crm.model.return_value = "Xoʻp." + TAG
    assert await crm_reply.run_once(crm) == 1
    assert len(notes(crm)) == told and all("+998901234567" in note and text in note for note in notes(crm))


@pytest.mark.asyncio
async def test_number_in_a_complaint_is_reported_even_after_an_earlier_alert(crm):  # noqa: F811
    crm.model.return_value = "Uzr." + PERSON
    message("Logoyim qani?", ago=60)
    await crm_reply.run_once(crm)
    message("90 123 45 67 ga telefon qiling", uid="m2", ago=25)
    await crm_reply.run_once(crm)
    assert len(notes(crm)) == 2 and "90 123 45 67" in notes(crm)[1]


@pytest.mark.asyncio
@pytest.mark.parametrize("ours,reply,answered", [
    ("Rahmat, qoʻngʻiroq qilamiz.", "👍", 0), ("Boshlaymizmi?", "👍", 1), ("Rahmat, qoʻngʻiroq qilamiz.", "?", 1),
    ("Directʼga yozdim.", "+", 1),
])
async def test_only_a_closing_emoji_needs_no_answer(crm, ours, reply, answered):  # noqa: F811
    crm_inbox.remember_own(ours)
    message("Logo kerak", uid="m0", ago=200)
    message(ours, uid="out-1", ago=100, side="outgoing_message")
    message(reply, uid="m2", ago=30)
    assert await crm_reply.run_once(crm) == answered
    assert crm.model.await_count == answered and notes(crm) == []


@pytest.mark.asyncio
async def test_first_message_with_only_an_emoji_is_answered(crm):  # noqa: F811
    message("👋")
    assert await crm_reply.run_once(crm) == 1


@pytest.mark.asyncio
async def test_one_account_cannot_spend_the_monthly_credit(crm, monkeypatch):  # noqa: F811
    monkeypatch.setattr(crm_inbox, "_PER_HOUR", 1)
    crm.model.return_value = "Uzr." + PERSON
    for number in range(4):
        message(f"Savol {number}", uid=f"m{number}", ago=60 - number)
        await crm_reply.run_once(crm)
    assert crm.model.await_count == 1


@pytest.mark.asyncio
async def test_answer_stopped_by_a_filter_is_written_again_at_once(crm):  # noqa: F811
    crm.model.side_effect = [Unusable(dm_manager.FALLBACK_REPLY), ASK + TAG]
    message("Logo qancha?")
    assert await crm_reply.run_once(crm) == 1 and crm.runs == [ASK]


@pytest.mark.asyncio
async def test_small_change_of_the_saved_text_does_not_stop_the_answer(crm):  # noqa: F811
    crm.returns = lambda text: text.replace("\n", "\r\n").replace("👍", "") + " "
    crm.model.return_value = "Logo 8 mln soʻm 👍\nQaysi biznes uchun?" + TAG
    message("Logo qancha?")
    assert await crm_reply.run_once(crm) == 1


@pytest.mark.asyncio
async def test_old_text_left_in_the_field_is_never_sent(crm):  # noqa: F811
    crm.returns = lambda text: "Boshqa mijozga yozilgan eski javob"
    message("Logo qancha?")
    assert await crm_reply.run_once(crm) == 0 and crm.runs == []


@pytest.mark.asyncio
async def test_message_typed_on_the_phone_counts_as_a_person(crm):  # noqa: F811
    """amoCRM telefondan yozilgan javobga boshqa muallif turini qoʻyishi mumkin."""
    message("Logo qancha?", ago=200)
    message("8 mln", uid="out-1", ago=100, side="outgoing_message", author={"type": "external"})
    message("Xoʻp", uid="m2", ago=50)
    assert await crm_reply.run_once(crm) == 0
    crm.model.assert_not_awaited()


@pytest.mark.asyncio
async def test_one_lost_answer_does_not_stop_the_others_but_two_do(crm, monkeypatch):  # noqa: F811
    message("Logo qancha?")
    await crm_reply.run_once(crm)
    later(monkeypatch, 500)
    message("Patent kerak", uid="n1", chat="chat-2")
    assert await crm_reply.run_once(crm) == 1  # birinchisi tasdiqlanmadi, ikkinchi mijoz kutib qolmaydi
    assert len(notes(crm)) == 1 and "yarim soat" not in notes(crm)[0]
    later(monkeypatch, 500)
    message("Qadoq kerak", uid="k1", chat="chat-3")
    message("Nom kerak", uid="k2", chat="chat-4", ago=1900)
    assert await crm_reply.run_once(crm) == 0
    assert "yarim soat" in notes(crm)[1]
    assert len(notes(crm)) == 3 and "yetmayapti" in notes(crm)[2] and "Nom kerak" in notes(crm)[2]
    crm_reply._retry_at.clear()
    message(ASK, uid="out-2", chat="chat-2", ago=0, side="outgoing_message")  # tasdiq kechikib keldi
    assert await crm_reply.run_once(crm) == 1 and crm.model.await_args[0][0] == "Qadoq kerak"


@pytest.mark.asyncio
async def test_client_text_cannot_put_a_link_into_the_team_chat(crm):  # noqa: F811
    crm.model.return_value = "Uzr." + PERSON
    message('<a href="https://yomon.example">bosing</a>')
    await crm_reply.run_once(crm)
    assert "&lt;a href" in notes(crm)[0] and '<a href="https://yomon' not in notes(crm)[0]


def test_emoji_only_own_message_is_not_remembered(crm):  # noqa: F811
    """Aks holda jamoa yuborgan har qanday rasm yoki emoji Oishaniki deb olinardi."""
    crm_inbox.remember_own("🔥")
    message("", uid="out-1", side="outgoing_message")
    with crm_inbox._db() as db:
        assert [row["side"] for row in db.execute("SELECT side FROM ig_crm_messages")] == ["jamoa"]


@pytest.mark.asyncio
@pytest.mark.parametrize("promise", ["Buni aniqlab aytamiz.", "Jamoamiz hisoblab beradi.", "Команда рассчитает и напишет."])
async def test_promise_to_find_out_reaches_the_team_and_hides_no_complaint(crm, monkeypatch, promise):  # noqa: F811
    message("Yirik zavod uchun narxi qancha?")
    crm.model.return_value = f"{promise} {TAG}"
    assert await crm_reply.run_once(crm) == 1
    assert len(notes(crm)) == 1 and "aniqlab aytish kerak" in notes(crm)[0]
    message(promise, uid="o1", ago=0, side="outgoing_message")  # amoCRM: yetkazildi
    later(monkeypatch, 120)
    message("Pulimni qaytaring!", uid="m2")
    crm.model.return_value = 'Tushundim. [LEAD_DATA: {"service_request": false, "serious": true, "odam": "shikoyat"}]'
    await crm_reply.run_once(crm)
    assert len(notes(crm)) == 2 and "shikoyat" in notes(crm)[1]


@pytest.mark.asyncio
async def test_private_talk_is_not_shown_to_the_whole_group(crm):  # noqa: F811
    message("Kechqurun futbolga borasanmi?")
    crm.model.return_value = 'Xoʻp. [LEAD_DATA: {"service_request": false, "serious": true}]'
    assert await crm_reply.run_once(crm) == 0
    assert len(notes(crm)) == 1 and "futbol" not in notes(crm)[0] and f"/leads/detail/{LEAD}" in notes(crm)[0]


@pytest.mark.asyncio
async def test_two_unusable_answers_call_a_person_without_paying_again(crm):  # noqa: F811
    crm.model.return_value = Unusable(dm_manager.FALLBACK_REPLY)
    message("90 123 45 67, logo kerak")
    for _ in range(3):
        crm_reply._retry_at.clear()
        await crm_reply.run_once(crm)
    assert crm.model.await_count == 2 and crm.runs == []
    assert len(notes(crm)) == 1 and "yaroqli javob topa olmadi" in notes(crm)[0] and "90 123 45 67" in notes(crm)[0]


@pytest.mark.asyncio
async def test_corrected_number_reaches_the_seller(crm, monkeypatch):  # noqa: F811
    monkeypatch.setattr(direct_intake.DirectIntake, "_save", AsyncMock(return_value=True))
    message("Raqamim 90 123 45 67")
    await crm_reply.run_once(crm)
    message(ASK, uid="out-1", ago=0, side="outgoing_message")
    crm.model.return_value = "Rahmat, yozib oldim." + TAG
    message("Uzr, adashibman: 91 765 43 21", uid="m2", ago=25)
    assert await crm_reply.run_once(crm) == 1
    assert [call[0][1].data["phone"] for call in crm.ready.call_args_list] == ["+998901234567", "+998917654321"]


@pytest.mark.asyncio
async def test_number_oisha_cannot_read_is_shown_to_the_team(crm):  # noqa: F811
    message("8 916 123 45 67")
    crm.model.return_value = "Rahmat, jamoamiz bogʻlanadi." + TAG
    assert await crm_reply.run_once(crm) == 1
    crm.ready.assert_not_called()
    assert len(notes(crm)) == 1 and "8 916 123 45 67" in notes(crm)[0] and "oʻqiy olmadi" in notes(crm)[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("text,answered", [
    ("Menga boshqa yozmang", 0), ("Не пишите мне больше", 0), ("Yozmang, qoʻngʻiroq qiling", 1), ("Менга ёзманг", 0),
    ("Izohga yozmang, shu yerda ayting", 1), ("Pulimni qaytaring, boshqa menga yozmang", 0),
    ("Почему вы не пишите?", 1), ("А тексты для упаковки вы не пишите?", 1), ("Iltimos, ruscha yozmang", 1),
])
async def test_request_not_to_write_is_respected(crm, text, answered):  # noqa: F811
    """Yozmaymiz, lekin jamoa gapni oʻqiydi: ichida shikoyat boʻlishi mumkin."""
    message(text)
    assert await crm_reply.run_once(crm) == answered
    assert crm.model.await_count == answered and [text in note for note in notes(crm)] == [True] * (1 - answered)


@pytest.mark.asyncio
async def test_hidden_number_is_not_passed_on(crm, monkeypatch, tmp_path):  # noqa: F811
    (tmp_path / "shaxsiy.json").write_text('{"phones": ["+998901234567"]}', encoding="utf-8")
    message("90 123 45 67 ga yozing")
    assert await crm_reply.run_once(crm) == 1
    crm.ready.assert_not_called()


@pytest.mark.asyncio
async def test_voice_from_a_russian_speaker_is_answered_in_russian(crm):  # noqa: F811
    message("Здравствуйте, нужен логотип", ago=100)
    message("Здравствуйте!", uid="out-1", ago=1000, side="outgoing_message")
    message("", uid="m2", ago=950, message_type="voice")
    assert await crm_reply.run_once(crm) == 1 and crm.runs == [crm_reply.ONLY_TEXT_RU]


@pytest.mark.asyncio
async def test_answer_that_became_too_long_is_not_sent(crm):  # noqa: F811
    crm.model.return_value = "Ж" * 501 + TAG
    message("Logo qancha?")
    assert await crm_reply.run_once(crm) == 0 and len(notes(crm)) == 1
