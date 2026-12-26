"""Isolated website receipts and local mirror, never uses a production account or external source."""
import asyncio
import json
import re
import shutil
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api import security
from src.api.crm.navigation import CALLBACKS, INBOX
from src.api.rbac import Principal, Role
from src.api.crm.routes import parallel_crm
from src.services.core.crm.parallel import duplicates, runtime
from src.services.core.crm.parallel.read_guard import ReadsBlocked
from src.services.core.crm.parallel.storage import SQLiteMirror
from src.services.core.crm.parallel.store import Store
from src.services.core.crm.seller_field import seller_field_payload
from src.services.core.leads import callback_assignments as assignments
from src.services.core.leads import callback_receipts as receipts
from src.services.core.leads import callback_roster

PHONE = "+998900000000"
OWNER = Principal("owner", Role.OWNER, "session")
ALPHA = Principal("alpha", Role.SELLER, "session", path_prefix="/api/seller-panel,/api/crm/parallel")
BETA = Principal("beta", Role.SELLER, "session")
KEY = "a" * 64
OTHER = "b" * 64
CHECK = CALLBACKS + "/compare"
HEADERS = {"origin": "http://testserver", "X-Oisha-CRM": "1"}


def _assign(key):
    row = receipts.review()["items"][0]
    assignments.change(row["id"], row["version"], row["stamp"], key, OWNER.subject)


def _new(phone=PHONE):
    receipts.receive("Synthetic customer", phone, {}, local_only=True)
    _assign(KEY)


@pytest.fixture
def web(tmp_path, monkeypatch):
    who = [OWNER]
    monkeypatch.setattr(security, "authorize_connection", lambda request: who[0])
    app = FastAPI()
    app.include_router(parallel_crm.router)
    monkeypatch.setattr(receipts, "_DB_PATH", tmp_path / "journal.db")
    monkeypatch.setattr(receipts, "_BACKUP_FOLDER", tmp_path / "archives")
    sellers = {KEY: callback_roster.Seller("alpha", "Synthetic seller", KEY),
               OTHER: callback_roster.Seller("beta", "Second seller", OTHER)}
    monkeypatch.setattr(callback_roster, "directory", lambda: sellers)
    monkeypatch.setenv("OISHA_CRM_SELLER_ENUM_MAP_JSON", json.dumps({"alpha": 10, "beta": 11}))
    monkeypatch.setenv("OISHA_CRM_PARALLEL_ENABLED", "1")
    now = int(time.time())
    monkeypatch.setattr(receipts, "time", SimpleNamespace(time=lambda: now - 70))
    monkeypatch.setattr(assignments, "time", SimpleNamespace(time=lambda: now - 50))
    path = tmp_path / "mirror.sqlite"
    path.touch()
    store = Store(SQLiteMirror(path))
    asyncio.run(store.init())
    monkeypatch.setattr(runtime, "_store", store)
    monkeypatch.setattr(runtime, "_initialized", True)
    meta = {"sync": {"state": "ready"}, "cursor_contacts": now - 11, "cursor_leads": now - 12,
            "checked_contacts": now - 10, "checked_leads": now - 10}
    asyncio.run(store.set_metadata(meta))
    return SimpleNamespace(client=TestClient(app), who=who, sellers=sellers, now=now, store=store, meta=meta)


def _crm(web, contact, lead, seller, status=99):
    fields = [{"field_code": "PHONE", "values": [{"value": "90 000 00 00"}]}]
    asyncio.run(web.store.upsert("contacts", {"id": contact, "custom_fields_values": fields}, web.now))
    payload = {"id": lead, "status_id": status, "pipeline_id": 777,
               "custom_fields_values": seller_field_payload(seller), "_embedded": {"contacts": [{"id": contact}]}}
    asyncio.run(web.store.upsert("leads", payload, web.now))


def _page(web, who, **params):
    web.who[0] = who
    path = INBOX if who.role is Role.SELLER else CALLBACKS
    page = web.client.get(path, params=params)
    assert page.status_code == 200 and page.headers["cache-control"] == "no-store"
    reference = re.search(r'data-check="([a-f0-9]{64})"', page.text)
    assert reference and "CRM bilan solishtirish" in page.text
    return {"reference": reference.group(1), **params}


def _post(web, body, status=200):
    result = web.client.post(CHECK, headers=HEADERS, json=body)
    assert result.status_code == status
    assert result.headers["cache-control"] == "no-store"
    for private in (PHONE, "Synthetic", KEY, OTHER, "customer", "lead_id", "seller_key", "receipt_id"):
        assert private not in result.text
    return result.json()


def test_recheck_after_handoff_uses_one_scoped_scan_and_never_changes_the_journal(web, monkeypatch):
    _new()
    _new("+998900000001")
    original = receipts._DB_PATH.read_bytes()
    scan = AsyncMock(wraps=duplicates.phone_index)
    monkeypatch.setattr(duplicates, "phone_index", scan)
    seller = _page(web, ALPHA)
    scan.assert_not_awaited()
    clear = _post(web, seller)
    assert clear["rows"] == [{"contacts": 0, "open": 0}] * 2
    scan.assert_awaited_once()
    _crm(web, 12345, 45678, 11)
    _crm(web, 23456, 56789, 10, status=142)
    assert _post(web, seller) == clear
    _crm(web, 34567, 67890, 10)
    assert _post(web, seller)["rows"] == [{"contacts": 0, "open": 0}, {"contacts": 1, "open": 1}]
    assert _post(web, _page(web, OWNER))["rows"] == [{"contacts": 0, "open": 0}, {"contacts": 3, "open": 2}]
    assert scan.await_count == 4
    assert receipts._DB_PATH.read_bytes() == original


def test_foreign_dialling_variants_warn_once_before_and_after_assignment(web):
    receipts.receive("Synthetic customer", "+447000000000", {}, local_only=True)
    row = receipts.review()["items"][0]
    fields = [{"field_code": "PHONE", "values": [{"value": "00447000000000"}]}]
    asyncio.run(web.store.upsert("contacts", {"id": 12, "custom_fields_values": fields}, web.now))
    owner = _page(web, OWNER)
    assert _post(web, owner)["rows"] == [{"contacts": 1, "open": 0}]
    payload = {"seller": KEY, "stamp": row["stamp"], "version": 0}
    reply = web.client.post(CALLBACKS + "/1/assignment", headers=HEADERS, json=payload)
    assert reply.status_code == 409 and not receipts.review()["items"][0]["assigned"]
    _assign(KEY)
    fields[0]["values"].append({"value": "+447000000000"})
    asyncio.run(web.store.upsert("contacts", {"id": 12, "custom_fields_values": fields}, web.now))
    deal = {"id": 22, "status_id": 111, "pipeline_id": 3, "custom_fields_values": seller_field_payload(10),
            "_embedded": {"contacts": [{"id": 12}]}}
    asyncio.run(web.store.upsert("leads", deal, web.now))
    assert _post(web, _page(web, ALPHA))["rows"] == [{"contacts": 1, "open": 1}]


def test_page_binding_and_first_receipt_only_match(web, monkeypatch):
    monkeypatch.setattr(receipts, "PAGE", 1)
    _new()
    _new("+998900000001")
    _crm(web, 1, 2, 10)
    first = _page(web, ALPHA)
    _post(web, {**first, "page": 2}, 409)
    assert _post(web, _page(web, ALPHA, page=2))["rows"] == [{"contacts": 1, "open": 1}]
    assert _post(web, _page(web, OWNER, before=2))["rows"] == [{"contacts": 1, "open": 1}]
    assert _post(web, _page(web, OWNER, related=2))["rows"] == [{"contacts": 0, "open": 0}]


def test_rejects_cross_origin_unknown_principal_and_stale_foreign_pages(web, monkeypatch):
    _new()
    owner = _page(web, OWNER)
    seller = _page(web, ALPHA)
    scan = AsyncMock(side_effect=AssertionError("no mirror scan"))
    monkeypatch.setattr(duplicates, "phone_index", scan)
    for headers in ({}, {"origin": "http://testserver"}, {"X-Oisha-CRM": "1"}, {**HEADERS, "origin": "https://other"}):
        assert web.client.post(CHECK, headers=headers, json=seller).status_code == 403
    for extra in ({"page": False}, {"phone": PHONE}, {"reference": "invalid"}, {"page": 0}):
        assert web.client.post(CHECK, headers=HEADERS, json={**seller, **extra}).status_code == 422
    for principal in (Principal("other", Role.ADMIN, "session"), Principal("alpha", Role.SELLER, "trusted_proxy"),
                      Principal("owner", Role.OWNER, "session", path_prefix=CALLBACKS),
                      Principal("alpha", Role.SELLER, "session", path_prefix=CHECK)):
        web.who[0] = principal
        _post(web, owner, 403)
    web.who[0] = BETA
    other = _post(web, seller, 409)
    assert _post(web, {"reference": "0" * 64}, 409) == other
    web.who[0] = ALPHA
    _post(web, owner, 409)
    _post(web, {**seller, "before": 2}, 403)
    _assign(None)
    _assign(KEY)
    assert _post(web, seller, 409) == other
    scan.assert_not_awaited()


@pytest.mark.parametrize("issue", ["read_block", "disabled", "wrong_source", "missing", "sync", "partial"])
def test_missing_coverage_never_claims_no_duplicates_or_blocks_normal_review(web, monkeypatch, issue):
    _new()
    body = _page(web, OWNER)
    scan = AsyncMock(side_effect=AssertionError("no scan"))
    monkeypatch.setattr(duplicates, "phone_index", scan)
    if issue == "read_block":
        monkeypatch.setattr(runtime, "get_store", AsyncMock(side_effect=ReadsBlocked(45)))
    if issue == "disabled":
        monkeypatch.setenv("OISHA_CRM_PARALLEL_ENABLED", "0")
    if issue == "wrong_source":
        monkeypatch.setattr(runtime, "storage_status", lambda: "shared_pool")
        monkeypatch.setattr(runtime, "get_store", AsyncMock(side_effect=AssertionError("no shared DB")))
    if issue == "missing":
        asyncio.run(web.store.set_meta("cursor_contacts", 0))
    if issue == "sync":
        asyncio.run(web.store.set_meta("sync", {"state": "syncing"}))
    if issue == "partial":
        asyncio.run(web.store.set_meta("progress_leads", {"id": 1}))
    assert "rows" not in _post(web, body, 503)
    assert _page(web, OWNER) == body
    scan.assert_not_awaited()


def test_coverage_must_be_after_receipt_and_assignment_even_for_a_match(web, monkeypatch):
    _new()
    _crm(web, 1, 2, 10)
    body = _page(web, ALPHA)
    asyncio.run(web.store.set_meta("cursor_leads", web.now - 50))
    scan = AsyncMock(wraps=duplicates.phone_index)
    monkeypatch.setattr(duplicates, "phone_index", scan)
    assert _post(web, body)["rows"] == [None]
    scan.assert_not_awaited()
    asyncio.run(web.store.set_meta("cursor_leads", web.now - 49))
    assert _post(web, body)["rows"] == [{"contacts": 1, "open": 1}]


@pytest.mark.parametrize("issue", ["withdraw", "remap", "left", "checkpoint", "new_page"])
def test_changes_during_scan_discard_all_results(web, issue, monkeypatch):
    _new()
    body = _page(web, ALPHA)

    async def racing(store, scope):
        if issue == "withdraw":
            _assign(None)
        if issue == "remap":
            monkeypatch.setenv("OISHA_CRM_SELLER_ENUM_MAP_JSON", json.dumps({"alpha": 20, "beta": 11}))
        if issue == "left":
            web.sellers.clear()
        if issue == "checkpoint":
            await store.set_meta("cursor_contacts", web.now - 20)
        if issue == "new_page":
            _new("+998900000001")
        return {PHONE[1:]: {1}}, {PHONE[1:]: {2}}

    monkeypatch.setattr(duplicates, "phone_index", racing)
    status = {"left": 403, "checkpoint": 503}.get(issue, 409)
    assert "rows" not in _post(web, body, status)


def test_check_button_shows_scoped_results_and_removes_stale_labels_on_error():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node unavailable")
    templates = Path(__file__).resolve().parents[1] / "src" / "api" / "crm" / "templates"
    script = r"""
const assert = require("node:assert/strict");
let check, sent=0, fail=false;
const button = {dataset:{check:"f".repeat(64),page:"2"},addEventListener:(_,handler)=>{check=handler}};
const status={}, labels=[{dataset:{}},{dataset:{}},{dataset:{}}];
global.document={
  getElementById:id=>id==="compare-requests"?button:status,
  querySelectorAll:s=>{assert.equal(s,"[data-overlap]");return labels;},
  addEventListener(){}
};
global.fetch=async(path,options)=>{
  sent++;
  assert.equal(path,"/api/crm/parallel/callbacks/compare");
  assert.equal(options.headers["X-Oisha-CRM"],"1");
  assert.equal(options.cache,"no-store");
  assert.deepEqual(JSON.parse(options.body),{reference:"f".repeat(64),page:2});
  return {ok:!fail,json:async()=>({rows:[{contacts:2,open:3},{contacts:0,open:0},null],through:"synthetic"})};
};
require("./parallel_callbacks.js");
(async()=>{
  assert.equal(sent,0);
  await Promise.all([check(),check()]);
  assert.equal(sent,1);
  assert.equal(labels[0].dataset.hit,"yes");
  assert.match(labels[0].textContent,/2 ta kontakt, 3 ta ochiq bitim/);
  assert.match(labels[1].textContent,/Sizga biriktirilgan/);
  assert.match(labels[2].textContent,/yetarli emas/);
  assert.match(status.textContent,/synthetic/);
  fail=true;
  await check();
  assert.ok(labels.every(l=>!l.textContent && !l.dataset.hit));
  assert.match(status.textContent,/noma/);
  assert.equal(button.disabled,false);
})();
"""
    subprocess.run([node, "-"], input=script, text=True, cwd=templates, timeout=10, check=True)
