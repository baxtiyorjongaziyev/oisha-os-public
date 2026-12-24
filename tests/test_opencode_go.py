"""Synthetic service account only. Every HTTP call uses an in-memory transport."""

import json

import httpx
import pytest

from src.services.utils import opencode_go as go

pytestmark = pytest.mark.asyncio
_ME = "/console/api/v2/me"
_BUDGETS = "/console/api/v2/budget-policies"
_MODELS = "/inference/go/v1/models"
_USAGE = "/inference/go/v1/usage"
_CHAT = "/inference/go/openai/v1/chat/completions"


@pytest.fixture
def api(monkeypatch, tmp_path):
    (tmp_path / "opencode-go").write_text("synthetic\n", encoding="ascii")
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(tmp_path))
    rule = {
        "kind": "budget",
        "period": "month",
        "scope": "each",
        "per": "set",
        "limitDollars": 0,
        "selector": {"includeUnknownPrice": False},
    }
    audience = {"mode": "service-accounts", "serviceAccountIDs": ["test-service"]}
    data = {
        _ME: {
            "credential": {
                "kind": "service_key",
                "service_account": {"id": "test-service"},
            }
        },
        _BUDGETS: [{"audience": audience, "rules": [rule]}],
        _MODELS: {
            "data": [
                {
                    "id": "kimi-k3",
                    "type": "chat",
                    "go": {"training": False, "zdr": True},
                }
            ]
        },
        _USAGE: {
            "usage": {
                k: {"status": "ok", "percent": 5}
                for k in ("rolling", "weekly", "monthly")
            }
        },
        _CHAT: {
            "usage": {"cost": 0.0, "opencode": {"billing_source": "go"}},
            "choices": [
                {"finish_reason": "stop", "message": {"content": " reviewed "}}
            ],
        },
    }
    calls = []

    def handle(request):
        calls.append(request)
        assert request.url.host == "opencode.ai" and request.url.scheme == "https"
        assert request.headers["authorization"] == "Bearer synthetic"
        assert request.method == ("POST" if request.url.path == _CHAT else "GET")
        item = data[request.url.path]
        if isinstance(item, Exception):
            raise item
        return (
            item if isinstance(item, httpx.Response) else httpx.Response(200, json=item)
        )

    original = httpx.AsyncClient

    def client(**kwargs):
        assert kwargs["trust_env"] is False and kwargs["follow_redirects"] is False
        return original(transport=httpx.MockTransport(handle), **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", client)
    return data, calls


async def test_health_and_generation_recheck_cap_for_each_review(api):
    data, calls = api
    assert await go.health() == "ready"
    assert len(calls) == 4 and all(c.method == "GET" for c in calls)
    assert await go.generate_technical("review") == "reviewed"
    first = calls[-1]
    assert first.url.path == _CHAT
    payload = json.loads(first.content)
    assert payload["model"] == "kimi-k3" and "tools" not in payload
    assert payload["messages"][-1] == {"role": "user", "content": "review"}
    data[_CHAT]["usage"]["opencode"]["billing_source"] = "go-plus"
    assert await go.generate_technical("second review") == "reviewed"
    assert (
        first.headers["x-opencode-session"] != calls[-1].headers["x-opencode-session"]
    )
    data[_BUDGETS] = []
    assert await go.generate_technical("review") is None
    assert sum(c.url.path == _BUDGETS for c in calls) == 4
    assert sum(c.method == "POST" for c in calls) == 2


async def test_no_credentials_or_empty_input_no_network(api, monkeypatch):
    _, calls = api
    assert await go.generate_technical(" ") is None
    monkeypatch.delenv("CREDENTIALS_DIRECTORY")
    assert await go.health() == "credential_missing"
    assert await go.generate_technical("review") is None
    assert not calls


@pytest.mark.parametrize(
    ("path", "replacement"),
    [
        (_ME, {"credential": {"kind": "personal_key"}}),
        (_ME, httpx.Response(401)),
        (_ME, httpx.Response(307, headers={"Location": "https://example.invalid"})),
        (_BUDGETS, httpx.Response(403)),
        (_BUDGETS, {"rules": []}),
        (_BUDGETS, httpx.Response(200, text="broken")),
        (_MODELS, httpx.ReadTimeout("synthetic timeout")),
        (_MODELS, {"data": [{"id": "kimi-k3", "type": "chat"}]}),
        (_USAGE, httpx.Response(429)),
        (_USAGE, {"usage": {}}),
    ],
)
async def test_failed_verification_never_submits_prompt(api, path, replacement):
    data, calls = api
    data[path] = replacement
    assert await go.generate_technical("review") is None
    assert all(c.method == "GET" for c in calls)


@pytest.mark.parametrize(
    "changes",
    [
        {"limitDollars": False},
        {"limitDollars": "0"},
        {"limitDollars": 0.01},
        {"endsAt": "2024-12-31"},
        {"scope": "member"},
        {"kind": "usage"},
        {"selector": {"models": ["other"], "includeUnknownPrice": True}},
        {"selector": {"inputPriceAtLeast": 1, "includeUnknownPrice": False}},
        {"selector": None},
    ],
)
async def test_guard_requires_permanent_all_spend_zero(api, changes):
    data, calls = api
    data[_BUDGETS][0]["rules"][0].update(changes)
    assert await go.generate_technical("review") is None
    assert all(c.method == "GET" for c in calls)


@pytest.mark.parametrize(
    ("audience", "ready"),
    [
        ({"mode": "workspace"}, True),
        ({"mode": "all-service-accounts"}, True),
        ({"mode": "everyone"}, False),
        ({"mode": "service-accounts", "serviceAccountIDs": ["other"]}, False),
        ({"mode": "service-accounts", "serviceAccountIDs": "test-service"}, False),
    ],
)
async def test_budget_must_cover_this_service(api, audience, ready):
    data, _ = api
    data[_BUDGETS][0]["audience"] = audience
    data[_BUDGETS][0]["rules"][0]["scope"] = "combined"
    assert (await go.health() == "ready") is ready


@pytest.mark.parametrize(
    ("window", "changes"),
    [
        ("rolling", {"status": "rate-limited"}),
        ("weekly", {"percent": 100}),
        ("monthly", {"percent": True}),
    ],
)
async def test_exhausted_or_unknown_allowance_blocks_submission(api, window, changes):
    data, calls = api
    data[_USAGE]["usage"][window].update(changes)
    assert await go.generate_technical("review") is None
    assert all(c.method == "GET" for c in calls)


@pytest.mark.parametrize("changes", [{"training": True}, {"zdr": False}])
async def test_privacy_cannot_be_relaxed_by_catalog_changes(api, changes):
    data, calls = api
    data[_MODELS]["data"][0]["go"].update(changes)
    assert await go.generate_technical("review") is None
    assert all(c.method == "GET" for c in calls)


@pytest.mark.parametrize(
    "usage",
    [
        {},
        {"cost": 0, "opencode": {"billing_source": "balance"}},
        {"cost": 0, "opencode": {"billing_source": "byok"}},
        {"cost": 0, "opencode": {"billing_source": "go", "estimated": True}},
        {"cost": 0.01, "opencode": {"billing_source": "go"}},
        {"cost": False, "opencode": {"billing_source": "go-plus"}},
    ],
)
async def test_discard_unconfirmed_billing_and_never_retry(api, usage):
    data, calls = api
    data[_CHAT]["usage"] = usage
    assert await go.generate_technical("review") is None
    assert sum(c.method == "POST" for c in calls) == 1


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(307, headers={"Location": "https://example.invalid"}),
        httpx.Response(429),
        httpx.ReadTimeout("synthetic"),
        httpx.Response(200, text="invalid JSON"),
    ],
)
async def test_generation_failure_does_not_retry_or_redirect(api, response):
    data, calls = api
    data[_CHAT] = response
    assert await go.generate_technical("review") is None
    assert sum(c.method == "POST" for c in calls) == 1
