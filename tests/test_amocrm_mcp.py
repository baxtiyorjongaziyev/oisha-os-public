import asyncio

import pytest

from src.services.core.amocrm_mcp.client import (
    AmoReadError,
    RateLimiter,
    ReadOnlyAmoClient,
    path_allowed,
)
from src.services.core.amocrm_mcp.server import AmoCRMReadService, BearerAuth

SECRET = "s" * 40


class FakeResponse:
    def __init__(self, status, payload=None, headers=None):
        self.status_code = status
        self._payload = payload or {}
        self.headers = headers or {}

    def json(self):
        return self._payload


class FakeAmo:
    base_url = "https://jonbranding.amocrm.ru"

    def __init__(self, responses, refresh_ok=True):
        self.responses = list(responses)
        self.calls = []
        self.refresh_ok = refresh_ok
        self.refreshed = 0

    def is_auth_blocked(self):
        return False

    def refresh_token(self):
        self.refreshed += 1
        return self.refresh_ok

    async def _request_with_auth(self, fn, url, **kwargs):
        self.calls.append((fn, url, kwargs))
        return self.responses.pop(0)


class NoWaitLimiter(RateLimiter):
    def __init__(self):
        super().__init__(0.0)
        self.cooldowns = []

    def cooldown(self, seconds):
        self.cooldowns.append(seconds)

    async def wait(self):
        return None


def _client(responses, **kw):
    amo = FakeAmo(responses, **kw)
    limiter = NoWaitLimiter()
    return ReadOnlyAmoClient(amo, http_get=object(), limiter=limiter), amo, limiter


def test_allowlist_is_read_paths_only():
    assert path_allowed("/api/v4/leads")
    assert path_allowed("/api/v4/leads/12/notes")
    assert path_allowed("/api/v4/leads/unsorted")
    assert not path_allowed("/api/v4/leads/unsorted/abc/accept")
    assert not path_allowed("/api/v4/leads/12/link")
    assert not path_allowed("/oauth2/access_token")
    assert not path_allowed("/api/v4/leads/../account")


def test_disallowed_path_never_hits_network():
    client, amo, _ = _client([])
    with pytest.raises(AmoReadError):
        asyncio.run(client.get("/api/v4/account"))
    assert amo.calls == []


def test_429_honours_retry_after_then_succeeds():
    client, amo, limiter = _client([
        FakeResponse(429, headers={"Retry-After": "5"}),
        FakeResponse(200, {"ok": 1}),
    ])
    assert asyncio.run(client.get("/api/v4/leads")) == {"ok": 1}
    assert limiter.cooldowns == [5.0]
    assert len(amo.calls) == 2


def test_429_gives_up_after_retries():
    client, amo, limiter = _client([FakeResponse(429)] * 4)
    with pytest.raises(AmoReadError, match="429"):
        asyncio.run(client.get("/api/v4/leads"))
    assert len(amo.calls) == 4
    assert limiter.cooldowns == [2.0, 4.0, 8.0]


def test_401_refreshes_once():
    client, amo, _ = _client([FakeResponse(401), FakeResponse(200, {"a": 1})])
    assert asyncio.run(client.get("/api/v4/tasks")) == {"a": 1}
    assert amo.refreshed == 1


def test_rate_limiter_spaces_calls():
    clock = [0.0]
    slept = []

    async def fake_sleep(s):
        slept.append(s)
        clock[0] += s

    lim = RateLimiter(0.5, clock=lambda: clock[0], sleep=fake_sleep)

    async def run():
        for _ in range(3):
            await lim.wait()

    asyncio.run(run())
    assert slept == [0.5, 0.5]


def test_search_leads_maps_pipeline_and_status_names():
    pipelines = {"_embedded": {"pipelines": [{"id": 7, "name": "Sotuv", "_embedded": {
        "statuses": [{"id": 70, "name": "Yangi"}]}}]}}
    leads = {"_embedded": {"leads": [{"id": 1, "name": "LUNA", "pipeline_id": 7, "status_id": 70,
                                      "_embedded": {"contacts": [{"id": 9}]}}]}}
    client, amo, _ = _client([FakeResponse(200, leads), FakeResponse(200, pipelines)])
    svc = AmoCRMReadService(client)
    out = asyncio.run(svc.search_leads("LUNA"))
    assert out[0]["pipeline"] == "Sotuv" and out[0]["status"] == "Yangi"
    assert out[0]["contact_ids"] == [9]
    assert ("query", "LUNA") in amo.calls[0][2]["params"]


def test_phone_lookup_uses_last_nine_digits():
    client, amo, _ = _client([FakeResponse(200, {"_embedded": {"contacts": []}})])
    asyncio.run(AmoCRMReadService(client).find_contact_by_phone("+998 90 123-45-67"))
    assert amo.calls[0][2]["params"]["query"] == "901234567"


async def _call(app, path, headers=()):
    sent = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(msg):
        sent.append(msg)

    await app({"type": "http", "path": path, "headers": list(headers)}, receive, send)
    return sent


def _inner():
    seen = []

    async def app(scope, receive, send):
        seen.append(scope["path"])
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    return app, seen


def test_bearer_auth_rejects_missing_and_wrong_secret():
    inner, seen = _inner()
    guard = BearerAuth(inner, SECRET)
    assert asyncio.run(_call(guard, "/mcp"))[0]["status"] == 401
    bad = [(b"authorization", b"Bearer " + b"x" * 40)]
    assert asyncio.run(_call(guard, "/mcp", bad))[0]["status"] == 401
    assert asyncio.run(_call(guard, "/k/" + "x" * 40 + "/mcp"))[0]["status"] == 401
    assert seen == []


def test_bearer_auth_accepts_header_and_path_secret():
    inner, seen = _inner()
    guard = BearerAuth(inner, SECRET)
    ok = [(b"authorization", ("Bearer " + SECRET).encode())]
    assert asyncio.run(_call(guard, "/mcp", ok))[0]["status"] == 200
    assert asyncio.run(_call(guard, f"/k/{SECRET}/mcp"))[0]["status"] == 200
    assert seen == ["/mcp", "/mcp"]


def test_short_secret_refused():
    with pytest.raises(RuntimeError):
        BearerAuth(lambda *a: None, "short")


def test_mcp_exposes_only_read_tools():
    from src.services.core.amocrm_mcp.server import build_mcp

    client, _, _ = _client([])
    mcp = build_mcp(AmoCRMReadService(client))
    names = {t.name for t in asyncio.run(mcp.list_tools())}
    assert names == {"list_pipelines", "search_leads", "get_lead", "find_contact_by_phone",
                     "get_lead_notes", "get_lead_tasks", "count_leads", "analyze_leads",
                     "list_leads_by_seller", "list_users", "list_lead_fields", "list_unsorted"}


def test_network_error_is_retried():
    import requests

    class Flaky(FakeAmo):
        async def _request_with_auth(self, fn, url, **kwargs):
            self.calls.append(url)
            if len(self.calls) == 1:
                raise requests.ConnectionError("boom")
            return FakeResponse(200, {"ok": 1})

    amo = Flaky([])
    client = ReadOnlyAmoClient(amo, http_get=object(), limiter=NoWaitLimiter())
    assert asyncio.run(client.get("/api/v4/leads")) == {"ok": 1}
    assert len(amo.calls) == 2


def test_status_without_pipeline_resolves_pipeline():
    pipelines = {"_embedded": {"pipelines": [{"id": 7, "name": "Sotuv", "_embedded": {
        "statuses": [{"id": 70, "name": "Yangi"}]}}]}}
    client, amo, _ = _client([FakeResponse(200, pipelines), FakeResponse(200, {})])
    asyncio.run(AmoCRMReadService(client).search_leads(status_id=70))
    params = amo.calls[1][2]["params"]
    assert ("filter[statuses][0][pipeline_id]", 7) in params
    assert ("filter[statuses][0][status_id]", 70) in params


def test_phone_lookup_drops_non_matching_contacts():
    def contact(cid, phone):
        return {"id": cid, "custom_fields_values": [
            {"field_code": "PHONE", "values": [{"value": phone}]}]}
    payload = {"_embedded": {"contacts": [contact(1, "+998901234567"), contact(2, "+998711112233")]}}
    client, _, _ = _client([FakeResponse(200, payload)])
    out = asyncio.run(AmoCRMReadService(client).find_contact_by_phone("901234567"))
    assert [c["id"] for c in out] == [1]


def test_rate_limiter_rechecks_cooldown_after_sleep():
    clock = [0.0]
    lim = None

    async def fake_sleep(s):
        clock[0] += s
        if clock[0] < 1.5:
            lim.cooldown(2.0)  # another caller hit 429 while we slept

    lim = RateLimiter(0.0, clock=lambda: clock[0], sleep=fake_sleep)
    lim.cooldown(1.0)
    asyncio.run(lim.wait())
    assert clock[0] >= 3.0


# --- count_leads -----------------------------------------------------------

import time as _time


class FakeReadClient:
    def __init__(self, pages):
        self.pages = list(pages)
        self.calls = []

    async def get(self, path, params=None):
        self.calls.append((path, params))
        if path == "/api/v4/leads/pipelines":
            return {"_embedded": {"pipelines": [{"id": 1, "name": "Sotuv", "_embedded": {
                "statuses": [{"id": 10, "name": "Yangi"}, {"id": 142, "name": "Won"}]}}]}}
        return self.pages.pop(0) if self.pages else {}


def _lead(i, status=10, price=100, seller=None, tags=(), age_days=0):
    lead = {"id": i, "pipeline_id": 1, "status_id": status, "price": price,
            "updated_at": int(_time.time()) - age_days * 86400,
            "_embedded": {"tags": [{"name": t} for t in tags]}}
    if seller:
        lead["custom_fields_values"] = [{"field_name": "Sotuvchi", "values": [{"value": seller}]}]
    return lead


def test_count_leads_paginates_and_groups_by_seller():
    first = [_lead(i, seller="Tetamura") for i in range(249)] + [_lead(999, tags=["omeganzerin"])]
    second = [_lead(1000, seller="Omeganzerin", status=142, price=50),
              _lead(1001, age_days=20), _lead(1002, tags=["random"])]
    fake = FakeReadClient([{"_embedded": {"leads": first}}, {"_embedded": {"leads": second}}])
    svc = AmoCRMReadService(fake)
    res = asyncio.run(svc.count_leads(pipeline_id=1, group_by="seller"))
    pages = [dict(p)["page"] for path, p in fake.calls if path == "/api/v4/leads"]
    assert pages == [1, 2]
    assert dict(fake.calls[0][1])["limit"] == 250 and dict(fake.calls[0][1])["with"] == "tags"
    assert res["total"]["count"] == 253 and res["truncated"] is False
    g = res["groups"]
    assert g["Tetamura"]["count"] == 249
    assert g["Omeganzerin"] == {"count": 2, "open": 1, "price_sum": 150, "stale_14d": 0}
    assert g["belgilanmagan"]["count"] == 2 and g["belgilanmagan"]["stale_14d"] == 1
    assert "leads" not in res


def test_count_leads_cached_and_groups_by_status():
    fake = FakeReadClient([{"_embedded": {"leads": [_lead(1), _lead(2, status=142)]}}])
    svc = AmoCRMReadService(fake)
    res = asyncio.run(svc.count_leads(pipeline_id=1, group_by="status"))
    assert res["groups"]["Yangi"]["count"] == 1 and res["groups"]["Won"]["open"] == 0
    n = len(fake.calls)
    assert asyncio.run(svc.count_leads(pipeline_id=1, group_by="status")) == res
    assert len(fake.calls) == n


def test_count_leads_rejects_bad_group_by():
    with pytest.raises(AmoReadError):
        asyncio.run(AmoCRMReadService(FakeReadClient([])).count_leads(group_by="x"))


def test_list_unsorted_returns_source_and_filters_category():
    page = {"_embedded": {"unsorted": [{
        "uid": "u1", "category": "chats", "source_name": "Instagram", "source_uid": "s1",
        "created_at": 1765440000,
        "metadata": {"client": {"name": "Ali"}, "origin": "instagram"},
        "_embedded": {"leads": [{"id": 5}], "contacts": [{"id": 7}]},
    }]}}
    fake = FakeReadClient([page])
    res = asyncio.run(AmoCRMReadService(fake).list_unsorted("Chats", 500))
    path, params = fake.calls[0]
    assert path == "/api/v4/leads/unsorted"
    assert dict(params)["limit"] == 250 and dict(params)["filter[category][]"] == "chats"
    assert res == [{"uid": "u1", "category": "chats", "source_name": "Instagram", "source_uid": "s1",
                    "origin": "instagram", "from": "Ali", "created_at": "2025-12-11 13:00",
                    "lead_ids": [5], "contact_ids": [7]}]


def test_list_unsorted_rejects_unknown_category():
    with pytest.raises(AmoReadError):
        asyncio.run(AmoCRMReadService(FakeReadClient([])).list_unsorted("instagram"))


def test_retry_after_parses_http_date():
    from datetime import datetime, timedelta, timezone
    from email.utils import format_datetime
    from src.services.core.amocrm_mcp.client import _retry_after

    future = format_datetime(datetime.now(timezone.utc) + timedelta(seconds=12))
    delay = _retry_after(FakeResponse(429, headers={"Retry-After": future}), 2.0)
    assert 8.0 <= delay <= 15.0


def test_get_lead_tasks_paginates():
    page1 = {"_embedded": {"tasks": [{"id": i, "text": f"t{i}"} for i in range(50)]}}
    page2 = {"_embedded": {"tasks": [{"id": 50, "text": "t50"}]}}
    client, amo, _ = _client([FakeResponse(200, page1), FakeResponse(200, page2)])
    tasks = asyncio.run(AmoCRMReadService(client).get_lead_tasks(123))
    assert len(tasks) == 51
    assert amo.calls[0][2]["params"]["page"] == 1
    assert amo.calls[1][2]["params"]["page"] == 2
