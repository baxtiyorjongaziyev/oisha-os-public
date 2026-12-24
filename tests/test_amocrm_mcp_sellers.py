import asyncio
import time

import pytest

from src.services.core.amocrm_mcp.client import AmoReadError, path_allowed, write_allowed
from src.services.core.amocrm_mcp.sellers import (
    UNASSIGNED, list_lead_fields, list_leads_by_seller, list_users, seller_resolver, set_seller,
)
from src.services.core.amocrm_mcp.server import AmoCRMReadService
from src.services.core.amocrm_mcp.writes import AmoCRMWriteService

ACTOR = {"actor": "mcp"}


def _lead(i, status=10, seller=None, tags=(), age_days=0):
    lead = {"id": i, "name": f"L{i}", "pipeline_id": 1, "status_id": status,
            "updated_at": int(time.time()) - age_days * 86400,
            "_embedded": {"tags": [{"name": t} for t in tags]}}
    if seller:
        lead["custom_fields_values"] = [{"field_name": "Sotuvchi", "values": [{"value": seller}]}]
    return lead


class FakeClient:
    def __init__(self, leads=(), extra=None):
        self.leads = list(leads)
        self.extra = extra or {}
        self.calls = []

    async def get(self, path, params=None):
        self.calls.append((path, params))
        if path == "/api/v4/leads/pipelines":
            return {"_embedded": {"pipelines": [{"id": 1, "name": "Sotuv", "_embedded": {
                "statuses": [{"id": 10, "name": "Yangi"}, {"id": 142, "name": "Won"}]}}]}}
        if path == "/api/v4/leads":
            return {"_embedded": {"leads": self.leads}}
        return self.extra[path]


def test_tag_only_seller_is_recognised_without_field_values():
    # Tags carry the seller name and no lead has the field: must not be "belgilanmagan".
    leads = [_lead(1, tags=["Tetamura"]), _lead(2, tags=["sigmon"]), _lead(3, tags=["vip"])]
    seller_of = seller_resolver(leads)
    assert [seller_of(l) for l in leads] == ["Tetamura", "Sigmona", UNASSIGNED]


def test_field_wins_over_tag_and_unknown_field_value_kept():
    leads = [_lead(1, seller="Omeganzerin", tags=["Tetamura"]), _lead(2, seller="Ali"),
             _lead(3, tags=["ali"])]
    seller_of = seller_resolver(leads)
    assert [seller_of(l) for l in leads] == ["Omeganzerin", "Ali", "Ali"]


def test_list_leads_by_seller_unassigned_open_oldest_first():
    leads = [_lead(1, tags=["Tetamura"]), _lead(2, age_days=20), _lead(3, age_days=1),
             _lead(4, status=142)]
    svc = AmoCRMReadService(FakeClient(leads))
    res = asyncio.run(list_leads_by_seller(svc, "belgilanmagan", pipeline_id=1))
    assert res["matched"] == 2 and [l["id"] for l in res["leads"]] == [2, 3]
    assert res["leads"][0]["stale_14d"] is True and res["leads"][0]["status"] == "Yangi"
    res = asyncio.run(list_leads_by_seller(svc, "tetamura", pipeline_id=1, limit=1))
    assert res["matched"] == 1 and res["leads"][0]["id"] == 1


def test_users_and_fields_are_read_paths():
    assert path_allowed("/api/v4/users") and path_allowed("/api/v4/leads/custom_fields")
    client = FakeClient(extra={
        "/api/v4/users": {"_embedded": {"users": [{"id": 7, "name": "Tetamura", "email": "x"}]}},
        "/api/v4/leads/custom_fields": {"_embedded": {"custom_fields": [
            {"id": 1559389, "name": "Sotuvchi", "type": "select",
             "enums": [{"id": 1390509, "value": "Tetamura"}]},
            {"id": 5, "name": "Izoh", "type": "text", "enums": None}]}},
    })
    assert asyncio.run(list_users(client)) == [{"id": 7, "name": "Tetamura"}]
    fields = asyncio.run(list_lead_fields(client))
    assert fields[0]["enums"] == [{"id": 1390509, "value": "Tetamura"}]
    assert fields[1]["enums"] is None


class RecordingWriter(AmoCRMWriteService):
    def __init__(self, client):
        super().__init__(client, audit_fn=lambda e: None)
        self.updates = []

    async def update_lead(self, actor, lead_id, **kw):
        self.updates.append((lead_id, kw))
        return {"lead_id": lead_id}


def test_set_seller_sets_enum_adds_tag_and_drops_other_seller_tags():
    lead = {"id": 9, "_embedded": {"tags": [{"name": "Sigmon"}, {"name": "vip"}]}}
    w = RecordingWriter(FakeClient(extra={"/api/v4/leads/9": lead}))
    asyncio.run(set_seller(w, ACTOR, 9, "tetamura"))
    lead_id, kw = w.updates[0]
    assert lead_id == 9
    assert kw["custom_fields"] == {1559389: {"enum_id": 1390509}}
    assert kw["add_tags"] == ["Tetamura"] and kw["remove_tags"] == ["Sigmon"]


def test_set_seller_rejects_unknown_name():
    w = RecordingWriter(FakeClient())
    with pytest.raises(AmoReadError):
        asyncio.run(set_seller(w, ACTOR, 9, "Begona"))
    assert w.updates == []


def test_still_no_delete_path():
    assert not write_allowed("DELETE", "/api/v4/leads/9")
    assert not write_allowed("PATCH", "/api/v4/leads")
