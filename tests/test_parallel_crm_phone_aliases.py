"""Synthetic mirror and mock writes only. No customer data or outbound calls."""
import asyncio
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api import security
from src.api.rbac import Permission, Principal, Role
from src.api.routes import parallel_crm, simple_crm
from src.services.core.crm.parallel import duplicates, runtime
from src.services.core.crm.parallel.storage import SQLiteMirror
from src.services.core.crm.parallel.store import Store
from src.services.core.crm.seller_field import seller_field_payload
from src.services.core.leads import callback_receipts as receipts
from src.services.core.leads import callback_roster, meta_replay

BASE = "/api/crm/parallel"
CREATES = (BASE + "/leads", "/api/simple-crm/leads")
OWNER = Principal("owner", Role.OWNER, "session")
ALPHA = Principal("alpha", Role.SELLER, "session")
BETA = Principal("beta", Role.SELLER, "session")
PHONE = "+447000000000"
ALIAS = "00 44 7000 000000"
BODY = {"name": "Synthetic", "phone": PHONE}


@pytest.fixture
def panel(tmp_path, monkeypatch):
    who = [OWNER]
    monkeypatch.setattr(security, "authorize_connection", lambda request: who[0])
    app = FastAPI()
    app.include_router(parallel_crm.router)
    app.include_router(simple_crm.router)
    monkeypatch.setattr(receipts, "_DB_PATH", tmp_path / "no-receipts.db")
    monkeypatch.setattr(receipts, "_BACKUP_FOLDER", tmp_path / "archives")
    directory = {key: callback_roster.Seller(name, "Synthetic", key)
                 for name, key in (("alpha", "a" * 64), ("beta", "b" * 64))}
    monkeypatch.setattr(callback_roster, "directory", lambda: directory)
    monkeypatch.setenv("OISHA_CRM_SELLER_ENUM_MAP_JSON", json.dumps({"alpha": 10, "beta": 11}))
    monkeypatch.setenv("OISHA_CRM_PARALLEL_ENABLED", "1")
    monkeypatch.setenv("OISHA_CRM_PARALLEL_WRITEBACK", "1")
    path = tmp_path / "mirror.sqlite"
    path.touch()
    store = Store(SQLiteMirror(path))
    asyncio.run(store.init())
    now = int(time.time())
    asyncio.run(store.set_metadata({"sync": {"state": "ready"}, "cursor_contacts": now, "cursor_leads": now,
                                    "checked_contacts": now, "checked_leads": now}))
    monkeypatch.setattr(runtime, "get_store", AsyncMock(return_value=store))
    writer = Mock(create_lead=AsyncMock(return_value=99), add_lead_note=Mock(return_value=True))
    monkeypatch.setattr(simple_crm, "_amocrm", lambda: writer)
    client = TestClient(app, headers={"origin": "http://testserver", "X-Oisha-CRM": "1"})
    return SimpleNamespace(client=client, who=who, store=store, now=now, writer=writer)


def _add(panel, cid, seller, *phones, status=99):
    fields = [{"field_code": "PHONE", "values": [{"value": phone} for phone in phones]}]
    asyncio.run(panel.store.upsert("contacts", {"id": cid, "custom_fields_values": fields}, panel.now))
    deal = {"id": cid + 100, "status_id": status, "pipeline_id": cid + 10,
            "custom_fields_values": seller_field_payload(seller), "_embedded": {"contacts": [{"id": cid}]}}
    asyncio.run(panel.store.upsert("leads", deal, panel.now))


def _check(panel, who, number):
    panel.who[0] = who
    result = panel.client.post(BASE + "/phone-check", json={**BODY, "phone": number})
    assert result.status_code == 200 and result.headers["cache-control"] == "no-store"
    return result.json()


def _overlaps(panel, who):
    panel.who[0] = who
    result = panel.client.get(BASE + "/overlaps")
    assert result.status_code == 200 and result.headers["cache-control"] == "no-store"
    return result.json()


def test_both_directions_and_overlap_groups_use_only_visible_open_deals(panel):
    _add(panel, 1, 10, ALIAS)
    _add(panel, 2, 11, PHONE)
    _add(panel, 3, 10, PHONE, status=142)
    for number in (PHONE, ALIAS):
        assert _check(panel, ALPHA, number) == {
            "matched": True, "open": 1, "lead_ids": [101], "pipeline_ids": {"101": 11}}
        assert _check(panel, BETA, number) == {
            "matched": True, "open": 1, "lead_ids": [102], "pipeline_ids": {"102": 12}}
        assert _check(panel, OWNER, number) == {
            "matched": True, "open": 2, "lead_ids": [102, 101], "pipeline_ids": {"101": 11, "102": 12}}
    clear = {"shared_numbers": 0, "groups": [], "common_contact": [], "pipeline_ids": {}}
    assert _overlaps(panel, ALPHA) == _overlaps(panel, BETA) == clear
    assert _overlaps(panel, OWNER) == {
        "shared_numbers": 1, "groups": [[102, 101]], "common_contact": [False],
        "pipeline_ids": {"101": 11, "102": 12}}


@pytest.mark.parametrize("path", CREATES)
@pytest.mark.parametrize("stored,entered", [(ALIAS, PHONE), (PHONE, ALIAS)])
def test_post_rechecks_new_alias_even_after_clean_preflight(panel, path, stored, entered):
    _add(panel, 1, 11, entered)
    assert _check(panel, ALPHA, entered)["matched"] is False
    _add(panel, 2, 10, stored)
    reply = panel.client.post(path, json={**BODY, "phone": entered})
    assert reply.status_code == 409 and PHONE not in reply.text and "102" not in reply.text
    panel.writer.create_lead.assert_not_awaited()
    panel.who[0] = OWNER
    assert panel.client.post(path, json={**BODY, "phone": entered, "confirm_separate": True}).is_success
    panel.writer.create_lead.assert_awaited_once()
    sent = panel.writer.create_lead.await_args.kwargs
    assert sent["separate_contact"] is True and sent["phone"] == entered.replace(" ", "")


@pytest.mark.parametrize("path", CREATES)
@pytest.mark.parametrize("scope", [(), (Permission.LEAD_READ_ASSIGNED.value,)])
def test_unscoped_writer_cannot_infer_global_matches_or_bypass_with_confirmation(panel, path, scope):
    panel.who[0] = Principal("service", Role.SERVICE, "bearer", frozenset((*scope, Permission.LEAD_WRITE.value)))
    for confirm in (False, True):
        assert panel.client.post(path, json={**BODY, "confirm_separate": confirm}).status_code == 403
    runtime.get_store.assert_not_awaited()
    panel.writer.create_lead.assert_not_awaited()


def test_aliases_count_once_and_ambiguous_meta_replay_stays_on_hold(panel):
    _add(panel, 1, 10, PHONE, ALIAS)
    assert asyncio.run(meta_replay._phone_check(PHONE)) is None
    _add(panel, 2, 10, ALIAS)
    _add(panel, 3, 10, PHONE + " ext 00")
    _add(panel, 4, 10, "+1" + PHONE[1:])
    assert asyncio.run(meta_replay._phone_check(PHONE)) == "ambiguous_phone"
    assert asyncio.run(meta_replay._phone_check("+00" + PHONE[1:])) == "ambiguous_phone"
    assert _overlaps(panel, ALPHA) == {
        "shared_numbers": 1, "groups": [[102, 101]], "common_contact": [False],
        "pipeline_ids": {"101": 11, "102": 12}}
    contacts, deals = asyncio.run(duplicates.phone_index(panel.store, None))
    assert contacts[PHONE[1:]] == {1, 2} and deals[PHONE[1:]] == {101, 102}
    assert "00" + PHONE[1:] not in contacts


@pytest.mark.parametrize("length", [10, 13, 14, 15])
def test_imported_international_prefix_does_not_consume_number_length(panel, length):
    number = "44" + "0" * (length - 2)
    _add(panel, 1, 10, "00" + number)
    assert _check(panel, ALPHA, "+" + number)["lead_ids"] == [101]
    assert _check(panel, BETA, "+" + number)["matched"] is False
    # A warning key must never change exact remote binding or receipt identity.
    assert duplicates.digits("00" + number) != duplicates.digits("+" + number)


@pytest.mark.parametrize("raw", ["00447000000", "000447000000000", "00447000000000 ext 9",
                                 "00447000000000/1", "001234567890123456", "0447000000000"])
def test_partial_or_mixed_prefixes_do_not_collapse_into_a_valid_match(raw):
    assert duplicates.overlap_key(raw) != duplicates.overlap_key(PHONE)
    assert duplicates.overlap_key(raw) == duplicates.digits(raw)


@pytest.mark.parametrize("path", CREATES)
def test_long_import_support_does_not_expand_manual_write_validation(panel, path):
    long_number = {**BODY, "phone": "00447000000000000"}
    assert panel.client.post(BASE + "/phone-check", json=long_number).status_code == 422
    for confirm in (True, False):
        assert panel.client.post(path, json={**long_number, "confirm_separate": confirm}).status_code == 422
    runtime.get_store.assert_not_awaited()
    panel.writer.create_lead.assert_not_awaited()


def test_mirror_warning_key_never_replaces_the_original_receipt_probe(panel):
    # The first 00 is a dialling prefix. Do not interpret the remaining 8998 again
    # as a legacy local prefix when checking a historical website receipt.
    number = "008998900000000"
    receipts.receive("Synthetic legacy", "+" + number, {}, local_only=True)
    assert _check(panel, OWNER, number).get("website_match") is True
    for path in CREATES:
        assert panel.client.post(path, json={**BODY, "phone": number}).status_code == 409
    panel.writer.create_lead.assert_not_awaited()
