"""Provider boundary regression tests. All inputs, transports and credentials are synthetic."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from src.services.core.business_reply import handoff, llm, media
from src.services.utils import astra_background as astra
from src.services.utils import ai_control, free_ai_router, gemini_fallback
from src.services.utils.gemini_failover import models


@pytest.mark.asyncio
async def test_astra_and_text_fallback_match_agent_response_shape(monkeypatch):
    monkeypatch.setenv("OISHA_ASTRA_BACKGROUND", "1")
    monkeypatch.setattr(astra, "run", AsyncMock(return_value="synthetic"))
    answer, model = await gemini_fallback.generate_content_with_fallback(
        None, primary_model="synthetic", contents="test",
    )
    assert model == astra.MODEL
    for result in [answer, models._FallbackResponse("synthetic", "test", "synthetic")]:
        part = result.candidates[0].content.parts[0]
        assert part.function_call is None
        assert part.text == result.text == "synthetic"
        assert result.parsed is result.usage_metadata is None


def test_gemini_local_quota_pause_honors_existing_fallback():
    error = models.GeminiModelCooldownError("All configured Gemini models are cooling down")
    assert models.is_quota_error(error)
    assert models.is_transient_error(error)
    assert not models.is_transient_error(RuntimeError("400 invalid prompt"))


@pytest.mark.asyncio
async def test_401_pauses_only_anthropic_and_rechecks_after_expiry(monkeypatch, caplog):
    monkeypatch.delenv("OISHA_ASTRA_BACKGROUND", raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-api" + "-synthetic-value")
    monkeypatch.setattr(llm, "_claude_day", ("", {}))
    monkeypatch.setenv("MRJON_REPLY_PROVIDERS", "anthropic,gemini")
    monkeypatch.setenv("MRJON_COACH_PROVIDERS", "anthropic,gemini")
    monkeypatch.setattr(llm, "_anthropic_retry_at", 0.0, raising=False)
    monkeypatch.setattr(llm, "monotonic", lambda: 100.0, raising=False)
    monkeypatch.setattr(astra, "generate", AsyncMock(return_value=None))
    fallback = AsyncMock(return_value="synthetic fallback")
    monkeypatch.setattr(llm, "_router", fallback)
    post = AsyncMock(side_effect=[
        httpx.Response(401, request=httpx.Request("POST", "https://example.invalid/?k=synthetic-value")),
        httpx.Response(200, request=httpx.Request("POST", "https://example.invalid/"),
                       json={"content": [{"type": "text", "text": "synthetic recovery"}]}),
    ])
    monkeypatch.setattr(llm, "controlled", post)

    assert (await llm.generate("ctx", "text")).provider == "gemini"
    assert await handoff.coach_text("ctx", "text") == "synthetic fallback"
    assert (await llm._try_providers("text", "ctx", probe=True)).provider == "gemini"
    post.assert_awaited_once()
    assert "401" in caplog.text and "synthetic-value" not in caplog.text

    monkeypatch.setattr(llm, "monotonic", lambda: 401.0)
    assert (await llm.generate("ctx", "text")).provider == "anthropic"
    assert post.await_count == 2


@pytest.mark.asyncio
async def test_failed_astra_is_not_retried_as_an_approved_provider(monkeypatch, caplog):
    monkeypatch.setenv("OISHA_ASTRA_BACKGROUND", "1")
    monkeypatch.setenv("MRJON_REPLY_PROVIDERS", "gemini,groq")
    run = AsyncMock(side_effect=[RuntimeError("synthetic-private"), "misattributed"])
    monkeypatch.setattr(astra, "run", run)
    extract = AsyncMock(side_effect=ValueError("synthetic-private"))
    monkeypatch.setattr(media, "_extract", extract)
    router = free_ai_router.FreeAIProviderRouter(SimpleNamespace(GROQ_API_KEY="synthetic"))
    monkeypatch.setattr(free_ai_router, "get_free_ai_router", lambda: router)
    monkeypatch.setattr(router, "_groq_text", AsyncMock(return_value=SimpleNamespace(text="answer")))
    draft = await llm.generate("ctx", "text")
    run.assert_awaited_once()
    extract.assert_awaited_once()
    assert draft.provider == "groq" and draft.text == "answer"
    assert "synthetic-private" not in caplog.text


@pytest.mark.asyncio
async def test_coach_keeps_provider_error_details_private(monkeypatch, caplog):
    monkeypatch.setenv("MRJON_COACH_PROVIDERS", "anthropic")
    monkeypatch.setattr(llm, "_anthropic", AsyncMock(side_effect=RuntimeError("synthetic-private")))
    assert await handoff.coach_text("ctx", "text") is None
    assert "RuntimeError" in caplog.text and "synthetic-private" not in caplog.text


@pytest.mark.asyncio
async def test_astra_pause_skips_command_without_repeated_warning(monkeypatch, caplog):
    monkeypatch.setenv("OISHA_ASTRA_BACKGROUND", "1")
    monkeypatch.setenv("OISHA_AI_LEDGER", "synthetic")
    monkeypatch.setattr(ai_control, "ready", lambda *args: False)
    launch = AsyncMock()
    monkeypatch.setattr(astra.asyncio, "create_subprocess_exec", launch)
    assert await astra.generate("test") is None
    launch.assert_not_awaited()
    assert "Astra unavailable" not in caplog.text


@pytest.mark.asyncio
async def test_coach_tries_astra_once_instead_of_anthropic(monkeypatch):
    monkeypatch.setenv("OISHA_ASTRA_BACKGROUND", "1")
    monkeypatch.setenv("MRJON_COACH_PROVIDERS", "anthropic,gemini,groq")
    first = AsyncMock(return_value=None)
    monkeypatch.setattr(llm, "_anthropic", first)
    run = AsyncMock(side_effect=[RuntimeError("synthetic"), "wrong provider"])
    monkeypatch.setattr(astra, "run", run)
    monkeypatch.setattr(media, "_extract", AsyncMock(return_value=""))
    router = free_ai_router.FreeAIProviderRouter(SimpleNamespace(GROQ_API_KEY="synthetic"))
    monkeypatch.setattr(free_ai_router, "get_free_ai_router", lambda: router)
    monkeypatch.setattr(router, "_groq_text", AsyncMock(return_value=SimpleNamespace(text="answer")))
    assert await handoff.coach_text("ctx", "text") == "answer"
    first.assert_not_awaited()
    run.assert_awaited_once()


@pytest.mark.asyncio
async def test_http_status_is_visible_but_no_request_or_response_data(monkeypatch, caplog):
    router = free_ai_router.FreeAIProviderRouter(SimpleNamespace(GROQ_API_KEY="synthetic"))
    request = httpx.Request("POST", "https://example.invalid/?k=synthetic-private")
    response = httpx.Response(503, request=request, text="synthetic-private")
    failure = httpx.HTTPStatusError("synthetic-private", request=request, response=response)
    monkeypatch.setattr(router, "_groq_text", AsyncMock(side_effect=failure))
    with pytest.raises(free_ai_router.AllProvidersUnavailableError) as exc:
        await router.generate_text("test", providers=("groq",), allow_astra=False)
    assert "503" in caplog.text and "503" in str(exc.value)
    assert "synthetic-private" not in caplog.text + str(exc.value)


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["synthetic answer", None])
async def test_codex_goes_first_and_claude_backs_up_only_the_client_reply(monkeypatch, text):
    monkeypatch.setenv("OISHA_ASTRA_BACKGROUND", "1")
    monkeypatch.setenv("MRJON_REPLY_PROVIDERS", "anthropic")
    monkeypatch.setenv("MRJON_COACH_PROVIDERS", "anthropic")
    provider = AsyncMock()
    monkeypatch.setattr(llm, "_anthropic", provider)
    monkeypatch.setattr(astra, "run", AsyncMock(return_value=text))
    assert await handoff.coach_text("test", "test") == text
    provider.assert_not_awaited()  # sotuvchi maslahatiga kredit sarflanmaydi
    provider.return_value = "Claude javobi"
    draft = await llm._try_providers("test", "test")
    expected = ("openai-codex", text) if text else ("anthropic", "Claude javobi")
    assert (draft.provider, draft.text) == expected
    assert astra.run.await_count == 2
