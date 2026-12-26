"""Manager follow-up queues. All leads and tasks are synthetic and in memory."""
import asyncio
import time

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from src.api import security
from src.api.rbac import Principal, Role
from src.api.crm.routes import parallel_crm as api
from src.services.core.crm.parallel.schema import revision
from src.services.core.crm.parallel.store import Store
from tests.test_crm_assignment_review import sales, SNAP
from tests.test_parallel_crm import SQLitePool, lead, seller


QUEUE = SNAP + "?sales_access=true"
NOW = int(time.time())


def task(key, target, deadline, **extra):
    return {"id": key, "entity_type": "leads", "entity_id": target, "complete_till": deadline,
            "is_completed": False, "text": "SYNTHETIC PRIVATE TASK", **extra}


@pytest.fixture
def queue(monkeypatch):
    store = Store(SQLitePool())
    current = [Principal("owner", Role.OWNER, "test")]
    monkeypatch.setattr(security, "authorize_connection", lambda request: current[0])
    monkeypatch.setenv("OISHA_CRM_SELLER_ENUM_MAP_JSON", '{"11":5}')
    monkeypatch.setattr(api.runtime, "enabled", lambda: True)
    monkeypatch.setattr(api.assignment_review, "active_seller_enums", lambda: [5])

    async def get_store():
        return store

    async def prepare():
        await store.init()
        await store.set_metadata({
            "sync": {"state": "ready", "checked_at": NOW},
            "cursor_leads": NOW, "checked_leads": NOW,
            "cursor_tasks": NOW, "checked_tasks": NOW,
        })
        leads = [sales(1, [], name="Synthetic 10%"), sales(2, seller(6)), sales(3, []),
                 sales(4, []), sales(5, []), sales(6, []), sales(7, []), sales(8, []),
                 sales(9, seller(5)), sales(10, [], status_id=142), lead(11), sales(12, [], is_deleted=True)]
        for row in leads:
            await store.upsert("leads", row, NOW)
        tasks = [
            task(23, 1, None), task(24, 1, NOW-999999, is_completed=None),
            task(11, 1, NOW-86400), task(12, 1, NOW-30), task(13, 1, NOW+100),
            task(14, 2, NOW-99999), task(15, 3, NOW-10), task(16, 4, NOW+86400),
            task(17, 5, NOW-90000, is_deleted=True), task(18, 5, NOW-33, is_completed=True),
            task(19, 5, NOW-60, entity_type="contacts"), task(20, 6, None),
            task(21, 7, "bad"), task(22, 8, NOW-30, is_completed=None),
            *[task(i+20, i, NOW-990000) for i in range(9, 13)]]
        for row in tasks:
            await store.upsert("tasks", row, NOW)

    asyncio.run(prepare())
    monkeypatch.setattr(api.runtime, "get_store", get_store)
    app = FastAPI()
    app.include_router(api.router)
    return TestClient(app), store, current


def test_review_groups_deals_once_by_earliest_open_deadline(queue):
    client, _, _ = queue
    response = client.get(QUEUE)
    assert response.status_code == 200
    assert "SYNTHETIC PRIVATE TASK" not in response.text
    data = response.json()
    result = data["followup"]
    assert result["counts"] == {"day": 2, "late": 1, "none": 1, "planned": 1, "unknown": 3}
    assert result["items"]["1"] == {"state": "day", "due_at": NOW-86400}
    assert result["items"]["5"] == {"state": "none", "due_at": None}
    assert result["items"]["6"] == {"state": "unknown", "due_at": None}
    assert [r["id"] for r in data["leads"]][:4] == [2, 1, 3, 5]
    assert data["leads"][1]["revision"] == revision(sales(1, [], name="Synthetic 10%"))
    assert result["checked_at"] == NOW
    assert "followup" not in client.get(SNAP).json()


def test_filter_and_priority_apply_before_pagination(queue):
    client, store, _ = queue
    asyncio.run(store.upsert_many("leads", [sales(i, []) for i in range(100, 315)], NOW))
    first = client.get(QUEUE).json()
    assert first["loaded_total"] == 223 and len(first["leads"]) == 200
    assert [r["id"] for r in first["leads"][:2]] == [2, 1]
    assert len(first["followup"]["items"]) == 200
    second = client.get(QUEUE + "&followup=none&offset=200").json()
    assert second["loaded_total"] == 216
    assert len(second["leads"]) == 16 and second["followup"]["counts"]["day"] == 2
    search = client.post(QUEUE + "&followup=late", json={"q": "%"},
                         headers={"X-Oisha-CRM": "1", "Origin": "http://testserver"}).json()
    assert search["loaded_total"] == 0 and search["followup"]["counts"]["day"] == 1
    assert sum(search["followup"]["counts"].values()) == 1
    assert not search["followup"]["items"]


@pytest.mark.parametrize("bad", [
    {"cursor_tasks": NOW-1810}, {"checked_tasks": NOW+5000},
    {"sync": {"state": "partial"}}, {"progress_tasks": {"page": 3}},
    {"cursor_tasks": None}, {"progress_leads": {"page": 2}},
    {"deleted_tasks": {"skipped": True}}, {"cursor_leads": NOW-1810},
])
def test_stale_coverage_shows_ordinary_queue_without_task_claims(queue, bad):
    client, store, _ = queue
    asyncio.run(store.set_metadata(bad))
    data = client.get(QUEUE + "&followup=day").json()
    assert data["followup"] is None
    assert data["loaded_total"] == 8
    assert data["leads"][0]["id"] == 8
    if "cursor_tasks" in bad:
        assert data["leads_fresh"] is True


def test_manager_only_filter_no_task_leak_to_seller(queue):
    client, _, current = queue
    assert client.get(QUEUE + "&followup=invalid").status_code == 422
    assert client.get(SNAP + "?followup=day").status_code == 400
    current[0] = Principal("11", Role.SELLER, "test")
    assert client.get(QUEUE + "&followup=day").status_code == 403
    assert client.get(SNAP + "?followup=day").status_code == 403
    data = client.get(SNAP).json()
    assert "followup" not in data and [r["id"] for r in data["leads"]] == [9]


def test_failed_task_query_preserves_assignments_and_hides_deadlines(queue, monkeypatch):
    client, store, _ = queue
    original = store.sql

    async def offline(query, params=None):
        if "pending AS MATERIALIZED" in query:
            raise TimeoutError
        return await original(query, params)

    monkeypatch.setattr(store, "sql", offline)
    data = client.get(QUEUE + "&followup=late").json()
    assert data["followup"] is None and data["loaded_total"] == 8
    assert client.get("/api/crm/parallel/assets/parallel_followup.js").status_code == 200
