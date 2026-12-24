"""Exercise SDK serialization offline. Live probes keep their independent opt-in."""
import importlib
import importlib.util
import inspect
import json
import runpy
import socket
from pathlib import Path

import httpx
import pytest


@pytest.mark.parametrize("module,probe,host", [
    ("ai", "gemini_generate_content", "generativelanguage.googleapis.com"),
    ("genai_config", "gemini_chat_config", "generativelanguage.googleapis.com"),
    ("summary", "ai_summary", "generativelanguage.googleapis.com"),
    ("contact_ai", "ai_response", "generativelanguage.googleapis.com"),
    ("ai", "cerebras", "api.cerebras.ai"),
    ("ai", "groq", "api.groq.com"),
    ("ai", "openrouter", "openrouter.ai"),
    ("ai", "cloudflare", "api.cloudflare.com"),
])
@pytest.mark.asyncio
async def test_provider_request_and_response(monkeypatch, tmp_path, module, probe, host):
    calls = []

    def respond(self, request, *args, **kwargs):
        assert request.url.host == host
        assert request.method == "POST"
        payload = json.loads(request.content)
        calls.append(request.url.path)
        if host == "generativelanguage.googleapis.com":
            assert request.url.path.endswith("/synthetic-model:generateContent")
            assert payload["contents"][-1]["parts"][0]["text"]
            body = {"candidates": [{"content": {"role": "model", "parts": [{"text": "Synthetic"}]}}]}
        elif host == "api.cloudflare.com":
            assert "/accounts/synthetic/ai/run/" in request.url.path
            assert payload["messages"][0]["content"]
            body = {"success": True, "result": {"response": "Synthetic"}}
        else:
            assert request.url.path.endswith("/chat/completions")
            assert payload["model"] and payload["messages"][0]["content"]
            body = {"choices": [{"index": 0, "message": {"role": "assistant", "content": "Synthetic"}}]}
        client = importlib.import_module(type(request).__module__.split(".")[0])
        return client.Response(200, request=request, json=body)

    def deny_network(*args, **kwargs):
        pytest.fail("Offline provider contract attempted a network connection")

    connect = socket.socket.connect

    def local_only(sock, address):
        if sock.family in (socket.AF_INET, socket.AF_INET6):
            deny_network()
        return connect(sock, address)

    monkeypatch.setattr(socket.socket, "connect", local_only)
    monkeypatch.setattr(socket, "getaddrinfo", deny_network)
    monkeypatch.setattr(httpx.Client, "send", respond)
    if importlib.util.find_spec("httpx2"):
        monkeypatch.setattr(importlib.import_module("httpx2").Client, "send", respond)
    for key in ("GEMINI_API_KEY", "CEREBRAS_API_KEY", "GROQ_API_KEY", "OPENROUTER_API_KEY",
                "CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_AI_API_TOKEN"):
        monkeypatch.setenv(key, "synthetic")
    monkeypatch.setenv("LIVE_TEST_GEMINI_MODEL", "synthetic-model")
    monkeypatch.setenv("GOOGLE_GENAI_USE_VERTEXAI", "false")
    functions = runpy.run_path(str(Path(__file__).with_name(f"test_{module}.py")))
    run = functions[f"test_{probe}_live"]
    result = run(tmp_path) if module == "contact_ai" else run()
    if inspect.isawaitable(result):
        await result
    assert len(calls) == 1
    if module == "contact_ai":
        assert (tmp_path / "ai_response_last.txt").read_text(encoding="utf-8") == "Synthetic"
