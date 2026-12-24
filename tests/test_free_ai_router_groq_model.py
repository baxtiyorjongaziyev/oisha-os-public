import pytest

from src.services.utils import groq_body


def test_groq_default_model_is_not_retired():
    from src.settings import AppSettings

    assert AppSettings.model_fields["GROQ_TEXT_MODEL"].default == "openai/gpt-oss-120b"


def test_groq_body_lowers_reasoning_for_gpt_oss():
    msgs = [{"role": "user", "content": "salom"}]
    assert groq_body.groq_body("openai/gpt-oss-120b", msgs, 100, 0.3)["reasoning_effort"] == "low"
    assert "reasoning_effort" not in groq_body.groq_body("other-model", msgs, 100, 0.3)


def test_retired_env_model_is_replaced():
    assert groq_body.resolve_model("llama-3.3-70b-versatile") == "openai/gpt-oss-120b"
    assert groq_body.resolve_model("openai/gpt-oss-120b") == "openai/gpt-oss-120b"


@pytest.mark.asyncio
async def test_router_sends_replacement_for_retired_model():
    from types import SimpleNamespace

    from src.services.utils.free_ai_router import FreeAIProviderRouter

    sent = {}

    class _Resp:
        def raise_for_status(self):
            return None

        def json(self):
            return {"choices": [{"message": {"content": "salom"}}]}

    class _Client:
        async def request(self, method, url, **kwargs):
            sent.update(kwargs["json"])
            return _Resp()

    cfg = SimpleNamespace(GROQ_TEXT_MODEL="llama-3.3-70b-versatile", GROQ_API_KEY="k", FREE_AI_PROVIDER_TIMEOUT_SECONDS=5)
    await FreeAIProviderRouter(cfg, http_client=_Client())._groq_text("hi", None, 50, 0.3)
    assert sent["model"] == "openai/gpt-oss-120b" and sent["reasoning_effort"] == "low"
