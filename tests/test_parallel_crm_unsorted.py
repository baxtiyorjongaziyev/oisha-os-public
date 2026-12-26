"""Incoming requests: synthetic rows and a fake amoCRM. No live request is accepted or declined."""
import asyncio
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
import requests
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api import security
from src.api.rbac import Principal, Role
from src.api.crm.routes import parallel_crm as api
from src.services.core.crm.parallel import unsorted
from src.services.core.crm.parallel.remote import AmoRemote
from src.services.core.crm.parallel.sync import Sync
from tests.test_parallel_crm import lead, store as store

ROOT = "/api/crm/parallel"
HEADERS = {"Origin": "http://testserver", "X-Oisha-CRM": "1"}
INBOX, NEW, SECOND = 11, 12, 13
PIPELINE = {"id": 1, "name": "Synthetic", "_embedded": {"statuses": [
    {"id": SECOND, "name": "Second", "sort": 30, "type": 0},
    {"id": INBOX, "name": "Неразобранное", "sort": 10, "type": 1},
    {"id": NEW, "name": "New", "sort": 20, "type": 0},
    {"id": 142, "name": "Won", "sort": 10000, "type": 0}]}}


def row(uid="u1", lead_id=501, name="Synthetic One", **changes):
    return {"uid": uid, "category": "chats", "source_name": "amo.ext.1:2", "pipeline_id": 1,
            "created_at": 1000, "metadata": {
                "from": name, "service": "amo.ext.1", "client": {"name": name, "avatar": "https://x.test/a"},
                "last_message_text": "Synthetic\n question"},
            "_embedded": {"leads": [{"id": lead_id}], "contacts": [{"id": 9}]}, **changes}


class FakeAmo:
    """The amoCRM endpoints this feature touches, behind the real AmoRemote."""
    base_url = "https://synthetic.test"

    def __init__(self):
        self.rows = {"u1": row(), "u2": row("u2", 502, "Second Two")}
        self.statuses = {501: INBOX, 502: INBOX}
        self.writes, self.fail, self.stuck, self.after_accept = [], None, False, None

    def refresh_token(self):
        return False

    async def _request_with_auth(self, function, url, **kwargs):
        path = url.removeprefix(self.base_url)
        status, body = self.answer(function, path, kwargs)
        return SimpleNamespace(status_code=status, headers={}, json=lambda: body)

    def answer(self, function, path, kwargs):
        if function in (requests.post, requests.delete):
            return self.write(function, path, kwargs)
        assert function is requests.get
        if path == "/api/v4/account":
            return 200, {"id": 42, "currency": "UZS", "subdomain": "synthetic-qa"}
        if path == unsorted.PATH:
            if self.fail == "list":
                return 500, {}
            wanted = kwargs["params"].get("filter[uid]")
            rows = [r for r in self.rows.values() if wanted in (None, r["uid"])]
            return (200, {"_embedded": {"unsorted": rows}}) if rows else (204, None)
        if path.startswith("/api/v4/leads/") and path.rsplit("/", 1)[1].isdigit():
            lead_id = int(path.rsplit("/", 1)[1])
            if lead_id not in self.statuses:
                return 204, None
            return 200, lead(lead_id, status_id=self.statuses[lead_id])
        return 204, None

    def write(self, function, path, kwargs):
        uid, action = path.removeprefix(unsorted.PATH + "/").split("/")
        assert (function is requests.post) == (action == "accept")
        assert kwargs["allow_redirects"] is False
        self.writes.append((uid, action, kwargs["json"]))
        if self.fail == "write":
            return 400, {}
        if not self.stuck:
            lead_id = self.rows.pop(uid)["_embedded"]["leads"][0]["id"]
            if action == "accept":
                self.statuses[lead_id] = self.after_accept or kwargs["json"]["status_id"]
            else:
                del self.statuses[lead_id]
        if self.fail == "lost_answer":
            raise TimeoutError("synthetic ambiguous outcome")
        return 200, {"uid": uid}


@pytest.fixture
def case(store, monkeypatch):
    monkeypatch.setenv("OISHA_CRM_PARALLEL_ENABLED", "1")
    monkeypatch.setenv("OISHA_CRM_PARALLEL_WRITEBACK", "1")
    monkeypatch.setenv("OISHA_CRM_PARALLEL_WORKER", "0")
    monkeypatch.setenv("OISHA_CRM_SELLER_ENUM_MAP_JSON", '{"71":5}')
    monkeypatch.setattr(api.runtime, "get_store", AsyncMock(return_value=store))
    monkeypatch.setattr(api.runtime, "wake", lambda: None)
    who = [Principal("synthetic-owner", Role.OWNER, "session")]
    monkeypatch.setattr(security, "authorize_connection", lambda request: who[0])
    app = FastAPI()
    app.include_router(api.router)
    asyncio.run(store.upsert("pipelines", PIPELINE, 100))
    amo = FakeAmo()
    sync = Sync(store, AmoRemote(amo), writeback=True, can_dispatch=lambda: True)
    asyncio.run(sync.run())
    with TestClient(app) as client:
        yield SimpleNamespace(client=client, who=who, amo=amo, store=store, sync=sync)


def inbox(case, query=""):
    return case.client.post(ROOT + "/snapshot?pipeline=1", json={"q": query}, headers=HEADERS).json()["unsorted"]


def decide(case, action="accept", uid="u1", key=None, **changes):
    body = {"request_id": key or str(uuid4()), "action": action, "confirmed": True, **changes}
    return case.client.post(f"{ROOT}/unsorted/{uid}", json=body, headers=HEADERS)


def progress(case, response):
    return case.client.get(f"{ROOT}/unsorted/operations/{response.json()['id']}").json()


def run(case):
    return asyncio.run(case.sync.run())


def test_owner_sees_the_same_list_as_amocrm(case):
    result = inbox(case)
    assert result["total"] == 2 and result["can_act"] is True and result["target"] == "New"
    first = result["items"][0]
    assert (first["name"], first["source"], first["text"]) == ("Synthetic One", "Telegram", "Synthetic question")
    assert "avatar" not in json.dumps(result)
    assert [i["uid"] for i in inbox(case, "second")["items"]] == ["u2"]
    assert case.client.get(ROOT + "/snapshot?pipeline=2").json()["unsorted"]["total"] == 0
    assert case.client.get(ROOT + "/snapshot").json()["unsorted"] is None
    # A request handled in amoCRM leaves the list on the next sync.
    del case.amo.rows["u1"]
    run(case)
    assert [i["uid"] for i in inbox(case)["items"]] == ["u2"]


def test_unread_list_is_unknown_not_zero(store):
    assert asyncio.run(unsorted.board(store, 1)) is None


@pytest.mark.parametrize("broken", ["list", "row"])
def test_failed_read_keeps_the_last_list_and_the_deal_sync(case, broken):
    before = asyncio.run(case.store.meta(unsorted.META))
    if broken == "list":
        case.amo.fail = "list"
    else:
        case.amo.rows["bad"] = {"uid": None}
    case.sync.clock = lambda: time.time() + 60
    assert run(case)["state"] == "ready"
    assert asyncio.run(case.store.meta(unsorted.META)) == before


def test_every_page_is_read(case):
    calls = []

    async def request(method, path, params):
        calls.append(params["page"])
        return {"_embedded": {"unsorted": [row(f"p{params['page']}", params["page"])]},
                "_links": {"next": {"href": "synthetic"}} if params["page"] < 3 else {}}
    case.sync.remote.request = request
    asyncio.run(case.store.lease(case.sync.token))
    asyncio.run(unsorted.pull(case.sync))
    assert calls == [1, 2, 3] and inbox(case)["total"] == 3


@pytest.mark.parametrize("category, metadata, label, name", [
    ("sip", {"from": "synthetic caller"}, "Qoʻngʻiroq", "synthetic caller"),
    ("mail", {"from": {"name": "", "email": "qa@example.test"}, "subject": "Hi"}, "Pochta", "qa@example.test"),
    ("forms", {"form_name": "Landing", "ip": "192.0.2.1"}, "Sayt formasi", "Landing"),
    ("chats", {"service": "instagram_business_comments", "client": {"name": "A"}}, "Instagram izohi", "A"),
    ("chats", {"service": "instagram_business"}, "Instagram", ""),
    ("chats", None, "Suhbat", ""),
])
def test_source_labels(category, metadata, label, name):
    item = unsorted.parse(row(category=category, metadata=metadata, source_name=None))
    assert (item["source"], item["name"]) == (label, name)
    assert "192.0.2.1" not in json.dumps(item)


def test_seller_neither_sees_nor_decides(case):
    case.who[0] = Principal("71", Role.SELLER, "session")
    assert inbox(case) is None
    assert decide(case).status_code == 403
    case.who[0] = Principal("synthetic-target", Role.TARGETOLOG, "session")
    assert inbox(case)["can_act"] is False
    assert decide(case).status_code == 403
    assert case.amo.writes == []


def test_request_guards(case, monkeypatch):
    assert decide(case, confirmed=False).status_code == 422
    assert decide(case, action="delete").status_code == 422
    assert decide(case, uid="missing").status_code == 404
    assert decide(case, uid="a.b").status_code == 422
    body = {"request_id": str(uuid4()), "action": "decline", "confirmed": True}
    assert case.client.post(ROOT + "/unsorted/u1", json=body).status_code == 403
    monkeypatch.setenv("OISHA_CRM_PARALLEL_WRITEBACK", "0")
    assert decide(case).status_code == 409
    assert inbox(case)["can_act"] is False


def test_repeat_is_idempotent_and_second_decision_waits(case):
    key = str(uuid4())
    assert decide(case, key=key).status_code == 202
    assert decide(case, key=key).json()["id"] == key
    assert decide(case, "decline", key=key).status_code == 409
    assert decide(case, "decline").status_code == 409
    assert inbox(case)["items"][0]["operation"]["state"] == "queued"
    run(case)
    assert len(case.amo.writes) == 1


@pytest.mark.parametrize("moved_on", [None, SECOND])
def test_accept_is_sent_once_and_read_back(case, moved_on):
    case.amo.after_accept = moved_on
    response = decide(case)
    run(case)
    assert case.amo.writes == [("u1", "accept", {"status_id": NEW})]
    assert (progress(case, response)["state"], progress(case, response)["reason"]) == (
        "applied", "unsorted_accept_verified")
    assert [i["uid"] for i in inbox(case)["items"]] == ["u2"]
    run(case)
    assert len(case.amo.writes) == 1


def test_decline_is_sent_once_and_read_back(case):
    response = decide(case, "decline")
    run(case)
    assert case.amo.writes == [("u1", "decline", {})]
    assert progress(case, response)["reason"] == "unsorted_decline_verified"
    page = case.client.get(ROOT + "/snapshot?pipeline=1").json()["operation_page"]
    assert page["delivery"]["sent"] == 1


def test_already_handled_in_amocrm_sends_nothing(case):
    response = decide(case, "decline")
    del case.amo.rows["u1"]
    case.amo.statuses[501] = NEW
    run(case)
    assert case.amo.writes == [] and case.amo.statuses[501] == NEW
    assert (progress(case, response)["state"], progress(case, response)["reason"]) == ("discarded", "unsorted_gone")


@pytest.mark.parametrize("changes", [{"pipeline_id": 2}, {"_embedded": {"leads": [{"id": 777}]}}])
def test_changed_request_is_a_conflict_the_owner_can_discard(case, changes):
    response = decide(case, "decline")
    case.amo.rows["u1"].update(changes)
    run(case)
    assert case.amo.writes == [] and progress(case, response)["state"] == "conflict"
    path = f"{ROOT}/operations/{response.json()['id']}/discard"
    assert case.client.post(path, headers=HEADERS).json() == {"state": "discarded"}


@pytest.mark.parametrize("action", ["accept", "decline"])
def test_lost_answer_is_checked_and_never_repeated(case, action):
    case.amo.fail = "lost_answer"
    response = decide(case, action)
    run(case)
    assert progress(case, response)["state"] == "uncertain"
    case.amo.fail = None
    run(case)
    assert (progress(case, response)["state"], progress(case, response)["reason"]) == (
        "applied", "matched_after_uncertain")
    assert len(case.amo.writes) == 1


@pytest.mark.parametrize("problem", ["rejected", "ignored"])
def test_write_without_effect_needs_review(case, problem):
    if problem == "rejected":
        case.amo.fail = "write"
    else:
        case.amo.stuck = True
    response = decide(case, "decline")
    run(case)
    assert progress(case, response)["state"] == "uncertain"
    run(case)
    assert progress(case, response)["reason"] == "ambiguous_write_review_required"
    assert len(case.amo.writes) == 1 and inbox(case)["total"] == 2


def test_decline_is_not_confirmed_while_the_deal_lives(case):
    """The request left the inbox, but somebody accepted it at the same moment."""
    case.amo.fail = "lost_answer"
    response = decide(case, "decline")
    run(case)
    case.amo.fail = None
    case.amo.statuses[501] = NEW
    run(case)
    assert progress(case, response)["state"] == "conflict"


def test_quiet_hours_and_revoked_access_send_nothing(case, monkeypatch):
    case.sync.can_dispatch = lambda: False
    response = decide(case)
    run(case)
    assert progress(case, response)["reason"] == "quiet_hours_deferred"
    case.sync.can_dispatch = lambda: True
    monkeypatch.setattr("src.services.core.crm.parallel.write_scope._allowed", lambda operation: False)
    run(case)
    assert progress(case, response)["reason"] == "actor_access_changed"
    assert case.amo.writes == []
