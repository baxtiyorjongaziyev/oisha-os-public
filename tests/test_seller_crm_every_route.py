"""Every CRM route, called by a seller with another seller's deal. Synthetic data only."""
import asyncio
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest

from src.api.rbac import Principal, Role
from src.api.crm.routes import parallel_crm as api
from src.services.core.crm.parallel.schema import baseline, revision
from tests.test_parallel_crm import lead, seller, store as store
from tests.test_parallel_crm_write_scope import HEADERS, ROOT, case as case

OWN, FOREIGN, EMPTY, TAGGED = 101, 201, 301, 401
HIDDEN = (FOREIGN, EMPTY, TAGGED)
SECRET = "SYNTHETIC-HIDDEN"
MANAGER_ONLY = {
    ("GET", "/checks"), ("GET", "/callbacks"), ("POST", "/callbacks/{receipt_id}/assignment"),
    ("GET", "/sales-plan"), ("GET", "/sales-report"), ("GET", "/meta-receipts"),
    ("GET", "/task-links"), ("POST", "/sync"),
    ("POST", "/unsorted/{uid}"), ("GET", "/unsorted/operations/{operation_id}"),
}
SCOPED = {
    ("GET", "/console"), ("GET", "/assets/{asset}"), ("GET", "/snapshot"), ("POST", "/snapshot"), ("GET", "/overlaps"),
    ("POST", "/phone-check"), ("POST", "/leads"), ("GET", "/leads/{lead_id}"),
    ("GET", "/leads/{lead_id}/notes"), ("PATCH", "/leads/{lead_id}"),
    ("POST", "/operations/{operation_id}/discard"),
    ("GET", "/leads/{lead_id}/calls"), ("GET", "/leads/{lead_id}/calls/{note_id}/recording"),
    ("GET", "/leads/{lead_id}/calls/{note_id}/transcript"),
    ("GET", "/leads/{lead_id}/chats"), ("GET", "/leads/{lead_id}/chats/{chat_id}"),
    ("GET", "/my-callbacks"), ("POST", "/my-callbacks/outcome"), ("POST", "/callbacks/compare"),
    ("GET", "/tasks"), ("GET", "/my-tasks"),
    ("POST", "/leads/{lead_id}/contact-check"),
    ("POST", "/leads/{lead_id}/chats/{chat_id}/reply"), ("GET", "/leads/{lead_id}/chat-replies/{request_id}"),
    ("GET", "/seller-chats/waiting"), ("POST", "/leads/{lead_id}/seller-chats/tie"),
    ("POST", "/leads/{lead_id}/seller-chats/{link_id}/forget"),
    ("POST", "/leads/{lead_id}/seller-chats/{link_id}/advice"),
}


def routes():
    return {(method, route.path.removeprefix(ROOT)) for route in api.router.routes
            for method in getattr(route, "methods", None) or () if method != "HEAD"}


@pytest.fixture
def world(case):
    def add(kind, **item):
        asyncio.run(case.store.upsert(kind, item, 100))

    rows = {
        OWN: lead(OWN, name="SYNTHETIC own", custom_fields_values=seller(5)),
        FOREIGN: lead(FOREIGN, name=SECRET, custom_fields_values=seller(6)),
        EMPTY: lead(EMPTY, name=SECRET),
        TAGGED: lead(TAGGED, name=SECRET, _embedded={"tags": [{"id": 1, "name": "S5"}]}),
    }
    for number, row in rows.items():
        asyncio.run(case.store.upsert("leads", row, 100))
        text = "SYNTHETIC own" if number == OWN else SECRET
        add("tasks", id=number + 1, entity_id=number, entity_type="leads", text=text,
            complete_till=2000000000, is_completed=False)
        add("notes", id=number + 2, entity_id=number, note_type="common", created_at=1,
            params={"text": text})
    asyncio.run(case.store.set_meta("checked_notes", 100))
    return SimpleNamespace(**vars(case), rows=rows)


def test_every_route_is_classified():
    """A new route must be added here together with its own seller check."""
    unknown = {r for r in routes() if "deliver" not in r[1]} - MANAGER_ONLY - SCOPED
    assert not unknown


def test_manager_routes_refuse_a_seller(world):
    paths = MANAGER_ONLY | {r for r in routes() if "deliver" in r[1]}
    for method, path in sorted(paths):
        url = ROOT + path.replace("{receipt_id}", "1")
        body = {"version": 0, "stamp": "a" * 64, "seller": None} if method == "POST" else None
        response = world.client.request(method, url, json=body, headers=HEADERS)
        assert response.status_code == 403, (method, path, response.status_code)


@pytest.mark.parametrize("hidden", HIDDEN)
def test_foreign_unassigned_and_tag_only_deals_cannot_be_opened_or_changed(world, hidden):
    row = world.rows[hidden]
    assert world.client.get(f"{ROOT}/leads/{hidden}").status_code == 404
    assert world.client.get(f"{ROOT}/leads/{hidden}/notes").status_code == 404
    for patch in ({"name": "x"}, {"price": 1}, {"status_id": 11}, {"note": "x"},
                  {"task": {"text": "x", "complete_till": 2000000000}}):
        body = {"request_id": str(uuid4()), "revision": revision(row), "patch": patch}
        response = world.client.patch(f"{ROOT}/leads/{hidden}", json=body, headers=HEADERS)
        assert response.status_code == 404, patch
    assert asyncio.run(world.store.operations()) == []


@pytest.mark.parametrize("hidden", HIDDEN)
@pytest.mark.parametrize("path", ["calls", "calls/89/recording", "calls/89/transcript",
                                  "chats", "chats/SYNTHETIC-CHAT"])
def test_calls_and_chats_of_a_hidden_deal_are_refused(world, monkeypatch, hidden, path):
    async def remote_lead(lead_id):
        return world.rows[lead_id]

    monkeypatch.setattr(world.remote, "lead", remote_lead)
    response = world.client.get(f"{ROOT}/leads/{hidden}/{path}")
    assert response.status_code == 404 and SECRET not in response.text


@pytest.mark.parametrize("hidden", HIDDEN)
@pytest.mark.parametrize("path", ["", "/synthetic-chat"])
def test_chats_of_a_hidden_deal_are_refused(world, monkeypatch, hidden, path):
    async def remote_lead(lead_id):
        return world.rows[lead_id]

    monkeypatch.setattr(world.remote, "lead", remote_lead)
    response = world.client.get(f"{ROOT}/leads/{hidden}/chats{path}")
    assert response.status_code == 404 and SECRET not in response.text


@pytest.mark.parametrize("search", ["", "SYNTHETIC", "hidden", "201", "#301"])
@pytest.mark.parametrize("query", ["", "?pipeline=1", "?focus_id=201", "?focus_id=301", "?focus_id=401"])
def test_board_search_and_focus_never_show_a_hidden_deal(world, query, search):
    response = world.client.post(ROOT + "/snapshot" + query, json={"q": search}, headers=HEADERS)
    assert response.status_code == 200
    data = response.json()
    assert SECRET not in response.text
    assert {row["id"] for row in data["leads"]} <= {OWN}
    assert set(data["cards"]) <= {str(OWN)}
    assert data["loaded_total"] <= 1
    assert not data["focus_visible"]


def test_task_page_and_list_show_only_own_deals(world):
    page = world.client.get(ROOT + "/tasks")
    assert page.status_code == 200 and SECRET not in page.text
    seen = []
    for group in ("overdue", "today", "tomorrow", "later"):
        response = world.client.get(f"{ROOT}/my-tasks?group={group}")
        assert response.status_code == 200 and SECRET not in response.text
        seen += [task["lead_id"] for task in response.json()["items"]]
    assert seen == [OWN]
    assert world.client.get(ROOT + "/my-tasks?seller=6").status_code == 403


@pytest.mark.parametrize("hidden", HIDDEN)
def test_task_of_a_hidden_deal_cannot_be_finished_or_moved(world, hidden):
    for change in ({"result": "x"}, {"text": "x"}, {"complete_till": 2000000100}):
        body = {"request_id": str(uuid4()), "revision": revision(world.rows[hidden]),
                "patch": {"task_update": {"id": hidden + 1, "seen_at": 0, **change}}}
        response = world.client.patch(f"{ROOT}/leads/{hidden}", json=body, headers=HEADERS)
        assert response.status_code == 404, change
    assert asyncio.run(world.store.operations()) == []


@pytest.mark.parametrize("hidden", HIDDEN)
def test_replies_and_seller_chats_of_a_hidden_deal_are_refused(world, monkeypatch, hidden):
    async def remote_lead(lead_id):
        return world.rows[lead_id]

    monkeypatch.setattr(world.remote, "lead", remote_lead)
    monkeypatch.setenv("OISHA_SELLER_CHATS", "1")
    lead_url = f"{ROOT}/leads/{hidden}"
    reply = {"request_id": str(uuid4()), "text": "x", "seen": "x"}
    for path, body in (("chats/SYNTHETIC-CHAT/reply", reply), ("seller-chats/tie", {"key": "a" * 32}),
                       ("seller-chats/1/forget", None), ("seller-chats/1/advice", None)):
        response = world.client.post(f"{lead_url}/{path}", json=body, headers=HEADERS)
        assert response.status_code == 404 and SECRET not in response.text, path
    assert world.client.get(f"{lead_url}/chat-replies/{uuid4()}").status_code == 404


@pytest.mark.parametrize("hidden", HIDDEN)
def test_contacts_of_a_hidden_deal_cannot_be_checked_or_changed(world, hidden):
    check = world.client.post(f"{ROOT}/leads/{hidden}/contact-check", json={"phone": "+998900000001"}, headers=HEADERS)
    assert check.status_code == 404 and SECRET not in check.text
    for patch in ({"contact_update": {"id": 9, "seen_at": 0, "name": "x"}},
                  {"contact_add": {"phone": "+998900000001", "name": "x"}}):
        body = {"request_id": str(uuid4()), "revision": revision(world.rows[hidden]), "patch": patch}
        assert world.client.patch(f"{ROOT}/leads/{hidden}", json=body, headers=HEADERS).status_code == 404
    assert asyncio.run(world.store.operations()) == []


def test_seller_snapshot_has_no_manager_review(world):
    data = world.client.get(ROOT + "/snapshot").json()
    assert data["seller_view"] is True and data["can_write"] is True
    assert not any(data[key] for key in ("can_manage", "can_view_sales_plan", "can_review_tasks",
                                         "can_review_deliveries"))
    assert not {"assignment_gaps", "sales_assignment_gaps", "sales_unmapped", "intake_review",
                "meta_delivery_24h", "followup"} & set(data)
    for query in ("sales_gaps=true", "sales_access=true", "followup=late"):
        assert world.client.get(ROOT + "/snapshot?" + query).status_code == 403


@pytest.mark.parametrize("hidden", HIDDEN)
def test_journal_of_a_hidden_deal_stays_hidden(world, hidden):
    key = str(uuid4())
    row = world.rows[hidden]
    asyncio.run(world.store.enqueue(key, hidden, "manager", baseline(row), {"name": SECRET},
                                    actor_scope="full:session"))
    response = world.client.get(f"{ROOT}/snapshot?focus_id={hidden}&tracked={key}")
    data = response.json()
    assert data["operations"] == data["active_operations"] == [] and data["tracked_operation"] is None
    assert data["operation_page"]["total"] == 0 and key not in response.text
    assert world.client.post(f"{ROOT}/operations/{key}/discard", headers=HEADERS).status_code == 404
    assert asyncio.run(world.store.operation(key))["state"] == "queued"


def test_shared_phone_of_a_hidden_deal_is_not_revealed(world):
    phone = [{"field_code": "PHONE", "values": [{"value": "+998000000001"}]}]
    asyncio.run(world.store.upsert("contacts", {"id": 9, "name": SECRET, "custom_fields_values": phone}, 100))
    for number in HIDDEN:
        row = {**world.rows[number]}
        row["_embedded"] = {**row.get("_embedded", {}), "contacts": [{"id": 9, "is_main": True}]}
        asyncio.run(world.store.upsert("leads", row, 100))
    check = world.client.post(ROOT + "/phone-check", headers=HEADERS,
                              json={"name": "x", "phone": "+998 00 000 00 01"})
    overlaps = world.client.get(ROOT + "/overlaps")
    for response in (check, overlaps):
        assert SECRET not in response.text
        assert not any(str(number) in response.text for number in HIDDEN)


def test_own_deal_reads_and_every_kind_of_edit_work(world):
    card = world.client.get(f"{ROOT}/leads/{OWN}")
    assert card.status_code == 200 and card.json()["tasks"][0]["text"] == "SYNTHETIC own"
    asyncio.run(world.store.upsert("pipelines", {"id": 1, "_embedded": {"statuses": [{"id": 11}]}}, 100))
    for patch in ({"name": "x"}, {"price": 5}, {"status_id": 11}, {"note": "x"},
                  {"task": {"text": "x", "complete_till": 2000000000}}):
        key = str(uuid4())
        body = {"request_id": key, "revision": revision(world.rows[OWN]), "patch": patch}
        assert world.client.patch(f"{ROOT}/leads/{OWN}", json=body, headers=HEADERS).status_code == 202
        assert world.client.post(f"{ROOT}/operations/{key}/discard", headers=HEADERS).status_code == 200


def test_seller_cannot_change_the_responsible_user(world):
    body = {"request_id": str(uuid4()), "revision": revision(world.rows[OWN]),
            "patch": {"responsible_user_id": 8}}
    assert world.client.patch(f"{ROOT}/leads/{OWN}", json=body, headers=HEADERS).status_code == 403


def test_seller_without_a_field_value_sees_nothing(world):
    world.who[0] = Principal("99", Role.SELLER, "session")
    for path in ("/snapshot", "/overlaps", f"/leads/{OWN}", f"/leads/{OWN}/notes"):
        response = world.client.get(ROOT + path)
        assert response.status_code == 403 and "Sotuvchi" in json.loads(response.text)["detail"]


def test_another_persons_pending_edit_is_explained_not_revealed(world):
    row = world.rows[OWN]
    key = str(uuid4())
    asyncio.run(world.store.enqueue(key, OWN, "manager", baseline(row), {"name": SECRET},
                                    actor_scope="full:session"))
    body = {"request_id": str(uuid4()), "revision": revision(row), "patch": {"note": "x"}}
    response = world.client.patch(f"{ROOT}/leads/{OWN}", json=body, headers=HEADERS)
    assert response.status_code == 409 and "rahbarga" in response.json()["detail"]
    assert key not in response.text and SECRET not in response.text


def test_search_by_client_name_or_phone_stays_inside_own_deals(world):
    for number, contact in ((OWN, 9), (FOREIGN, 10), (EMPTY, 11), (TAGGED, 12)):
        phone = [{"field_code": "PHONE", "values": [{"value": "+998 00 000-00-01"}]}]
        asyncio.run(world.store.upsert(
            "contacts", {"id": contact, "name": "Oʻktam Sinov", "custom_fields_values": phone}, 100))
        row = {**world.rows[number]}
        row["_embedded"] = {**row.get("_embedded", {}), "contacts": [{"id": contact, "is_main": True}]}
        asyncio.run(world.store.upsert("leads", row, 100))
    for query in ("o'ktam", "00 000 00 01", "+998000000001"):
        for extra in ({}, {"pipeline": 1}):
            data = world.client.post(ROOT + "/snapshot", params=extra, json={"q": query}, headers=HEADERS).json()
            assert [row["id"] for row in data["leads"]] == [OWN], query
            assert data["loaded_total"] == 1
