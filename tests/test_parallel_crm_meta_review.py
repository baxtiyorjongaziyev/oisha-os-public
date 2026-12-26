"""Synthetic split CRM, Hunter and local delivery databases only."""
import asyncio
import json
import shutil
import sqlite3
import subprocess
import time
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api import security
from src.api.rbac import Permission, Principal, Role
from src.api.crm.routes import parallel_crm as api
from src.services.core.crm.parallel import runtime
from src.services.core.crm.parallel.storage import SQLiteMirror, Store
from src.services.core.instagram import leadgen_delivery as delivery
from src.services.core.instagram import leadgen_receipts as journal
from src.services.core.instagram.leadgen_custom_fields import FIELD_META_LEAD_ID
from src.services.core.leads.hunter import _SCHEMA
from tests.test_parallel_crm import SQLitePool

BASE = "/api/crm/parallel"
MID = "69000000000000001"
NEXT = "69000000000000002"


@pytest.fixture
def panel(tmp_path, monkeypatch):
    path = tmp_path / "isolated.sqlite"
    path.touch()
    store = Store(SQLiteMirror(path))
    asyncio.run(store.init())
    now = int(time.time())
    asyncio.run(store.set_metadata({"sync": {"state": "ready"}, "checked_contacts": now, "checked_leads": now,
                                    "cursor_contacts": now, "cursor_leads": now}))
    hunter = Store(SQLitePool(tmp_path / "hunter.db"))
    for statement in _SCHEMA:
        asyncio.run(hunter.sql(statement))
    store.pool.hunter = hunter
    monkeypatch.setattr(runtime, "get_store", AsyncMock(return_value=store))
    monkeypatch.setattr(api.assignment_review, "active_seller_enums", lambda: [5])
    monkeypatch.setenv("OISHA_CRM_SELLER_ENUM_MAP_JSON", '{"seller":5}')
    local = tmp_path / "delivery.db"
    monkeypatch.setattr(delivery, "_DB_PATH", local)
    journal.receipt(MID)
    who = [Principal("owner", Role.OWNER, "session")]
    monkeypatch.setattr(security, "authorize_connection", lambda request: who[0])
    app = FastAPI()
    app.include_router(api.router)
    yield SimpleNamespace(store=store, hunter=hunter, now=now, local=local, who=who, client=TestClient(app))
    hunter.pool.conn.close()


def _hunter(p, mid, state="pending", lid=None, age=0):
    asyncio.run(p.hunter.sql(
        """INSERT INTO hunter_candidates
           (source,external_id,state,lead_id,changed_at,created_at,dedup_key,name,kind,day,phone,note)
           VALUES('meta_lead_ads',?,?,?,?,?,'shared','Synthetic Name','inbound','test','private-phone','secret')""",
        ["leadgen:" + mid, state, lid, p.now - age, p.now - age],
    ))


def _check(p):
    result = p.client.get(BASE + "/meta-receipts")
    assert result.status_code == 200 and result.headers["cache-control"] == "no-store"
    for word in (MID, NEXT, "leadgen:", "private-phone", "Synthetic Name", "secret", "contact_post",
                 "deal_post", "note_post", "repeat_post", "lead_id", "contact_id"):
        assert word not in result.text
    return result.json()


def _snapshot(p):
    result = p.client.get(BASE + "/snapshot")
    assert result.status_code == 200 and result.headers["cache-control"] == "no-store"
    return result.json()


def test_one_event_one_row_both_sources_and_same_phone_is_not_identity(panel):
    _hunter(panel, MID, age=90000)
    _hunter(panel, MID, age=89999)
    journal.advance(MID, None, "ready")
    journal.advance(NEXT, None, "contact_post")
    with closing(sqlite3.connect(panel.local)) as db, db:
        db.execute("UPDATE meta_crm_receipts SET updated_at=datetime(?, 'unixepoch')", (panel.now - 10,))
    fields = [{"field_id": FIELD_META_LEAD_ID, "values": [{"value": MID}, {"value": MID}]}]
    for lid in (31, 32, 33):
        lead = {"id": lid, "custom_fields_values": fields, "is_deleted": lid == 33}
        asyncio.run(panel.store.upsert("leads", lead, panel.now))
    original = panel.local.read_bytes()
    snap = _snapshot(panel)
    assert sum(snap["meta_delivery_24h"].values()) == 2
    assert snap["meta_delivery_older"] == {}
    assert snap["meta_delivery_oldest_at"] == panel.now - 90000
    assert snap["meta_delivery_missing"] is None
    result = _check(panel)
    assert result["fresh"] and not result["more"] and result["missing"] is None
    assert [item["deals"] for item in result["items"]] == [2, 0]
    assert result["items"][0]["reason"] == "event_seen"
    assert result["items"][0]["receipt"] == 1
    second = result["items"][1]
    assert second["receipt"].startswith("M-") and second["first_seen"] is None
    assert abs(second["updated_at"] - panel.now) < 30
    assert panel.local.read_bytes() == original


def test_confirmed_events_resolve_across_both_logs_and_the_archive(panel):
    _hunter(panel, MID, "duplicate", 71234567)
    journal.advance(MID, None, "repeat_post", None, 71234567)
    _hunter(panel, NEXT)
    delivery.save_crm_checkpoint(NEXT, 81234567)
    assert not delivery.is_delivery_complete(NEXT)
    assert _check(panel)["items"] == []
    with closing(sqlite3.connect(panel.local)) as db, db:
        db.execute("CREATE TABLE deliveries_archive AS SELECT * FROM deliveries")
        db.execute("DELETE FROM deliveries")
    assert _check(panel)["items"] == []
    _hunter(panel, NEXT, "sent", 91234567)
    result = _check(panel)
    assert len(result["items"]) == 1 and result["items"][0]["reason"] == "conflict"
    assert not any(str(lid) in json.dumps(result) for lid in (71234567, 81234567, 91234567))


def test_ambiguous_local_post_is_not_assumed_delivered_and_mismatched_target_needs_review(panel):
    journal.advance(MID, None, "deal_ok", 42, 53)
    assert len(_check(panel)["items"]) == 1
    delivery.save_crm_checkpoint(MID, 54)
    assert _check(panel)["items"][0]["reason"] == "conflict"


def test_merge_before_limit_and_do_not_count_retries(panel):
    for i in range(70):
        event = str(80000000 + i)
        _hunter(panel, event, age=90001 - i)
        journal.advance(event, None, "ready")
        if i < 19:
            delivery.save_crm_checkpoint(event, 100 + i)
    page = _check(panel)
    assert len(page["items"]) == 50 and page["more"]
    assert [row["receipt"] for row in page["items"]] == list(range(20, 70))
    assert sum(_snapshot(panel)["meta_delivery_24h"].values()) == 51


def test_hunter_outage_preserves_local_events_without_claiming_full_coverage(panel, monkeypatch):
    journal.advance(NEXT, None, "repeat_post", None, 27)
    fail = AsyncMock(side_effect=ValueError("SQL read operations are forbidden"))
    monkeypatch.setattr(panel.hunter.pool, "execute", fail)
    snap = _snapshot(panel)
    assert snap["meta_delivery_missing"] == "hunter"
    result = _check(panel)
    assert result["missing"] == "hunter" and len(result["items"]) == 1
    fail.assert_awaited_once()
    assert panel.store.reads.state != "blocked"


@pytest.mark.parametrize("issue", ["missing", "empty", "invalid", "bad_time", "incomplete_archive"])
def test_partial_local_source_is_unknown_and_never_created_by_review(panel, issue):
    _hunter(panel, MID, "failed")
    if issue == "missing":
        panel.local.unlink()
    elif issue == "empty":
        panel.local.write_bytes(b"")
    elif issue == "invalid":
        panel.local.write_bytes(b"not a synthetic database")
    else:
        with closing(sqlite3.connect(panel.local)) as db, db:
            if issue == "bad_time":
                db.execute("INSERT INTO meta_crm_receipts(leadgen_id,phase,updated_at) VALUES(?, 'ready', 'x')", (MID,))
            else:
                db.execute("CREATE TABLE deliveries_archive(leadgen_id TEXT)")
    original = panel.local.read_bytes() if panel.local.exists() else None
    assert _snapshot(panel)["meta_delivery_missing"] == "local"
    result = _check(panel)
    assert result["missing"] == "local" and len(result["items"]) == 1
    assert (panel.local.read_bytes() if panel.local.exists() else None) == original


@pytest.mark.parametrize("who", [
    Principal("seller", Role.SELLER, "session"),
    Principal("report", Role.SERVICE, "bearer", frozenset({Permission.LEAD_READ_ALL.value})),
])
def test_nonmanagers_never_read_local_receipts_or_see_review_fields(panel, monkeypatch, who):
    panel.who[0] = who
    journal.advance(MID, None, "ready")
    from src.services.core.crm.parallel import meta_review

    blocked = AsyncMock(side_effect=AssertionError("not allowed"))
    monkeypatch.setattr(meta_review, "collect", blocked)
    assert panel.client.get(BASE + "/meta-receipts").status_code == 403
    assert not any(k.startswith("meta_delivery") for k in _snapshot(panel))
    blocked.assert_not_awaited()


def test_incomplete_mirror_does_not_report_no_match(panel, monkeypatch):
    journal.advance(MID, None, "ready")
    sql = panel.store.sql

    async def truncated(query, params=None):
        if "COUNT(DISTINCT" in query and "json_each" in query:
            return []
        return await sql(query, params)

    monkeypatch.setattr(panel.store, "sql", truncated)
    result = _check(panel)
    assert not result["fresh"] and result["items"][0]["deals"] is None


def test_hunter_empty_response_is_not_evidence_and_event_keys_are_exact(panel, monkeypatch):
    _hunter(panel, "0" + MID, "sent", 9)
    journal.advance(MID, None, "ready")
    assert len(_check(panel)["items"]) == 1
    monkeypatch.setattr(panel.hunter, "sql", AsyncMock(return_value=[]))
    assert _check(panel)["missing"] == "hunter"


def test_changed_mirror_during_comparison_marks_counts_preliminary(panel, monkeypatch):
    journal.advance(MID, None, "ready")
    sql = panel.store.sql

    async def changing(query, params=None):
        rows = await sql(query, params)
        if "COUNT(DISTINCT" in query and "json_each" in query:
            await panel.store.upsert("leads", {"id": 2001}, panel.now)
        return rows

    monkeypatch.setattr(panel.store, "sql", changing)
    assert not _check(panel)["fresh"]


def test_shared_production_store_still_reads_local_holds(panel, monkeypatch):
    from src import database_pool
    from src.services.core.crm.parallel import meta_review
    from src.services.core.crm.parallel.storage import open_store

    monkeypatch.delenv("OISHA_CRM_SQLITE_PATH", raising=False)
    monkeypatch.setattr(database_pool, "db_pool", panel.hunter.pool)
    journal.advance(MID, None, "ready")
    events, missing = asyncio.run(meta_review.collect(open_store()))
    assert missing is None and len(events) == 1


def test_new_local_attempt_supersedes_old_failure_without_promising_no_write(panel):
    _hunter(panel, MID, "failed", age=99000)
    journal.advance(MID, None, "deal_post")
    assert _check(panel)["items"][0]["reason"] == "pending"
    assert _snapshot(panel)["meta_delivery_24h"] == {"pending": 1}


def test_old_local_holds_keep_last_activity_and_not_first_seen(panel):
    journal.advance(MID, None, "ready")
    with closing(sqlite3.connect(panel.local)) as db, db:
        db.execute("UPDATE meta_crm_receipts SET updated_at=datetime('now','-2 days')")
    snap = _snapshot(panel)
    assert snap["meta_delivery_older"] == {"pending": 1}
    assert snap["meta_delivery_24h"] == {}
    item = _check(panel)["items"][0]
    assert item["first_seen"] is None and item["updated_at"] == snap["meta_delivery_oldest_at"]


@pytest.mark.parametrize("lag", [0, 60])
def test_fresh_mirror_may_not_yet_cover_a_new_receipt(panel, lag):
    journal.advance(MID, None, "deal_post")
    asyncio.run(panel.store.set_metadata({"cursor_leads": panel.now - lag}))
    result = _check(panel)
    assert not result["fresh"] and result["items"][0]["deals"] is None


def test_archive_conflict_needs_no_hunter_or_local_reservation(panel):
    delivery.save_crm_checkpoint(MID, 1333001)
    with closing(sqlite3.connect(panel.local)) as db, db:
        db.execute("CREATE TABLE deliveries_archive AS SELECT * FROM deliveries")
    delivery.save_crm_checkpoint(MID, 1333002)
    result = _check(panel)
    assert result["items"][0]["receipt"].startswith("D-")
    assert result["items"][0]["reason"] == "conflict"
    assert _snapshot(panel)["meta_delivery_24h"] == {"conflict": 1}


@pytest.mark.skipif(not shutil.which("node"), reason="Node needed for isolated UI test")
def test_manager_partial_review_and_late_response():
    path = Path(__file__).resolve().parents[1] / "src/api/crm/templates/parallel_receipts.js"
    js = """
const assert = require("assert").strict;
const nodes = {};
const $ = id => nodes[id] ??= {
  rows: [], replaceChildren(){this.rows=[];}, append(line){this.rows.push(line);}
};
const document = {getElementById:$}, time = t => String(t), el = (tag, line) => line;
let reply;
const request = () => reply;
""" + path.read_text(encoding="utf-8") + """
(async()=>{
  const owner = {can_manage:true, meta_delivery_missing:"hunter"};
  resetReceiptReview(owner);
  const check = $("check-receipts").onclick, result = $("receipt-result"), list = $("receipt-list");
  assert.equal($("meta-receipts").hidden,false);
  reply = {fresh:true,missing:"hunter",items:[]};
  await check();
  assert.match(result.textContent, /Hunter/);
  assert.doesNotMatch(result.textContent, /qolmadi/);
  const record = {receipt:"M-9",first_seen:null,updated_at:1234,reason:"conflict",deals:null};
  for (const deals of [null,0]) {
    reply = {fresh:false,missing:"local",items:[{...record,deals}]};
    await check();
    assert.match(result.textContent, /Oisha/);
    assert.match(result.textContent, /dastlabki/);
    assert.match(list.rows[0], /#M-9.*Oxirgi qayd 1234.*turli bitimlar/);
    assert.doesNotMatch(list.rows[0], /topilmadi|undefined|null/);
  }
  reply = {fresh:true,missing:"hunter",items:[
    {...record,receipt:"C-8",reason:"claimed",deals:0},
    {...record,receipt:"P-1",first_seen:22,reason:"missing_phone",observed_at:1888,deals:1},
    {...record,receipt:"F-1",first_seen:23,reason:"phone_conflict",observed_at:1889,deals:0},
    {...record,receipt:"F-2",first_seen:24,reason:"invalid_phone",observed_at:1900,deals:null},
    {...record,receipt:"M-10",reason:"note_seen",deals:0,note_deals:2}
  ]};
  await check();
  assert.match(list.rows[0], /#C-8.*Oxirgi urinish 1234.*Natija nomaʼlum/);
  assert.doesNotMatch(list.rows[0], /telefon|xato|undefined|null/);
  assert.match(list.rows[1], /#P-1.*Telefon tekshiruvi 1888.*telefon raqami topilmagan.*1 ta bitim/);
  assert.match(list.rows[2], /#F-1.*Telefon tekshiruvi 1889.*turli telefon/);
  assert.match(list.rows[4], /M-10.*2 ta bitim izohida.*Qayta yubormang/);
  assert.doesNotMatch(list.rows[4], /topilmadi/);
  assert.match(list.rows[3], /#F-2.*Telefon tekshiruvi 1900.*telefon raqamini tekshiring/);
  assert.doesNotMatch(result.textContent, /qolmadi/);
  let resolve;
  reply = new Promise(done=>{resolve=done;});
  const late = check();
  resetReceiptReview({...owner,seller_view:true});
  resolve({items:[record],fresh:true});
  await late;
  assert.equal($("meta-receipts").hidden,true);
  assert.equal(list.rows.length,0);
  assert.equal(result.textContent,"");
})().catch(err=>{console.error(err); process.exitCode=1;});
"""
    subprocess.run([shutil.which("node"), "-e", js], check=True, timeout=10)
