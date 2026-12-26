"""Synthetic fixtures only; no customer data or live amoCRM calls."""
import asyncio

from src.services.core.crm.parallel.fields import lead_fields, seller_name
from src.services.core.crm.parallel.store import Store
from src.services.core.crm.seller_field import SELLER_FIELD_ID
from tests.test_parallel_crm import SQLitePool, lead


def _field(fid, name, *values, code=None):
    return {"field_id": fid, "field_name": name, "field_code": code,
            "field_type": "text", "values": [{"value": v} for v in values]}


FIELDS = [
    _field(1, "Lead manbasi", "Target"),
    _field(2, "Xizmat", "Patentlash", "Logo"),
    _field(3, "Izoh", "   "),
    _field(4, "utm_source", "instagram", code="UTM_SOURCE"),
    _field(5, "Meta Lead ID", "123"),
    _field(SELLER_FIELD_ID, "Sotuvchi", "Sigmon"),
    {"field_id": 6, "field_name": "Buzuq", "values": "not-a-list"},
    "not-a-dict",
]


def test_fields_split_main_and_tracking_and_skip_empty():
    result = lead_fields({"custom_fields_values": FIELDS})
    assert [(f["name"], f["value"]) for f in result["main"]] == [
        ("Lead manbasi", "Target"), ("Xizmat", "Patentlash, Logo"), ("Sotuvchi", "Sigmon")]
    assert [f["name"] for f in result["tracking"]] == ["utm_source", "Meta Lead ID"]


def test_lead_without_fields_is_empty_not_error():
    assert lead_fields({}) == {"main": [], "tracking": []}
    assert lead_fields({"custom_fields_values": None}) == {"main": [], "tracking": []}
    assert seller_name({}) is None


def test_seller_comes_from_seller_field_only():
    assert seller_name({"custom_fields_values": FIELDS}) == "Sigmon"
    assert seller_name({"custom_fields_values": [_field(9, "Sotuvchi", "Boshqa")]}) is None


def test_mirror_keeps_fields_and_api_returns_them(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from src.api import security
    from src.api.rbac import Principal, Role
    from src.api.crm.routes import parallel_crm as api

    store = Store(SQLitePool())
    asyncio.run(store.init())
    asyncio.run(store.upsert("leads", lead(custom_fields_values=FIELDS[:6]), 100))
    monkeypatch.setattr(security, "authorize_connection",
                        lambda request: Principal("owner", Role.OWNER, "test"))

    async def get_store():
        return store
    monkeypatch.setattr(api.runtime, "get_store", get_store)
    app = FastAPI()
    app.include_router(api.router)
    client = TestClient(app)
    snap = client.get("/api/crm/parallel/snapshot")
    assert snap.status_code == 200, snap.text
    assert snap.json()["leads"][0]["seller"] == "Sigmon"
    detail = client.get("/api/crm/parallel/leads/101").json()
    assert [f["name"] for f in detail["fields"]["main"]] == ["Lead manbasi", "Xizmat", "Sotuvchi"]
    assert len(detail["fields"]["tracking"]) == 2


def test_date_fields_are_readable_tashkent_dates():
    date = {"field_id": 7, "field_name": "Qayta aloqa sanasi", "field_type": "date",
            "values": [{"value": 1797292800}]}
    moment = {"field_id": 8, "field_name": "Uchrashuv", "field_type": "date_time",
              "values": [{"value": 1797292800}]}
    rows = lead_fields({"custom_fields_values": [date, moment]})["main"]
    assert rows[0]["value"] == "15.12.2026"
    assert rows[1]["value"] == "15.12.2026 05:00"
