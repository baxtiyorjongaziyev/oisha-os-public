"""Companies, notes and calls in the mirror. Synthetic fixtures only."""
import asyncio
from types import SimpleNamespace

import pytest

from src.services.core.crm.parallel.remote import AmoRemote, safe_note
from src.services.core.crm.parallel.store import Store
from src.services.core.crm.parallel.sync import Sync
from tests.test_parallel_crm import FakeRemote, SQLitePool, lead, seller


@pytest.fixture(autouse=True)
def synthetic_daytime(monkeypatch):
    monkeypatch.setattr("src.services.core.crm.parallel.sync.is_quiet_hours", lambda: False)


@pytest.fixture
def store():
    pool = SQLitePool()
    result = Store(pool)
    asyncio.run(result.init())
    yield result
    pool.conn.close()


def note(note_id, entity_id=101, created=100, note_type="common", **params):
    return {"id": note_id, "entity_id": entity_id, "created_at": created,
            "updated_at": created, "note_type": note_type, "params": params}


def test_safe_note_drops_recording_links_and_phones():
    raw = note(5, note_type="call_in", text="SYNTHETIC", duration=65, phone="+998000000000",
               link="https://synthetic.invalid/rec.mp3", uniq="x", call_status=4)
    raw["_links"] = {"self": {"href": "https://synthetic.invalid"}}
    safe = safe_note(raw)
    assert safe["params"] == {"text": "SYNTHETIC", "duration": 65,
                              "call_status": 4, "call_result": None}
    assert "_links" not in safe
    plain = safe_note(note(6, text="SYNTHETIC", link="https://synthetic.invalid"))
    assert plain["params"] == {"text": "SYNTHETIC"}
    assert safe_note({"no": "id"}) == {"no": "id"}  # rejected later, never skipped


@pytest.mark.asyncio
async def test_remote_reads_lead_notes_collection_with_checkpoint():
    seen = {}

    class Client:
        base_url = "https://synthetic-qa.amocrm.ru"

        async def _request_with_auth(self, fn, url, **kwargs):
            seen["url"], seen["params"] = url, kwargs["params"]
            data = {"_embedded": {"notes": [note(7, note_type="call_out", duration=3,
                                                 link="https://synthetic.invalid")]},
                    "_links": {}}
            return SimpleNamespace(status_code=200, json=lambda: data)

    rows, more = await AmoRemote(Client()).page("notes", 1, 20000, 20900)
    assert seen["url"].endswith("/api/v4/leads/notes")
    assert seen["params"]["filter[updated_at][from]"] == 5600
    assert "link" not in rows[0]["params"] and more is False


@pytest.mark.asyncio
async def test_companies_and_notes_are_mirrored(store):
    remote = FakeRemote()
    remote.pages = {
        ("companies", 1): ([{"id": 31, "name": "SYNTHETIC company", "updated_at": 100}], False),
        ("notes", 1): ([note(41, created=100, text="old"), note(42, created=300, text="new"),
                        note(43, entity_id=999, text="other lead")], False),
    }
    result = await Sync(store, remote, clock=lambda: 500).run()
    assert result["state"] == "ready"
    assert (await store.get("companies", 31))["name"] == "SYNTHETIC company"
    assert [n["id"] for n in await store.notes_for(101)] == [42, 41]
    assert await store.meta("cursor_notes") == 500
    assert await store.meta("checked_notes") == 500


def _client(store, monkeypatch, principal):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from src.api import security
    from src.api.crm.routes import parallel_crm as api

    monkeypatch.setattr(security, "authorize_connection", lambda request: principal[0])
    monkeypatch.setenv("OISHA_CRM_SELLER_ENUM_MAP_JSON", '{"seller-a":5,"seller-b":6}')

    async def get_store():
        return store
    monkeypatch.setattr(api.runtime, "get_store", get_store)
    monkeypatch.setattr(api.runtime, "get_remote", lambda: FakeRemote())
    app = FastAPI()
    app.include_router(api.router)
    return TestClient(app)


def test_api_serves_notes_calls_and_companies_from_mirror(store, monkeypatch):
    from src.api.rbac import Principal, Role

    current = [Principal("seller-a", Role.SELLER, "test")]
    client = _client(store, monkeypatch, current)
    item = lead(custom_fields_values=seller(5), _embedded={"companies": [{"id": 31}]})
    asyncio.run(store.upsert("leads", item, 100))
    asyncio.run(store.upsert("leads", lead(102, custom_fields_values=seller(6)), 100))
    asyncio.run(store.upsert("companies", {"id": 31, "name": "SYNTHETIC company"}, 100))
    for row in (note(41, text="SYNTHETIC note"),
                safe_note(note(42, created=200, note_type="call_in", duration=125)),
                note(43, entity_id=102, text="other seller")):
        asyncio.run(store.upsert("notes", row, 100))
    asyncio.run(store.set_meta("checked_notes", 100))
    live = FakeRemote()
    live.item = item
    from src.api.crm.routes import parallel_crm as api
    monkeypatch.setattr(api.runtime, "get_remote", lambda: live)
    path = "/api/crm/parallel/leads/"

    detail = client.get(path + "101").json()
    assert detail["companies"] == [{"id": 31, "name": "SYNTHETIC company"}]
    body = client.get(path + "101/notes").json()
    assert body["scope"] == "mirror"
    assert body["notes"][0] == {"id": 42, "created_at": 200, "type": "call_in", "text": "",
                                "call": {"direction": "in", "duration": 125}}
    assert body["notes"][1]["text"] == "SYNTHETIC note" and "call" not in body["notes"][1]
    # Another seller's lead and its notes stay hidden.
    assert client.get(path + "102/notes").status_code == 404


def test_api_falls_back_to_amocrm_before_first_notes_pull(store, monkeypatch):
    from src.api.rbac import Principal, Role

    client = _client(store, monkeypatch, [Principal("owner", Role.OWNER, "test")])
    asyncio.run(store.upsert("leads", lead(), 100))
    body = client.get("/api/crm/parallel/leads/101/notes").json()
    assert body["scope"] == "latest_50" and body["notes"][0]["id"] == 3


def test_reassigned_lead_hides_mirrored_notes_from_former_seller(store, monkeypatch):
    from src.api.rbac import Principal, Role
    from src.api.crm.routes import parallel_crm as api

    client = _client(store, monkeypatch, [Principal("seller-a", Role.SELLER, "test")])
    asyncio.run(store.upsert("leads", lead(custom_fields_values=seller(5)), 100))
    asyncio.run(store.upsert("notes", note(41, text="SYNTHETIC note"), 100))
    asyncio.run(store.set_meta("checked_notes", 100))
    remote = FakeRemote()
    remote.item = lead(custom_fields_values=seller(6))  # moved to seller-b in amoCRM
    monkeypatch.setattr(api.runtime, "get_remote", lambda: remote)
    assert client.get("/api/crm/parallel/leads/101/notes").status_code == 404

    class Down(FakeRemote):
        async def lead(self, lead_id):
            raise RuntimeError("synthetic outage")
    monkeypatch.setattr(api.runtime, "get_remote", lambda: Down())
    assert client.get("/api/crm/parallel/leads/101/notes").status_code == 503


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["tasks", "notes", "leads"])
async def test_full_scan_sends_no_date_filter(kind):
    """amoCRM answers filter[updated_at][from]=0 on tasks/notes with an empty 204."""
    from types import SimpleNamespace
    from src.services.core.crm.parallel.remote import AmoRemote
    seen = {}

    class Client:
        base_url = "https://synthetic-qa.amocrm.ru"
        async def _request_with_auth(self, fn, url, **kwargs):
            seen["params"] = kwargs["params"]
            return SimpleNamespace(status_code=200, json=lambda: {"_embedded": {kind: []}, "_links": {}})

    await AmoRemote(Client()).page(kind, 1, 0, 900)
    assert "filter[updated_at][from]" not in seen["params"]
    assert seen["params"]["order[id]"] == "asc"


@pytest.mark.asyncio
async def test_empty_amocrm_answer_is_not_reported_as_zero(store):
    from src.services.core.crm.parallel import reconcile

    class Empty:
        async def page(self, kind, page, start, end):
            return [], False

    await store.upsert("tasks", {"id": 1, "updated_at": 10}, 10)
    report = await reconcile.reconcile(store, Empty(), kinds=["tasks"])
    row = report["kinds"]["tasks"]
    assert row["empty_source"] is True and row["complete"] is False
    assert report["ok"] is False
    assert "oʻqib boʻlmadi" in reconcile.format_uz(report)
