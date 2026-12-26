"""Only synthetic in-memory CRM rows. Every journal query is exercised through the API."""
import asyncio
import json
from uuid import UUID

from src.api.rbac import Principal, Role
from tests.test_parallel_crm import lead, seller, store as store
from tests.test_parallel_crm_write_scope import HEADERS, ROOT, case as case


def add(case, number, state, *, lid=None, timestamp=50, actor="71", scope="seller:session", enum=5,
        reason=None, current=None, deleted=False):
    key = str(UUID(int=number))
    lid = lid or number
    item = lead(lid, custom_fields_values=seller(current or enum), is_deleted=deleted)
    asyncio.run(case.store.upsert("leads", item, timestamp))
    base = {"actor_scope": scope, "seller_enum": enum, "name": "private-baseline"}
    case.store.pool.conn.execute(
        """INSERT INTO parallel_crm_outbox(id,lead_id,actor,base,patch,state,reason,created_at,changed_at)
           VALUES(?,?,?,?,?,?,?,?,?)""",
        (key, lid, actor, json.dumps(base), '{"note":"private-draft"}', state, reason, timestamp, timestamp),
    )
    case.store.pool.conn.commit()
    return key


def snapshot(case, q="", **params):
    response = case.client.post(ROOT + "/snapshot", params=params, json={"q": q},
                                headers={"X-Oisha-CRM": "1", "Origin": "http://testserver"})
    assert response.status_code == 200, response.text[:120]
    assert response.headers["cache-control"] == "no-store"
    assert "private-baseline" not in response.text and "private-draft" not in response.text
    data = response.json()
    for item in data["operations"] + data["active_operations"]:
        assert set(item) == {"id", "lead_id", "state", "reason", "created_at", "changed_at"}
    return data


def test_oldest_unresolved_work_survives_more_than_a_page_of_history(case):
    keys = [add(case, i, state, timestamp=i) for i, state in
            enumerate(("conflict", "uncertain", "queued", "sending"), 1)]
    for i in range(200, 307):
        add(case, i, "applied", timestamp=i, reason="verified_by_readback")
    add(case, 307, "discarded", timestamp=400)
    first = snapshot(case)
    assert [item["id"] for item in first["operations"][:4]] == keys
    assert len(first["operations"]) == 100
    assert first["operations"][4]["lead_id"] == 307
    assert first["operation_page"] == {
        "offset": 0, "limit": 100, "total": 112, "active": 4, "review": 2,
        "verified": 107, "last_verified": 306,
        "delivery": {"sent": 0, "last_sent": None, "leads": 0, "notes": 0, "tasks": 0,
                     "already_matched": 0, "recovered": 0, "legacy": 107},
    }
    last = snapshot(case, journal_offset=100)
    assert len(last["operations"]) == 12
    assert len({o["id"] for o in first["operations"] + last["operations"]}) == 112
    assert snapshot(case, journal_offset=10000)["operations"] == last["operations"]
    assert {op["id"] for op in last["active_operations"]} == set(keys)


def test_stable_ties_and_offpage_card_have_independent_active_state(case):
    keys = [add(case, i, "conflict") for i in range(1, 206)]
    first = snapshot(case, focus_id=1, tracked=keys[0])
    assert [op["id"] for op in first["operations"]] == keys[:100]
    assert len(first["leads"]) == 200
    assert len(first["active_operations"]) == 201
    assert first["focus_visible"] is True
    assert first["tracked_operation"]["id"] == keys[0]
    assert keys[-1] in {op["id"] for op in first["active_operations"]}
    detail = case.client.get(ROOT + "/leads/205").json()
    assert detail["active_operation"]["id"] == keys[-1]
    assert "actor" not in detail["active_operation"]
    second = snapshot(case, journal_offset=100, q="no matching synthetic card")
    assert [op["id"] for op in second["operations"]] == keys[100:200]
    assert not second["active_operations"]
    assert [op["id"] for op in snapshot(case, journal_offset=200)["operations"]] == keys[200:]


def test_watch_exact_request_after_it_leaves_active_results(case):
    key = add(case, 1, "applied", reason="verified_by_readback")
    other = add(case, 2, "sending", lid=1)
    for i in range(5, 110):
        add(case, i, "queued")
    result = snapshot(case, focus_id=1, tracked=key)
    assert key not in {op["id"] for op in result["operations"]}
    assert result["tracked_operation"]["state"] == "applied"
    assert other in {op["id"] for op in result["active_operations"]}
    assert snapshot(case, focus_id=1, tracked=str(UUID(int=99)))["tracked_operation"] is None
    assert snapshot(case, tracked=key)["tracked_operation"] is None


def test_journal_totals_pagination_and_activity_never_cross_actor_scope(case):
    visible = add(case, 8, "queued")
    hidden = [
        add(case, 20, "conflict", actor="72"),
        add(case, 21, "conflict", scope="full:session"),
        add(case, 22, "conflict", scope="seller:trusted_proxy"),
        add(case, 23, "queued", current=6),
        add(case, 24, "queued", deleted=True),
        add(case, 25, "applied", actor="72", reason="verified_by_readback"),
        add(case, 26, "conflict", enum=6, current=5),
    ]
    sales = snapshot(case, focus_id=20, tracked=hidden[0])
    assert sales["focus_visible"] is True and sales["tracked_operation"] is None
    assert sales["operation_page"]["total"] == 1
    assert sales["operation_page"]["review"] == sales["operation_page"]["verified"] == 0
    assert sales["operation_page"]["last_verified"] is None
    assert [row["id"] for row in sales["active_operations"]] == [visible]
    assert not any(key in json.dumps(sales) for key in hidden)
    assert case.client.get(ROOT + "/leads/20").json()["active_operation"] is None
    assert not snapshot(case, focus_id=23)["focus_visible"]
    assert not snapshot(case, focus_id=24)["focus_visible"]
    case.who[0] = Principal("owner", Role.OWNER, "session")
    manager = snapshot(case)
    assert manager["operation_page"]["total"] == 8
    assert manager["operation_page"]["review"] == 4
    assert manager["operation_page"]["verified"] == 1


def test_empty_journal_and_bounds(case):
    result = snapshot(case, journal_offset=100, focus_id=101)
    assert not result["operations"] and not result["active_operations"]
    assert result["operation_page"]["total"] == result["operation_page"]["offset"] == 0
    assert result["operation_page"]["last_verified"] is None
    for params in ({"journal_offset": -1}, {"tracked": "bad"}, {"focus_id": 0}):
        assert case.client.get(ROOT + "/snapshot", params=params).status_code == 422


def test_discard_releases_old_entry_and_keeps_tracking_status(case):
    key = add(case, 1, "conflict")
    for i in range(2, 108):
        add(case, i, "queued")
    assert case.client.post(ROOT + "/operations/" + key + "/discard", headers=HEADERS).status_code == 200
    result = snapshot(case, focus_id=1, tracked=key)
    assert result["tracked_operation"]["state"] == "discarded"
    assert key not in {op["id"] for op in result["active_operations"]}
    assert case.client.get(ROOT + "/leads/1").json()["active_operation"] is None


def test_seller_scope_cannot_change_inside_snapshot(case, monkeypatch):
    from src.services.core.crm.parallel import journal

    key = add(case, 17, "conflict")
    read = journal.page

    async def remap(*args, **kwargs):
        result = await read(*args, **kwargs)
        monkeypatch.setenv("OISHA_CRM_SELLER_ENUM_MAP_JSON", '{"71":6,"72":5}')
        return result

    monkeypatch.setattr(journal, "page", remap)
    response = case.client.get(ROOT + "/snapshot", params={"focus_id": 17, "tracked": key})
    assert response.status_code == 403
    assert key not in response.text


def test_reassigned_board_card_cannot_leak_during_read(case, monkeypatch):
    from src.services.core.crm.parallel import journal

    key = add(case, 17, "conflict")
    read = journal.page

    async def transfer(*args, **kwargs):
        result = await read(*args, **kwargs)
        await case.store.upsert("leads", lead(17, custom_fields_values=seller(6)), 500)
        return result

    monkeypatch.setattr(journal, "page", transfer)
    response = case.client.get(ROOT + "/snapshot")
    assert response.status_code == 403
    assert key not in response.text and "SYNTHETIC QA" not in response.text


def test_transfer_during_detail_cannot_disclose_card_or_operation(case, monkeypatch):
    key = add(case, 17, "queued")
    original = case.store.task_count

    async def transfer(lid):
        await case.store.upsert("leads", lead(lid, custom_fields_values=seller(6)), 500)
        return await original(lid)

    monkeypatch.setattr(case.store, "task_count", transfer)
    response = case.client.get(ROOT + "/leads/17")
    assert response.status_code == 404
    assert key not in response.text and "SYNTHETIC QA" not in response.text
