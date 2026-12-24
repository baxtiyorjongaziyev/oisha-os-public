"""Synthetic website and mirror data only. Neither CRM nor the public website is contacted."""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api import security
from src.api.rbac import Permission, Principal, Role
from src.api.routes import parallel_crm, simple_crm
from src.services.core.crm.parallel import duplicates, phone_guard, runtime
from src.services.core.crm.parallel.read_guard import ReadsBlocked
from src.services.core.crm.seller_field import seller_field_payload
from src.services.core.leads import callback_assignments as assignments
from src.services.core.leads import callback_receipts as receipts
from src.services.core.leads import callback_roster

BASE = "/api/crm/parallel"
CHECK = BASE + "/phone-check"
CREATES = (BASE + "/leads", "/api/simple-crm/leads")
PHONE = "+998900000000"
BODY = {"phone": PHONE, "name": "Synthetic manual"}
CLEAR = {"matched": False, "open": 0, "lead_ids": [], "pipeline_ids": {}}
OWNER = Principal("synthetic-owner", Role.OWNER, "session")
ALPHA = Principal("alpha", Role.SELLER, "session", path_prefix="/api/seller-panel,/api/crm/parallel")
BETA = Principal("beta", Role.SELLER, "session")
KEY = "a" * 64
OTHER = "b" * 64


@pytest.fixture
def panel(tmp_path, monkeypatch):
    who = [OWNER]
    monkeypatch.setattr(security, "authorize_connection", lambda connection: who[0])
    app = FastAPI()
    app.include_router(parallel_crm.router)
    app.include_router(simple_crm.router)
    client = TestClient(app, headers={"origin": "http://testserver", "X-Oisha-CRM": "1"})
    monkeypatch.setattr(receipts, "_DB_PATH", tmp_path / "synthetic.db")
    sellers = {KEY: callback_roster.Seller("alpha", "Synthetic A", KEY),
               OTHER: callback_roster.Seller("beta", "Synthetic B", OTHER)}
    monkeypatch.setattr(callback_roster, "directory", lambda: sellers)
    monkeypatch.setenv("OISHA_CRM_SELLER_ENUM_MAP_JSON", json.dumps({"alpha": 10, "beta": 11}))
    monkeypatch.setenv("OISHA_CRM_PARALLEL_ENABLED", "1")
    monkeypatch.setenv("OISHA_CRM_PARALLEL_WRITEBACK", "1")
    db = SimpleNamespace(meta=AsyncMock(return_value={}))
    monkeypatch.setattr(runtime, "get_store", AsyncMock(return_value=db))
    monkeypatch.setattr(phone_guard, "checkpoint", AsyncMock(return_value={"phone_revision": 1}))
    monkeypatch.setattr(duplicates, "phone_snapshot", AsyncMock(return_value=({}, {}, {}, set())))
    writer = Mock(create_lead=AsyncMock(return_value=99), add_lead_note=Mock(return_value=True))
    writer.get_lead = AsyncMock(return_value={"id": 99, "pipeline_id": simple_crm.SALES_PIPELINE_ID,
                                              "custom_fields_values": seller_field_payload(11)})
    monkeypatch.setattr(simple_crm, "_amocrm", lambda: writer)
    return SimpleNamespace(client=client, who=who, sellers=sellers, db=db, writer=writer)


def _check(panel, who=OWNER, phone=PHONE):
    panel.who[0] = who
    response = panel.client.post(CHECK, json={**BODY, "phone": phone})
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    assert all(value not in response.text for value in (PHONE, "Synthetic", KEY, OTHER, "receipt_id", "seller_key"))
    return response.json()


def _assign(key=KEY):
    item = receipts.review()["items"][0]
    assignments.change(item["id"], item["version"], item["stamp"], key, OWNER.subject)


def test_website_match_exists_only_for_the_current_assignee_and_owner(panel):
    assert _check(panel) == _check(panel, ALPHA) == CLEAR
    assert not receipts._DB_PATH.exists()
    receipts.receive("Synthetic website", PHONE, {}, local_only=True)
    assert _check(panel, ALPHA) == CLEAR
    owner = _check(panel)
    assert owner["matched"] and owner["website_match"] and owner["contact_match"] is False
    assert owner["open"] == 0 and owner["lead_ids"] == [] and "saytdan" in owner["warning"]
    assert "CRMʼda bor" not in owner["warning"]
    assert _check(panel, Principal("trusted", Role.OWNER, "trusted_proxy")) == owner
    _assign()
    original = receipts._DB_PATH.read_bytes()
    assert _check(panel, ALPHA) == owner
    assert _check(panel, BETA) == _check(panel, ALPHA, "+998900000001") == CLEAR
    assert receipts._DB_PATH.read_bytes() == original
    _assign(None)
    assert _check(panel, ALPHA) == CLEAR
    assert _check(panel) == owner
    _assign(OTHER)
    assert _check(panel, ALPHA) == CLEAR and _check(panel, BETA) == owner
    del panel.sellers[OTHER]
    assert _check(panel, BETA) == CLEAR


@pytest.mark.parametrize("who", [
    Principal("admin", Role.ADMIN, "session"), Principal("alpha", Role.SELLER, "trusted_proxy"),
    Principal("alpha", Role.SELLER, "session", path_prefix=CHECK),
    Principal("owner", Role.OWNER, "session", path_prefix=CHECK), Principal("owner", Role.OWNER, "token"),
    Principal("svc", Role.SERVICE, "bearer", frozenset({Permission.LEAD_READ_ALL.value, Permission.LEAD_WRITE.value})),
])
def test_no_website_signal_for_unentitled_roles_even_during_storage_failure(panel, who, monkeypatch):
    receipts.receive("Synthetic", PHONE, {}, local_only=True)
    _assign()
    assert _check(panel, who) == CLEAR
    monkeypatch.setattr(receipts, "reader", Mock(side_effect=AssertionError("No private journal access")))
    assert _check(panel, who) == CLEAR


@pytest.mark.parametrize("stored,entered", [
    (PHONE, "90 000 00 00"), (PHONE, "998900000000.0"), (PHONE, "00998900000000"),
    ("+00998900000000", PHONE), ("+8998900000000", PHONE), ("+0998900000000", PHONE),
    ("+447000000000", "00447000000000"),
])
def test_website_aliases_warn_without_linking(panel, stored, entered):
    receipts.receive("Synthetic website", stored, {}, local_only=True)
    assert _check(panel, phone=entered)["website_match"] is True
    assert _check(panel, BETA, entered) == CLEAR


@pytest.mark.parametrize("result", [
    None, {}, {"hold": "ambiguous_phone"}, {"lead_id": 10}, {"lead_id": 10, "task": True},
])
def test_pending_and_failed_forwarding_are_visible_only_to_owner(panel, result):
    claim = receipts.receive("Synthetic", PHONE, {})
    if result is not None:
        receipts.record_result(claim, result)
    if result and result.get("task"):
        assert _check(panel) == CLEAR
    else:
        assert _check(panel)["website_match"] is True
    assert _check(panel, BETA) == CLEAR


def test_mirror_and_journal_coverage_are_independent(panel, monkeypatch):
    receipts.receive("Synthetic website", PHONE, {}, local_only=True)
    _assign()
    duplicates.phone_snapshot.return_value = ({PHONE[1:]: {44}}, {PHONE[1:]: {45}}, {45: 3}, set())
    both = _check(panel, ALPHA)
    assert both["matched"] and both["website_match"] and both["contact_match"]
    assert both["lead_ids"] == [45] and both["pipeline_ids"] == {"45": 3} and both["open"] == 1
    assert "CRMʼda bor" in both["warning"] and "saytdan" in both["warning"]
    assert _check(panel, BETA) == {"matched": True, "open": 1, "lead_ids": [45], "pipeline_ids": {"45": 3}}
    phone_guard.checkpoint.return_value = None
    stale = _check(panel, ALPHA)
    assert stale["matched"] is None and stale["website_match"] and "open" not in stale
    assert _check(panel, BETA) == {"matched": None}
    phone_guard.checkpoint.return_value = {"phone_revision": 1}
    monkeypatch.setattr(receipts, "reader", Mock(side_effect=PermissionError))
    unavailable = _check(panel, ALPHA)
    assert unavailable["lead_ids"] == [45] and "tekshirib boʻlmadi" in unavailable["warning"]
    assert "website_match" not in unavailable
    duplicates.phone_snapshot.return_value = ({}, {}, {}, set())
    assert _check(panel, ALPHA) == _check(panel, BETA) == {"matched": None}


@pytest.mark.parametrize("path", CREATES)
def test_visible_request_requires_explicit_confirmation_even_after_clean_preflight(panel, path):
    assert _check(panel) == CLEAR
    receipts.receive("Synthetic", PHONE, {}, local_only=True)
    original = receipts._DB_PATH.read_bytes()
    assert panel.client.post(path, json=BODY).status_code == 409
    assert panel.client.post(path, json={**BODY, "confirm_separate": "true"}).status_code == 422
    panel.writer.create_lead.assert_not_awaited()
    reply = panel.client.post(path, json={**BODY, "confirm_separate": True})
    assert reply.status_code in (200, 201)
    panel.writer.create_lead.assert_awaited_once()
    assert panel.writer.create_lead.await_args.kwargs["separate_contact"] is True
    assert receipts._DB_PATH.read_bytes() == original


@pytest.mark.parametrize("path", CREATES)
def test_direct_post_does_not_disclose_a_foreign_assignment(panel, path):
    receipts.receive("Synthetic", PHONE, {}, local_only=True)
    _assign()
    panel.who[0] = Principal("alpha", Role.SELLER, "session")
    assert panel.client.post(path, json=BODY).status_code == 409
    panel.writer.create_lead.assert_not_awaited()
    panel.who[0] = BETA
    assert panel.client.post(path, json=BODY).status_code in (200, 201)
    panel.writer.create_lead.assert_awaited_once()


def test_roster_outage_and_read_hold_do_not_disclose_ownership_or_allow_unchecked_creation(panel):
    receipts.receive("Synthetic", PHONE, {}, local_only=True)
    _assign()
    panel.sellers.clear()
    assert _check(panel, ALPHA) == _check(panel, BETA, "+998900000001") == {"matched": None}
    assert panel.client.post(CREATES[0], json=BODY).status_code == 409
    panel.who[0] = OWNER
    runtime.get_store.side_effect = ReadsBlocked(30)
    for path in (CHECK, *CREATES):
        for confirm in (False, True):
            response = panel.client.post(path, json={**BODY, "confirm_separate": confirm})
            assert response.status_code == 503 and response.headers["X-Oisha-CRM-Reads"] == "blocked"
    panel.writer.create_lead.assert_not_awaited()


@pytest.mark.parametrize("problem", ["missing", "empty", "unreadable"])
def test_absent_journal_with_prior_history_is_unknown_and_never_silently_recreated(panel, tmp_path, monkeypatch, problem):
    folder = tmp_path / "private-backups"
    monkeypatch.setattr(receipts, "_BACKUP_FOLDER", folder)
    if problem == "unreadable":
        folder.write_text("synthetic unexpected file", encoding="utf-8")
    else:
        folder.mkdir()
        (folder / "callbacks-2026-12-19.sqlite").write_bytes(b"synthetic name only")
    if problem == "empty":
        receipts._DB_PATH.touch(mode=0o600)
    assert _check(panel, ALPHA) == _check(panel) == {"matched": None}
    assert panel.client.get(BASE + "/callbacks").status_code == 503
    for path in CREATES:
        assert panel.client.post(path, json=BODY).status_code == 409
    panel.writer.create_lead.assert_not_awaited()
    with pytest.raises(OSError):
        receipts.receive("Synthetic", PHONE, {}, local_only=True)
    if problem == "empty":
        assert receipts._DB_PATH.stat().st_size == 0
    else:
        assert not receipts._DB_PATH.exists()
