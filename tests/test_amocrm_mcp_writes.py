import asyncio
import json

import pytest

from src.services.core.amocrm_mcp.client import AmoReadError, ReadOnlyAmoClient, write_allowed
from src.services.core.amocrm_mcp.server import AmoCRMReadService, build_mcp
from src.services.core.amocrm_mcp.writes import AmoCRMWriteService, audit
from src.services.core.amocrm_mcp.client import RateLimiter

ACTOR = {"actor": "mcp", "client": "test/1"}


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


def _writer(responses, hunter=None):
    amo = FakeAmo(responses)
    limiter = NoWaitLimiter()
    client = ReadOnlyAmoClient(amo, http_get=object(), limiter=limiter,
                               http_write=lambda method: method)
    log = []
    w = AmoCRMWriteService(client, hunter_factory=(lambda: hunter), audit_fn=log.append)
    return w, amo, log, limiter


def test_no_delete_and_write_allowlist():
    assert write_allowed("PATCH", "/api/v4/leads/5")
    assert write_allowed("POST", "/api/v4/leads/5/notes")
    assert not write_allowed("DELETE", "/api/v4/leads/5")
    assert not write_allowed("POST", "/api/v4/leads")  # new leads only via HunterWriter
    assert not write_allowed("PATCH", "/api/v4/leads")  # no bulk patch


def test_update_lead_sends_only_given_fields_and_audits():
    w, amo, log, _ = _writer([FakeResponse(200, {"id": 5, "updated_at": 1})])
    out = asyncio.run(w.update_lead(ACTOR, 5, status_id=70, price=1000, add_tags=["vip"]))
    method, url, kwargs = amo.calls[0]
    assert method == "PATCH" and url.endswith("/api/v4/leads/5")
    assert kwargs["json"] == {"status_id": 70, "price": 1000, "tags_to_add": [{"name": "vip"}]}
    assert out["lead_id"] == 5
    assert log[0]["tool"] == "update_lead" and log[0]["ok"] and log[0]["client"] == "test/1"


def test_failed_write_is_audited():
    w, _, log, _ = _writer([FakeResponse(400, {"title": "Bad"})])
    with pytest.raises(AmoReadError):
        asyncio.run(w.add_note(ACTOR, "leads", 5, "salom"))
    assert log[0]["ok"] is False and "rejected" in log[0]["error"]


def test_post_is_not_retried_on_5xx_but_patch_is():
    w, amo, _, _ = _writer([FakeResponse(502), FakeResponse(200, {})])
    with pytest.raises(AmoReadError):
        asyncio.run(w.add_note(ACTOR, "leads", 5, "x"))
    assert len(amo.calls) == 1
    w2, amo2, _, _ = _writer([FakeResponse(502), FakeResponse(200, {"id": 9})])
    asyncio.run(w2.complete_task(ACTOR, 9, "done"))
    assert len(amo2.calls) == 2


def test_post_retried_on_429():
    w, amo, _, limiter = _writer([
        FakeResponse(429, headers={"Retry-After": "3"}),
        FakeResponse(200, {"_embedded": {"tasks": [{"id": 77}]}}),
    ])
    out = asyncio.run(w.add_task(ACTOR, 5, "qo'ng'iroq", 4_000_000_000))
    assert out == {"task_id": 77} and limiter.cooldowns == [3.0]


def test_task_in_past_refused():
    w, amo, log, _ = _writer([])
    with pytest.raises(AmoReadError):
        asyncio.run(w.add_task(ACTOR, 5, "x", 1000))
    assert amo.calls == []


def test_create_lead_goes_through_hunter():
    from src.services.core.leads.hunter import WriteResult

    seen = []

    class Hunter:
        async def submit(self, candidate):
            seen.append(candidate)
            return WriteResult(True, "duplicate", 42)

    w, amo, log, _ = _writer([], hunter=Hunter())
    out = asyncio.run(w.create_lead(ACTOR, "LUNA", phone="+998901234567", note="Claude"))
    assert seen[0].source == "claude_mcp" and seen[0].kind == "inbound"
    assert out["lead_id"] == 42 and out["state"] == "duplicate" and "hint" in out
    assert amo.calls == []  # no direct amoCRM write
    assert log[0]["tool"] == "create_lead"


def test_create_contact_reuses_existing_phone():
    existing = {"_embedded": {"contacts": [{"id": 3, "custom_fields_values": [
        {"field_code": "PHONE", "values": [{"value": "+998901234567"}]}]}]}}
    w, amo, _, _ = _writer([FakeResponse(200, existing)])
    out = asyncio.run(w.create_contact(ACTOR, "Ali", phone="+998901234567"))
    assert out == {"created": False, "contact_id": 3,
                   "hint": "contact with this phone already exists"}
    assert len(amo.calls) == 1  # only the lookup GET


def test_audit_appends_jsonl(tmp_path):
    p = tmp_path / "a.jsonl"
    audit({"tool": "x"}, str(p))
    audit({"tool": "y"}, str(p))
    lines = [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines()]
    assert [l["tool"] for l in lines] == ["x", "y"] and all("ts" in l for l in lines)


def test_write_tools_registered_and_no_delete():
    w, _, _, _ = _writer([])
    mcp = build_mcp(AmoCRMReadService(w.client), w)
    names = {t.name for t in asyncio.run(mcp.list_tools())}
    assert {"create_lead", "update_lead", "create_contact", "update_contact", "add_note",
            "add_task", "complete_task", "set_lead_seller"} <= names
    assert not any("delete" in n for n in names)


def test_update_lead_remove_tags_and_enum_field():
    w, amo, log, _ = _writer([FakeResponse(200, {"id": 5, "updated_at": 1})])
    asyncio.run(w.update_lead(ACTOR, 5, custom_fields={1559389: {"enum_id": 1390509}},
                              add_tags=["Tetamura"], remove_tags=["Sigmona"]))
    body = amo.calls[0][2]["json"]
    assert body["custom_fields_values"] == [{"field_id": 1559389,
                                             "values": [{"enum_id": 1390509}]}]
    assert body["tags_to_add"] == [{"name": "Tetamura"}]
    assert body["tags_to_delete"] == [{"name": "Sigmona"}]
    assert log[0]["ok"] is True

