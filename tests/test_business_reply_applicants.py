"""Ish soʻrab yozgan nomzod mijoz emas: unga ham, sotuv guruhiga ham hech narsa yozilmaydi."""
from unittest.mock import AsyncMock

import pytest

from src.services.core.business_reply import handler, llm
from tests.test_business_reply import _FakeBot, _message, wired  # noqa: F401

APPLICANTS = [
    "Assalomu alaykum, sotuv menejeri vakansiyasi boʻyicha yozyapman. Oylik qancha?",
    "Salom, brending agentligingizga ishga kirmoqchiman",
    "Rezyumemni yuborsam boʻladimi?",
    "Ishga kirsam degandim, ish qidirib yuribman",
    "Hozir ish qidiryapman, sotuvda 3 yil tajribam bor",
    "Oxirgi ishimda mebel sotganman. Eng yaxshi oyimda 200 mln sotganman. Dushanbadan boshlay olaman.",
    "1. Brending xizmatlarini sotganman 2. Eng yaxshi oyim 150 mln 3. Ertadan ish boshlashim mumkin",
    "Вакансия бўйича ёзяпман",
    "Здравствуйте, пишу по вакансии менеджера по продажам",
    "Ищу работу, могу отправить резюме",
]
CLIENTS = [
    "Logotip narxi qancha?",
    "Vakansiya eʼloni uchun dizayn kerak",
    "Brending xizmati kerak, qachondan boshlay olasiz?",
    "Mebel sotamiz, oxirgi oyda sotuv tushib ketdi, brendbuk kerak",
    "Mebel sotganman, eng yaxshi oyimda 200 mln boʻlgan. Endi logotip kerak",
    "Sotuv menejerimiz siz bilan bogʻlanadi",
    "Loyihani qachon ishga tushiramiz?",
    "Ish qachon tayyor boʻladi?",
    "Shartnomani imzoladik, ishga kirishamizmi?",
    "Obyektni bahorda ishga topshiramiz",
    "Сколько стоит логотип? Можем начать работу завтра",
]


@pytest.fixture
def queue(wired, monkeypatch):  # noqa: F811
    """Xizmat taklif qiladigan model va yoqilgan sotuv navbati."""
    monkeypatch.setenv("MRJON_HANDOFF_ENABLED", "1")
    calls = AsyncMock(return_value={"status": "scheduled"})
    monkeypatch.setattr(handler, "_queue_handoff", calls)
    monkeypatch.setattr(handler.handoff, "on_client_message", AsyncMock(return_value=None))
    monkeypatch.setattr(handler.handoff, "active_for_chat", AsyncMock(return_value=None))
    monkeypatch.setattr(handler.handoff, "resolve", AsyncMock(return_value=True))
    monkeypatch.setattr(handler.negotiation, "history", AsyncMock(return_value=""))
    wired["draft"] = llm.Draft(text="Qaysi xizmat kerak?", provider="anthropic")
    return calls


@pytest.mark.asyncio
@pytest.mark.parametrize("inbound", ["0", "1"])
@pytest.mark.parametrize("mode", ["draft", "live"])
@pytest.mark.parametrize("text", APPLICANTS)
async def test_applicant_is_left_to_owner(queue, monkeypatch, text, mode, inbound):
    monkeypatch.setenv("OISHA_INBOUND_NEGOTIATION", inbound)
    bot = _FakeBot()
    result = await handler.process_business_message(_message(text), client=bot, mode=mode)
    assert result == {"status": "skipped", "reason": "job_applicant"}
    assert not bot.calls and not bot.read
    queue.assert_not_awaited()
    handler.handoff.resolve.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("text", CLIENTS)
async def test_client_is_still_answered(queue, text):
    bot = _FakeBot()
    result = await handler.process_business_message(_message(text), client=bot, mode="live")
    assert result["status"] == "sent"
    assert bot.calls[0][1]["text"] == "Qaysi xizmat kerak?"


@pytest.mark.asyncio
async def test_later_messages_of_applicant_stay_with_owner(queue, wired):  # noqa: F811
    wired["ctx"].history = [
        "[24.12 10:00] Mijoz: Vakansiya boʻyicha yozyapman", "[24.12 10:05] Men: Ovozli xabar yuboring",
        "[24.12 10:09] Mijoz: Qachon javob berasiz?"]
    bot = _FakeBot()
    result = await handler.process_business_message(_message("Qachon javob berasiz?"), client=bot, mode="live")
    assert result["reason"] == "job_applicant" and not bot.calls
    result = await handler.process_business_message(_message("Logotip ham qilasizlarmi?"), client=bot, mode="live")
    assert result["status"] == "sent"


@pytest.mark.asyncio
async def test_answers_sent_one_by_one(queue, wired):  # noqa: F811
    wired["ctx"].history = ["[24.12 10:00] Mijoz: Oxirgi ishimda texnika sotganman",
                            "[24.12 10:01] Mijoz: Eng yaxshi oyimda 90 mln"]
    result = await handler.process_business_message(_message("Ertadan"), client=_FakeBot(), mode="live")
    assert result["reason"] == "job_applicant"


@pytest.mark.asyncio
async def test_our_own_vacancy_words_do_not_mark_client(queue, wired):  # noqa: F811
    wired["ctx"].history = ["[24.12 10:00] Men: Vakansiya boʻyicha yozgan edingizmi?"]
    result = await handler.process_business_message(_message("Yoʻq, logotip kerak"), client=_FakeBot(), mode="live")
    assert result["status"] == "sent"


@pytest.mark.asyncio
async def test_voice_application_is_left_to_owner(queue, monkeypatch):
    monkeypatch.setattr(handler.media, "read", AsyncMock(return_value="Men sotuv menejeri boʻlib ishga kirmoqchiman"))
    message = dict(_message(""), voice={"file_id": "synthetic", "duration": 60})
    bot = _FakeBot()
    result = await handler.process_business_message(message, client=bot, mode="live")
    assert result["reason"] == "job_applicant" and not bot.calls


@pytest.mark.asyncio
@pytest.mark.parametrize("inbound", ["0", "1"])
async def test_model_recognised_applicant_is_left_to_owner(queue, wired, monkeypatch, inbound):  # noqa: F811
    monkeypatch.setenv("OISHA_INBOUND_NEGOTIATION", inbound)
    wired["ctx"].lead_ids = [999]
    wired["draft"] = llm.parse("EGAGA: ishga nomzod\nXabaringizni oldim.", "anthropic")
    bot = _FakeBot()
    result = await handler.process_business_message(_message("Eʼloningizni koʻrdim"), client=bot, mode="live")
    assert result["reason"] == "job_applicant" and not bot.calls
    queue.assert_not_awaited()


def test_prompt_tells_model_applicant_is_not_client():
    assert "EGAGA: ishga nomzod" in llm.STYLE_RULES
