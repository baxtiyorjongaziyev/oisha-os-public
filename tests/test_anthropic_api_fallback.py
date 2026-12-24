"""Claude API zaxirasi: faqat sintetik kalit, tarmoqqa chiqilmaydi."""
import json
from types import SimpleNamespace

import httpx
import pytest

from src.services.utils.free_ai_router import (
    DEFAULT_TEXT_PROVIDERS,
    AllProvidersUnavailableError,
    FreeAIProviderRouter,
)

FAKE_KEY = "sk-ant-api" + "-synthetic"


def _router(payload, status=200):
    seen = []

    def handle(request):
        seen.append(request)
        return httpx.Response(status, json=payload)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    return FreeAIProviderRouter(SimpleNamespace(), http_client=client), seen


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.delenv("OISHA_AI_LEDGER", raising=False)
    monkeypatch.delenv("ANTHROPIC_TEXT_MODEL", raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", FAKE_KEY)


def test_api_is_tried_right_after_subscription():
    assert DEFAULT_TEXT_PROVIDERS[:3] == ("claude_max", "anthropic", "gemini")


@pytest.mark.parametrize("value", ["", "your-anthropic-api-key", "sk-ant-oat01-synthetic", "sk-ant-admin01-synthetic"])
def test_placeholder_or_subscription_token_is_not_a_key(monkeypatch, value):
    monkeypatch.setenv("ANTHROPIC_API_KEY", value)
    assert FreeAIProviderRouter(SimpleNamespace()).available("anthropic") is False


@pytest.mark.parametrize("kind", ["api", "usr"])
def test_workspace_and_personal_keys_are_accepted(monkeypatch, kind):
    monkeypatch.setenv("ANTHROPIC_API_KEY", f"sk-ant-{kind}-synthetic")
    assert FreeAIProviderRouter(SimpleNamespace()).available("anthropic") is True


@pytest.mark.asyncio
async def test_generates_text_when_subscription_is_unavailable():
    router, seen = _router({
        "content": [{"type": "thinking", "thinking": ""}, {"type": "text", "text": "javob"}],
        "stop_reason": "end_turn", "usage": {"input_tokens": 5, "output_tokens": 2},
    })
    result = await router.generate_text(
        "savol", system="tizim", max_tokens=50, providers=("claude_max", "anthropic"), allow_astra=False
    )
    assert (result.text, result.provider, result.tokens_in, result.tokens_out) == ("javob", "anthropic", 5, 2)
    body = json.loads(seen[0].content)
    assert seen[0].headers["x-api-key"] == FAKE_KEY
    assert (body["model"], body["system"], body["max_tokens"]) == ("claude-haiku-5-5", "tizim", 50)
    assert "temperature" not in body


@pytest.mark.asyncio
@pytest.mark.parametrize("payload,status", [
    ({"error": {"message": "Your credit balance is too low"}}, 400),
    ({"content": [], "stop_reason": "refusal"}, 200),
])
async def test_failure_pauses_and_moves_on(payload, status):
    router, seen = _router(payload, status)
    with pytest.raises(AllProvidersUnavailableError):
        await router.generate_text("savol", providers=("anthropic",), allow_astra=False)
    assert router.available("anthropic") is False and len(seen) == 1
