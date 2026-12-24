"""Synthetic subscription failures only. All provider and delivery calls are stubbed."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from src.services.call_analytics.scorer import CallScorerMixin
from src.services.core.agent_brain import OishaBrain
from src.services.core.business_reply import llm, media
from src.services.core.crm.archiver import campaign
from src.services.core.crm.call_intel_service import CallIntelService
from src.services.core.instagram_weekly_report import InstagramWeeklyReportAgent
from src.services.core.telegram import streaming
from src.services.customer_360.query_engine import Customer360QueryEngine
from src.services.utils import astra_background as astra
from src.services.utils import free_ai_router, gemini_fallback
from src.services.utils.subscription_policy import SubscriptionUnavailable

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def subscription(monkeypatch):
    monkeypatch.setenv("OISHA_SUBSCRIPTION_ONLY", "1")
    monkeypatch.setenv("OISHA_ASTRA_BACKGROUND", "1")
    generate = AsyncMock(side_effect=SubscriptionUnavailable("quota"))
    monkeypatch.setattr(astra, "generate", generate)
    return generate


async def test_business_quota_uses_only_claude_then_recovers(monkeypatch, subscription):
    paid = AsyncMock()
    claude = AsyncMock(return_value=None)
    monkeypatch.setattr(llm, "_anthropic", claude)
    monkeypatch.setattr(llm, "_router", paid)
    monkeypatch.setattr(llm, "_providers", lambda: ["anthropic", "gemini"])
    monkeypatch.setattr(media, "_extract", paid)
    monkeypatch.setattr(llm, "system_prompt", lambda: "system")
    monkeypatch.setattr(llm, "user_prompt", lambda *args: "prompt")
    assert await llm.generate("context", "hello") is None
    claude.assert_awaited_once()  # egasi qarori, 2026-12-23: mijozga javob uchun yagona istisno
    assert await llm.coach_reply("question", "system", ["anthropic", "gemini"]) is None
    assert await media.gemini([{"text": "prompt"}], "system", "test", 50) == ""
    subscription.side_effect = None
    subscription.return_value = SimpleNamespace(text="Ready")
    draft = await llm.generate("context", "hello")
    assert draft.text == "Ready" and draft.provider == "openai-codex"
    claude.assert_awaited_once()
    paid.assert_not_awaited()


async def test_no_placeholder_or_paid_stream_on_quota(subscription):
    client = AsyncMock()
    gemini = Mock()
    assert await streaming.stream_gemini_response(client, 1, gemini, "test") == ""
    client.send_message.assert_not_awaited()
    client.edit_message.assert_not_awaited()
    subscription.side_effect = None
    subscription.return_value = SimpleNamespace(text="Ready")
    assert await streaming.stream_gemini_response(client, 1, gemini, "test", reply_to=2) == "Ready"
    client.send_message.assert_awaited_once_with(1, "Ready", reply_to=2)
    gemini.models.generate_content_stream.assert_not_called()


@pytest.mark.parametrize("text", [None, " ", "not JSON", '{"step1":"x"}'])
async def test_campaign_preserves_existing_templates(monkeypatch, subscription, text):
    from google import genai

    gemini = Mock()
    monkeypatch.setattr(genai, "Client", gemini)
    monkeypatch.setenv("GEMINI_API_KEY", "synthetic")
    if text is not None:
        subscription.side_effect = None
        subscription.return_value = SimpleNamespace(text=text)
    steps = await campaign.generate_outreach_campaign({}, "", "Synthetic", [])
    assert "Synthetic" in steps["step1"]
    assert all(steps.values()) and len(steps) == 3
    gemini.assert_not_called()


@pytest.mark.parametrize("empty", [False, True])
async def test_router_and_diagnosis_stop_before_network(subscription, empty):
    if empty:
        subscription.side_effect = None
        subscription.return_value = None
    router = Mock()
    with pytest.raises(SubscriptionUnavailable):
        await free_ai_router.FreeAIProviderRouter.generate_text(router, "test")
    router.available.assert_not_called()
    gemini = Mock()
    with pytest.raises(SubscriptionUnavailable):
        await gemini_fallback.generate_content_with_fallback(gemini, primary_model="test", contents="test")
    gemini.aio.models.generate_content.assert_not_called()
    brain = OishaBrain()
    brain._client = gemini
    with pytest.raises(SubscriptionUnavailable):
        await brain._call_diagnose_llm("test")
    gemini.models.generate_content.assert_not_called()


async def test_customer_360_uses_existing_local_card_on_quota():
    engine = object.__new__(Customer360QueryEngine)
    assert await engine._generate_ai_answer("query", "synthetic") == engine._profile_card("synthetic")


async def test_media_extraction_still_routes_to_gemini(subscription):
    subscription.side_effect = None
    subscription.return_value = None
    generate = AsyncMock(return_value=SimpleNamespace(text="transcript"))
    client = SimpleNamespace(models=SimpleNamespace(generate_content=generate))
    response, _ = await gemini_fallback.generate_content_with_fallback(
        client, primary_model="test", contents=[SimpleNamespace(inline_data=b"synthetic")]
    )
    assert response.text == "transcript"
    generate.assert_awaited_once()


async def test_call_scoring_defers_on_quota_or_bad_json_and_recovers(subscription):
    scorer = CallScorerMixin()
    paid = AsyncMock()
    scorer._analyze_with_claude_max = scorer._analyze_transcript_openai = paid
    scorer._gemini_generate_content = scorer._analyze_transcript_free_ai = paid
    scorer._normalise_analysis = lambda data, *_: data
    assert await scorer.analyze_transcript("synthetic sample") == {"_analysis_failed": True}
    subscription.assert_awaited_once()
    subscription.side_effect = None
    subscription.return_value = SimpleNamespace(text="not JSON")
    assert await scorer.analyze_transcript("synthetic sample") == {"_analysis_failed": True}
    subscription.return_value = SimpleNamespace(text='{"summary":"ok"}')
    assert await scorer.analyze_transcript("synthetic sample") == {"summary": "ok"}
    paid.assert_not_awaited()


async def test_call_intel_avoids_synthetic_scores_on_failure(monkeypatch):
    router = SimpleNamespace(generate_text=AsyncMock(side_effect=SubscriptionUnavailable("quota")))
    monkeypatch.setattr(free_ai_router, "get_free_ai_router", lambda: router)
    assert await CallIntelService.analyze_transcript(Mock(), "synthetic sample transcript") == {}
    router.generate_text.assert_awaited_once()


async def test_report_does_not_spend_on_api_after_quota(monkeypatch, subscription):
    import openai

    api = Mock()
    monkeypatch.setattr(openai, "AsyncOpenAI", api)
    agent = InstagramWeeklyReportAgent(SimpleNamespace(OPENAI_API_KEY=Mock()))
    assert await agent._build_ai_report([]) is None
    subscription.assert_awaited_once()
    agent.settings.OPENAI_API_KEY.get_secret_value.assert_not_called()
    api.assert_not_called()


@pytest.mark.parametrize("reason", ["unavailable", "quota", "limit", "timeout"])
def test_subscription_pause_is_never_transient(reason):
    from src.services.utils.gemini_failover.models import is_quota_error, is_transient_error

    exc = SubscriptionUnavailable(reason)
    assert not is_transient_error(exc)
    assert not is_quota_error(exc)


@pytest.mark.asyncio
async def test_safe_ai_call_does_not_fall_back_on_subscription_pause(monkeypatch):
    from src.utils import ai_utils

    providers = AsyncMock(return_value="paid")
    monkeypatch.setattr(ai_utils, "_try_all_providers", providers)
    monkeypatch.setattr(ai_utils, "generate_content_with_fallback",
                        AsyncMock(side_effect=SubscriptionUnavailable()))
    with pytest.raises(SubscriptionUnavailable):
        await ai_utils.safe_ai_call(object(), "salom")
    providers.assert_not_called()
