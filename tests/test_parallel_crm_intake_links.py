"""Synthetic journal links, isolated SQLite, no customer or live CRM data."""
import asyncio
import json
import time
from unittest.mock import AsyncMock

import pytest

from src.services.core.crm.parallel import intake
from tests.test_parallel_crm import lead, seller, store  # noqa: F401


async def recorded(store, payload, remote_id, age=0, state="verified"):
    fingerprint, _ = intake._identify(payload)
    await store.sql(
        """INSERT INTO parallel_crm_intake(fingerprint,payload,state,remote_id,created_at)
           VALUES(?,?,?,?,?)""",
        [fingerprint, "{}", state, remote_id, int(time.time()) - age],
    )


async def put(store, key, payload):
    await store.sql(
        """INSERT INTO parallel_crm_entities(kind,id,payload,observed_at)
           VALUES('leads',?,?,100)""", [key, json.dumps(payload)],
    )


@pytest.fixture
def writer(store, monkeypatch):
    monkeypatch.setattr(intake.runtime, "writable", lambda: True)
    monkeypatch.setattr(intake.runtime, "get_store", AsyncMock(return_value=store))
    monkeypatch.setattr(intake.runtime, "wake", lambda: None)
    return AsyncMock(return_value=250)


@pytest.mark.asyncio
@pytest.mark.parametrize("age", [0, 301])
@pytest.mark.parametrize("manual", [True, False])
@pytest.mark.parametrize("remote_id,item", [
    (101, None), (101, {"id": 101, "is_deleted": True}), (None, None),
    (101, {"id": 102}), (101, {"id": "101"}), (101, {"id": 101.0}),
    (1, {"id": True}), (0, {"id": 0}), (101, {}), (101, {"id": 101, "is_deleted": "false"}),
    (101, {"id": 101, "is_deleted": None}), ("unsafe", None), (101, {"id": 101, "is_deleted": 2}),
])
async def test_broken_link_can_neither_replay_nor_republish(store, writer, remote_id, item, manual, age):
    payload = {"name": "Synthetic private"}
    await recorded(store, payload, remote_id, age)
    if item is not None:
        await put(store, remote_id, item)
    await store.upsert("contacts", {"id": 101}, 100)
    before = await store.sql("SELECT * FROM parallel_crm_intake")
    for replay in (True, False):
        with pytest.raises(intake.ManualIntakeUnverified) as held:
            await intake.accept(None, payload, writer, manual=manual, allow_replay=replay)
        assert "101" not in str(held.value) and "private" not in str(held.value)
    writer.assert_not_awaited()
    assert await store.sql("SELECT * FROM parallel_crm_intake") == before


@pytest.mark.asyncio
async def test_preserve_healthy_ttl_even_for_won_and_shared_leads(store, writer, monkeypatch):
    payload = {"name": "Synthetic"}
    await recorded(store, payload, 101)
    await recorded(store, {"name": "Other synthetic"}, 101)
    await store.upsert("leads", lead(status_id=142), 100)
    assert await intake.accept(None, payload, writer) == 101
    assert await intake.accept(None, payload, writer, allow_replay=False) is None
    with pytest.raises(intake.ManualIntakeReplay):
        await intake.accept(None, payload, writer, manual=True)
    writer.assert_not_awaited()
    await store.sql("UPDATE parallel_crm_intake SET created_at=created_at-301")
    monkeypatch.setattr(intake.AmoRemote, "lead", AsyncMock(return_value=lead(250)))
    assert await intake.accept(None, payload, writer) == 250
    writer.assert_awaited_once()
    assert sorted(row["remote_id"] for row in await store.sql("SELECT remote_id FROM parallel_crm_intake")) == [101, 250]


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["rejected", "synthetic-private-data"])
async def test_conflicting_state_cannot_be_treated_as_safe_retry(store, writer, state):
    payload = {"name": "Synthetic"}
    await recorded(store, payload, 101, state=state)
    with pytest.raises(intake.ManualIntakeUnverified):
        await intake.accept(None, payload, writer)
    writer.assert_not_awaited()
    assert await intake.review_counts(store) == {"invalid_record": 1}


@pytest.mark.asyncio
@pytest.mark.parametrize("stamp", ["invalid", 0, -100, 101.5])
@pytest.mark.parametrize("state", ["verified", "rejected", "sending"])
async def test_invalid_timestamp_never_allows_publication_or_disappears(store, writer, state, stamp):
    payload = {"name": "Synthetic"}
    await recorded(store, payload, 101 if state == "verified" else None, state=state)
    await store.upsert("leads", lead(), 100)
    await store.sql("UPDATE parallel_crm_intake SET created_at=?", [stamp])
    with pytest.raises(intake.ManualIntakeUnverified):
        await intake.accept(None, payload, writer)
    writer.assert_not_awaited()
    assert await intake.review_counts(store) == {"invalid_record": 1}


@pytest.mark.asyncio
async def test_malformed_receipt_on_legacy_mirror_cannot_block_other_cards(store, writer):
    await store.sql("DROP INDEX parallel_crm_entity_ref")
    await store.upsert("leads", lead(), 100)
    await store.sql("""INSERT INTO parallel_crm_entities(kind,id,payload,observed_at)
                       VALUES('leads',510,'invalid-json',100)""")
    payload = {"name": "Synthetic input"}
    await recorded(store, payload, 510, 305)
    with pytest.raises(intake.ManualIntakeUnverified):
        await intake.accept(None, payload, writer)
    assert await intake.review_counts(store) == {"invalid_link": 1}
    items, total = await store.entities("leads")
    assert total == 1 and items == [lead()]


async def seed(store):
    await store.upsert("leads", lead(custom_fields_values=seller(5)), 100)
    await store.upsert("leads", lead(102, is_deleted=True), 100)
    await put(store, 103, {"id": "103"})
    await put(store, 104, lead(999, custom_fields_values=seller(5)))
    await put(store, 110, {})
    for number, remote in enumerate([101, 101, 101, 102, 103, 104, 105, None]):
        await recorded(store, {"name": "private synthetic " + str(number)}, remote)
    await recorded(store, {"a": 1}, None, 900, "sending")
    await recorded(store, {"a": 2}, None, 3, "sending")
    await recorded(store, {"a": 3}, None, state="uncertain")
    await recorded(store, {"a": 4}, None, state="rejected")
    await recorded(store, {"a": 5}, None, state="synthetic-private-data")
    now = int(time.time())
    await store.set_metadata({"sync": {"state": "ready"}, "checked_leads": now, "cursor_leads": now})


def test_manager_links_only_counts_and_no_stale_conclusion(store, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from src.api import security
    from src.api.rbac import Principal, Role
    from src.api.crm.routes import parallel_crm as api

    asyncio.run(seed(store))
    current = [Principal("seller-a", Role.SELLER, "test")]
    monkeypatch.setattr(security, "authorize_connection", lambda request: current[0])
    monkeypatch.setenv("OISHA_CRM_SELLER_ENUM_MAP_JSON", '{"seller-a":5}')
    monkeypatch.setattr(api.runtime, "get_store", AsyncMock(return_value=store))
    app = FastAPI()
    app.include_router(api.router)
    client = TestClient(app)
    url = "/api/crm/parallel/snapshot"
    before = store.pool.conn.total_changes
    scoped = client.get(url).json()
    assert "intake_links" not in scoped and "intake_review" not in scoped
    assert [item["id"] for item in scoped["leads"]] == [101]
    assert client.get("/api/crm/parallel/leads/104").status_code == 404
    current[0] = Principal("owner", Role.OWNER, "test")
    board = client.get(url + "?focus_id=104").json()
    assert [item["id"] for item in board["leads"]] == [101] and board["loaded_total"] == 1
    assert not board["focus_visible"]
    assert client.get("/api/crm/parallel/leads/103").status_code == 404
    fresh = client.post(url + "?offset=200", json={"q": "absent"},
                        headers={"X-Oisha-CRM": "1", "Origin": "http://testserver"}).json()
    assert fresh["intake_links"] == {"verified": 8, "matched": 3, "missing": 2, "deleted": 1,
                                      "invalid": 2, "shared_deals": 1}
    issues = {"sending": 1, "uncertain": 1, "rejected": 1, "invalid_record": 1}
    assert fresh["intake_review"] == {**issues, "missing_lead": 2, "invalid_link": 2}
    assert store.pool.conn.total_changes == before
    asyncio.run(store.sql("INSERT INTO parallel_crm_lease VALUES(1,?,?)", ["synthetic", int(time.time())+45]))
    pulling = client.get(url).json()
    assert pulling["intake_links"] is None and pulling["intake_review"] == issues
    asyncio.run(store.sql("DELETE FROM parallel_crm_lease WHERE id=1"))
    asyncio.run(store.set_meta("deleted_leads", {"skipped": 1}))
    partial = client.get(url).json()
    assert partial["intake_links"] is None
    assert partial["intake_review"] == issues
    asyncio.run(store.set_meta("deleted_leads", {}))
    asyncio.run(store.set_meta("cursor_leads", int(time.time()) - 1900))
    assert client.get(url).json()["intake_links"] is None
    asyncio.run(store.sql("DROP TABLE parallel_crm_intake"))
    unavailable = client.get(url).json()
    assert unavailable["intake_links"] is None and unavailable["intake_review"] is None
