"""Synthetic local-only subscription, quota recovery and isolation tests."""
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from scripts.prod import oisha_self_improve as worker
from src.services.core.diagnosis import technical_advice as advice
from src.services.core.diagnosis.error_diagnosis import ErrorDiagnosisMixin
from src.services.utils import astra_background as astra
from src.services.utils import subscription_policy as policy


@pytest.fixture(autouse=True)
def strict(monkeypatch):
    monkeypatch.setenv("OISHA_SUBSCRIPTION_ONLY", "1")
    monkeypatch.setenv("OISHA_ASTRA_BACKGROUND", "1")
    monkeypatch.setattr(policy, "_expiry", 0)
    monkeypatch.setattr(policy, "_reason", "unverified")
    monkeypatch.setattr(policy, "probe", AsyncMock(return_value="ready"))
    monkeypatch.setattr(astra, "run", AsyncMock(return_value="synthetic"))
    monkeypatch.setattr(advice, "_fetch", AsyncMock(return_value="test proposal"))
    monkeypatch.setattr(asyncio, "open_unix_connection", AsyncMock(), raising=False)


def metadata():
    return {"type": "chatgpt", "planType": "prolite"}, {
        "planType": "prolite", "limitId": "codex",
        "primary": {"usedPercent": 97}, "secondary": None,
        "credits": {"balance": "0", "hasCredits": False, "unlimited": False},
    }


@pytest.mark.parametrize("attr,value,status", [
    ("primary", None, "unverified"), ("secondary", {}, "unverified"),
    ("primary", {"usedPercent": 100}, "limit"),
    ("primary", {"usedPercent": False}, "unverified"),
    ("secondary", {"usedPercent": 100}, "limit"),
    ("rateLimitReachedType", "weekly", "limit"),
    ("planType", "enterprise", "unverified"),
    ("limitId", "other", "unverified"),
    ("credits", {}, "billing"),
    ("credits", {"hasCredits": True, "balance": "1", "unlimited": False}, "billing"),
    ("credits", {"hasCredits": False, "balance": "3", "unlimited": False}, "billing"),
])
def test_credit_and_both_window_checks(attr, value, status):
    account, limits = metadata()
    assert policy._verdict(account, limits) == "ready"
    limits[attr] = value
    assert policy._verdict(account, limits) == status
    assert policy._verdict({"type": "apiKey"}, limits) == "unverified"


@pytest.mark.asyncio
async def test_app_server_protocol_only_reads_metadata():
    account, limits = metadata()
    rows = [{"method": "notification"}, {"id": 2, "result": {"account": account}},
            {"id": 1, "result": {"rateLimits": limits}}]
    client = SimpleNamespace(stdin=Mock(drain=AsyncMock()), stdout=AsyncMock())
    client.stdout.readline.side_effect = [json.dumps(row).encode() for row in rows]
    assert await policy._exchange(client) == "ready"
    assert [json.loads(c.args[0])["method"] for c in client.stdin.write.call_args_list] == [
        "initialize", "initialized", "account/rateLimits/read", "account/read",
    ]


@pytest.mark.asyncio
async def test_limit_technical_only_and_recovery(monkeypatch):
    policy.probe.side_effect = ["limit", "ready"]
    with pytest.raises(policy.SubscriptionUnavailable, match="limit"):
        await astra.generate("customer text")
    advice._fetch.assert_not_awaited()
    diagnosis = ErrorDiagnosisMixin()
    text = "HTTP 429 private details"
    answer = await diagnosis._get_root_cause_and_solution(text)
    assert "test proposal" in answer
    advice._fetch.assert_awaited_once_with("quota")
    astra.run.assert_not_awaited()
    assert policy.probe.await_count == 1
    monkeypatch.setattr(policy, "_expiry", 0)
    assert (await astra.generate("synthetic input")).text == "synthetic"
    assert policy.probe.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["billing", "disabled", "unverified", "unavailable"])
async def test_unrelated_failure_never_forwards_metadata(reason):
    policy.probe.return_value = reason
    diagnosis = ErrorDiagnosisMixin()
    result = await diagnosis._get_root_cause_and_solution("Timeout")
    assert result == diagnosis._suggest_error_fix("Timeout")
    advice._fetch.assert_not_awaited()
    astra.run.assert_not_awaited()


@pytest.mark.asyncio
async def test_no_key_and_unknown_topic_preserve_local_advice():
    advice._fetch.side_effect = FileNotFoundError
    assert await advice.on_limit("customer notes", "local") == "local"
    assert await advice.on_limit("timeout private", "local") == "local"
    advice._fetch.assert_awaited_once_with("timeout")


@pytest.mark.asyncio
async def test_worker_rejects_arbitrary_data_and_throttles(tmp_path, monkeypatch):
    provider = SimpleNamespace(generate_technical=AsyncMock(return_value="draft"))
    monkeypatch.setattr(worker, "STATE", tmp_path)
    monkeypatch.setattr(worker, "_provider", lambda: provider)
    assert await worker.review("timeout customer text") is None
    assert await worker.review("../foo") is None
    provider.generate_technical.assert_not_awaited()
    assert await worker.review("timeout") == "draft"
    assert await worker.review("timeout") == "draft"
    assert await worker.review("sqlite") is None
    provider.generate_technical.assert_awaited_once()
    assert "customer" not in provider.generate_technical.await_args.args[0]


@pytest.mark.asyncio
async def test_disabled_unsupported_and_failed(monkeypatch):
    monkeypatch.delenv("OISHA_ASTRA_BACKGROUND")
    with pytest.raises(policy.SubscriptionUnavailable, match="disabled"):
        await astra.generate("test")
    monkeypatch.setenv("OISHA_ASTRA_BACKGROUND", "1")
    assert await astra.generate({"mime_type": "audio/ogg", "data": b""}) is None
    astra.run.side_effect = [None, TimeoutError()]
    for reason in ("cooldown", "unavailable"):
        with pytest.raises(policy.SubscriptionUnavailable, match=reason):
            await astra.generate("test")
    policy.pause_for_limit()
    with pytest.raises(policy.SubscriptionUnavailable, match="limit"):
        await policy.require_subscription(Path("synthetic"))


@pytest.mark.asyncio
async def test_static_code_suggestion_retains_local_default():
    from src.services.core.diagnosis.health_quality import _exception_advice

    assert "synthetic" in await _exception_advice("local")
    astra.run.side_effect = policy.SubscriptionUnavailable("limit")
    assert "test proposal" in await _exception_advice("local")
    advice._fetch.assert_awaited_once_with("exceptions")
    advice._fetch.return_value = None
    assert await _exception_advice("local") == "local"
