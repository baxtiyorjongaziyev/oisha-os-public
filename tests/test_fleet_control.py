"""Synthetic calls, isolated task registry and mock providers only."""
import sqlite3

import httpx
import pytest
from fastapi.testclient import TestClient

from src.services.core import sales_learning as learning
from src.services.core.task_registry import TaskRegistry
from src.services.utils import ai_control as control
from src.services.utils import fleet_gateway as gateway


@pytest.mark.asyncio
async def test_shared_retry_and_unknown_billing(tmp_path, monkeypatch):
    path = str(tmp_path / "ai.db")
    monkeypatch.setenv("OISHA_AI_LEDGER", path)
    url = "https://api.groq.com/openai/v1/chat/completions"
    calls = []

    async def send(url, **kwargs):
        calls.append(url)
        if len(calls) == 1:
            return httpx.Response(429, headers={"Retry-After": "90"})
        return httpx.Response(200, json={"usage": {"prompt_tokens": 3, "completion_tokens": 2}})

    for role, model in [("amina", "x"), ("mrjon", "x"), ("oisha", "y")]:
        await control.controlled(send, url, role=role, json={"model": model})
    assert len(calls) == 2
    first, second = control.report(path)
    assert first["limited"] == 1
    assert second["unpriced"] == 1 and second["reported_usd"] is None
    assert second["input_tokens"] == 3
    assert control.delay("90", 0) == 90


def test_role_auth_and_stream(monkeypatch):
    monkeypatch.setenv("FLEET_AMINA", "synthetic-test")
    client = TestClient(gateway.app)
    assert client.post("/v1/chat/completions", json={}).status_code == 401

    async def generate(role, payload):
        assert role == "amina"
        return {"choices": [{"message": {"tool_calls": [{"id": "test"}]}, "finish_reason": "tool_calls"}]}

    monkeypatch.setattr(gateway, "generate", generate)
    response = client.post("/v1/chat/completions", headers={"Authorization": "Bearer synthetic-test"},
                           json={"stream": True, "role": "mrjon"})
    assert response.status_code == 200 and "tool_calls" in response.text and "[DONE]" in response.text


@pytest.mark.asyncio
async def test_sales_review_recover_and_deduplicate(tmp_path):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row

    async def execute(query, params=None):
        return conn.execute(query, params or []).fetchall()

    registry = TaskRegistry(execute)
    path = str(tmp_path / "ai.db")
    sample = dict(rubrik_amal_qiladi=True, sifat_bahosi=54, rubrik_baholar={"qiymat": 40, "other": 1})
    for i in (0, 1, 1, 2):
        learning.enqueue(path, f"synthetic-{i}", "Mijoz", sample)
    learning.enqueue(path, "excluded", "HR", sample)
    learning.enqueue(path, "high", "Mijoz", dict(sample, sifat_bahosi=98))
    written = []
    roles = []

    async def writer(role, stage, score, count, prior):
        roles.append(role)
        if role == "mrjon":
            assert prior and count == 3
            if len(roles) == 4:
                raise TimeoutError
        return "Synthetic exercise only"

    def remember(scope, rule, evidence, source):
        written.append(evidence)

    for _ in range(2):
        await learning.process(path, registry, writer, remember)
    with pytest.raises(TimeoutError):
        await learning.process(path, registry, writer, remember)
    with learning.database(path) as db:
        db.execute("UPDATE learning SET retry=0")
    assert await learning.process(path, registry, writer, remember)
    assert not await learning.process(path, registry, writer, remember)
    assert roles == ["amina"] * 3 + ["mrjon"] * 2
    assert len(set(written)) == 3
    assert len(await registry.list(status="done")) == 4
    assert len(await registry.list(viewer="mrjon")) == 1


@pytest.mark.asyncio
async def test_fallback_no_credentials_or_tools_lost(monkeypatch, tmp_path):
    monkeypatch.setenv("OISHA_AI_LEDGER", str(tmp_path / "db"))
    monkeypatch.setattr(gateway, "targets", lambda: [
        ("https://api.groq.com/v1", "test-one", "synthetic-one"),
        ("https://openrouter.ai/v1", "test-two", "synthetic-two"),
    ])
    calls = []

    async def post(self, url, json, headers):
        calls.append(url)
        assert "api_key" not in json and json["tools"][0]["type"] == "function"
        if "groq" in url:
            return httpx.Response(429)
        return httpx.Response(200, json={"choices": [{"message": {"content": "OK"}}]})

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    for role in ("mrjon", "amina"):
        reply = await gateway.generate(role, {"messages": [], "tools": [{"type": "function"}], "api_key": "test"})
        assert reply["choices"][0]["message"]["content"] == "OK"
    assert len(calls) == 3


def test_review_access():
    from deploy.fleet.bridge import route
    assert route("amina", ["reviews"]) == ("/api/tasks?status=done&limit=50", None)
    with pytest.raises(ValueError):
        route("amina", ["reviews", "mrjon"])


def test_native_codex_usage_and_limit(tmp_path):
    from src.services.utils.astra_background import MODEL, track
    path = str(tmp_path / "meter")
    track(path, b'{"type":"turn.completed","usage":{"input_tokens":34,"output_tokens":5}}', False, "background")
    track(path, b'{"type":"turn.failed","error":"rate_limit"}', True, "background")
    assert not control.ready(path, "openai-codex", MODEL)
    entry = control.report(path)[0]
    assert entry["input_tokens"] == 34 and entry["output_tokens"] == 5 and entry["limited"] == 1


def test_anthropic_usage():
    response = httpx.Response(200, json={"usage": {"input_tokens": 123, "output_tokens": 47}})
    assert control.usage(response) == (123, 47, None)


def test_measured_zero_and_absent_stages(tmp_path):
    path = str(tmp_path / "learning")
    rubric = {"ehtiyojlar": 0, "qiymat": 0, "yakunlash": 50}
    sample = dict(rubrik_amal_qiladi=True, sifat_bahosi=30, rubrik_baholar=rubric)
    learning.enqueue(path, "synthetic-1", "Mijoz", dict(sample, measured_stages=["qiymat", "yakunlash"]))
    learning.enqueue(path, "synthetic-2", "Mijoz", dict(sample, measured_stages=[]))
    with learning.database(path) as db:
        rows = db.execute("SELECT stage, score FROM learning").fetchall()
        assert [tuple(row) for row in rows] == [("qiymat", 0)]
