"""Instagram mijozi matni faqat Metaʼga eʼlon qilingan AI xizmatlarga boradi."""
import asyncio
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from src.services.core.chat_manager import extractor, responder, store
from src.services.core.instagram import dm_manager, lead_qualifier
from src.services.core.instagram.ai_router import PLATFORM_DATA_PROVIDERS
from src.services.core.instagram_agent import generate_comment_reply
from src.services.utils.free_ai_router import AllProvidersUnavailableError, FreeAIProviderRouter

ALLOWED = {"anthropic", "gemini", "groq"}


class Router:
    def __init__(self):
        self.kwargs = []

    async def generate_text(self, prompt, **kwargs):
        self.kwargs.append(kwargs)
        return SimpleNamespace(text="Rahmat! Qaysi sohada ishlaysiz?", provider="gemini")


CALLS = {
    "direct": lambda: dm_manager.generate_reply("Logo kerak", [], dm_manager.DMLead()),
    "izoh": lambda: generate_comment_reply("Logo narxi qancha?", "Brending haqida", "sinov"),
    "saralash": lambda: lead_qualifier.generate_qualifying_dm_response("Logo kerak"),
    "birinchi_xabar": lambda: lead_qualifier.generate_initial_dm_message_ai("Logo kerak", "sinov"),
}


@pytest.mark.parametrize("name", CALLS)
def test_instagram_callers_limit_providers(name, monkeypatch):
    monkeypatch.setattr("src.services.core.instagram.astra_sales.enabled", lambda: False)
    router = Router()
    with patch("src.services.utils.free_ai_router.get_free_ai_router", return_value=router):
        asyncio.run(CALLS[name]())
    assert len(router.kwargs) == 1
    assert set(router.kwargs[0]["providers"]) == ALLOWED


@pytest.mark.parametrize("channel, limited", [("instagram", True), ("telegram", False)])
def test_chat_manager_limits_only_meta_channels(channel, limited, monkeypatch):
    router = Router()
    messages = [{"direction": "in", "author": "client", "text": "Logo kerak"}]
    monkeypatch.setattr(store, "get_messages", lambda *a, **k: messages)
    monkeypatch.setattr(store, "mark_extracted", lambda *a, **k: None)
    monkeypatch.setattr(store, "get_settings", lambda: {"follow_ups": True})
    monkeypatch.setattr(store, "dialogs_needing_followup", lambda *a: [{"id": 1, "channel": channel, "last_at": 1.0}])
    monkeypatch.setattr(store, "save_followup_draft", lambda *a: True)
    monkeypatch.setattr(responder, "_system", lambda: "tizim")
    asyncio.run(extractor.extract_dialog({"id": 1, "channel": channel}, router))
    asyncio.run(responder.run_followups(router))
    assert len(router.kwargs) == 2
    assert all(("providers" in k) is limited for k in router.kwargs)


def test_router_never_tries_undeclared_providers(monkeypatch):
    router = FreeAIProviderRouter()
    tried = []
    monkeypatch.setattr(router, "available", lambda provider: tried.append(provider))
    with pytest.raises(AllProvidersUnavailableError):
        asyncio.run(router.generate_text("x", providers=PLATFORM_DATA_PROVIDERS, allow_astra=False))
    assert set(tried) == ALLOWED
