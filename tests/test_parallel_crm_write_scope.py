"""Synthetic identities and an isolated outbox. No live credentials or CRM requests."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api import security
from src.api.rbac import Principal, Role
from src.api.crm.routes import parallel_crm as api
from src.services.core.crm import team_roster
from src.services.core.crm.parallel.schema import revision
from src.services.core.crm.parallel.sync import Sync
from tests.test_parallel_crm import FakeRemote, lead, seller, store as store

ROOT = "/api/crm/parallel"
HEADERS = {"Origin": "http://testserver", "X-Oisha-CRM": "1"}
MAPPING = "OISHA_CRM_SELLER_ENUM_MAP_JSON"
PROXIES = "OISHA_PROXY_ROLE_MAP_JSON"
PATCH = {"name": "Synthetic new"}
NOTE = {"note": "Synthetic activity"}
TASK = {"task": {"text": "Synthetic task", "complete_till": 2000000000}}


@pytest.fixture
def case(store, monkeypatch, tmp_path):
    roster = tmp_path / "synthetic-roster.sqlite"
    roster.touch()
    monkeypatch.setattr(team_roster, "DEFAULT_DB_PATH", str(roster))
    monkeypatch.setenv(MAPPING, '{"71":5,"72":6}')
    monkeypatch.setenv("OISHA_CRM_PARALLEL_ENABLED", "1")
    monkeypatch.setenv("OISHA_CRM_PARALLEL_WRITEBACK", "1")
    monkeypatch.setenv("OISHA_CRM_PARALLEL_WORKER", "0")
    monkeypatch.setattr(api.runtime, "get_store", AsyncMock(return_value=store))
    monkeypatch.setattr(api.runtime, "wake", lambda: None)
    staff = [SimpleNamespace(role="seller", tg_user_id=71), SimpleNamespace(role="seller", tg_user_id=72)]
    monkeypatch.setattr(team_roster, "get_active_staff", lambda: staff)
    who = [Principal("71", Role.SELLER, "session")]
    monkeypatch.setattr(security, "authorize_connection", lambda request: who[0])
    app = FastAPI()
    app.include_router(api.router)
    remote = FakeRemote()
    monkeypatch.setattr(api.runtime, "get_remote", lambda: remote)
    remote.item = lead(custom_fields_values=seller(5))
    remote.client = SimpleNamespace(CLOSED_LEAD_STATUS_IDS={142, 143})
    asyncio.run(store.upsert("leads", remote.item, 100))
    monkeypatch.setattr("src.services.core.crm.non_client_filter.is_lead_marked_as_non_client",
                        AsyncMock(return_value=(False, "")))
    posts = []

    async def request(method, path, **kwargs):
        if method == "post":
            posts.append(kwargs["json"][0])
            kind = "notes" if path.endswith("notes") else "tasks"
            return {"_embedded": {kind: [{"id": 89}]}}
        return {"id": 89, "entity_id": 101, **posts[-1]}

    remote.request = request
    with TestClient(app) as client:
        yield SimpleNamespace(client=client, who=who, staff=staff, remote=remote, posts=posts,
                              sync=Sync(store, remote, writeback=True, can_dispatch=lambda: True),
                              store=store)


def submit(case, patch):
    body = {"request_id": str(uuid4()), "revision": revision(case.remote.item), "patch": patch}
    result = case.client.patch(ROOT + "/leads/101", json=body, headers=HEADERS)
    assert result.status_code == 202, result.text
    assert "actor" not in result.text and "scope" not in result.text
    return body["request_id"]


def dispatch(case, key):
    asyncio.run(case.sync.dispatch())
    return asyncio.run(case.store.operation(key))


@pytest.mark.parametrize("patch", [PATCH, NOTE, TASK])
@pytest.mark.parametrize("change", ["replace", "duplicate", "delete", "staff_left", "invalid"])
def test_seller_loses_access_while_lead_enum_stays_the_same(case, monkeypatch, patch, change):
    key = submit(case, patch)
    if change == "staff_left":
        case.staff.pop(0)
    else:
        monkeypatch.setenv(MAPPING, {
            "replace": '{"71":6,"72":5}', "duplicate": '{"71":5,"72":5}',
            "delete": "{}", "invalid": "broken",
        }[change])
    row = dispatch(case, key)
    assert (row["state"], row["reason"]) == ("conflict", "actor_access_changed")
    assert not case.remote.patches and not case.posts


@pytest.mark.parametrize("patch", [PATCH, NOTE, TASK])
@pytest.mark.parametrize("role", [Role.SELLER, Role.OWNER, Role.ADMIN])
def test_authorized_edit_survives_queue_and_does_not_replay(case, patch, role):
    case.who[0] = Principal("71" if role == Role.SELLER else "manager", role, "session")
    key = submit(case, patch)
    assert dispatch(case, key)["state"] == "applied"
    assert dispatch(case, key)["state"] == "applied"
    assert len(case.posts) + len(case.remote.patches) == 1


@pytest.mark.parametrize("patch", [PATCH, NOTE, TASK])
@pytest.mark.parametrize("point", ["claim", "readback"])
def test_access_changes_during_dispatch(case, monkeypatch, point, patch):
    key = submit(case, patch)
    original = case.store.transition

    async def transition(*args, **kwargs):
        ok = await original(*args, **kwargs)
        if ok and args[2] == "sending" and point == "claim":
            monkeypatch.setenv(MAPPING, "{}")
        return ok

    async def read(lead_id):
        if point == "readback" and (case.posts or case.remote.patches):
            monkeypatch.setenv(MAPPING, "{}")
        return dict(case.remote.item)

    monkeypatch.setattr(case.store, "transition", transition)
    monkeypatch.setattr(case.remote, "lead", read)
    row = dispatch(case, key)
    assert row["state"] == "conflict"
    assert row["reason"] == ("actor_access_changed" if point == "claim" else "actor_review_required")
    assert dispatch(case, key)["state"] == "conflict"
    assert len(case.posts) + len(case.remote.patches) == int(point == "readback")
    if patch != PATCH:
        assert asyncio.run(case.store.get("notes" if patch == NOTE else "tasks", 89)) is None


@pytest.mark.parametrize("state", ["queued", "uncertain"])
def test_revocation_before_already_matching_readback(case, monkeypatch, state):
    key = submit(case, PATCH)
    asyncio.run(case.store.state(key, state))
    case.remote.item.update(PATCH)
    monkeypatch.setenv(MAPPING, "{}")
    assert dispatch(case, key)["state"] == "conflict"
    assert not case.remote.patches


@pytest.mark.parametrize("marker", [None, "unknown", True, "seller:bearer"])
def test_missing_or_invalid_issuer_must_not_default_to_manager(case, marker):
    key = submit(case, PATCH)
    row = asyncio.run(case.store.operation(key))
    base = json.loads(row["base"])
    base.pop("actor_scope", None)
    if marker is not None:
        base["actor_scope"] = marker
    asyncio.run(case.store.sql("UPDATE parallel_crm_outbox SET base=? WHERE id=?", [json.dumps(base), key]))
    assert dispatch(case, key)["state"] == "conflict"
    assert not case.remote.patches


@pytest.mark.parametrize("change", ["keep", "revoked", "unmapped", "role"])
def test_trusted_proxy_subject_is_independent_of_telegram_roster(case, monkeypatch, change):
    case.who[0] = Principal("synthetic", Role.SELLER, "trusted_proxy")
    monkeypatch.setenv(PROXIES, '{"synthetic":"seller"}')
    monkeypatch.setenv(MAPPING, '{"synthetic":5}')
    key = submit(case, PATCH)
    if change == "unmapped":
        monkeypatch.setenv(MAPPING, "{}")
    elif change == "revoked":
        monkeypatch.setenv(PROXIES, "{}")
    elif change == "role":
        monkeypatch.setenv(PROXIES, '{"synthetic":"viewer"}')
    assert dispatch(case, key)["state"] == ("applied" if change == "keep" else "conflict")
    assert len(case.remote.patches) == int(change == "keep")


@pytest.mark.parametrize("original", [Role.OWNER, Role.SELLER])
def test_same_subject_does_not_transfer_journal_between_scopes(case, original):
    case.who[0] = Principal("71", original, "session" if original == Role.OWNER else "trusted_proxy")
    key = submit(case, PATCH)
    case.who[0] = Principal("71", Role.SELLER, "session")
    assert case.client.get(ROOT + "/snapshot").json()["operations"] == []
    path = ROOT + "/operations/" + key + "/discard"
    assert case.client.post(path, headers=HEADERS).status_code == 404
    case.who[0] = Principal("manager", Role.ADMIN, "session")
    assert case.client.post(path, headers=HEADERS).status_code == 200


def test_missing_roster_does_not_fall_back_to_static_seller(case, monkeypatch, tmp_path):
    key = submit(case, PATCH)
    missing = tmp_path / "missing.sqlite"
    monkeypatch.setattr(team_roster, "DEFAULT_DB_PATH", str(missing))
    assert dispatch(case, key)["state"] == "conflict"
    assert not missing.exists() and not case.remote.patches


def test_unavailable_staff_history_at_final_verification_never_replays(case, monkeypatch):
    from src.services.core.crm.staff_changes import StaffChangesUnavailable

    key = submit(case, NOTE)
    original = case.store.upsert_for_operation

    async def update(kind, *args):
        changed = await original(kind, *args)
        if kind == "notes":
            def unavailable():
                raise StaffChangesUnavailable("synthetic")

            monkeypatch.setattr(team_roster, "get_active_staff", unavailable)
        return changed

    monkeypatch.setattr(case.store, "upsert_for_operation", update)
    assert dispatch(case, key)["reason"] == "actor_review_required"
    assert dispatch(case, key)["state"] == "conflict"
    assert len(case.posts) == 1


@pytest.mark.parametrize("role,expected", [("admin", "applied"), ("seller", "conflict")])
def test_proxy_manager_authorization_must_survive_delay(case, monkeypatch, role, expected):
    monkeypatch.setenv(PROXIES, '{"manager":"admin"}')
    case.who[0] = Principal("manager", Role.ADMIN, "trusted_proxy")
    key = submit(case, PATCH)
    monkeypatch.setenv(PROXIES, json.dumps({"manager": role}))
    assert dispatch(case, key)["state"] == expected
    assert len(case.remote.patches) == int(expected == "applied")


def test_cannot_enqueue_after_mapping_changes_during_stage_validation(case, monkeypatch):
    original = case.store.get

    async def change(kind, entity_id):
        if kind == "pipelines":
            monkeypatch.setenv(MAPPING, '{"71":6,"72":5}')
            return {"_embedded": {"statuses": [{"id": 11}]}}
        return await original(kind, entity_id)

    monkeypatch.setattr(case.store, "get", change)
    body = {"request_id": str(uuid4()), "revision": revision(case.remote.item), "patch": {"status_id": 11}}
    response = case.client.patch(ROOT + "/leads/101", json=body, headers=HEADERS)
    assert response.status_code == 404
    assert not asyncio.run(case.store.operations())
