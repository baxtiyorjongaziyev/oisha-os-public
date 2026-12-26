"""Opening a client as an amoCRM deal, with a synthetic amoCRM."""
from __future__ import annotations

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api import security
from src.api.crm import lead_create as crm_lead_create
from src.api.rbac import Permission, Principal, Role, require_permissions
from src.services.core.crm import seller_field
from src.api.routes.state import api_state
from src.services.core.crm.amocrm_pipeline_config import (
    SALES_NEW_STATUS_ID,
    SALES_PIPELINE_ID,
)

SELLER_ENUM = 1390509
OTHER_ENUM = 1390507


def _owned(enum_id):
    return [{"field_id": seller_field.SELLER_FIELD_ID, "values": [{"value": "x", "enum_id": enum_id}]}]


class FakeAmo:
    def __init__(self):
        self.created = []
        self.notes = []
        self.note_result = {"_embedded": {"notes": [{"id": 123}]}}
        self.leads = {
            5: {"id": 5, "pipeline_id": SALES_PIPELINE_ID, "custom_fields_values": _owned(SELLER_ENUM)},
            6: {"id": 6, "pipeline_id": SALES_PIPELINE_ID, "custom_fields_values": _owned(OTHER_ENUM)},
            7: {"id": 7, "pipeline_id": 1, "custom_fields_values": _owned(SELLER_ENUM)},
            8: {"id": 8, "pipeline_id": SALES_PIPELINE_ID},
        }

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

    @app.post("/leads")
    async def post(body: crm_lead_create.NewLead,
                   principal: Principal = require_permissions(Permission.LEAD_WRITE)):
        return await crm_lead_create.create_lead(body, principal)

    return TestClient(app)


def test_viewer_cannot_write(monkeypatch, amo):
    r = _client(monkeypatch, Role.VIEWER).post(
        "/leads", json={"name": "A", "phone": "+998901234567"}
    )
    assert r.status_code == 403
    assert amo.created == []


def test_create_lead_goes_to_sales_new(monkeypatch, amo):
    r = _client(monkeypatch).post(
        "/leads",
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
        "/leads", json={"name": "Ali", "phone": "+998901234567"}
    )
    assert amo.created[0]["custom_fields"] is None


def test_create_lead_strips_spreadsheet_dot_zero_and_preserves_foreign(monkeypatch, amo):
    r1 = _client(monkeypatch).post(
        "/leads",
        json={"name": "Ali", "phone": "998901234567.0"},
    )
    assert r1.status_code == 200
    assert amo.created[0]["phone"] == "+998901234567"

    r2 = _client(monkeypatch).post(
        "/leads",
        json={"name": "Ivan", "phone": "861 234 56 78"},
    )
    assert r2.status_code == 200
    assert amo.created[1]["phone"] == "8612345678"


def test_create_lead_reports_lost_note(monkeypatch, amo):
    amo.note_result = False
    r = _client(monkeypatch).post(
        "/leads", json={"name": "Ali", "phone": "+998901234567"}
    )
    assert r.json()["note_saved"] is False


@pytest.mark.parametrize(
    "payload",
    [{"name": "A", "phone": "abcdefgh"}, {"name": "A", "phone": "1 2 3 4"}, {"name": "  ", "phone": "+998901234567"}],
)
def test_create_lead_rejects_bad_input(monkeypatch, amo, payload):
    r = _client(monkeypatch).post("/leads", json=payload)
    assert r.status_code == 422
    assert amo.created == []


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
        "/leads", json={"name": "Synthetic", "phone": "+998000000001"}
    )
    assert result.status_code == 404
    assert "lead_id" not in result.json()
    assert amo.notes == []


def test_manual_duplicate_confirmation_requires_boolean(monkeypatch, amo):
    result = _client(monkeypatch).post(
        "/leads",
        json={"name": "Synthetic", "phone": "+998000000001", "confirm_separate": "true"},
    )
    assert result.status_code == 422
    assert not amo.created


def test_replayed_customer_does_not_append_another_note(monkeypatch, amo):
    from unittest.mock import AsyncMock
    from src.services.core.crm.parallel.intake import ManualIntakeReplay
    amo.create_lead = AsyncMock(side_effect=ManualIntakeReplay)
    result = _client(monkeypatch).post(
        "/leads",
        json={"name": "Synthetic", "phone": "+998000000001", "confirm_separate": True},
    )
    assert result.status_code == 409
    assert "lead_id" not in result.json()
    assert amo.notes == []


def test_note_is_signed_by_the_person_who_added_the_client(monkeypatch, amo):
    _client(monkeypatch).post("/leads", json={"name": "Ali", "phone": "+998901234567"})
    assert amo.notes[0][1].startswith("[Oddiy CRM, seller 42] ")


def test_account_without_a_seller_option_cannot_create(monkeypatch, amo):
    reply = _client(monkeypatch, subject="999").post(
        "/leads", json={"name": "Ali", "phone": "+998901234567"})
    assert reply.status_code == 403
    assert amo.created == []


def test_two_accounts_on_one_seller_option_fail_closed(monkeypatch, amo):
    monkeypatch.setenv("OISHA_CRM_SELLER_ENUM_MAP_JSON", json.dumps({"42": SELLER_ENUM, "43": SELLER_ENUM}))
    reply = _client(monkeypatch).post("/leads", json={"name": "Ali", "phone": "+998901234567"})
    assert reply.status_code == 403
    assert amo.created == []
