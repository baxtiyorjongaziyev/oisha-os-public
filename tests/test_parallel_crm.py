"""Synthetic fixtures only; no customer data or live amoCRM calls."""
import asyncio
import copy
import sqlite3
from uuid import uuid4

import pytest

from src.services.core.crm.parallel.schema import RemoteLead, baseline, revision
from src.services.core.crm.parallel.store import Store
from src.services.core.crm.parallel.sync import Sync


@pytest.fixture(autouse=True)
def synthetic_daytime(monkeypatch):
    monkeypatch.setattr("src.services.core.crm.parallel.sync.is_quiet_hours", lambda: False)


class SQLitePool:
    """Test-only adapter matching DatabasePool's execute/commit contract."""
    def __init__(self, path=":memory:"):
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row

    async def execute(self, query, params=None):
        result = self.conn.execute(query, params or [])
        return [dict(row) for row in result.fetchall()] if result.description else []

    async def commit(self):
        self.conn.commit()


SELLER = 1559389  # synthetic stand-in for the "Sotuvchi" field id


def seller(enum_id):
    return [{"field_id": SELLER, "field_name": "Sotuvchi", "field_type": "select",
             "values": [{"value": "S" + str(enum_id), "enum_id": enum_id}]}]


def lead(entity_id=101, **changes):
    return RemoteLead.model_validate({
        "id": entity_id, "name": "SYNTHETIC QA lead", "updated_at": 100,
        "pipeline_id": 1, "status_id": 10, "responsible_user_id": 7,
        **changes,
    }).model_dump()


class FakeRemote:
    def __init__(self):
        self.item = lead()
        self.patches = []
        self.pages = {}
        self.calls = []
        self.account_id = 42
        self.fail_after_patch = False
        self.failed_kind = None

    async def account(self):
        return {"id": self.account_id, "currency": "UZS", "subdomain": "synthetic-qa"}

    async def lead(self, lead_id):
        return copy.deepcopy(self.item)

    async def lead_fields(self):
        return []

    async def page(self, kind, page, start, end):
        self.calls.append((kind, page, start, end))
        if kind == self.failed_kind:
            raise RuntimeError("synthetic network failure")
        return self.pages.get((kind, page), ([], False))

    async def patch(self, lead_id, patch):
        self.patches.append((lead_id, copy.deepcopy(patch)))
        self.item.update(patch)
        self.item["updated_at"] += 1
        if self.fail_after_patch:
            raise TimeoutError("synthetic ambiguous outcome")
        return self.item["updated_at"]

    async def notes(self, lead_id):
        return [{"id": 3, "text": "SYNTHETIC QA note"}]


@pytest.fixture
def store():
    pool = SQLitePool()
    result = Store(pool)
    asyncio.run(result.init())
    yield result
    pool.conn.close()


async def queue(store, remote, patch=None, *, actor_scope="full:session"):
    await store.upsert("leads", remote.item, 100)
    return await store.enqueue(str(uuid4()), 101, "synthetic-owner",
                               baseline(remote.item), patch or {"name": "SYNTHETIC renamed"},
                               actor_scope=actor_scope)


@pytest.mark.asyncio
async def test_import_paginates_and_upserts_without_duplicates(store):
    remote = FakeRemote()
    remote.pages = {("leads", 1): ([lead()], True),
                    ("leads", 2): ([lead(102)], False)}
    sync = Sync(store, remote, clock=lambda: 200)
    assert (await sync.run())["state"] == "ready"
    assert await store.meta("cursor_leads") == 200
    assert (await store.entities("leads"))[1] == 2
    await sync.run()
    assert (await store.entities("leads"))[1] == 2
    assert [c[1] for c in remote.calls if c[0] == "leads"] == [1, 2, 1, 2]


@pytest.mark.asyncio
async def test_bounded_pull_resumes_page_and_keeps_checkpoint(store):
    remote = FakeRemote()
    remote.pages = {("leads", 1): ([lead()], True),
                    ("leads", 2): ([lead(102)], False)}
    sync = Sync(store, remote, clock=lambda: 200)
    assert await sync.pull("leads", max_pages=1) is False
    assert await store.meta("cursor_leads") is None
    assert (await store.meta("progress_leads"))["page"] == 2
    assert await sync.pull("leads") is True
    assert await store.meta("cursor_leads") == 200
    assert remote.calls[-1][1:] == (2, 0, 200)


@pytest.mark.asyncio
async def test_failure_does_not_advance_entity_watermark(store):
    remote = FakeRemote()
    await store.set_meta("cursor_leads", 80)
    remote.failed_kind = "leads"
    assert (await Sync(store, remote).run())["state"] == "unavailable"
    assert await store.meta("cursor_leads") == 80
    assert await store.meta("checked_leads") is None


@pytest.mark.asyncio
async def test_write_verified_and_journal_survives_repeated_sync(store):
    remote = FakeRemote()
    op = await queue(store, remote)
    sync = Sync(store, remote, writeback=True)
    await sync.run()
    assert (await store.operation(op["id"]))["state"] == "applied"
    assert len(remote.patches) == 1
    await sync.run()
    assert len(remote.patches) == 1
    audit = await store.sql("SELECT state FROM parallel_crm_audit WHERE operation_id=? ORDER BY seq", [op["id"]])
    assert [r["state"] for r in audit] == ["queued", "sending", "applied"]


@pytest.mark.asyncio
async def test_conflicting_remote_change_is_never_overwritten(store):
    remote = FakeRemote()
    op = await queue(store, remote)
    remote.item["responsible_user_id"] = 8
    await Sync(store, remote, writeback=True).run()
    assert not remote.patches
    assert (await store.operation(op["id"]))["reason"] == "remote_changed"


@pytest.mark.asyncio
async def test_timeout_after_success_is_read_back_without_resending(store):
    remote = FakeRemote()
    op = await queue(store, remote)
    remote.fail_after_patch = True
    sync = Sync(store, remote, writeback=True)
    result = await sync.run()
    assert result["state"] == "partial"
    assert result["outbox_errors"] == 1
    assert any(call[0] == "leads" for call in remote.calls)
    assert (await store.operation(op["id"]))["state"] == "uncertain"
    remote.fail_after_patch = False
    await sync.run()
    assert (await store.operation(op["id"]))["state"] == "applied"
    assert len(remote.patches) == 1


@pytest.mark.asyncio
async def test_restart_marks_interrupted_edit_for_read_only_review(store):
    remote = FakeRemote()
    op = await queue(store, remote)
    await store.state(op["id"], "sending")
    await Sync(store, remote, writeback=True).run()
    assert (await store.operation(op["id"]))["state"] == "conflict"
    assert not remote.patches


@pytest.mark.asyncio
async def test_read_only_mode_never_dispatches(store):
    remote = FakeRemote()
    op = await queue(store, remote)
    await Sync(store, remote, writeback=False).run()
    assert not remote.patches
    assert (await store.operation(op["id"]))["state"] == "queued"


@pytest.mark.asyncio
async def test_another_worker_cannot_acquire_active_lease(store):
    assert await store.lease("worker-a")
    assert not await store.lease("worker-b")
    assert await store.lease("worker-a")
    assert (await Sync(store, FakeRemote(), writeback=True).run())["state"] == "busy"


@pytest.mark.asyncio
async def test_cancel_between_read_and_write_prevents_remote_patch(store):
    remote = FakeRemote()
    op = await queue(store, remote)
    original = remote.lead

    async def read_and_cancel(entity_id):
        current = await original(entity_id)
        await store.discard(op["id"])
        return current

    remote.lead = read_and_cancel
    await Sync(store, remote, writeback=True).run()
    assert not remote.patches
    assert (await store.operation(op["id"]))["state"] == "discarded"


@pytest.mark.asyncio
async def test_account_switch_blocks_outbound_and_inbound(store):
    remote = FakeRemote()
    await store.set_meta("account", {"id": 999})
    op = await queue(store, remote)
    result = await Sync(store, remote, writeback=True).run()
    assert result["state"] == "unavailable"
    assert not remote.patches and not remote.calls
    assert (await store.operation(op["id"]))["state"] == "queued"


@pytest.mark.asyncio
async def test_only_one_active_edit_per_lead(store):
    remote = FakeRemote()
    op = await queue(store, remote)
    with pytest.raises(sqlite3.IntegrityError):
        await queue(store, remote)
    await store.discard(op["id"])
    assert (await queue(store, remote))["state"] == "queued"


@pytest.mark.asyncio
async def test_search_escapes_wildcards_and_scopes_seller(store):
    await store.upsert("leads", lead(name="SYNTHETIC 100%", custom_fields_values=seller(5)), 100)
    await store.upsert("leads", lead(102, name="SYNTHETIC other", custom_fields_values=seller(6)), 100)
    rows, count = await store.entities("leads", query="%")
    assert count == 1 and rows[0]["id"] == 101
    rows, count = await store.entities("leads", field_enum=(SELLER, 6))
    assert count == 1 and rows[0]["id"] == 102
    rows, count = await store.entities("leads", field_enum=(SELLER, 7))
    assert count == 0 and rows == []


@pytest.mark.asyncio
async def test_contacts_and_tasks_are_mirrored_with_independent_checkpoints(store):
    remote = FakeRemote()
    remote.pages = {
        ("contacts", 1): ([{"id": 15, "name": "SYNTHETIC contact"}], False),
        ("tasks", 1): ([{"id": 17, "entity_id": 101, "entity_type": "leads",
                         "text": "SYNTHETIC call", "complete_till": 300}], False),
    }
    await Sync(store, remote, clock=lambda: 200).run()
    assert (await store.get("contacts", 15))["name"] == "SYNTHETIC contact"
    assert (await store.tasks_for(101))[0]["id"] == 17
    assert await store.meta("cursor_contacts") == 200
    assert await store.meta("cursor_tasks") == 200


@pytest.mark.asyncio
async def test_remote_http_error_is_not_empty_success():
    from types import SimpleNamespace
    from src.services.core.crm.parallel.remote import AmoRemote, RemoteUnavailable

    class Client:
        base_url = "https://synthetic-qa.amocrm.ru"
        async def _request_with_auth(self, *args, **kwargs):
            return SimpleNamespace(status_code=503)
    with pytest.raises(RemoteUnavailable):
        await AmoRemote(Client()).page("leads", 1, 0, 200)


def test_api_authorization_idempotency_and_csrf(store, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from src.api import security
    from src.api.rbac import Principal, Role
    from src.api.crm.routes import parallel_crm as api

    current = [Principal("seller-a", Role.SELLER, "test")]
    monkeypatch.setattr(security, "authorize_connection", lambda request: current[0])
    monkeypatch.setenv("OISHA_CRM_SELLER_ENUM_MAP_JSON", '{"seller-a":5,"seller-b":6}')
    monkeypatch.setenv("OISHA_CRM_PARALLEL_ENABLED", "1")
    monkeypatch.setenv("OISHA_CRM_PARALLEL_WRITEBACK", "1")

    async def get_store():
        return store
    monkeypatch.setattr(api.runtime, "get_store", get_store)
    monkeypatch.setattr(api.runtime, "wake", lambda: None)
    remote = FakeRemote()
    monkeypatch.setattr(api.runtime, "get_remote", lambda: remote)
    # Both leads have the same amoCRM responsible user, as in production.
    asyncio.run(store.upsert("leads", lead(custom_fields_values=seller(5)), 100))
    asyncio.run(store.upsert("leads", lead(102, custom_fields_values=seller(6)), 100))
    app = FastAPI()
    app.include_router(api.router)
    client = TestClient(app)
    path = "/api/crm/parallel"
    snap = client.get(path+"/snapshot").json()
    assert client.get(path+"/meta-receipts").status_code == 403
    assert "meta_delivery_older" not in snap
    assert "meta_delivery_oldest_at" not in snap
    assert "meta_delivery_24h" not in snap
    assert "intake_review" not in snap
    assert "assignment_gaps" not in snap
    assert "meta_id_overlaps" not in snap
    assert "sales_assignment_gaps" not in snap
    assert client.get(path+"/snapshot?sales_gaps=true").status_code == 403
    assert snap["leads_fresh"] is False
    import time
    now = int(time.time())
    asyncio.run(store.set_metadata({"sync": {"state": "ready", "checked_at": now},
                                    "checked_leads": now, "cursor_leads": now - 2000}))
    resumed = client.get(path+"/snapshot").json()
    assert not resumed["leads_fresh"] and resumed["leads_covered_until"] == now - 2000
    asyncio.run(store.set_meta("cursor_leads", now))
    assert client.get(path+"/snapshot").json()["leads_fresh"]
    asyncio.run(store.set_meta("progress_leads", {"page": 2}))
    assert not client.get(path+"/snapshot").json()["leads_fresh"]
    asyncio.run(store.set_meta("progress_leads", None))
    assert [r["id"] for r in snap["leads"]] == [101] and snap["seller_view"] is True
    assert client.get(path+"/leads/102").status_code == 404
    current[0] = Principal("seller-b", Role.SELLER, "test")
    assert [r["id"] for r in client.get(path+"/snapshot").json()["leads"]] == [102]
    assert client.get(path+"/leads/101").status_code == 404
    current[0] = Principal("owner", Role.OWNER, "test")
    snap = client.get(path+"/snapshot").json()
    assert client.get(path+"/meta-receipts").status_code == 503
    assert snap["meta_delivery_older"] is None
    assert snap["meta_delivery_oldest_at"] is None
    assert snap["meta_delivery_24h"] is None  # no Hunter table in this fixture
    assert snap["intake_review"] == {}
    assert snap["assignment_gaps"] == 0
    review = client.get(path+"/snapshot?sales_gaps=true")
    assert review.status_code == 200 and review.json()["leads"] == []
    assert snap["meta_id_overlaps"] == 0
    assert sorted(r["id"] for r in snap["leads"]) == [101, 102] and snap["seller_view"] is False
    current[0] = Principal("seller-a", Role.SELLER, "test")
    body = {"request_id": str(uuid4()), "revision": revision(lead(custom_fields_values=seller(5))),
            "patch": {"name": "SYNTHETIC renamed"}}
    assert client.patch(path+"/leads/101", json=body).status_code == 403
    headers = {"Origin": "http://testserver", "X-Oisha-CRM": "1"}
    assert client.patch(path+"/leads/101", json=body, headers={**headers, "Origin": "https://evil.test"}).status_code == 403
    assign = {**body, "patch": {"responsible_user_id": 8}}
    assert client.patch(path+"/leads/101", json=assign, headers=headers).status_code == 403
    first = client.patch(path+"/leads/101", json=body, headers=headers)
    assert first.status_code == 202, first.text
    assert client.patch(path+"/leads/101", json=body, headers=headers).json() == first.json()
    assert client.patch(path+"/leads/102", json=body, headers=headers).status_code == 404
    assert client.post(path+"/sync", headers=headers).status_code == 403
    discard = path + "/operations/" + body["request_id"] + "/discard"
    assert client.get(path+"/snapshot").json()["operations"] == [first.json()]
    asyncio.run(store.upsert("leads", lead(custom_fields_values=seller(6)), 101))
    assert client.get(path+"/snapshot").json()["operations"] == []
    current[0] = Principal("seller-b", Role.SELLER, "test")
    assert client.get(path+"/snapshot").json()["operations"] == []
    assert client.post(discard, headers=headers).status_code == 404
    current[0] = Principal("owner", Role.OWNER, "test")
    assert client.get(path+"/snapshot").json()["operations"] == [first.json()]
    assert client.post(discard, headers=headers).json() == {"state": "discarded"}
    current[0] = Principal("unmapped", Role.SELLER, "test")
    assert client.get(path+"/snapshot").status_code == 403
    current[0] = Principal("targetolog", Role.TARGETOLOG, "test")
    assert client.patch(path+"/leads/101", json=body, headers=headers).status_code == 403
    current[0] = None
    assert client.get(path+"/snapshot").status_code == 401


@pytest.mark.parametrize("patch", [{}, {"name": None}, {"name": " "}, {"status_id": 0},
                                    {"price": -1}, {"price": True}, {"price": 1.5}, {"price": "100"},
                                    {"price": None}, {"price": 10**12 + 1}, {"price": 1, "note": "x"},
                                    {"unknown": 1}, {"responsible_user_id": 0}])
def test_patch_rejects_unsupported_or_invalid_changes(patch):
    from pydantic import ValidationError
    from src.services.core.crm.parallel.schema import LeadPatch
    with pytest.raises(ValidationError):
        LeadPatch.model_validate(patch)


def test_revision_ignores_request_links_but_not_content():
    from src.services.core.crm.parallel.schema import revision

    def read(query, **changes):
        return lead(_links={"self": {"href": "https://synthetic.invalid/leads/101?" + query}},
                    _embedded={"contacts": [{"id": 1, "_links": {"self": {"href": query}}}]}, **changes)
    assert revision(read("with=contacts")) == revision(read("with=contacts&page=1&limit=250"))
    assert revision(read("x")) != revision(read("x", price=5))
    assert revision(read("x")) != revision(read("x", custom_fields_values=seller(5)))


@pytest.mark.asyncio
async def test_price_is_sent_and_read_back(store):
    remote = FakeRemote()
    remote.item["price"] = 500
    op = await queue(store, remote, {"price": 1500})
    await Sync(store, remote, writeback=True).run()
    assert remote.patches == [(101, {"price": 1500})]
    assert (await store.operation(op["id"]))["state"] == "applied"
    assert (await store.get("leads", 101))["price"] == 1500


@pytest.mark.asyncio
async def test_price_changed_in_amocrm_is_not_overwritten_even_with_same_timestamp(store):
    remote = FakeRemote()
    remote.item["price"] = 500
    op = await queue(store, remote, {"price": 1500})
    remote.item["price"] = 900
    await Sync(store, remote, writeback=True).run()
    current = await store.operation(op["id"])
    assert not remote.patches
    assert (current["state"], current["reason"]) == ("conflict", "remote_changed")


@pytest.mark.asyncio
async def test_board_cards_show_main_contact_and_only_trusted_deadlines(store):
    import time
    from src.services.core.crm.parallel.board_cards import card_details
    now = int(time.time())
    refs = {"contacts": [{"id": 1}, {"id": 2, "is_main": True}]}
    leads = [lead(101, _embedded=refs), lead(102)]
    await store.upsert("contacts", {"id": 2, "name": "SYNTHETIC contact"}, now)
    for number, (due, done) in enumerate([(300, False), (200, False), (100, True)]):
        await store.upsert("tasks", {"id": number + 1, "entity_id": 101, "entity_type": "leads",
                                     "complete_till": due, "is_completed": done}, now)
    stale = await card_details(store, leads, {})
    assert stale == {"101": {"contact": "SYNTHETIC contact"}, "102": {"contact": None}}
    meta = {"sync": {"state": "ready"}}
    for kind in ("leads", "tasks"):
        meta.update({"cursor_" + kind: now - 1, "checked_" + kind: now - 1})
    fresh = await card_details(store, leads, meta)
    assert fresh["101"]["due_at"] == 200 and fresh["102"]["due_at"] is None


@pytest.mark.asyncio
async def test_missing_lead_does_not_starve_other_writes_or_inbound_pull(store):
    from src.services.core.crm.parallel.remote import RemoteMissing
    remote = FakeRemote()
    op = await queue(store, remote)

    async def missing(entity_id):
        raise RemoteMissing("synthetic deleted lead")
    remote.lead = missing
    remote.pages[("leads", 1)] = ([lead(102)], False)
    result = await Sync(store, remote, writeback=True).run()
    assert result["state"] == "ready"
    assert remote.calls
    assert (await store.get("leads", 102))["id"] == 102
    assert (await store.operation(op["id"]))["state"] == "conflict"
    assert (await store.operation(op["id"]))["reason"] == "remote_deleted"
    assert not remote.patches


@pytest.mark.asyncio
async def test_update_during_page_scan_does_not_drop_unchanged_lead(store):
    from types import SimpleNamespace
    from src.services.core.crm.parallel.remote import AmoRemote
    items = [lead(i) for i in range(1, 502)]

    class Client:
        base_url = "https://synthetic-qa.amocrm.ru"
        async def _request_with_auth(self, fn, url, **kwargs):
            params = kwargs["params"]
            assert params.get("order[id]") == "asc"
            lower = params.get("filter[updated_at][from]", 0)
            upper = params.get("filter[updated_at][to]", float("inf"))
            eligible = [row for row in items if lower <= row["updated_at"] <= upper]
            page = params["page"]
            rows = copy.deepcopy(eligible[(page-1)*250:page*250])
            data = {"_embedded": {"leads": rows}, "_links": {}}
            if page*250 < len(eligible):
                data["_links"]["next"] = {"href": "synthetic"}
            if page == 1:
                # Would leave the old fixed-upper-bound result set and shift page 2.
                items[0]["updated_at"] = 201
            return SimpleNamespace(status_code=200, json=lambda: data)

    await Sync(store, AmoRemote(Client()), clock=lambda: 200).pull("leads")
    assert (await store.entities("leads", limit=1000))[1] == 501
    assert await store.get("leads", 251)
    assert await store.meta("cursor_leads") == 200


@pytest.mark.asyncio
async def test_daily_full_reconciliation_revisits_old_records(store):
    remote = FakeRemote()
    await store.set_meta("cursor_leads", 200)
    await store.set_meta("full_v2_leads", 200)
    await Sync(store, remote, clock=lambda: 90000).pull("leads")
    assert remote.calls[0][2] == 0
    assert await store.meta("full_v2_leads") == 90000


@pytest.mark.asyncio
async def test_open_tasks_are_not_hidden_by_completed_history(store):
    for entity_id in range(1, 102):
        await store.upsert("tasks", {
            "id": entity_id, "entity_id": 101, "entity_type": "leads",
            "text": "SYNTHETIC task", "is_completed": entity_id != 101,
            "complete_till": entity_id,
        }, 100)
    tasks = await store.tasks_for(101)
    assert len(tasks) == 100
    assert tasks[0]["id"] == 101
    assert tasks[0]["is_completed"] is False
    assert await store.task_count(101) == 101


@pytest.mark.asyncio
async def test_quiet_hours_defer_writes_but_allow_inbound_sync(store):
    remote = FakeRemote()
    op = await queue(store, remote)
    remote.pages[("leads", 1)] = ([remote.item], False)
    result = await Sync(store, remote, writeback=True, can_dispatch=lambda: False).run()
    assert result["state"] == "ready"
    assert remote.calls and not remote.patches
    actual = await store.operation(op["id"])
    assert actual["state"] == "queued"
    assert actual["reason"] == "quiet_hours_deferred"



def test_worker_start_follows_flags(monkeypatch):
    from src.services.core.crm.parallel import runtime
    monkeypatch.setenv("OISHA_CRM_PARALLEL_ENABLED", "0")
    monkeypatch.delenv("OISHA_CRM_PARALLEL_WORKER", raising=False)
    assert runtime.start_worker() is None
    monkeypatch.setenv("OISHA_CRM_PARALLEL_ENABLED", "1")
    monkeypatch.setenv("OISHA_CRM_PARALLEL_WORKER", "0")
    assert runtime.start_worker() is None


def test_worker_interval_has_safe_floor(monkeypatch):
    from src.services.core.crm.parallel import runtime
    monkeypatch.delenv("OISHA_CRM_PARALLEL_INTERVAL_SEC", raising=False)
    assert runtime.interval_seconds() == 900
    monkeypatch.setenv("OISHA_CRM_PARALLEL_INTERVAL_SEC", "5")
    assert runtime.interval_seconds() == 60
    monkeypatch.setenv("OISHA_CRM_PARALLEL_INTERVAL_SEC", "abc")
    assert runtime.interval_seconds() == 900


def _composed_app_runs(monkeypatch, enabled):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from src.api.crm.routes import parallel_crm as api
    from src.services.core.crm.parallel import runtime
    calls = []

    async def fake_store():
        return None

    async def fake_run():
        calls.append(1)

    monkeypatch.setenv("OISHA_CRM_PARALLEL_ENABLED", "1" if enabled else "0")
    monkeypatch.delenv("OISHA_CRM_PARALLEL_WORKER", raising=False)
    monkeypatch.setattr(runtime, "get_store", fake_store)
    monkeypatch.setattr(runtime, "run_once", fake_run)
    app = FastAPI()
    app.include_router(api.router)
    with TestClient(app):
        import time
        time.sleep(0.2)
    return calls


def test_composed_app_starts_exactly_one_worker(monkeypatch):
    assert _composed_app_runs(monkeypatch, enabled=True) == [1]


def test_composed_app_starts_no_worker_when_disabled(monkeypatch):
    assert _composed_app_runs(monkeypatch, enabled=False) == []


@pytest.mark.asyncio
async def test_page_is_written_in_few_statements_not_per_row(store):
    """On Turso each statement is a network round trip: a 250-row page must not cost 500."""
    remote = FakeRemote()
    remote.pages = {("contacts", 1): ([{"id": n, "name": "SYNTHETIC " + str(n)}
                                       for n in range(1, 251)], False)}
    writes = []
    original = store.pool.execute

    async def counting(query, params=None):
        if "INSERT INTO parallel_crm_entities" in query:
            writes.append(len(params or []))
        return await original(query, params)

    store.pool.execute = counting
    assert await Sync(store, remote, clock=lambda: 1000).pull("contacts") is True
    assert writes == [6]  # one page, three payload and three lease parameters
    rows = await store.sql("SELECT COUNT(*) AS n FROM parallel_crm_entities WHERE kind='contacts'")
    assert rows[0]["n"] == 250


@pytest.mark.asyncio
async def test_batched_upsert_updates_existing_and_last_duplicate_wins(store):
    await store.upsert("contacts", {"id": 1, "name": "SYNTHETIC old"}, 1)
    await store.upsert_many("contacts", [{"id": 1, "name": "SYNTHETIC first"},
                                         {"id": 2, "name": "SYNTHETIC two"},
                                         {"id": 1, "name": "SYNTHETIC last"}], 5)
    assert (await store.get("contacts", 1))["name"] == "SYNTHETIC last"
    assert (await store.get("contacts", 2))["name"] == "SYNTHETIC two"


@pytest.mark.asyncio
async def test_full_scan_flags_rows_amocrm_no_longer_returns(store):
    """A deleted amoCRM contact is kept but flagged, hidden from lists, and revived if it returns."""
    for n in range(1, 41):
        await store.upsert("contacts", {"id": n, "name": "SYNTHETIC " + str(n)}, 1)
    remote = FakeRemote()
    remote.pages = {("contacts", 1): ([{"id": n, "name": "SYNTHETIC " + str(n)}
                                       for n in range(1, 40)], False)}  # 40 is gone
    assert await Sync(store, remote, clock=lambda: 100_000).pull("contacts") is True
    assert (await store.get("contacts", 40))["is_deleted"] is True
    assert (await store.meta("deleted_contacts"))["marked"] == 1
    rows, total = await store.entities("contacts")
    assert total == 39 and all(row["id"] != 40 for row in rows)
    await store.upsert("contacts", {"id": 40, "name": "SYNTHETIC 40"}, 100_001)
    assert "is_deleted" not in await store.get("contacts", 40)


@pytest.mark.asyncio
async def test_suspicious_full_scan_flags_nothing(store):
    """If a scan misses many rows it is distrusted: nothing is flagged."""
    for n in range(1, 11):
        await store.upsert("contacts", {"id": n, "name": "SYNTHETIC " + str(n)}, 1)
    remote = FakeRemote()
    remote.pages = {("contacts", 1): ([{"id": 1, "name": "SYNTHETIC 1"}], False)}
    initial = await Sync(store, remote, clock=lambda: 100_000).run()
    assert initial["state"] == "partial"
    assert (await store.meta("deleted_contacts"))["skipped"] == 9
    assert "is_deleted" not in await store.get("contacts", 5)
    result = await Sync(store, remote, clock=lambda: 100_001).run()
    assert result["state"] == "partial"
    assert result["untrusted_scans"] == ["contacts"]
    remote.pages[("contacts", 1)] = ([{"id": n} for n in range(1, 11)], False)
    recovered = await Sync(store, remote, clock=lambda: 200_000).run()
    assert recovered["state"] == "ready"
    assert "untrusted_scans" not in recovered
    assert "is_deleted" not in await store.get("contacts", 5)


@pytest.mark.asyncio
async def test_incremental_pull_never_flags_deletions(store):
    await store.upsert("contacts", {"id": 1, "name": "SYNTHETIC 1"}, 1)
    await store.set_meta("full_v2_contacts", 99_000)
    await store.set_meta("cursor_contacts", 99_000)
    remote = FakeRemote()
    assert await Sync(store, remote, clock=lambda: 100_000).pull("contacts") is True
    assert "is_deleted" not in await store.get("contacts", 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["notes", "tasks"])
async def test_activity_is_read_back_once(store, kind, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    monkeypatch.setattr("src.services.core.crm.non_client_filter.is_lead_marked_as_non_client",
                        AsyncMock(return_value=(False, "")))
    from src.services.core.crm.parallel.schema import LeadPatch
    remote = FakeRemote()
    sent = []

    async def request(method, path, **kwargs):
        if method == "post":
            sent.append(kwargs["json"][0])
            return {"_embedded": {kind: [{"id": 99}]}}
        return {"id": 99, "entity_id": 101, **sent[0]}

    remote.client = SimpleNamespace(CLOSED_LEAD_STATUS_IDS={142, 143})
    remote.request = request
    patch = ({"note": "synthetic"} if kind == "notes" else
             {"task": {"text": "synthetic", "complete_till": 2000000000}})
    op = await queue(store, remote, LeadPatch(**patch).model_dump(exclude_unset=True))
    sync = Sync(store, remote, writeback=True)
    await sync.run()
    assert (await store.operation(op["id"]))["state"] == "applied"
    await sync.run()
    assert len(sent) == 1


@pytest.mark.asyncio
async def test_intake_saved_before_publish_and_duplicate_suppressed(store, monkeypatch):
    from src.services.core.crm.parallel import intake
    from unittest.mock import AsyncMock
    monkeypatch.setattr(intake.runtime, "writable", lambda: True)
    monkeypatch.setattr(intake.runtime, "get_store", AsyncMock(return_value=store))
    monkeypatch.setattr(intake, "AmoRemote", lambda client: FakeRemote())

    async def create():
        assert (await store.sql("SELECT state FROM parallel_crm_intake")) == [{"state": "sending"}]
        return 101

    publish = AsyncMock(side_effect=create)
    for _ in range(2):
        assert await intake.accept(None, {"name": "synthetic"}, publish) == 101
    assert publish.await_count == 1
    assert (await store.get("leads", 101))["id"] == 101


@pytest.mark.asyncio
async def test_period_snapshot_excludes_deleted_and_rejects_stale(store, monkeypatch):
    from src.services.core.crm.parallel import reports
    from unittest.mock import AsyncMock
    import time
    monkeypatch.setattr(reports.runtime, "enabled", lambda: True)
    monkeypatch.setattr(reports.runtime, "get_store", AsyncMock(return_value=store))
    await store.set_meta("sync", {"state": "ready"})
    await store.set_meta("account", {"currency": "UZS"})
    for kind in ("leads", "contacts", "companies", "notes", "users", "tasks"):
        await store.set_meta("cursor_" + kind, int(time.time()))
        await store.set_meta("checked_" + kind, int(time.time()))
    await store.upsert("leads", lead(created_at=10), 100)
    await store.upsert("leads", lead(102, created_at=10, is_deleted=True), 100)
    for parent in (101, 102):
        await store.upsert("notes", {"id": parent + 10, "entity_id": parent,
                                    "created_at": 15, "note_type": "call_in"}, 100)
    from unittest.mock import AsyncMock
    query = AsyncMock(wraps=store.sql)
    monkeypatch.setattr(store, "sql", query)
    snapshot = await reports.period_snapshot(10, 20)
    assert query.await_count == 1
    assert [x["id"] for x in snapshot[1]] == [101]
    assert [x["entity_id"] for x in snapshot[5]] == [101]
    await store.set_meta("deleted_leads", {"skipped": 2})
    assert await reports.period_snapshot(10, 20) is None
    await store.set_meta("deleted_leads", {"marked": 0})
    await store.set_meta("cursor_notes", int(time.time()) - 1900)
    assert await reports.period_snapshot(10, 20) is None
    await store.set_meta("cursor_notes", await store.meta("checked_notes"))
    await store.set_meta("checked_notes", 1)
    assert await reports.period_snapshot(10, 20) is None


@pytest.mark.asyncio
async def test_ambiguous_activity_never_posts_twice(store):
    from unittest.mock import AsyncMock
    remote = FakeRemote()
    remote.request = AsyncMock(side_effect=TimeoutError)
    op = await queue(store, remote, {"note": "synthetic timeout"})
    sync = Sync(store, remote, writeback=True)
    await sync.run()
    await sync.run()
    assert (await store.operation(op["id"]))["state"] == "conflict"
    assert remote.request.await_count == 1


@pytest.mark.asyncio
async def test_ambiguous_phone_intake_preserves_local_record(store, monkeypatch):
    from src.services.core.crm.parallel import intake
    from unittest.mock import AsyncMock
    monkeypatch.setattr(intake.runtime, "writable", lambda: True)
    monkeypatch.setattr(intake.runtime, "get_store", AsyncMock(return_value=store))
    publish = AsyncMock(side_effect=TimeoutError)
    data = {"name": "synthetic timeout"}
    with pytest.raises(TimeoutError):
        await intake.accept(None, data, publish)
    assert await intake.accept(None, data, publish) is None
    assert publish.await_count == 1
    rows = await store.sql("SELECT state,payload FROM parallel_crm_intake")
    assert rows[0]["state"] == "uncertain"
    assert "synthetic timeout" in rows[0]["payload"]


@pytest.mark.asyncio
async def test_explicit_rejection_can_be_retried(store, monkeypatch):
    from src.services.core.crm.parallel import intake
    from unittest.mock import AsyncMock
    monkeypatch.setattr(intake.runtime, "writable", lambda: True)
    monkeypatch.setattr(intake.runtime, "get_store", AsyncMock(return_value=store))
    monkeypatch.setattr(intake, "AmoRemote", lambda client: FakeRemote())

    async def reject():
        await asyncio.to_thread(intake.rejected, 429)

    payload = {"name": "synthetic"}
    assert await intake.accept(None, payload, reject) is None
    assert await intake.accept(None, payload, AsyncMock(return_value=101)) == 101


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [142, 143, 10])
async def test_closed_or_private_lead_blocks_task(store, monkeypatch, status):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    remote = FakeRemote()
    remote.item["status_id"] = status
    remote.client = SimpleNamespace(CLOSED_LEAD_STATUS_IDS={142, 143})
    remote.request = AsyncMock()
    monkeypatch.setattr("src.services.core.crm.non_client_filter.is_lead_marked_as_non_client",
                        AsyncMock(return_value=(True, "privacy_exclusion")))
    op = await queue(store, remote, {"task": {"text": "synthetic", "complete_till": 2000000000}})
    await Sync(store, remote, writeback=True).run()
    assert (await store.operation(op["id"]))["reason"] == "task_not_allowed"
    remote.request.assert_not_awaited()


@pytest.mark.asyncio
async def test_phone_overlap_respects_seller_and_deleted_records(store):
    from src.services.core.crm.parallel.duplicates import phone_index
    for cid in (1, 2, 3):
        fields = [{"field_code": "PHONE", "values": [{"value": "+998 00 000-00-01"}]}]
        await store.upsert("contacts", {"id": cid, "custom_fields_values": fields,
                                        "is_deleted": cid == 3}, 100)
        item = lead(100 + cid, pipeline_id=cid, custom_fields_values=seller(cid),
                    _embedded={"contacts": [{"id": cid}]})
        await store.upsert("leads", item, 100)
    contacts, deals = await phone_index(store, None)
    assert contacts["998000000001"] == {1, 2}
    assert deals["998000000001"] == {101, 102}
    contacts, deals = await phone_index(store, (SELLER, 1))
    assert contacts["998000000001"] == {1}
    assert deals["998000000001"] == {101}
    from src.api.crm.routes import parallel_crm as api
    from unittest.mock import AsyncMock, patch
    import json
    import time
    now = int(time.time())
    await store.set_metadata({"sync": {"state": "ready"}, "checked_contacts": now,
                              "checked_leads": now, "cursor_leads": now, "cursor_contacts": now})
    with patch.object(api.runtime, "get_store", AsyncMock(return_value=store)), (
        patch.object(api, "_scope", return_value=(SELLER, 1))
    ), patch.object(api, "same_origin"):
        response = await api.phone_check(api.NewLead(name="Synthetic", phone="000000001"),
                                         None, None, None)
        scoped = await api.overlaps(None)
        assert json.loads(scoped.body) == {
            "shared_numbers": 0, "groups": [], "pipeline_ids": {}, "common_contact": []
        }
        with patch.object(api, "_scope", return_value=None), patch.object(api, "has_permission", return_value=True):
            all_visible = await api.overlaps(None)
            assert json.loads(all_visible.body) == {
                "shared_numbers": 1, "groups": [[102, 101]], "pipeline_ids": {"101": 1, "102": 2},
                "common_contact": [False],
            }
        await store.set_meta("cursor_leads", now - 1900)
        with pytest.raises(api.HTTPException) as unavailable:
            await api.overlaps(None)
        assert unavailable.value.status_code == 503
        stale = await api.phone_check(api.NewLead(name="Synthetic", phone="000000001"),
                                      None, None, None)
        assert json.loads(stale.body) == {"matched": None}
    assert json.loads(response.body) == {
        "matched": True, "open": 1, "lead_ids": [101], "pipeline_ids": {"101": 1}
    }
    assert await phone_index(store, (SELLER, 4)) == ({}, {})


@pytest.mark.parametrize("raw", ["998901234567.0", "00998901234567", "90 123 45 67"])
def test_phone_index_uses_intake_normalization(raw):
    from src.services.core.crm.parallel.duplicates import digits
    assert digits(raw) == digits("+998901234567")


@pytest.mark.asyncio
async def test_intake_review_only_counts_exceptions_and_stalled_sends(store):
    import time
    from src.services.core.crm.parallel.intake import review_counts
    now = int(time.time())
    for index, state in enumerate(["sending", "uncertain", "rejected", "verified", "sending"]):
        await store.sql(
            "INSERT INTO parallel_crm_intake(fingerprint,payload,state,created_at) VALUES(?,?,?,?)",
            [str(index), "synthetic private content", state, now if index == 0 else now - 901])
    expected = {"sending": 1, "uncertain": 1, "rejected": 1}
    assert await review_counts(store) == {**expected, "missing_lead": 1}
    await store.sql("UPDATE parallel_crm_intake SET remote_id=101 WHERE state='verified'")
    await store.upsert("contacts", {"id": 101}, now)
    assert await review_counts(store) == {**expected, "missing_lead": 1}
    await store.upsert("leads", lead(101), now)
    assert await review_counts(store) == expected
    # A known deletion is accounted for, not a reason to recreate the lead.
    await store.upsert("leads", lead(101, is_deleted=True), now + 1)
    assert await review_counts(store) == expected


@pytest.mark.asyncio
async def test_delete_hint_waits_for_cooldown_and_resumes_full_scan(store):
    remote = FakeRemote()
    hints = {"contacts"}
    now = [10100]
    sync = Sync(store, remote, clock=lambda: now[0], delete_hints=hints)
    await store.set_meta("cursor_contacts", 10000)
    await store.set_meta("full_v2_contacts", 10000)
    await sync.pull("contacts")
    assert remote.calls[-1][2] == 10000
    assert hints == {"contacts"}
    now[0] = 13600
    remote.pages[("contacts", 1)] = ([{"id": 1}], True)
    assert not await sync.pull("contacts", max_pages=1)
    assert remote.calls[-1][2] == 0
    assert not hints
    hints.add("contacts")
    assert await sync.pull("contacts")
    assert remote.calls[-1][1:3] == (2, 0)
    assert hints == {"contacts"}


@pytest.mark.asyncio
async def test_metadata_preserves_json_types_without_leaking_extra_keys(store):
    expected = {"progress": None, "state": {"ready": True}, "checked": 42, "name": "synthetic"}
    for key, value in expected.items():
        await store.set_meta(key, value)
    await store.set_meta("other", "excluded")
    assert await store.metadata(iter([*expected, "missing"])) == expected
    assert await store.metadata([]) == {}


@pytest.mark.asyncio
async def test_failed_sweep_does_not_publish_completion(store, monkeypatch):
    from unittest.mock import AsyncMock
    progress = {"page": 2, "start": 0, "end": 500}
    await store.set_metadata({"progress_contacts": progress, "cursor_contacts": 100})
    monkeypatch.setattr(store, "mark_missing", AsyncMock(side_effect=TimeoutError))
    with pytest.raises(TimeoutError):
        await Sync(store, FakeRemote()).pull("contacts")
    assert await store.meta("cursor_contacts") == 100
    assert await store.meta("progress_contacts") == progress
    assert await store.meta("checked_contacts") is None
    assert await store.meta("full_v2_contacts") is None


@pytest.mark.asyncio
async def test_checkpoint_statement_rolls_back_every_key_on_error(store):
    await store.set_meta("cursor_tasks", 123)
    await store.sql("""CREATE TRIGGER reject_checkpoint BEFORE INSERT ON parallel_crm_meta
                        WHEN NEW.key='checked_tasks' BEGIN SELECT RAISE(ABORT,'synthetic'); END""")
    with pytest.raises(sqlite3.IntegrityError):
        await store.set_metadata({"cursor_tasks": 456, "checked_tasks": 457})
    assert await store.meta("cursor_tasks") == 123
    assert await store.meta("checked_tasks") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("patch", [{"status_id": 11}, {"note": "synthetic"},
                                  {"task": {"text": "synthetic", "complete_till": 2000000000}}])
async def test_same_second_seller_transfer_blocks_all_queued_writes(store, patch):
    from unittest.mock import AsyncMock
    remote = FakeRemote()
    remote.item = lead(custom_fields_values=seller(5))
    operation = await queue(store, remote, patch)
    remote.item["custom_fields_values"] = seller(6)
    remote.request = AsyncMock()
    await Sync(store, remote, writeback=True).run()
    result = await store.operation(operation["id"])
    assert (result["state"], result["reason"]) == ("conflict", "seller_changed")
    assert remote.patches == []
    remote.request.assert_not_awaited()


@pytest.mark.asyncio
async def test_reassignment_during_write_is_not_marked_verified(store):
    remote = FakeRemote()
    remote.item = lead(custom_fields_values=seller(5))
    operation = await queue(store, remote)
    original = remote.patch

    async def transfer(lead_id, patch):
        receipt = await original(lead_id, patch)
        remote.item["custom_fields_values"] = seller(6)
        return receipt

    remote.patch = transfer
    await Sync(store, remote, writeback=True).run()
    result = await store.operation(operation["id"])
    assert (result["state"], result["reason"]) == ("conflict", "readback_mismatch")


@pytest.mark.asyncio
async def test_remote_readback_rejects_wrong_deal_id():
    from unittest.mock import AsyncMock
    from src.services.core.crm.parallel.remote import AmoRemote, RemoteUnavailable
    remote = AmoRemote(None)
    remote.request = AsyncMock(return_value=lead(102))
    with pytest.raises(RemoteUnavailable, match="lead_id_mismatch"):
        await remote.lead(101)


@pytest.mark.asyncio
async def test_transfer_during_task_eligibility_check_stops_post(store, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    remote = FakeRemote()
    remote.item = lead(custom_fields_values=seller(5))
    remote.client = SimpleNamespace(CLOSED_LEAD_STATUS_IDS={142, 143})
    remote.request = AsyncMock()

    async def transfer(*args, **kwargs):
        remote.item["custom_fields_values"] = seller(6)
        return False, ""

    monkeypatch.setattr("src.services.core.crm.non_client_filter.is_lead_marked_as_non_client", transfer)
    op = await queue(store, remote, {"task": {"text": "synthetic", "complete_till": 2000000000}})
    await Sync(store, remote, writeback=True).run()
    assert (await store.operation(op["id"]))["reason"] == "remote_changed"
    remote.request.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("fields", [
    seller(5) + seller(6),
    [{"field_id": SELLER, "values": [{"enum_id": 5}, {"enum_id": 6}]}],
    seller("5"),
])
async def test_ambiguous_seller_is_manager_only(store, fields):
    from src.services.core.crm.parallel.duplicates import phone_index
    from src.services.core.crm.parallel.runtime import visible_to

    item = lead(101, custom_fields_values=fields, _embedded={"contacts": [{"id": 1}]})
    await store.upsert("leads", item, 100)
    await store.upsert("contacts", {"id": 1, "custom_fields_values": [
        {"field_code": "PHONE", "values": [{"value": "+998 00 000-00-01"}]}
    ]}, 100)
    assert visible_to(item, None)
    assert (await phone_index(store, None))[1]["998000000001"] == {101}
    for enum in (5, 6):
        scope = (SELLER, enum)
        assert not visible_to(item, enum)
        assert (await store.entities("leads", field_enum=scope))[1] == 0
        assert await phone_index(store, scope) == ({}, {})


@pytest.mark.asyncio
async def test_assignment_gaps_count_only_open_live_leads(store):
    for item in [
        lead(1, custom_fields_values=[]),
        lead(2, custom_fields_values=seller(1) + seller(2)),
        lead(3, custom_fields_values=seller(2)),
        lead(4, status_id=142),
        lead(5, status_id=143),
        lead(6, is_deleted=True),
    ]:
        await store.upsert("leads", item, 100)
    from src.services.core.crm.amocrm_pipeline_config import SALES_PIPELINE_ID
    await store.upsert("leads", lead(7, pipeline_id=SALES_PIPELINE_ID, custom_fields_values=[]), 100)
    counts = await store.lead_review_counts()
    assert counts["assignment_gaps"] == 3
    assert counts["sales_assignment_gaps"] == 1
    rows, total = await store.entities("leads", sales_gaps=True)
    assert total == 1 and [row["id"] for row in rows] == [7]
    assert await store.entities("leads", sales_gaps=True, offset=1) == ([], 1)
    with pytest.raises(ValueError):
        await store.entities("leads", sales_gaps=True, field_enum=(SELLER, 1))


@pytest.mark.asyncio
async def test_phone_scope_and_numbers_share_one_snapshot(store, monkeypatch):
    from unittest.mock import AsyncMock
    from src.services.core.crm.parallel.duplicates import phone_index

    for cid in (1, 2):
        await store.upsert("contacts", {"id": cid, "custom_fields_values": [
            {"field_code": "PHONE", "values": [{"value": "+998 00 000-00-01"}]}
        ]}, 100)
    for enum in (1, 2):
        await store.upsert("leads", lead(100 + enum, custom_fields_values=seller(enum),
                                        _embedded={"contacts": [{"id": 1}]}), 100)
    query = AsyncMock(wraps=store.sql)
    monkeypatch.setattr(store, "sql", query)
    number = "998000000001"
    assert await phone_index(store, (SELLER, 1)) == ({number: {1}}, {number: {101}})
    assert query.await_count == 1
    assert await phone_index(store, None) == ({number: {1, 2}}, {number: {101, 102}})


@pytest.mark.asyncio
async def test_meta_overlap_counts_distinct_live_leads_without_identifiers(store):
    for i, values in enumerate([[" 123 ", "123"], [123], ["456"], ["456"], [" "], [" "]], 1):
        fields = [{"field_id": 1554007, "values": [{"value": v} for v in values]}]
        item = lead(i, custom_fields_values=fields, status_id=142, is_deleted=i == 4)
        await store.upsert("leads", item, 100)
        if i == 1:
            assert (await store.lead_review_counts())["meta_id_overlaps"] == 0
    assert await store.lead_review_counts() == {
        "assignment_gaps": 0, "sales_assignment_gaps": 0, "meta_id_overlaps": 1,
    }


@pytest.mark.asyncio
async def test_late_contact_replayed_without_resetting_cursor_or_duplicating(store):
    from src.services.core.crm.parallel.remote import AmoRemote

    class DelayedContacts(AmoRemote):
        async def request(self, method, path, params):
            assert path == "/api/v4/contacts"
            lower = params["filter[updated_at][from]"]
            assert lower > 0
            synthetic = {"id": 17, "updated_at": 90000}
            rows = [synthetic] if lower <= synthetic["updated_at"] else []
            return {"_embedded": {"contacts": rows}}

    await store.set_meta("full_v2_contacts", 98000)
    await store.set_meta("cursor_contacts", 100000)
    now = 100900
    sync = Sync(store, DelayedContacts(None), clock=lambda: now)
    for now in (100900, 101800):
        await sync.pull("contacts")
        assert (await store.get("contacts", 17))["updated_at"] == 90000
        assert (await store.entities("contacts"))[1] == 1
        assert await store.meta("cursor_contacts") == now


@pytest.mark.asyncio
@pytest.mark.parametrize("phone", ["000000001 ext 12", "00000/00001", "00+0000001", "abc000000001"])
async def test_bad_phone_rejected_before_lookup_or_creation(monkeypatch, phone):
    from unittest.mock import AsyncMock, Mock
    from src.api.crm import lead_create as crm_lead_create
    from src.api.crm.routes import parallel_crm as api

    lookup = AsyncMock()
    writer = Mock()
    monkeypatch.setattr(api.runtime, "get_store", lookup)
    monkeypatch.setattr(api.runtime, "writable", lambda: True)
    monkeypatch.setattr(api, "same_origin", lambda request: None)
    monkeypatch.setattr(api, "_scope", lambda reader: (SELLER, 1))
    monkeypatch.setattr(crm_lead_create, "_amocrm", writer)
    body = api.NewLead(name="Synthetic", phone=phone)
    with pytest.raises(api.HTTPException) as check:
        await api.phone_check(body, None, None, None)
    with pytest.raises(api.HTTPException) as create:
        await api.intake(body, None, None)
    assert check.value.status_code == create.value.status_code == 422
    lookup.assert_not_awaited()
    writer.assert_not_called()


@pytest.mark.asyncio
async def test_imported_annotations_cannot_create_false_shared_phone(store):
    from src.services.core.crm.parallel.duplicates import phone_index

    # All four synthetic values collapse to the same digits if punctuation and text are stripped.
    values = ["+998 00 000-00-01", "9980000000 ext 01", "998000/000001", "998+000000001"]
    for cid, raw in enumerate(values, 1):
        fields = [{"field_code": "PHONE", "values": [{"value": raw}]}]
        await store.upsert("contacts", {"id": cid, "custom_fields_values": fields}, 100)
        item = lead(100 + cid, custom_fields_values=seller(cid),
                    _embedded={"contacts": [{"id": cid}]})
        await store.upsert("leads", item, 100)
    number = "998000000001"
    assert await phone_index(store, None) == ({number: {1}}, {number: {101}})
    assert await phone_index(store, (SELLER, 2)) == ({}, {})


@pytest.mark.asyncio
async def test_shared_contact_requires_all_visible_leads_for_that_number(store):
    from src.services.core.crm.parallel.duplicates import phone_snapshot

    # Synthetic numbers overlap on two leads but only the first has a common contact.
    first, second = "998000000001", "998000000002"
    for cid, phone in enumerate([first, second, second, first], 1):
        fields = [{"field_code": "PHONE", "values": [{"value": phone}]}]
        await store.upsert("contacts", {"id": cid, "custom_fields_values": fields}, 100)
    for lid, owner, links in [(101, 1, [1, 2]), (102, 1, [1, 3]), (103, 2, [4])]:
        item = lead(lid, custom_fields_values=seller(owner),
                    _embedded={"contacts": [{"id": cid} for cid in links]})
        await store.upsert("leads", item, 100)
    assert (await phone_snapshot(store, (SELLER, 1)))[3] == {first}
    assert (await phone_snapshot(store, (SELLER, 2)))[3] == set()
    assert (await phone_snapshot(store, None))[3] == set()


@pytest.mark.asyncio
@pytest.mark.parametrize("lookup, creation, expected", [
    (403, None, "rejected"),
    (429, None, "rejected"),
    (200, None, "rejected"),  # malformed search response
    (TimeoutError(), None, "rejected"),
    (204, 403, "rejected"),
    (204, 429, "rejected"),
    (204, 503, "uncertain"),
    (204, TimeoutError(), "uncertain"),
])
async def test_contact_intake_retry_boundary(store, monkeypatch, lookup, creation, expected):
    from unittest.mock import AsyncMock, Mock
    from src.services.core.crm.amocrm.contacts import AmoCRMContactsMixin
    from src.services.core.crm.amocrm.leads_create import AmoCRMLeadsCreateMixin
    from src.services.core.crm.parallel import intake

    class SyntheticClient(AmoCRMContactsMixin, AmoCRMLeadsCreateMixin):
        base_url = "https://example.invalid"
        _load_token = Mock()
        _get_headers = Mock(return_value={})

    monkeypatch.setattr(intake.runtime, "writable", lambda: True)
    monkeypatch.setattr(intake.runtime, "get_store", AsyncMock(return_value=store))
    get = Mock(return_value=Mock(status_code=lookup))
    get.return_value.json.return_value = {}
    if isinstance(lookup, Exception):
        get.side_effect = lookup
    post = Mock(return_value=Mock(status_code=creation))
    if isinstance(creation, Exception):
        post.side_effect = creation
    monkeypatch.setattr("requests.get", get)
    monkeypatch.setattr("requests.post", post)
    client = SyntheticClient()
    for _ in range(2):
        assert await client.create_lead(name="Synthetic", phone="+998901234567") is None
    assert await store.sql("SELECT state FROM parallel_crm_intake") == [{"state": expected}]
    assert post.call_count == (0 if creation is None else 1 if expected == "uncertain" else 2)
    if creation is None:
        assert get.call_count == 2


@pytest.mark.asyncio
async def test_meta_delivery_review_counts_events_not_retries_or_phones(store):
    import time
    from src.services.core.crm.parallel.intake import meta_delivery_review
    from src.services.core.leads.hunter import _SCHEMA

    for statement in _SCHEMA:
        await store.sql(statement)
    now = int(time.time())

    async def record(event, state, error=None, age=0, lead=None, source="meta_lead_ads"):
        await store.sql(
            """INSERT INTO hunter_candidates
               (source, external_id, state, error, lead_id, changed_at, created_at,
                dedup_key, name, kind, day, phone)
               VALUES(?,?,?,?,?,?,?,'same','Synthetic','inbound','test','same')""",
            [source, event, state, error, lead, now-age, now-age],
        )

    assert await meta_delivery_review(store) == {"recent": {}, "older": {}, "oldest_at": None}
    await record("leadgen:1", "pending")
    await record("leadgen:1", "failed", "no_contact_channel")
    await record("leadgen:2", "failed", "amocrm_rejected")
    await record("leadgen:3", "pending")
    await record("leadgen:4", "failed", age=90000)
    await record("leadgen:5", "failed", source="instagram")
    await record("leadgen:", "failed")
    await record("leadgen:6", "sent", age=90000, lead=101)
    await record("leadgen:6", "pending")
    assert await meta_delivery_review(store) == {
        "recent": {"no_channel": 1, "failed": 1, "pending": 1},
        "older": {"failed": 1}, "oldest_at": now - 90000,
    }
    from src.services.core.crm.parallel.intake import meta_receipts
    from src.services.core.instagram.leadgen_custom_fields import FIELD_META_LEAD_ID
    fields = [{"field_id": FIELD_META_LEAD_ID, "values": [{"value": "1"}, {"value": 1}]}]
    for key in (101, 102, 103):
        await store.upsert("leads", lead(key, custom_fields_values=fields, is_deleted=key == 103), now)
    comparison = await meta_receipts(store)
    assert comparison["fresh"] is False and not comparison["more"]
    assert len(comparison["items"]) == 4
    assert comparison["items"][0]["first_seen"] == now - 90000
    assert comparison["items"][1] == {
        "receipt": 1, "first_seen": now, "reason": "no_channel", "deals": 2,
    }
    assert comparison["items"][2]["deals"] == 0
    await record("leadgen:1", "duplicate", lead=102)
    await record("leadgen:2", "sent", lead=103)
    await record("leadgen:4", "pending")
    assert await meta_delivery_review(store) == {
        "recent": {"pending": 2}, "older": {}, "oldest_at": now - 90000,
    }
    await record("leadgen:4", "sent", lead=104)
    assert await meta_delivery_review(store) == {
        "recent": {"pending": 1}, "older": {}, "oldest_at": now,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["notes", "leads"])
@pytest.mark.parametrize("invalid_id", [True, False, 0, -1, "1", None])
async def test_invalid_remote_id_preserves_entire_page_and_checkpoint(store, kind, invalid_id):
    original = lead(1) if kind == "leads" else {"id": 1, "entity_id": 101}
    await store.upsert(kind, original, 10)
    await store.set_meta("cursor_" + kind, 10)
    remote = FakeRemote()
    remote.pages = {(kind, 1): ([dict(original, id=2), dict(original, id=invalid_id)], False)}
    with pytest.raises(ValueError, match="invalid_entity"):
        await Sync(store, remote, clock=lambda: 100000).pull(kind)
    assert await store.get(kind, 1) == original
    assert await store.get(kind, 2) is None
    assert await store.meta("cursor_" + kind) == 10
    assert await store.meta("full_v2_" + kind) is None


@pytest.mark.asyncio
async def test_empty_full_scan_does_not_hide_only_note(store):
    await store.upsert("notes", {"id": 1, "entity_id": 101}, 10)
    result = await Sync(store, FakeRemote(), clock=lambda: 100000).run()
    assert result["state"] == "partial"
    assert result["untrusted_scans"] == ["notes"]
    assert (await store.meta("deleted_notes"))["skipped"] == 1
    assert "is_deleted" not in await store.get("notes", 1)


@pytest.mark.asyncio
async def test_other_collection_cannot_complete_notes_scan():
    from types import SimpleNamespace
    from src.services.core.crm.parallel.remote import AmoRemote, RemoteUnavailable

    class Client:
        base_url = "https://synthetic.invalid"

        async def _request_with_auth(self, *args, **kwargs):
            return SimpleNamespace(status_code=200, json=lambda: {"_embedded": {"leads": []}})

    with pytest.raises(RemoteUnavailable, match="amocrm_invalid_collection"):
        await AmoRemote(Client()).page("notes", 1, 0, 200)


@pytest.mark.asyncio
async def test_mirror_batch_preserves_json_types_owner_and_observation(store):
    item = {"id": 99, "responsible_user_id": 42, "name": "Synthetic " + chr(0x1F4DE),
            "nested": [True, False, None, {"text": "two  spaces", "value": 3.5}]}
    await store.upsert_many("contacts", [item], 123)
    assert await store.get("contacts", 99) == item
    query = "SELECT owner_id, observed_at FROM parallel_crm_entities WHERE kind='contacts' AND id=99"
    assert dict((await store.sql(query))[0]) == {"owner_id": 42, "observed_at": 123}
    await store.upsert_many("contacts", [{"id": 99}], 456)
    assert dict((await store.sql(query))[0]) == {"owner_id": None, "observed_at": 456}


def test_mirror_batch_bounds_utf8_and_keeps_single_oversize_record(monkeypatch):
    import json
    from src.services.core.crm.parallel import store as module

    items = [{"id": i, "name": chr(0x1F4DE) * n} for i, n in enumerate([8, 8, 40, 1, 1], 1)]
    monkeypatch.setattr(module, "_BATCH_BYTES", 80)
    batches = list(module._entity_batches(items, 250))
    assert [len(json.loads(batch)) for batch in batches] == [1, 1, 1, 2]
    assert [row for batch in batches for row in json.loads(batch)] == items
    assert len(list(module._entity_batches(items, 1))) == len(items)
    assert not list(module._entity_batches([], 250))


@pytest.mark.asyncio
async def test_sync_reports_only_unfinished_scans_and_resumes(store):
    remote = FakeRemote()
    remote.pages = {("notes", n): ([{"id": n, "entity_id": 101}], n < 21)
                    for n in range(1, 22)}
    sync = Sync(store, remote, clock=lambda: 100000)
    first = await sync.run()
    assert first["state"] == "partial" and first["pending_scans"] == ["notes"]
    assert (await store.meta("progress_notes"))["page"] == 21
    second = await sync.run()
    assert second["state"] == "ready" and "pending_scans" not in second
    assert [page for kind, page, *_ in remote.calls if kind == "notes"] == list(range(1, 22))


async def _pull_once(store, remote, now, kind):
    sync = Sync(store, remote, clock=lambda: now)
    try:
        await sync.pull(kind)
    finally:
        await store.release(sync.token)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["contacts", "notes"])
async def test_lead_removal_refreshes_related_collection_once_after_cooldown(store, kind):
    remote = FakeRemote()
    await store.set_metadata({"full_v2_" + kind: 100000, "cursor_" + kind: 100000})
    await store.upsert("leads", lead(1), 1)
    await store.upsert("leads", lead(2), 1)
    remote.pages[("leads", 1)] = ([lead(2)], False)
    await _pull_once(store, remote, 100100, "leads")
    assert await store.meta("related_refresh_at") == 100100
    await store.upsert(kind, {"id": 10, "entity_id": 1}, 99999)
    remote.pages[(kind, 1)] = ([{"id": 11, "entity_id": 2, "updated_at": 95000}], False)
    await _pull_once(store, remote, 100200, kind)
    assert remote.calls[-1][2] == 100000
    assert "is_deleted" not in await store.get(kind, 10)
    await _pull_once(store, remote, 103600, kind)
    assert remote.calls[-1][2] == 0
    assert (await store.get(kind, 10))["is_deleted"] is True
    assert (await store.get(kind, 11))["entity_id"] == 2
    await _pull_once(store, remote, 107300, kind)
    assert remote.calls[-1][2] == 103600


@pytest.mark.asyncio
async def test_lead_removed_during_notes_scan_requires_later_full_confirmation(store):
    await store.set_metadata({"progress_notes": {"page": 2, "start": 0, "end": 100000},
                              "deleted_leads": {"at": 100100, "marked": 1}})
    remote = FakeRemote()
    await _pull_once(store, remote, 100200, "notes")
    await _pull_once(store, remote, 103800, "notes")
    assert remote.calls[-1][1:3] == (1, 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("missing", [False, True])
async def test_delayed_lead_response_preserves_operator_discard(store, missing):
    from src.services.core.crm.parallel.remote import RemoteMissing

    remote = FakeRemote()
    op = await queue(store, remote)
    original = remote.patch

    async def delayed(lead_id, patch):
        receipt = await original(lead_id, patch)
        await store.recover()
        await store.discard(op["id"])
        await store.upsert("leads", lead(name="Synthetic newer"), 200)
        if missing:
            raise RemoteMissing("synthetic delayed response")
        return receipt

    remote.patch = delayed
    sync = Sync(store, remote, writeback=True, can_dispatch=lambda: True)
    await sync.dispatch()
    assert (await store.operation(op["id"]))["state"] == "discarded"
    assert (await store.get("leads", 101))["name"] == "Synthetic newer"
    assert len(remote.patches) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("discarded", [False, True])
async def test_note_readback_missing_is_not_a_deleted_lead(store, discarded):
    from src.services.core.crm.parallel.remote import RemoteMissing

    remote = FakeRemote()
    op = await queue(store, remote, {"note": "Synthetic note"})
    requests = []

    async def request(method, path, **kwargs):
        requests.append(method)
        if method == "post":
            return {"_embedded": {"notes": [{"id": 99}]}}
        if discarded:
            await store.recover()
            await store.discard(op["id"])
            return {"id": 99, "entity_id": 101, "note_type": "common",
                    "params": {"text": "Synthetic note"}}
        raise RemoteMissing("synthetic missing note")

    remote.request = request
    sync = Sync(store, remote, writeback=True, can_dispatch=lambda: True)
    await sync.dispatch()
    result = await store.operation(op["id"])
    assert result["state"] == ("discarded" if discarded else "uncertain")
    assert result["reason"] != "remote_deleted"
    assert await store.get("notes", 99) is None
    await sync.dispatch()
    assert requests == ["post", "get"]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["notes", "tasks"])
@pytest.mark.parametrize("change", ["seller", "deleted", "timestamp", "missing"])
async def test_activity_rechecks_seller_after_post(store, monkeypatch, kind, change):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from src.services.core.crm.parallel.remote import RemoteMissing
    remote = FakeRemote()
    remote.item = lead(custom_fields_values=seller(5))
    remote.client = SimpleNamespace(CLOSED_LEAD_STATUS_IDS={142, 143})
    monkeypatch.setattr("src.services.core.crm.non_client_filter.is_lead_marked_as_non_client",
                        AsyncMock(return_value=(False, "")))
    patch = ({"note": "synthetic"} if kind == "notes" else
             {"task": {"text": "synthetic", "complete_till": 2000000000}})
    op = await queue(store, remote, patch)
    sent = []

    async def request(method, path, **kwargs):
        if method == "post":
            sent.append(kwargs["json"][0])
            return {"_embedded": {kind: [{"id": 99}]}}
        if change == "seller":
            remote.item["custom_fields_values"] = seller(6)
        elif change == "deleted":
            remote.item["is_deleted"] = True
        elif change == "missing":
            remote.lead = AsyncMock(side_effect=RemoteMissing("synthetic post-write failure"))
        else:
            remote.item["updated_at"] += 1
        return {"id": 99, "entity_id": 101, **sent[0]}

    remote.request = request
    sync = Sync(store, remote, writeback=True, can_dispatch=lambda: True)
    await sync.dispatch()
    result = await store.operation(op["id"])
    if change == "timestamp":
        assert result["state"] == "applied"
        assert (await store.get(kind, 99))["entity_id"] == 101
    else:
        expected = ("uncertain", "write_outcome_unknown") if change == "missing" else (
            "conflict", "readback_mismatch")
        assert (result["state"], result["reason"]) == expected
        assert await store.get(kind, 99) is None
    assert await store.get("leads", 101) == remote.item
    await sync.dispatch()
    assert len(sent) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("receipt,readback", [
    ([{"id": True}], {}), ([{"id": "1"}], {}), ([{"id": 1.5}], {}),
    ([{"id": 1}, {"id": 2}], {}), ([{"id": 1}], {"id": True}),
    ([{"id": 1}], {"entity_id": 101.0}), ([{"id": 1}], {"params": {"text": 123}}),
    ([{"id": 1}], {"is_deleted": True}),
])
async def test_ambiguous_activity_receipt_never_applied_or_reposted(store, receipt, readback):
    from unittest.mock import AsyncMock
    remote = FakeRemote()
    remote.request = AsyncMock(side_effect=[
        {"_embedded": {"notes": receipt}},
        {"id": 1, "entity_id": 101, "note_type": "common", "params": {"text": "123"}, **readback},
    ])
    op = await queue(store, remote, {"note": "123"})
    sync = Sync(store, remote, writeback=True, can_dispatch=lambda: True)
    await sync.dispatch()
    assert (await store.operation(op["id"]))["state"] == "uncertain"
    assert await store.get("notes", 1) is None
    await sync.dispatch()
    assert (await store.operation(op["id"]))["state"] == "conflict"
    assert [c.args[0] for c in remote.request.await_args_list].count("post") == 1


@pytest.mark.asyncio
async def test_discard_rechecks_actor_and_assignment_at_update_time(store):
    remote = FakeRemote()
    remote.item = lead(custom_fields_values=seller(5))
    op = await queue(store, remote, actor_scope="seller:session")
    key = op["id"]
    access = {"field_enum": (SELLER, 5), "actor": op["actor"], "actor_scope": "seller:session"}
    assert await store.operation(key, **access)
    assert not await store.operations(**dict(access, actor="other"))
    assert not await store.discard(key, **dict(access, actor="other"))
    await store.upsert("leads", lead(custom_fields_values=seller(6)), 200)
    for enum in (5, 6):
        scope = dict(access, field_enum=(SELLER, enum))
        assert not await store.operations(**scope)
        assert not await store.operation(key, **scope)
        assert not await store.discard(key, **scope)
    await store.upsert("leads", dict(remote.item, is_deleted=True), 201)
    assert not await store.operations(**access)
    assert not await store.discard(key, **access)
    assert (await store.operation(key))["state"] == "queued"
    await store.upsert("leads", remote.item, 202)
    assert await store.discard(key, **access)


@pytest.mark.parametrize("invalid_id", [True, "101", 101.0])
def test_single_lead_rejects_coerced_identity(invalid_id):
    with pytest.raises(ValueError):
        RemoteLead.model_validate(dict(lead(), id=invalid_id))


@pytest.mark.asyncio
@pytest.mark.parametrize("visible", ["none", "hidden", "own", "mixed", "stale"])
async def test_manual_customer_confirmation_is_scoped_on_direct_post(store, monkeypatch, visible):
    import time
    from unittest.mock import AsyncMock, Mock
    from src.api.rbac import Principal, Role
    from src.api.crm import lead_create as crm_lead_create
    from src.api.crm.routes import parallel_crm as api

    now = int(time.time())
    await store.set_metadata({"sync": {"state": "ready"}, "checked_leads": now,
                              "checked_contacts": now, "cursor_leads": now, "cursor_contacts": now})
    if visible == "stale":
        await store.set_meta("cursor_leads", now - 1900)
    for scope in ([5, 6] if visible == "mixed" else {"own": [5], "hidden": [6]}.get(visible, [])):
        fields = [{"field_code": "PHONE", "values": [{"value": "+998 00 000-00-01"}]}]
        await store.upsert("contacts", {"id": scope, "custom_fields_values": fields}, now)
        await store.upsert("leads", lead(100 + scope, custom_fields_values=seller(scope),
                                        _embedded={"contacts": [{"id": scope}]}), now)
    principal = Principal("synthetic", Role.SELLER, "test")
    monkeypatch.setenv("OISHA_CRM_SELLER_ENUM_MAP_JSON", '{"synthetic":5}')
    monkeypatch.setenv("OISHA_CRM_PARALLEL_ENABLED", "1")
    monkeypatch.setenv("OISHA_CRM_PARALLEL_WRITEBACK", "1")
    monkeypatch.setattr(api.runtime, "get_store", AsyncMock(return_value=store))
    monkeypatch.setattr(api, "same_origin", lambda request: None)
    client = Mock(create_lead=AsyncMock(return_value=333),
                  add_lead_note=Mock(return_value={"_embedded": {"notes": [{"id": 881}]}}),
                  get_lead=AsyncMock(return_value=lead(333, pipeline_id=crm_lead_create.SALES_PIPELINE_ID,
                                                       custom_fields_values=seller(5))))
    monkeypatch.setattr(crm_lead_create, "_amocrm", lambda: client)
    body = api.NewLead(name="Synthetic", phone="+998000000001")
    if visible in ("own", "mixed", "stale"):
        with pytest.raises(api.HTTPException) as exc:
            await api.intake(body, None, principal)
        assert exc.value.status_code == 409
        client.create_lead.assert_not_awaited()
        body = api.NewLead(**{**body.model_dump(), "confirm_separate": True})
    result = await crm_lead_create.create_lead(body, principal)
    assert result == {"ok": True, "lead_id": 333, "note_saved": True}
    assert client.create_lead.await_args.kwargs["separate_contact"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [201, 400, 503])
async def test_manual_contact_never_reuses_global_search_or_reposts_after_contact(store, monkeypatch, status):
    from unittest.mock import AsyncMock, Mock
    from src.services.core.crm.amocrm.leads_create import AmoCRMLeadsCreateMixin
    from src.services.core.crm.parallel import intake

    client = AmoCRMLeadsCreateMixin()
    client.base_url = "https://synthetic.invalid"
    client._load_token, client._get_headers = Mock(), Mock(return_value={})
    client.get_contact_by_phone = Mock(return_value={"id": 555})
    client.create_contact = Mock(return_value=88)
    monkeypatch.setattr(intake.runtime, "writable", lambda: True)
    monkeypatch.setattr(intake.runtime, "get_store", AsyncMock(return_value=store))
    remote = FakeRemote()
    remote.item = lead(101, custom_fields_values=seller(5), _embedded={"contacts": [{"id": 88}]})
    monkeypatch.setattr(intake, "AmoRemote", lambda client: remote)
    reply = Mock(status_code=status, text="synthetic")
    reply.json.return_value = {"_embedded": {"leads": [{"id": 101}]}}
    post = Mock(return_value=reply)
    monkeypatch.setattr("requests.post", post)
    fields = dict(name="Synthetic", phone="+998000000001", custom_fields=seller(5), separate_contact=True)
    assert await client.create_lead(**fields) == (101 if status == 201 else None)
    with pytest.raises(intake.ManualIntakeReplay):
        await client.create_lead(**fields)
    client.get_contact_by_phone.assert_not_called()
    client.create_contact.assert_called_once()
    post.assert_called_once()
    assert post.call_args.kwargs["json"][0]["_embedded"]["contacts"] == [{"id": 88}]
    state = "verified" if status == 201 else "uncertain"
    assert await store.sql("SELECT state FROM parallel_crm_intake") == [{"state": state}]


@pytest.mark.asyncio
@pytest.mark.parametrize("failure,code", [
    (RuntimeError("database_pool_commit_failed:SyntheticPanic"), "database_pool"),
    (RuntimeError("Hrana: connection closed before message completed PRIVATE"), "database_connection"),
    (RuntimeError("synthetic PRIVATE"), "runtime_error"),
    (ValueError("synthetic PRIVATE"), "invalid_data"),
    (TimeoutError("synthetic PRIVATE"), "timeout"),
])
async def test_failure_metadata_is_safe_and_survives_success(store, failure, code):
    remote = FakeRemote()
    original = remote.page

    async def fail_contacts(kind, *args):
        if kind == "contacts":
            raise failure
        return await original(kind, *args)

    remote.page = fail_contacts
    sync = Sync(store, remote)
    result = await sync.run()
    assert result["state"] == "unavailable"
    assert (result["stage"], result["error"], result["outbox_errors"]) == ("contacts", code, 0)
    assert "PRIVATE" not in str(result) and "SyntheticPanic" not in str(result)
    assert await store.meta("sync") == result
    remote.page = original
    assert (await sync.run())["state"] == "ready"
    assert await store.meta("last_sync_failure") == result


@pytest.mark.asyncio
async def test_inbound_recovery_does_not_reclassify_sending_edit(store):
    remote = FakeRemote()
    remote.pages["leads", 1] = ([remote.item], False)
    op = await queue(store, remote)
    await store.state(op["id"], "sending")
    assert (await Sync(store, remote, writeback=False).run())["state"] == "ready"
    assert (await store.operation(op["id"]))["state"] == "sending"
    assert remote.patches == []


@pytest.mark.asyncio
async def test_stale_worker_cannot_publish_unavailability_after_losing_lease(store, monkeypatch):
    from unittest.mock import AsyncMock
    previous = {"state": "ready", "checked_at": 100}
    await store.set_meta("sync", previous)
    sync = Sync(store, FakeRemote())
    assert await store.lease(sync.token)
    monkeypatch.setattr(store, "lease", AsyncMock(side_effect=[True, False]))
    result = await sync.run()
    assert store.lease.await_count == 2
    assert result["state"] == "busy"
    assert await store.meta("sync") == previous
    assert await store.meta("last_sync_failure") is None


@pytest.mark.asyncio
async def test_remote_outage_does_not_hide_outbox_failure(store):
    from src.services.core.crm.parallel.remote import RemoteUnavailable
    from unittest.mock import AsyncMock
    remote = FakeRemote()
    await queue(store, remote)
    remote.fail_after_patch = True
    remote.page = AsyncMock(side_effect=RemoteUnavailable("amocrm_http_503"))
    result = await Sync(store, remote, writeback=True, can_dispatch=lambda: True).run()
    assert result["outbox_errors"] == 1
    assert result["error"] == "amocrm_http_503"
    assert result["stage"] == "pipelines"
    assert len(remote.patches) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("failed", [True, False])
async def test_lease_handoff_during_remote_page_preserves_newer_status_and_cursor(store, failed):
    remote = FakeRemote()
    old = Sync(store, remote)
    ready = {"state": "ready", "checked_at": 333}
    latest = {"sync": ready, "cursor_pipelines": 333, "last_sync_failure": {"checked_at": 123}}

    async def transfer(*args):
        await store.release(old.token)
        assert await store.lease("new-worker")
        await store.set_metadata(latest, lease_token="new-worker")
        await store.upsert("pipelines", {"id": 1, "name": "synthetic current"}, 333)
        if failed:
            raise TimeoutError("synthetic late failure")
        return [{"id": 1, "name": "synthetic stale"}], False

    remote.page = transfer
    assert (await old.run())["state"] == "busy"
    assert await store.metadata(latest) == latest
    assert (await store.get("pipelines", 1))["name"] == "synthetic current"
    assert not await store.lease(old.token)


@pytest.mark.asyncio
async def test_expired_lease_cannot_publish_checkpoints(store):
    assert await store.lease("synthetic")
    await store.sql("UPDATE parallel_crm_lease SET expires=1")
    assert not await store.set_metadata({"sync": {"state": "ready"}}, lease_token="synthetic")
    assert await store.meta("sync") is None
    await store.upsert("contacts", {"id": 10}, 100)
    await store.upsert("contacts", {"id": 20}, 300)
    assert await store.mark_missing("contacts", 200, lease_token="synthetic") == {"marked": 0}
    assert not (await store.get("contacts", 10)).get("is_deleted")


@pytest.mark.asyncio
@pytest.mark.parametrize("absent", [0, 1, 2])
async def test_one_live_scan_per_kind_with_inclusive_observation_boundary(store, absent):
    from unittest.mock import AsyncMock

    for key in range(1, 21):
        await store.upsert("leads", lead(key), 99 if key <= absent else 100)
    await store.upsert("leads", lead(21, is_deleted=True), 10)
    await store.upsert("contacts", {"id": 1}, 1)
    store.sql = AsyncMock(wraps=store.sql)
    result = await store.mark_missing("leads", 100)
    assert result == ({"marked": 0, "skipped": 2} if absent == 2 else {"marked": absent})
    assert store.sql.await_count == (2 if absent == 1 else 1)
    assert (await store.get("leads", 1)).get("is_deleted", False) == (absent == 1)
    assert not (await store.get("contacts", 1)).get("is_deleted")


@pytest.mark.asyncio
async def test_board_filters_one_pipeline_and_hides_closed_deals(store):
    remote = FakeRemote()
    remote.pages = {("leads", 1): ([lead(201), lead(202, status_id=142), lead(203, status_id=143),
                                    lead(204, pipeline_id=2)], False)}
    assert (await Sync(store, remote, clock=lambda: 200).run())["state"] == "ready"
    rows, total = await store.entities("leads", pipeline_id=1, open_only=True)
    assert [r["id"] for r in rows] == [201] and total == 1
    rows, total = await store.entities("leads", pipeline_id=1)
    assert sorted(r["id"] for r in rows) == [201, 202, 203] and total == 3
    assert (await store.entities("leads", pipeline_id=2))[1] == 1
    assert (await store.entities("leads"))[1] == 4
    with pytest.raises(ValueError):
        await store.entities("contacts", pipeline_id=1)
