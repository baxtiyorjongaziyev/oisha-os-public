import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.services.call_analytics.scorer import CallScorerMixin
from src.services.utils import claude_max
from src.services.utils.free_ai_router import (
    DEFAULT_TEXT_PROVIDERS,
    INTERNAL_TEXT_PROVIDERS,
    AllProvidersUnavailableError,
    FreeAIProviderRouter,
)


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    monkeypatch.setattr(claude_max, "USAGE_FILE", tmp_path / "usage.json")
    monkeypatch.setattr(claude_max, "_lock", asyncio.Lock())
    monkeypatch.setattr(claude_max.shutil, "which", lambda _name: "/usr/bin/claude")


def _settings(**overrides):
    values = {
        "CLAUDE_MAX_ENABLED": True,
        "CLAUDE_CODE_OAUTH_TOKEN": "test-token",
        "CLAUDE_MAX_DAILY_LIMIT": 2,
    }
    return SimpleNamespace(**{**values, **overrides})


def _fake_cli(monkeypatch, payload):
    run = AsyncMock(return_value=json.dumps(payload).encode())
    monkeypatch.setattr(claude_max, "_run", run)
    return run


def test_claude_subscription_is_primary_default_provider():
    assert DEFAULT_TEXT_PROVIDERS[0] == "claude_max"
    assert INTERNAL_TEXT_PROVIDERS[0] == "claude_max"


def test_env_token_used_when_settings_token_is_none(monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "env-oauth-token")
    ns = SimpleNamespace(CLAUDE_MAX_ENABLED=True, CLAUDE_CODE_OAUTH_TOKEN=None, CLAUDE_MAX_DAILY_LIMIT=5)
    assert claude_max.is_available(ns) is True
    assert claude_max._token(ns) == "env-oauth-token"


@pytest.mark.parametrize(
    "override",
    [{"CLAUDE_MAX_ENABLED": False}, {"CLAUDE_CODE_OAUTH_TOKEN": ""}, {"CLAUDE_MAX_DAILY_LIMIT": 0}],
)
def test_unavailable_when_not_configured(override):
    assert claude_max.is_available(_settings()) is True
    assert claude_max.is_available(_settings(**override)) is False


def test_damaged_usage_file_turns_provider_off():
    claude_max.USAGE_FILE.write_text("{", encoding="utf-8")
    assert claude_max.is_available(_settings()) is False


def test_child_env_drops_other_secrets(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    monkeypatch.setenv("BOT_TOKEN", "x")
    env = claude_max._child_env("test-token", "/tmp/home")
    assert env["CLAUDE_CODE_OAUTH_TOKEN"] == "test-token"
    assert "ANTHROPIC_API_KEY" not in env and "BOT_TOKEN" not in env


@pytest.mark.asyncio
async def test_router_uses_claude_then_stops_at_daily_limit(monkeypatch):
    run = _fake_cli(monkeypatch, {"result": "javob", "usage": {"input_tokens": 2, "output_tokens": 3}})
    router = FreeAIProviderRouter(_settings())
    for _ in range(2):
        result = await router.generate_text("savol", providers=("claude_max",))
        assert (result.text, result.provider, result.tokens_out) == ("javob", "claude_max", 3)
    args = run.await_args.args[0]
    assert args[args.index("--tools") + 1] == ""
    assert "savol" not in args
    with pytest.raises(AllProvidersUnavailableError):
        await router.generate_text("savol", providers=("claude_max",))
    assert run.await_count == 2


@pytest.mark.asyncio
async def test_plan_limit_falls_back_and_pauses(monkeypatch):
    run = _fake_cli(monkeypatch, {"is_error": True, "result": "You've hit your limit"})
    router = FreeAIProviderRouter(_settings(GROQ_API_KEY="key", CLAUDE_MAX_DAILY_LIMIT=9))
    router._groq_text = AsyncMock(return_value="zaxira")
    for _ in range(2):
        assert await router.generate_text("savol", providers=("claude_max", "groq")) == "zaxira"
    assert run.await_count == 1


@pytest.mark.asyncio
async def test_timeout_kills_process(monkeypatch):
    async def hang(_data):
        await asyncio.sleep(60)

    proc = SimpleNamespace(returncode=None, communicate=hang, kill=MagicMock(), wait=AsyncMock())
    monkeypatch.setattr(claude_max.asyncio, "create_subprocess_exec", AsyncMock(return_value=proc))
    with pytest.raises(asyncio.TimeoutError):
        await claude_max._run(["claude"], "savol", "test-token", 0.01)
    proc.kill.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("text,gemini_calls", [
    ('{"summary": "claude", "rubrik_baholar": {}}', 0),
    ('{"summary": "chala"}', 1),
    ("JSON emas", 1),
])
async def test_call_scoring_prefers_claude_then_gemini(text, gemini_calls):
    scorer = CallScorerMixin()
    scorer.free_ai_router = MagicMock()
    scorer.free_ai_router.available.return_value = True
    scorer.free_ai_router.generate_text = AsyncMock(return_value=SimpleNamespace(text=text))
    scorer._normalise_analysis = lambda data, *_: data
    scorer._gemini_generate_content = AsyncMock(
        return_value=SimpleNamespace(text='{"summary": "gemini"}')
    )
    result = await scorer.analyze_transcript("Sotuvchi: salom")
    assert result["summary"] == ("gemini" if gemini_calls else "claude")
    assert scorer._gemini_generate_content.await_count == gemini_calls
