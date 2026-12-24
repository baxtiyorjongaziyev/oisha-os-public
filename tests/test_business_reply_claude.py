"""Mijozga 24/7 eng kuchli model yozadi: Codex toʻxtasa Claude (API krediti). Tarmoqqa chiqilmaydi."""
import json
from unittest.mock import AsyncMock

import httpx
import pytest

from src.services.core.business_reply import handler, handoff, llm, media
from src.services.utils import astra_background as astra
from src.services.utils.subscription_policy import SubscriptionUnavailable
from tests.test_business_reply import _FakeBot, _message, wired  # noqa: F401
from tests.test_business_reply_handoff import _at, pool  # noqa: F401

FAKE_KEY = "sk-ant-api" + "-synthetic"
TOP, NEXT = (model for model, _ in llm.CLIENT_MODELS)


@pytest.fixture
def claude(monkeypatch):
    """Serverdagi holat: obuna rejimi, Codex limiti tugagan. (soʻrovlar, model -> (status, stop, matn))."""
    monkeypatch.setenv("OISHA_ASTRA_BACKGROUND", "1")
    monkeypatch.setenv("OISHA_SUBSCRIPTION_ONLY", "1")
    monkeypatch.setenv("ANTHROPIC_API_KEY", FAKE_KEY)
    monkeypatch.setenv("ANTHROPIC_TEXT_MODEL", "claude-haiku-5-5")  # ichki ishlar modeli, mijozga ishlatilmaydi
    monkeypatch.delenv("OISHA_AI_LEDGER", raising=False)
    monkeypatch.delenv("MRJON_LIVE_PROVIDERS", raising=False)
    monkeypatch.setattr(astra, "generate", AsyncMock(side_effect=SubscriptionUnavailable("limit")))
    monkeypatch.setattr(llm, "_router", AsyncMock(side_effect=AssertionError("arzon model mijozga yozmaydi")))
    monkeypatch.setattr(llm, "_anthropic_retry_at", 0.0)
    monkeypatch.setattr(llm, "_claude_day", ("", {}))
    asked, answers = [], {}

    async def post(_send, _url, *, task, json, headers):
        asked.append(json)
        status, stop, text = answers.get(json["model"], (200, "end_turn", "Qaysi sohada ishlaysiz?"))
        return httpx.Response(status, request=httpx.Request("POST", "https://example.invalid/"), json={
            "content": [{"type": "thinking", "thinking": ""}, {"type": "text", "text": text}],
            "stop_reason": stop, "usage": {"input_tokens": 10, "output_tokens": 5},
        })

    monkeypatch.setattr(llm, "controlled", post)
    return asked, answers


def _models(asked):
    return [body["model"] for body in asked]


@pytest.mark.asyncio
async def test_top_claude_answers_when_codex_limit_is_over(claude):
    draft = await llm.generate("ctx", "Nom kerak")
    assert (draft.text, draft.provider) == ("Qaysi sohada ishlaysiz?", "anthropic")
    body = claude[0][0]
    assert _models(claude[0]) == [TOP] and "haiku" not in TOP
    assert "thinking" not in body and body["max_tokens"] >= 4000  # oʻylash ham shu chegaraga kiradi
    assert "ROSTGOʻYLIK" in body["system"] and "Nom kerak" in body["messages"][0]["content"]
    assert draft.provider in handler._live_providers()  # egaga qoralama emas, mijozga ketadi


@pytest.mark.asyncio
async def test_codex_stays_first(claude, monkeypatch):
    monkeypatch.setattr(astra, "generate", AsyncMock(return_value=type("A", (), {"text": "Codex javobi"})()))
    assert (await llm.generate("ctx", "Nom kerak")).provider == "openai-codex"
    assert claude[0] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [(529, "", ""), (200, "refusal", ""), (200, "refusal", "Men bunga"), (200, "max_tokens", "")])
async def test_next_strong_model_takes_over(claude, failure):
    asked, answers = claude
    answers[TOP] = failure
    assert (await llm.generate("ctx", "Nom kerak")).text == "Qaysi sohada ishlaysiz?"
    assert _models(asked) == [TOP, NEXT]


@pytest.mark.asyncio
async def test_daily_limit_moves_to_the_next_model_then_stops(claude, monkeypatch):
    monkeypatch.setattr(llm, "CLIENT_MODELS", ((TOP, 1), (NEXT, 1)))
    drafts = [await llm.generate("ctx", "Nom kerak") for _ in range(3)]
    assert _models(claude[0]) == [TOP, NEXT] and drafts[2] is None
    monkeypatch.setattr(llm, "_claude_day", ("2026-01-01", {TOP: 1, NEXT: 1}))  # ertasiga hisob yangilanadi
    assert await llm.generate("ctx", "Nom kerak")


@pytest.mark.asyncio
@pytest.mark.parametrize("status,calls", [(401, 1), (400, 2)])
async def test_bad_key_or_empty_credit_sends_nothing(claude, caplog, status, calls):
    asked, answers = claude
    answers[TOP] = answers[NEXT] = (status, "", "")
    assert await llm.generate("ctx", "Nom kerak") is None
    assert len(asked) == calls
    assert str(status) in caplog.text and FAKE_KEY not in caplog.text


@pytest.mark.asyncio
async def test_seller_advice_does_not_spend_the_credit(claude):
    assert await handoff.coach_text("ctx", "Narxi?") is None
    assert claude[0] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("draft,status", [
    (None, "silent"),
    (llm.Draft(text="Buni aniqlab aytaman.", provider="anthropic", follow_up="muddat"), "sent"),
    (llm.Draft(text="Uzr.", provider="anthropic", owner_reason="shikoyat"), "draft"),
])
async def test_client_is_never_told_to_wait_for_a_manager(wired, pool, monkeypatch, draft, status):
    """2026-12-23: mijozga «Menejerimiz sizga bugun soat 10:00 da yozadi» ketgan. Karta sotuvchiga boradi, xolos."""
    monkeypatch.setattr("src.services.api_server.helpers._get_amocrm_instance", lambda: None)
    monkeypatch.setattr("src.time_utils.is_quiet_hours", lambda: False)
    monkeypatch.setattr(handoff, "is_work_time", lambda now=None: False)
    wired["draft"] = draft
    bot = _FakeBot()
    message = dict(_message("Uchar foodga ruxsat kerakmi?"), date=int(_at(8, 48).timestamp()))
    assert (await handler.process_business_message(message, client=bot, mode="live"))["status"] == status
    to_client = [p["text"] for _, p in bot.calls if p["chat_id"] == 77]
    assert to_client == ([draft.text] if status == "sent" else [])
    assert (await handoff.active_for_chat(77))["state"] == "pending"


@pytest.mark.asyncio
async def test_first_hello_is_answered_at_night_too(wired, monkeypatch):
    monkeypatch.setattr("src.time_utils.is_quiet_hours", lambda: True)
    wired["draft"] = llm.Draft(text="Vaalaykum assalom, eshitaman.", provider="anthropic")
    result = await handler.process_business_message(_message("Assalomu alaykum"), client=_FakeBot(), mode="live")
    assert result["status"] == "sent"


@pytest.mark.asyncio
@pytest.mark.parametrize("mime,block", [("image/jpeg", "image"), ("application/pdf", "document")])
async def test_claude_reads_the_client_file_when_codex_is_down(claude, monkeypatch, mime, block):
    monkeypatch.setattr(media, "_extract", AsyncMock(return_value="matn"))
    claude[1][TOP] = (200, "end_turn", "Yashil logotip")
    assert await media.understand(b"synthetic", mime, reader=llm.read_file) == "Yashil logotip"
    content = claude[0][0]["messages"][0]["content"]
    assert content[0]["type"] == block and content[0]["source"]["media_type"] == mime
    assert claude[0][0]["system"] == media.INSTRUCTION
    claude[1][TOP] = (200, "end_turn", "UNREADABLE")
    assert await media.understand(b"synthetic", mime, reader=llm.read_file) == ""
    assert await media.understand(b"synthetic", mime) == ""  # jamoa ichki fayli kreditni sarflamaydi
    assert len(claude[0]) == 2 and json.dumps(claude[0])


@pytest.mark.asyncio
async def test_handler_gives_the_reader_to_client_files(wired, monkeypatch):
    read = AsyncMock(return_value="Yashil logotip")
    monkeypatch.setattr(handler.media, "read", read)
    wired["draft"] = llm.Draft(text="Chiroyli chiqibdi.", provider="anthropic")
    message = dict(_message("Qalay?"), photo=[{"file_id": "x"}])
    await handler.process_business_message(message, client=_FakeBot(), mode="live")
    assert read.await_args.kwargs["reader"] is llm.read_file


@pytest.mark.asyncio
async def test_server_sample_shows_answers_and_cost(claude, monkeypatch, capsys):
    from scripts.prod import business_answer_sample as sample

    monkeypatch.setattr(astra, "generate", AsyncMock(side_effect=SubscriptionUnavailable("disabled")))
    await sample.run()
    out = capsys.readouterr().out
    asked = len(sample.TEXTS) + sum(map(len, sample.DIALOGS))
    assert out.count("Qaysi sohada ishlaysiz?") == asked
    assert f"answers={asked} models={TOP} usd=" in out and "ogohlantirish: yoʻq" in out
    assert {model for model, _ in llm.CLIENT_MODELS} == set(sample.PRICES)


def test_owner_reply_never_carries_prayer_emoji():
    """Egasi qoidasi (2026-12-24): uning nomidan yozilgan javobda ibodat belgisi boʻlmaydi."""
    assert llm.parse("Rahmat 🙏🏻, kutaman 🙏", "x").text == "Rahmat, kutaman"
    assert llm.parse("🙏", "x").silent
