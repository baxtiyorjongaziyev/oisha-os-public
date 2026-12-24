"""Oddiy CRM web sahifasi va API — synthetic amoCRM fake bilan."""
from __future__ import annotations

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api import security
from src.api.rbac import Principal, Role
from src.api.routes import simple_crm
from src.services.core.crm import seller_field
from src.api.routes.state import api_state
from src.services.core.crm.amocrm_pipeline_config import (
    SALES_NEW_STATUS_ID,
    SALES_PIPELINE_ID,
    STATUS_WON,
)

SELLER_ENUM = 1390509
OTHER_ENUM = 1390507


def _owned(enum_id):
    return [{"field_id": seller_field.SELLER_FIELD_ID, "values": [{"value": "x", "enum_id": enum_id}]}]


class FakeResponse:
    def __init__(self, status_code, payload=None):
        self.status_code = status_code
        self._payload = payload or {}

    def json(self):
        return self._payload


class FakeAmo:
    base_url = "https://example.amocrm.ru"
    access_token = "t"

    def __init__(self):
        self.created = []
        self.notes = []
        self.status_updates = []
        self.lead_queries = []
        self.note_result = {"_embedded": {"notes": [{"id": 123}]}}
        self.leads_status = 200
        self.leads = {
            5: {"id": 5, "pipeline_id": SALES_PIPELINE_ID, "custom_fields_values": _owned(SELLER_ENUM)},
            6: {"id": 6, "pipeline_id": SALES_PIPELINE_ID, "custom_fields_values": _owned(OTHER_ENUM)},
            7: {"id": 7, "pipeline_id": 1, "custom_fields_values": _owned(SELLER_ENUM)},
            8: {"id": 8, "pipeline_id": SALES_PIPELINE_ID},
        }

    async def _request_with_auth(self, method, url, params=None, timeout=None):
        self.lead_queries.append(params)
        if self.leads_status != 200:
            return FakeResponse(self.leads_status)
        if params["filter[statuses][0][status_id]"] == SALES_NEW_STATUS_ID:
            return FakeResponse(
                200,
                {"_embedded": {"leads": [
                    {"id": 1, "name": "Ali", "custom_fields_values": _owned(SELLER_ENUM)},
                    {"id": 2, "name": "Vali", "custom_fields_values": _owned(OTHER_ENUM)},
                    {"id": 3, "name": "Egasiz"},
                    {"name": "no id"},
                ]}},
            )
        return FakeResponse(204)

    async def get_lead(self, lead_id):
        return self.leads.get(lead_id)

    async def create_lead(self, **kwargs):
        self.created.append(kwargs)
        self.leads[77] = {"id": 77, "pipeline_id": kwargs["pipeline_id"],
                          "custom_fields_values": kwargs["custom_fields"]}
        return 77

    def add_lead_note(self, lead_id, text):
        self.notes.append((lead_id, text))
        return self.note_result

    async def update_lead_status(self, lead_id, status_id, pipeline_id=None):
        self.status_updates.append((lead_id, status_id, pipeline_id))
        return True


@pytest.fixture
def amo(monkeypatch):
    fake = FakeAmo()
    monkeypatch.setattr(api_state, "amocrm_instance", fake, raising=False)
    monkeypatch.setenv("OISHA_CRM_SELLER_ENUM_MAP_JSON", json.dumps({"42": SELLER_ENUM}))
    return fake


def _client(monkeypatch, role=Role.SELLER, subject="42"):
    principal = None if role is None else Principal(subject, role, "session")
    monkeypatch.setattr(security, "authorize_connection", lambda conn: principal)
    app = FastAPI()
    app.include_router(simple_crm.router)
    return TestClient(app)


def test_page_redirects_without_cookie(monkeypatch):
    r = _client(monkeypatch).get("/api/simple-crm/", follow_redirects=False)
    assert r.status_code in (302, 307)
    assert "/api/auth/telegram/login" in r.headers["location"]


def test_page_served_with_cookie(monkeypatch):
    c = _client(monkeypatch)
    c.cookies.set("oisha_token", "x")
    r = c.get("/api/simple-crm/")
    assert r.status_code == 200
    assert "Yangi mijoz" in r.text


def test_api_requires_auth(monkeypatch, amo):
    assert _client(monkeypatch, None).get("/api/simple-crm/board").status_code == 401


def test_viewer_cannot_write(monkeypatch, amo):
    r = _client(monkeypatch, Role.VIEWER).post(
        "/api/simple-crm/leads", json={"name": "A", "phone": "+998901234567"}
    )
    assert r.status_code == 403
    assert amo.created == []


def test_board_groups_by_stage_for_owner(monkeypatch, amo):
    d = _client(monkeypatch, Role.OWNER).get("/api/simple-crm/board").json()
    assert [l["id"] for l in d["columns"][0]["leads"]] == [1, 2, 3]
    assert d["columns"][1]["leads"] == []
    assert {c["key"] for c in d["columns"]}.isdisjoint({"won", "lost"})


def test_board_scoped_to_seller(monkeypatch, amo):
    d = _client(monkeypatch).get("/api/simple-crm/board").json()
    assert d["columns"][0]["leads"] == [{"id": 1, "name": "Ali"}]
    assert all("filter[responsible_user_id]" not in q for q in amo.lead_queries)


def test_unmapped_seller_fails_closed(monkeypatch, amo):
    r = _client(monkeypatch, subject="999").get("/api/simple-crm/board")
    assert r.status_code == 403
    assert amo.lead_queries == []


def test_board_reports_amocrm_failure(monkeypatch, amo):
    amo.leads_status = 401
    assert _client(monkeypatch).get("/api/simple-crm/board").status_code == 502


def test_create_lead_goes_to_sales_new(monkeypatch, amo):
    r = _client(monkeypatch).post(
        "/api/simple-crm/leads",
        json={"name": " Ali ", "phone": "+998 90 123-45-67", "note": "logo kerak"},
    )
    assert r.json() == {"ok": True, "lead_id": 77, "note_saved": True}
    assert amo.created[0]["pipeline_id"] == SALES_PIPELINE_ID
    assert amo.created[0]["status_id"] == SALES_NEW_STATUS_ID
    assert amo.created[0]["name"] == "Ali"
    assert amo.created[0]["phone"] == "+998901234567"
    assert amo.created[0]["custom_fields"] == [
        {"field_id": seller_field.SELLER_FIELD_ID, "values": [{"enum_id": SELLER_ENUM}]}
    ]
    assert "logo kerak" in amo.notes[0][1]


def test_owner_created_lead_has_no_seller(monkeypatch, amo):
    _client(monkeypatch, Role.OWNER).post(
        "/api/simple-crm/leads", json={"name": "Ali", "phone": "+998901234567"}
    )
    assert amo.created[0]["custom_fields"] is None


def test_create_lead_strips_spreadsheet_dot_zero_and_preserves_foreign(monkeypatch, amo):
    r1 = _client(monkeypatch).post(
        "/api/simple-crm/leads",
        json={"name": "Ali", "phone": "998901234567.0"},
    )
    assert r1.status_code == 200
    assert amo.created[0]["phone"] == "+998901234567"

    r2 = _client(monkeypatch).post(
        "/api/simple-crm/leads",
        json={"name": "Ivan", "phone": "861 234 56 78"},
    )
    assert r2.status_code == 200
    assert amo.created[1]["phone"] == "8612345678"


def test_create_lead_reports_lost_note(monkeypatch, amo):
    amo.note_result = False
    r = _client(monkeypatch).post(
        "/api/simple-crm/leads", json={"name": "Ali", "phone": "+998901234567"}
    )
    assert r.json()["note_saved"] is False


@pytest.mark.parametrize(
    "payload",
    [{"name": "A", "phone": "abcdefgh"}, {"name": "A", "phone": "1 2 3 4"}, {"name": "  ", "phone": "+998901234567"}],
)
def test_create_lead_rejects_bad_input(monkeypatch, amo, payload):
    r = _client(monkeypatch).post("/api/simple-crm/leads", json=payload)
    assert r.status_code == 422
    assert amo.created == []


def test_call_logs_note(monkeypatch, amo):
    r = _client(monkeypatch).post("/api/simple-crm/leads/5/call", json={"result": "no_answer"})
    assert r.status_code == 200
    assert amo.notes == [(5, "[Oddiy CRM, seller 42] Qo'ng'iroq: Javob bermadi.")]


def test_call_failure_is_reported(monkeypatch, amo):
    amo.note_result = False
    r = _client(monkeypatch).post("/api/simple-crm/leads/5/call", json={"result": "talked"})
    assert r.status_code == 502


def test_unknown_call_result_rejected(monkeypatch, amo):
    r = _client(monkeypatch).post("/api/simple-crm/leads/5/call", json={"result": "x"})
    assert r.status_code == 422


@pytest.mark.parametrize("lead_id", [6, 7, 8, 404])
def test_seller_cannot_touch_foreign_or_other_pipeline_lead(monkeypatch, amo, lead_id):
    c = _client(monkeypatch)
    assert c.post(f"/api/simple-crm/leads/{lead_id}/call", json={"result": "talked"}).status_code == 404
    assert c.post(f"/api/simple-crm/leads/{lead_id}/stage", json={"stage": "won"}).status_code == 404
    assert amo.notes == [] and amo.status_updates == []


def test_owner_can_touch_any_sales_lead(monkeypatch, amo):
    r = _client(monkeypatch, Role.OWNER).post("/api/simple-crm/leads/6/stage", json={"stage": "won"})
    assert r.status_code == 200


def test_stage_change(monkeypatch, amo):
    r = _client(monkeypatch).post("/api/simple-crm/leads/5/stage", json={"stage": "won"})
    assert r.json() == {"ok": True, "note_saved": True}
    assert amo.status_updates == [(5, STATUS_WON, SALES_PIPELINE_ID)]
    assert "Sotildi" in amo.notes[0][1]


def test_unknown_stage_rejected(monkeypatch, amo):
    r = _client(monkeypatch).post("/api/simple-crm/leads/5/stage", json={"stage": "zzz"})
    assert r.status_code == 422
    assert amo.status_updates == []


def test_duplicate_enum_mapping_fails_closed(monkeypatch, amo):
    monkeypatch.setenv("OISHA_CRM_SELLER_ENUM_MAP_JSON", json.dumps({"42": SELLER_ENUM, "43": SELLER_ENUM}))
    assert _client(monkeypatch).get("/api/simple-crm/board").status_code == 403
    assert amo.lead_queries == []


def test_board_follows_next_page(monkeypatch, amo):
    pages = {
        1: {"_embedded": {"leads": [{"id": 1, "name": "A", "custom_fields_values": _owned(SELLER_ENUM)}]}, "_links": {"next": {"href": "x"}}},
        2: {"_embedded": {"leads": [{"id": 9, "name": "B", "custom_fields_values": _owned(SELLER_ENUM)}]}},
    }

    async def paged(method, url, params=None, timeout=None):
        amo.lead_queries.append(params)
        if params["filter[statuses][0][status_id]"] != SALES_NEW_STATUS_ID:
            return FakeResponse(204)
        return FakeResponse(200, pages[params["page"]])

    monkeypatch.setattr(amo, "_request_with_auth", paged)
    d = _client(monkeypatch).get("/api/simple-crm/board").json()
    assert [l["id"] for l in d["columns"][0]["leads"]] == [1, 9]


def test_bad_field_id_env_falls_back(monkeypatch):
    from src.services.core.crm import seller_field

    monkeypatch.setenv("OISHA_CRM_SELLER_FIELD_ID", "abc")
    assert seller_field._field_id() == seller_field.DEFAULT_SELLER_FIELD_ID


@pytest.mark.parametrize("change", [
    {"custom_fields_values": _owned(OTHER_ENUM)}, {"is_deleted": True}, {"id": 123}, None,
])
def test_manual_retry_never_returns_reassigned_id_or_attaches_note(monkeypatch, amo, change):
    from unittest.mock import AsyncMock
    amo.create_lead = AsyncMock(return_value=77)
    if change is not None:
        amo.leads[77] = {"id": 77, "pipeline_id": SALES_PIPELINE_ID,
                         "custom_fields_values": _owned(SELLER_ENUM), **change}
    result = _client(monkeypatch).post(
        "/api/simple-crm/leads", json={"name": "Synthetic", "phone": "+998000000001"}
    )
    assert result.status_code == 404
    assert "lead_id" not in result.json()
    assert amo.notes == []


def test_manual_duplicate_confirmation_requires_boolean(monkeypatch, amo):
    result = _client(monkeypatch).post(
        "/api/simple-crm/leads",
        json={"name": "Synthetic", "phone": "+998000000001", "confirm_separate": "true"},
    )
    assert result.status_code == 422
    assert not amo.created


def test_replayed_customer_does_not_append_another_note(monkeypatch, amo):
    from unittest.mock import AsyncMock
    from src.services.core.crm.parallel.intake import ManualIntakeReplay
    amo.create_lead = AsyncMock(side_effect=ManualIntakeReplay)
    result = _client(monkeypatch).post(
        "/api/simple-crm/leads",
        json={"name": "Synthetic", "phone": "+998000000001", "confirm_separate": True},
    )
    assert result.status_code == 409
    assert "lead_id" not in result.json()
    assert amo.notes == []
