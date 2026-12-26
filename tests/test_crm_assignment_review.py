"""Synthetic seller visibility, manager review and phone overlap tests."""
import asyncio
from types import SimpleNamespace
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from src.api import security
from src.api.rbac import Principal, Role
from src.api.crm.routes import parallel_crm as api
from src.services.core.crm import team_roster
from src.services.core.crm.amocrm_pipeline_config import SALES_PIPELINE_ID
from src.services.core.crm.parallel.duplicates import phone_index
from src.services.core.crm.parallel.fields import seller_name
from src.services.core.crm.parallel.runtime import visible_to
from src.services.core.crm.parallel.store import Store
from tests.test_parallel_crm import SQLitePool, SELLER, lead, seller


def sales(key, fields, **updates):
    return lead(key, pipeline_id=SALES_PIPELINE_ID, custom_fields_values=fields, **updates)


@pytest.mark.asyncio
@pytest.mark.parametrize("fields", [
    [{"field_id": SELLER, "values": ['{"enum_id":5}']}],
    [{"field_id": SELLER, "values": {"entry": {"enum_id": 5}}}],
    [{"field_id": SELLER, "values": ["not-json"]}],
    [{"field_id": SELLER, "values": 5}],
    [{"field_id": SELLER, "values": [{"enum_id": 5}, "bad"]}],
    [{"field_id": SELLER, "values": []}] + seller(5),
    seller(5) + [{"field_id": str(SELLER), "values": [{"enum_id": 6}]}],
    seller(5) + [None],
    seller(5) + ["not-json"],
    {"field": seller(5)[0]},
    [dict(seller(5)[0], field_id=float(SELLER))],
    seller(True), seller(5.0), seller(2**63), seller("5"),
])
async def test_invalid_assignment_never_enters_seller_scope(fields):
    store = Store(SQLitePool())
    await store.init()
    item = sales(51, fields, _embedded={"contacts": [{"id": 17}]})
    await store.upsert("leads", item, 100)
    await store.upsert("contacts", {"id": 17, "custom_fields_values": [
        {"field_code": "PHONE", "values": [{"value": "+998000000001"}]}]}, 100)
    op = str(uuid4())
    await store.enqueue(op, 51, "seller", {"seller_enum": 5}, {"name": "Synthetic"},
                        actor_scope="seller:session")
    assert not visible_to(item, 5)
    assert await store.entities("leads", field_enum=(SELLER, 5)) == ([], 0)
    assert await phone_index(store, (SELLER, 5)) == ({}, {})
    assert not await store.operation(op, field_enum=(SELLER, 5), actor="seller", actor_scope="seller:session")
    assert (await store.lead_review_counts())["sales_assignment_gaps"] == 1
    assert (await store.entities("leads", sales_gaps=True))[1] == 1


def test_ambiguous_label_does_not_pick_first_seller():
    assert seller_name(sales(1, seller(5) + seller(6))) is None
    assert seller_name(sales(2, [{"field_id": SELLER, "values": [{"value": "A"}, {"value": "B"}]}])) is None


@pytest.fixture
def review(monkeypatch):
    current = [Principal("owner", Role.OWNER, "test")]
    monkeypatch.setattr(security, "authorize_connection", lambda request: current[0])
    monkeypatch.setenv("OISHA_CRM_SELLER_ENUM_MAP_JSON", '{"11":5,"22":6,"33":7,"44":7}')
    monkeypatch.setattr(team_roster, "get_active_staff", lambda: [
        SimpleNamespace(role="seller", tg_user_id=uid) for uid in (11, 33, 44)] + [
        SimpleNamespace(role="admin", tg_user_id=22)])
    store = Store(SQLitePool())

    async def get_store():
        return store

    async def prepare():
        await store.init()
        for row in [sales(1, seller(5)), sales(2, seller(6)), sales(3, seller(7)),
                    sales(4, []), sales(5, seller(5) + seller(6)),
                    sales(6, seller(6), status_id=142), sales(7, seller(7), is_deleted=True),
                    lead(8, custom_fields_values=seller(6))]:
            await store.upsert("leads", row, 100)
    asyncio.run(prepare())
    monkeypatch.setattr(api.runtime, "get_store", get_store)
    app = FastAPI()
    app.include_router(api.router)
    return TestClient(app), current


SNAP = "/api/crm/parallel/snapshot"


def test_manager_review_separates_field_gaps_from_unconfirmed_access(review):
    client, current = review
    result = client.get(SNAP + "?sales_gaps=true&sales_access=true")
    assert result.status_code == 200
    data = result.json()
    assert data["sales_assignment_gaps"] == 2 and data["sales_unmapped"] == 2
    assert data["loaded_total"] == 4
    assert {row["id"]: row["assignment_status"] for row in data["leads"]} == {
        2: "unmapped", 3: "unmapped", 4: "absent", 5: "invalid"}
    assert client.get(SNAP + "?sales_gaps=true").json()["loaded_total"] == 2
    assert client.get(SNAP + "?sales_gaps=true&sales_access=true&offset=2").json()["loaded_total"] == 4
    assert client.post(SNAP + "?sales_gaps=true&sales_access=true", json={"q": "no-match"},
                       headers={"X-Oisha-CRM": "1", "Origin": "http://testserver"}).json()["loaded_total"] == 0
    current[0] = Principal("11", Role.SELLER, "test")
    assert client.get(SNAP + "?sales_gaps=true&sales_access=true").status_code == 403
    assert client.get(SNAP + "?sales_access=true").status_code == 403
    snap = client.get(SNAP).json()
    assert "sales_unmapped" not in snap
    assert [r["id"] for r in snap["leads"]] == [1]
    assert "assignment_status" not in snap["leads"][0]


def test_unknown_active_roster_never_becomes_zero_or_all_missing(review, monkeypatch):
    client, _ = review
    monkeypatch.setattr(team_roster, "get_active_staff", lambda **kw: [])
    data = client.get(SNAP + "?sales_gaps=true&sales_access=true").json()
    assert data["sales_unmapped"] is None
    assert data["sales_assignment_gaps"] == data["loaded_total"] == 2
