"""Synthetic links, mocked identities and an isolated SQLite mirror only."""
import asyncio
import time
from unittest.mock import AsyncMock

import pytest

from src.api import security
from src.api.rbac import Permission, Principal, Role
from src.api.crm.routes import parallel_crm as api
from tests.test_crm_followup import task
from tests.test_parallel_crm import lead, store as store
from tests.test_parallel_crm_write_scope import ROOT, case as case

URL = ROOT + "/task-links"


@pytest.fixture
def panel(case):
    case.who[0] = Principal("manager", Role.ADMIN, "session")
    now = int(time.time()) - 10
    case.now = now
    meta = {"sync": {"state": "ready", "checked_at": now}}
    for kind in ("contacts", "leads", "tasks", "companies"):
        meta["cursor_" + kind] = now - 10
        meta["checked_" + kind] = now
    asyncio.run(case.store.set_metadata(meta))
    return case


def put(panel, kind, *items):
    asyncio.run(panel.store.upsert_many(kind, list(items), panel.now))


def get(panel, **params):
    response = panel.client.get(URL, params=params)
    assert response.status_code == 200, response.text[:150]
    assert response.headers["cache-control"] == "no-store"
    assert "PRIVATE" not in response.text
    return response.json()


def test_contact_links_are_not_lead_links_and_multiple_tasks_on_one_deal_are_preserved(panel):
    now = panel.now
    put(panel, "contacts", {"id": 101, "name": "PRIVATE CONTACT", "phone": "PRIVATE"})
    put(panel, "companies", {"id": 101, "name": "PRIVATE COMPANY"})
    put(panel, "leads", lead(4, status_id=142), lead(5, status_id=143), lead(6, is_deleted=True))
    put(panel, "tasks", task(1, 101, now), task(2, 101, now-1, entity_type="contacts"),
        task(3, 101, now+500, entity_type="companies"), task(4, 4, now-10),
        task(5, 4, now-20), task(6, 5, None), task(7, 4, now, is_completed=True),
        task(8, 4, now, is_deleted=True), task(9, 6, now), task(10, 88, now, entity_type="contacts"),
        task(11, None, now, entity_type=None), task(12, 101, now, is_completed=None))
    result = get(panel)
    assert result["covered_until"] == now - 10 and result["total"] == 9
    assert result["counts"] == {"contacts": 1, "companies": 1, "closed": 3, "missing": 2,
                                "unlinked": 1, "invalid": 0, "unknown": 1}
    assert result["overdue"] == 6 and result["no_deadline"] == 1
    items = {int(item["id"]): item for item in result["items"]}
    assert items[2] == {"id": "2", "category": "contacts", "parent_id": 101, "due": now-1, "late": True,
                        "related_count": 0, "related_lead": None}
    assert items[3]["category"] == "companies" and not items[3]["late"]
    assert items[4]["parent_id"] == items[5]["parent_id"] == 4
    assert items[6]["late"] is None and items[6]["due"] is None
    for key in (9, 10, 11, 12):
        assert items[key]["parent_id"] is None
    assert items[12]["late"] is None
    assert get(panel, category="closed")["overdue"] == 2
    assert get(panel, category="unknown")["overdue"] == 0
    assert panel.client.post(URL).status_code == 405


def test_reference_types_and_due_dates_are_strict(panel):
    put(panel, "leads", lead(1, status_id=142))
    put(panel, "tasks", *(task(i, bad, panel.now) for i, bad in enumerate(
        ("1", True, 1.0, 0, -1, [], {}, 9007199254740992), 1)),
        task(12, 1, panel.now, entity_type="contacts"), task(13, 1, panel.now, entity_type="PRIVATE"),
        task(14, 1, True), task(15, 1, "12"), task(16, 1, 253402300800),
        task(17, 1, panel.now, is_completed=0), task(18, 1, panel.now, is_completed="false"))
    data = get(panel)
    assert data["counts"]["invalid"] == 9 and data["counts"]["unknown"] == 2
    assert data["counts"]["missing"] == 1
    assert data["no_deadline"] == 3
    assert all(row["parent_id"] is None for row in data["items"] if row["category"] != "closed")


def test_contact_context_is_a_distinct_explicit_link_not_an_assignment(panel):
    put(panel, "contacts", {"id": 44}, {"id": 45}, {"id": 46})
    put(panel, "tasks", *(task(i, i, panel.now, entity_type="contacts") for i in (44, 45, 46)))
    put(panel, "leads",
        lead(500, _embedded={"contacts": [{"id": 44}, {"id": 44}, {"id": 45}]}),
        lead(501, _embedded={"contacts": [{"id": 45}, {"id": "46"}, {"id": 46.0}, "private"]}),
        lead(502, _embedded={"contacts": [{"id": 44}]}, status_id=142),
        lead(503, _embedded={"contacts": [{"id": 44}]}, is_deleted=True))
    one, several, missing = get(panel)["items"]
    assert one["category"] == "contacts" and one["parent_id"] == 44
    assert one["related_count"] == 1 and one["related_lead"] == 500
    assert several["related_count"] == 2 and several["related_lead"] is None
    assert missing["related_count"] == 0 and missing["related_lead"] is None
    assert get(panel, category="closed")["total"] == 0


def test_large_task_number_is_preserved_in_the_console(panel):
    put(panel, "tasks", task(9007199254740993, 4, panel.now))
    assert get(panel)["items"][0]["id"] == "9007199254740993"


def test_filters_and_deadlines_precede_pagination(panel):
    put(panel, "leads", lead(4, status_id=143))
    put(panel, "contacts", {"id": 4})
    put(panel, "tasks", *(task(i, 4, panel.now) for i in range(1, 64)),
        task(80, 4, panel.now-1, entity_type="contacts"), task(81, 4, panel.now-20), task(82, 4, 0))
    data = get(panel, category="closed")
    assert data["total"] == 65 and data["counts"]["contacts"] == 1
    assert data["limit"] == len(data["items"]) == 25
    assert data["offset"] == 0 and data["overdue"] == 64 and data["no_deadline"] == 1
    pages = [get(panel, category="closed", offset=n)["items"] for n in (0, 25, 50)]
    assert [int(row["id"]) for page in pages for row in page] == [81, *range(1, 64), 82]
    assert get(panel, category="contacts")["items"][0]["id"] == "80"
    for bad in ({"category": "text"}, {"offset": -1}, {"offset": 2**63}):
        assert panel.client.get(URL, params=bad).status_code == 422


@pytest.mark.parametrize("role", [Role.SELLER, Role.TARGETOLOG, Role.SERVICE, Role.VIEWER])
def test_only_managers_can_query_any_task_review_data(panel, role, monkeypatch):
    both = frozenset([Permission.LEAD_READ_ALL.value, Permission.USERS_MANAGE_LIMITED.value])
    panel.who[0] = Principal("71", role, "session", scopes=both)
    get_store = AsyncMock(side_effect=AssertionError("no read allowed"))
    monkeypatch.setattr(api.runtime, "get_store", get_store)
    assert panel.client.get(URL).status_code == 403
    get_store.assert_not_awaited()


def test_recheck_scope_after_query(panel, monkeypatch):
    owner = Principal("owner", Role.OWNER, "session")
    panel.who[0] = owner
    assert get(panel)["total"] == 0
    assert panel.client.get(ROOT + "/snapshot").json()["can_review_tasks"] is True
    previous = panel.store.sql

    async def change(*args):
        rows = await previous(*args)
        panel.who[0] = Principal("71", Role.SELLER, "session")
        return rows

    monkeypatch.setattr(panel.store, "sql", change)
    assert panel.client.get(URL).status_code == 403
    assert panel.client.get(ROOT + "/snapshot").json()["can_review_tasks"] is False
    monkeypatch.setattr(security, "authorize_connection", lambda request: None)
    assert panel.client.get(URL).status_code == 401


@pytest.mark.parametrize("problem", ["lease", "stale", "progress", "deletions", "disabled", "truncated", "blocked"])
def test_no_false_empty_list_on_stale_or_partial_snapshot(panel, monkeypatch, problem):
    if problem == "lease":
        assert asyncio.run(panel.store.lease("synthetic"))
    elif problem == "disabled":
        monkeypatch.setattr(api.runtime, "enabled", lambda: False)
    elif problem == "blocked":
        monkeypatch.setattr(panel.store, "sql", AsyncMock(side_effect=RuntimeError("PRIVATE")))
    elif problem == "truncated":
        put(panel, "tasks", task(1, 33, panel.now))
        previous = panel.store.sql

        async def truncated(*args):
            return (await previous(*args))[:-1]

        monkeypatch.setattr(panel.store, "sql", truncated)
    else:
        meta = {"stale": {"cursor_contacts": panel.now-2000}, "progress": {"progress_tasks": {"page": 2}},
                "deletions": {"deleted_companies": {"skipped": True}}}
        asyncio.run(panel.store.set_metadata(meta[problem]))
    response = panel.client.get(URL)
    assert response.status_code == 503
    assert "PRIVATE" not in response.text and "total" not in response.json()
    assert response.headers["cache-control"] == "no-store"
