"""Codex toʻxtaganda Instagramga Claude (API krediti) javob yozadi. Tarmoqqa chiqilmaydi."""
import json
import time
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from src.services.core.instagram import (
    ai_router, astra_sales, comment_ai, comment_brain, dm_manager, leadgen_watchdog,
)
from src.services.utils.free_ai_router import FreeAIProviderRouter

FAKE_KEY = "sk-ant-api" + "-synthetic"
LEAD = {"tur": comment_brain.LEAD, "public": "", "dm": "Qaysi sohada ishlaysiz?", "nom": "", "soha": ""}


@pytest.fixture
def world(monkeypatch):
    """(Codex, Claudega ketgan soʻrovlar, Claude javobini almashtirish). Codex standart holatda toʻxtagan."""
    monkeypatch.setenv("INSTAGRAM_ASTRA_ENABLED", "1")
    monkeypatch.setenv("INSTAGRAM_CLAUDE_BACKUP", "1")
    monkeypatch.setenv("ANTHROPIC_API_KEY", FAKE_KEY)
    monkeypatch.setenv("ANTHROPIC_TEXT_MODEL", "claude-haiku-5-5")  # ichki ishlar modeli, mijozga ishlatilmaydi
    monkeypatch.delenv("OISHA_AI_LEDGER", raising=False)
    monkeypatch.delenv("INSTAGRAM_CLAUDE_DAILY_LIMIT", raising=False)
    monkeypatch.setattr(astra_sales, "_codex_retry_at", 0.0)
    monkeypatch.setattr(astra_sales, "_claude_day", ("", 0))
    monkeypatch.setattr(astra_sales, "_silent", 0)
    monkeypatch.setattr(astra_sales, "_next_alert_at", 0.0)
    codex = AsyncMock(return_value="")
    monkeypatch.setattr(astra_sales, "generate_answer", codex)
    asked, answer = [], {"text": json.dumps(LEAD, ensure_ascii=False), "status": 200, "stop": "end_turn"}

    def handle(request):
        asked.append(json.loads(request.content))
        return httpx.Response(answer["status"], json={
            "content": [{"type": "thinking", "thinking": ""}, {"type": "text", "text": answer["text"]}],
            "stop_reason": answer["stop"], "usage": {"input_tokens": 10, "output_tokens": 5},
        })

    router = FreeAIProviderRouter(ai_router._InstagramSettings(),
                                  http_client=httpx.AsyncClient(transport=httpx.MockTransport(handle)))
    monkeypatch.setattr(ai_router, "get_instagram_router", lambda: router)
    return codex, asked, answer


@pytest.mark.asyncio
async def test_claude_answers_comments_while_codex_is_down(world):
    codex, asked, _ = world
    for _ in range(2):
        decision = await comment_brain.decide_comment("Branding kerak", "Test")
        assert (decision.kind, decision.dm) == (comment_brain.LEAD, "Assalomu alaykum! Qaysi sohada ishlaysiz?")
    assert codex.await_count == 1  # pauzada Codex qayta chaqirilmaydi
    assert [body["model"] for body in asked] == ["claude-opus-5-6"] * 2
    assert asked[0]["output_config"] == {"effort": "low"} and "thinking" not in asked[0]
    assert "untrusted data" in asked[0]["system"] and "Branding kerak" in asked[0]["messages"][0]["content"]


@pytest.mark.asyncio
async def test_claude_answers_direct_and_the_contact_facts_are_still_checked(world):
    world[2]["text"] = "Qaysi sohada ishlaysiz? [LEAD_DATA: " + json.dumps(
        {"name": "Oʻylab topilgan", "phone": "+998900000000", "service_request": True, "serious": True}) + "]"
    raw = await dm_manager.generate_reply("Logo kerak", [], dm_manager.DMLead())
    data = dm_manager.parse_lead_data(raw)
    assert data["name"] == data["phone"] == ""
    assert dm_manager.can_send_reply(raw, "Qaysi sohada ishlaysiz?", [])


@pytest.mark.asyncio
async def test_codex_stays_first_and_its_bad_answer_is_not_replaced(world):
    codex, asked, _ = world

    async def answer(*_args, **_kwargs):
        astra_sales._codex_retry_at = time.monotonic() + 600  # shu paytda parallel soʻrov yiqildi
        return "tushunarsiz matn"

    codex.side_effect = answer
    assert await comment_brain.decide_comment("Branding kerak", "Test") is None
    assert asked == []


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["matn", "[]"])
async def test_an_unusable_paid_answer_goes_to_a_person_once(world, text):
    world[2]["text"] = text
    decision = await comment_brain.decide_comment("Branding kerak", "Test")
    assert decision == comment_brain.Decision(comment_brain.TEAM, unusable=True)
    assert await comment_brain.decide_dm([], "Test", False) == ("jamoa", "")


@pytest.mark.asyncio
@pytest.mark.parametrize("dm", ["https://example.org koʻring", "50 % chegirma beramiz", "3 kunda tayyor qilamiz"])
async def test_a_bad_text_is_replaced_and_the_person_is_not_left_to_sellers(world, dm):
    """Faqat matni yaroqsiz boʻlsa, qaror qoladi: odam javobsiz ham, sotuvchiga tashlangan ham boʻlmaydi."""
    world[2]["text"] = json.dumps({**LEAD, "dm": dm})
    decision = await comment_brain.decide_comment("Branding kerak", "Test")
    assert decision == comment_brain.Decision(comment_brain.LEAD, dm=comment_brain.OPENER)


@pytest.mark.asyncio
@pytest.mark.parametrize("public,shown", [
    ("Toʻgʻri, yaxshi brend bilan sotuv oshadi.", "Fikringiz uchun rahmat!"),  # natija vaʼdasi toʻxtaydi
    ("Foydasi tekkan boʻlsa xursandman.", "Foydasi tekkan boʻlsa xursandman."),
    ("", ""),  # model javob shart emas dedi
])
async def test_a_stopped_opinion_still_gets_a_thank_you(world, public, shown):
    world[2]["text"] = json.dumps({"tur": "fikr", "public": public, "dm": ""})
    decision = await comment_brain.decide_comment("Brend juda muhim narsa ekan", "Test")
    assert decision == comment_brain.Decision(comment_brain.OPINION, public=shown)


@pytest.mark.asyncio
@pytest.mark.parametrize("text,stop", [("", "refusal"), ("Men bunga", "refusal"), ("", "max_tokens")])
async def test_a_refused_comment_does_not_block_the_next_ones(world, text, stop):
    """Claude bitta izohga javob bermasa, uni odam oladi, keyingi mijozlar kutib qolmaydi."""
    _, asked, answer = world
    usual = answer["text"]
    answer.update(text=text, stop=stop)
    decision = await comment_brain.decide_comment("Dori doʻkoni uchun nom kerak", "Test")
    assert decision == comment_brain.Decision(comment_brain.TEAM, unusable=True)
    reply = await dm_manager.generate_reply("Dori doʻkoni uchun nom kerak", [], dm_manager.DMLead())
    assert not dm_manager.can_send_reply(reply, reply, [])
    answer.update(text=usual, stop="end_turn")
    assert (await comment_brain.decide_comment("Branding kerak", "Test")).kind == comment_brain.LEAD
    assert len(asked) == 3 and astra_sales._claude_day[1] == 3  # rad javobi ham pulli, hisobga kiradi


@pytest.mark.asyncio
async def test_no_credit_leaves_the_comment_for_later(world, caplog):
    _, asked, answer = world
    answer["status"] = 400  # kredit tugagan
    assert await comment_brain.decide_comment("Branding kerak", "Test") is None
    assert await comment_brain.decide_comment("Logo kerak", "Test") is None
    assert len(asked) == 1  # xatodan keyin darhol qayta soʻralmaydi
    assert astra_sales._claude_day[1] == 0  # pul yechilmagan soʻrov kunlik hisobga kirmaydi
    assert "[IG-CLAUDE] failed: anthropic:400 HTTPStatusError" in caplog.text  # sababi jurnalda
    reply = await dm_manager.generate_reply("Logo kerak", [], dm_manager.DMLead())
    assert not dm_manager.can_send_reply(reply, reply, [])


@pytest.mark.asyncio
async def test_daily_limit_protects_the_monthly_credit(world, monkeypatch):
    monkeypatch.setenv("INSTAGRAM_CLAUDE_DAILY_LIMIT", "1")
    assert (await comment_brain.decide_comment("Branding kerak", "Test")).kind == comment_brain.LEAD
    assert await comment_brain.decide_comment("Logo kerak", "Test") is None
    assert len(world[1]) == 1
    monkeypatch.setattr(astra_sales, "_claude_day", ("2026-01-01", 1))  # ertasiga hisob yangilanadi
    assert (await comment_brain.decide_comment("Logo kerak", "Test")).kind == comment_brain.LEAD


@pytest.mark.asyncio
@pytest.mark.parametrize("value", ["", "  ", "koʻp"])
async def test_a_broken_limit_does_not_stop_the_replies(world, monkeypatch, value):
    monkeypatch.setenv("INSTAGRAM_CLAUDE_DAILY_LIMIT", value)
    assert (await comment_brain.decide_comment("Branding kerak", "Test")).kind == comment_brain.LEAD


@pytest.mark.asyncio
@pytest.mark.parametrize("value, asked", [
    (None, 1), ("1", 1), ("0", 0), (" 0 ", 0), ("", 0), ("false", 0), ("OFF", 0),
])
async def test_on_by_default_and_can_be_switched_off(world, monkeypatch, value, asked):
    monkeypatch.delenv("INSTAGRAM_CLAUDE_BACKUP")
    if value is not None:
        monkeypatch.setenv("INSTAGRAM_CLAUDE_BACKUP", value)
    decision = await comment_brain.decide_comment("Branding kerak", "Test")
    assert (decision is not None, len(world[1])) == (bool(asked), asked)


@pytest.mark.asyncio
async def test_silence_of_both_models_is_reported_once_a_day(world, monkeypatch):
    """Kredit yoki kalit tugasa, izohlar bilinmay javobsiz qolmaydi. Bitta uzilish uchun xabar yoʻq."""
    alert = MagicMock(return_value=True)
    monkeypatch.setattr(leadgen_watchdog, "send_admin_alert", alert)
    counts = []
    for status in (500, 500, 200, 401, 401, 401, 401, 401):
        world[2]["status"] = status
        ai_router.get_instagram_router().blocked_until.clear()
        await comment_brain.decide_comment("Branding kerak", "Test")
        counts.append(alert.call_count)
    assert counts == [0, 0, 0, 0, 0, 1, 1, 1]
    assert "izoh" in alert.call_args[0][0].lower() and alert.call_args[1] == {"technical": True}


@pytest.mark.asyncio
async def test_internal_work_keeps_the_cheap_model(monkeypatch, world):
    router = ai_router.get_instagram_router()
    router.settings = object()
    await router.generate_text("savol", providers=("anthropic",), allow_astra=False)
    assert world[1][0]["model"] == "claude-haiku-5-5" and world[1][0]["thinking"] == {"type": "disabled"}


@pytest.mark.asyncio
async def test_sample_tool_shows_answers_and_sends_nothing(world, monkeypatch, capsys):
    from scripts.prod import instagram_answer_sample as sample
    from src.services.core import instagram_agent

    for name in ("send_ig_reply", "send_ig_private_reply", "reply_to_comment", "notify_crm"):
        monkeypatch.setattr(instagram_agent, name, lambda *a, **k: pytest.fail("yuborilmasligi kerak"))
    await sample.run(direct=False)
    shown = capsys.readouterr().out
    lead = f"tur: lead | ochiq: {comment_ai.public_line(comment_brain.Decision('lead'))} | direct: Assalomu alaykum! Qaysi sohada ishlaysiz?"
    asked = len(sample.COMMENTS + sample.FOLLOW_UPS + sample.SHOPPERS)
    assert shown.count(lead) == asked - len(sample.FOLLOW_UPS)
    assert shown.count("direct: Qaysi sohada ishlaysiz?") == len(sample.FOLLOW_UPS)  # davomida salom yoʻq
    assert f"answers={asked} usd=0.00 xato: 0" in shown
    assert sum("biz: Tushunaman" in str(call) for call in world[1]) == 1  # oldingi suhbat ham modelga boradi
    world[0].assert_not_awaited()  # Codex chaqirilmaydi


@pytest.mark.asyncio
async def test_one_error_does_not_spoil_the_whole_sample(world, monkeypatch, capsys):
    from scripts.prod import instagram_answer_sample as sample

    usual, turn, asked = FreeAIProviderRouter._request, [], len(sample.COMMENTS + sample.FOLLOW_UPS + sample.SHOPPERS)

    async def request(self, *args, **kwargs):
        turn.append(1)
        world[2]["status"] = 529 if len(turn) == 2 else 200
        return await usual(self, *args, **kwargs)

    monkeypatch.setattr(FreeAIProviderRouter, "_request", request)
    await sample.run(direct=False)
    shown = capsys.readouterr().out
    assert len(turn) == asked
    assert shown.count("JAVOB YOʻQ") == 1 and "xato: 1 [IG-CLAUDE] failed: anthropic:529 HTTPStatusError" in shown


@pytest.mark.asyncio
async def test_sample_talks_follow_the_server_route(world, monkeypatch, capsys):
    from scripts.prod import instagram_answer_sample as sample

    asked = []

    async def reply(text, history, state, rejected=""):
        asked.append((text, len(history)))
        if text == "Siz robotmisiz?":
            return dm_manager.FALLBACK_REPLY  # model javob bermadi
        sendable = "false" if "pul toʻlagandim" in text else "true"
        return f"Javob {len(asked)} [LEAD_DATA: " + '{"service_request": %s, "serious": true}]' % sendable

    monkeypatch.setattr(dm_manager, "generate_reply", reply)
    await sample.run(comments=False)
    shown = capsys.readouterr().out
    assert [turns for text, turns in asked if text in sample.TALKS[0]] == [0, 2, 4, 6, 8, 10, 12, 14]
    assert shown.count("Direct suhbati") == len(sample.TALKS) and shown.count("jamoaga matnisiz aytiladi: Javob") == 1
    assert "JAVOB YOʻQ" in shown and dm_manager.FALLBACK_REPLY not in shown  # tayyor matn javobdek koʻrinmasin
    assert astra_sales._next_alert_at == float("inf")  # sinovdagi xato texnik guruhga yozilmaydi
