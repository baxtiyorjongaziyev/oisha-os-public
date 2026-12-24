"""Jamoaga qachon va nima yoziladi: ortiqcha xabar ham, jimgina yoʻqolgan mijoz ham boʻlmasin. Hech narsa yuborilmaydi."""
import json

import pytest

from src.services.core.instagram import crm_reply, dm_manager
from src.services.core.instagram.astra_sales import Unusable
from tests.test_instagram_crm_reply import TAG, crm, message  # noqa: F401
from tests.test_instagram_crm_reply_team import later, notes

PERSON = "Odam bilan gaplashsam boʻladimi?"


async def turn(crm, monkeypatch, text, answer, uid, **tag):  # noqa: F811
    """Bitta savol-javob: javob ketsa, amoCRM uni tasdiqlaydi. Shu gapdan keyingi jamoa xabarlari qaytadi."""
    before, fields = len(notes(crm)), {"service_request": True, "serious": True, **tag}
    crm.model.return_value = f"{answer} [LEAD_DATA: {json.dumps(fields, ensure_ascii=False)}]"
    message(text, uid=uid)
    if await crm_reply.run_once(crm):
        message(answer, uid=f"o-{uid}", ago=0, side="outgoing_message")
    later(monkeypatch, 60)
    return notes(crm)[before:]


@pytest.mark.asyncio
async def test_team_is_not_told_that_oisha_answered_when_nothing_was_sent(crm, monkeypatch):  # noqa: F811
    crm.fail_write = True
    assert await turn(crm, monkeypatch, PERSON, "Jamoamizdan yozishadi.", "m1", odam="odam soʻradi") == []
    later(monkeypatch, 1900)
    await crm_reply.run_once(crm)
    assert len(notes(crm)) == 1 and "Mijozga siz javob bering" in notes(crm)[0]


@pytest.mark.asyncio
async def test_unanswered_question_is_reported_even_after_an_earlier_note(crm, monkeypatch):  # noqa: F811
    first = await turn(crm, monkeypatch, PERSON, "Jamoamizdan yozishadi.", "m1", odam="odam soʻradi")
    assert len(first) == 1 and "Oisha javob berdi" in first[0]
    crm.model.return_value = Unusable(dm_manager.FALLBACK_REPLY)
    message("Chegirma bormi?", uid="m2")
    assert await crm_reply.run_once(crm) == 0
    assert len(notes(crm)) == 2 and "Chegirma bormi?" in notes(crm)[1]


@pytest.mark.asyncio
async def test_only_a_call_time_is_passed_on_after_the_number(crm, monkeypatch):  # noqa: F811
    await turn(crm, monkeypatch, "Raqamim 90 123 45 67", "Rahmat!", "m0")
    for number, text in enumerate(["Logo 8 mln mi?", "2 ta doʻkonim bor", "Keyin firma uslubi ham kerak boʻladi",
                                   "3 xil sharbatim bor", "5 yildan beri ishlaymiz", "Hozir logotipim yoʻq"]):
        assert await turn(crm, monkeypatch, text, f"Javob {number}.", f"m{number + 1}") == [], text
    for number, text in enumerate(["Soat 11 da tel qiling", "Эртага эрталаб", "Yoʻq, kechqurun qulay"]):
        told = await turn(crm, monkeypatch, text, f"Vaqt {number}.", f"v{number}")
        assert len(told) == 1 and text in told[0], text
    assert await turn(crm, monkeypatch, "Yoki shanba", "Boʻladi.", "v9") == []  # 3 soatda koʻpi bilan uchta


@pytest.mark.asyncio
async def test_corrected_number_is_handed_over_once(crm, monkeypatch):  # noqa: F811
    await turn(crm, monkeypatch, "Raqamim 90 123 45 67", "Rahmat!", "m1")
    await turn(crm, monkeypatch, "Adashibman, 91 765 43 21", "Yozib oldim.", "m2")
    ready = crm.ready.call_count
    for number, text in enumerate(["Rahmat", "Logo ham kerakmi oʻzi?", "Tushunarli"]):
        assert await turn(crm, monkeypatch, text, f"Javob {number}.", f"r{number}") == []
    assert ready == 2 and crm.ready.call_count == 2 and crm.ready.call_args[0][1].data["phone"] == "+998917654321"


@pytest.mark.asyncio
async def test_private_talk_stays_private_after_a_number(crm, monkeypatch):  # noqa: F811
    await turn(crm, monkeypatch, "Raqamim 90 123 45 67", "Rahmat!", "m1")
    told = await turn(crm, monkeypatch, "Onam kasalxonada, xolangga ayt", "Tushunarli.", "m2", service_request=False)
    assert len(told) == 1 and "kasalxona" not in told[0]


@pytest.mark.asyncio
async def test_meeting_is_confirmed_by_the_team_even_without_a_number(crm, monkeypatch):  # noqa: F811
    assert await turn(crm, monkeypatch, "Logo qancha?", "Logo 8 mln soʻm, yarmi natija tasdiqlangach.", "m1") == []
    told = await turn(crm, monkeypatch, "Seshanba 11 da boraman", "Zoʻr, vaqtni jamoamiz tasdiqlaydi.", "m2")
    assert len(told) == 1 and "uchrashuvni tasdiqlang" in told[0] and "Seshanba 11 da" in told[0]


@pytest.mark.asyncio
async def test_wrong_price_is_asked_again_before_a_vague_answer(crm):  # noqa: F811
    cut, good = Unusable(f"Narx xizmatga qarab belgilanadi.{TAG}"), f"Logo 8 mln soʻm. Qaysi biznes uchun?{TAG}"
    message("Logo qancha?")
    crm.model.side_effect = [cut, good]
    assert await crm_reply.run_once(crm) == 1 and "8 mln" in crm.runs[-1]


@pytest.mark.asyncio
async def test_vague_answer_is_better_than_silence(crm):  # noqa: F811
    message("Logo qancha?")
    crm.model.return_value = Unusable(f"Narx xizmatga qarab belgilanadi.{TAG}")
    assert await crm_reply.run_once(crm) == 1 and crm.model.await_count == 2 and "belgilanadi" in crm.runs[-1]


@pytest.mark.asyncio
async def test_correction_is_remembered_after_the_note_topic_expires(crm, monkeypatch):  # noqa: F811
    await turn(crm, monkeypatch, "Raqamim 90 123 45 67", "Rahmat!", "m1")
    await turn(crm, monkeypatch, "Adashibman, 91 765 43 21", "Yozib oldim.", "m2")
    later(monkeypatch, 4 * 3600)
    await turn(crm, monkeypatch, "Logo haqida yana soʻramoqchiman", "Marhamat.", "m3", phone="+998917654321")
    assert crm.ready.call_count == 2
    told = await turn(crm, monkeypatch, "Soat 11 da tel qiling", "Xoʻp.", "m4")
    assert len(told) == 1 and "+998917654321" in told[0]  # eski raqamga qoʻngʻiroq qilinmasin


@pytest.mark.asyncio
async def test_number_and_time_in_one_message_are_told_once_even_after_a_failed_send(crm, monkeypatch):  # noqa: F811
    crm.fail_write = True
    assert await turn(crm, monkeypatch, "Raqamim 90 123 45 67, soat 11 da tel qiling", "Rahmat!", "m1") == []
    crm.fail_write = False
    later(monkeypatch, 700)
    assert await crm_reply.run_once(crm) == 1
    assert crm.ready.call_count == 1 and notes(crm) == []


@pytest.mark.parametrize("text", ["Uchrashsak boʻladimi?", "Ofisingizga borsam boʻladimi?", "Можно с вами встретиться?"])
def test_number_may_be_asked_when_the_client_wants_to_meet(text):
    assert dm_manager._READY_RE.search(text) and not dm_manager._READY_RE.search("Logo narxi qancha boʻladi?")


@pytest.mark.asyncio
async def test_manager_hears_that_a_client_with_a_known_number_agreed(crm, monkeypatch):  # noqa: F811
    await turn(crm, monkeypatch, "901234567", "Rahmat! Yana savolingiz bormi?", "n1")
    told = await turn(crm, monkeypatch, "Ha, roziman, boshlaymiz", "Zoʻr, davomini menejerimiz kelishib oladi.", "n2")
    assert len(told) == 1 and "mijoz tayyor" in told[0] and "roziman" in told[0]
