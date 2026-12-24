"""On-demand comparison of synthetic receipts. Never publish or contact a CRM."""
import asyncio
import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest

from src.api.rbac import Permission, Principal, Role
from src.services.core.crm.parallel import runtime
from src.services.core.instagram import leadgen_receipts as journal
from src.services.core.instagram.leadgen_custom_fields import FIELD_META_LEAD_ID
from tests.test_parallel_crm_meta_review import BASE, _snapshot
from tests.test_parallel_crm_meta_review import panel as panel


URL = BASE + "/meta-deliveries"


@pytest.fixture(autouse=True)
def enable(monkeypatch):
    monkeypatch.setattr(runtime, "enabled", lambda: True)


def add(panel, mid, lid, *, status=1, stamp=None):
    when = datetime.fromtimestamp(panel.now - 120).isoformat() if stamp is None else stamp
    with closing(sqlite3.connect(panel.local)) as db, db:
        db.execute("""INSERT INTO deliveries(leadgen_id,lead_id,amocrm_ok,updated_at,last_error)
                      VALUES(?,?,?,?,?)""", [mid, lid, status, when, "Synthetic private detail"])


def deal(panel, lid, *keys, **extra):
    fields = [{"field_id": FIELD_META_LEAD_ID, "values": [{"value": k} for k in keys]}] if keys else []
    payload = {"id": lid, "name": "Synthetic private deal", "custom_fields_values": fields, **extra}
    asyncio.run(panel.store.upsert("leads", payload, panel.now))


def read(panel):
    response = panel.client.get(URL)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    assert "private" not in response.text.lower()
    return response.json()


def unavailable(panel):
    response = panel.client.get(URL)
    assert response.status_code == 503
    assert "no-store" in response.headers["cache-control"]
    assert "private" not in response.text.lower()
    assert "total" not in response.text and "matched" not in response.text


def test_manager_compares_both_ids_including_closed_and_shared_targets(panel):
    # A repeat enquiry can reference a deal which still carries its first form key.
    add(panel, "00101", 1001)
    add(panel, "101", 1001)
    deal(panel, 1001, " 00101 ", "00101", status_id=142)
    add(panel, "102", 1002)
    deal(panel, 1002, 102, status_id=143)
    add(panel, "103", 1003)
    deal(panel, 1003)
    add(panel, "104", 1004)
    deal(panel, 1004, "104", is_deleted=True)
    add(panel, "105", 1005)
    add(panel, "106", 1006)
    deal(panel, 1006)
    deal(panel, 3006, "106")
    add(panel, "107", 1007)
    deal(panel, 1007, "107")
    deal(panel, 3007, "107")
    add(panel, "108", 1008, status=0)
    add(panel, "109", 1009)
    journal.advance("109", None, "deal_post", 41, 9999)
    add(panel, "110", 1010, stamp="malformed")
    add(panel, "111", 0)
    add(panel, "112", 1012, stamp=datetime.fromtimestamp(panel.now, UTC).isoformat())
    add(panel, "113", 1013, stamp=datetime.fromtimestamp(panel.now + 60).isoformat())
    add(panel, "114 ", 1014)
    add(panel, "115", 1015)
    with closing(sqlite3.connect(panel.local)) as db, db:
        db.execute("CREATE TABLE deliveries_archive AS SELECT * FROM deliveries WHERE leadgen_id='115'")
        db.execute("UPDATE deliveries_archive SET lead_id=2000")
    before = panel.local.read_bytes()
    panel.hunter.sql = AsyncMock(side_effect=AssertionError("Hunter is independent"))
    assert read(panel) == {
        "total": 16, "matched": 2, "missing_key": 1, "other_key": 1, "other_deal": 1, "multiple": 1,
        "missing": 1, "deleted": 1, "unconfirmed": 1, "invalid": 3, "conflict": 2,
        "awaiting_sync": 2, "shared_targets": 1,
        "covered_until": panel.now, "notes": None,
        "channels": {
            "both": 0, "sheets_only": 0, "telegram_only": 0, "neither": 16, "unknown": 0,
            "at_limit": 0, "history_paused": 0, "retry_unknown": 0, "retry_limit": 10, "matched_gaps": 2,
            "oldest_update": None, "latest_update": None,
        },
    }
    panel.hunter.sql.assert_not_awaited()
    assert panel.local.read_bytes() == before


@pytest.mark.parametrize("who", [
    Principal("seller", Role.SELLER, "session"), Principal("reader", Role.VIEWER, "session"),
    Principal("report", Role.SERVICE, "bearer", frozenset({
        Permission.LEAD_READ_ALL.value, Permission.USERS_MANAGE_LIMITED.value,
    })),
])
def test_nonmanagers_never_open_ledger_or_trigger_a_read(panel, monkeypatch, who):
    panel.who[0] = who
    denied = AsyncMock(side_effect=AssertionError("must not read"))
    monkeypatch.setattr(runtime, "get_store", denied)
    assert panel.client.get(URL).status_code == 403
    denied.assert_not_awaited()


def test_permissions_rechecked_after_lookup_and_snapshots_do_not_run_audit(panel, monkeypatch):
    from src.services.core.crm.parallel import delivery_links

    async def revoke(store):
        panel.who[0] = Principal("seller", Role.SELLER, "session")
        return {"total": 123}

    guarded = AsyncMock(side_effect=revoke)
    monkeypatch.setattr(delivery_links, "compare", guarded)
    assert _snapshot(panel)["can_review_deliveries"]
    guarded.assert_not_awaited()
    response = panel.client.get(URL)
    assert response.status_code == 403 and "123" not in response.text
    assert not _snapshot(panel)["can_review_deliveries"]


@pytest.mark.parametrize("fault", ["lease", "progress", "stale", "skipped", "partial", "missing_ledger",
                                    "bad_table", "disabled", "mismatched_id", "malformed_meta"])
def test_incomplete_audit_never_looks_clean(panel, monkeypatch, fault):
    add(panel, "42", 700)
    if fault == "lease":
        asyncio.run(panel.store.sql("INSERT INTO parallel_crm_lease VALUES (1,'synthetic',1)"))
    elif fault == "missing_ledger":
        panel.local.unlink()
    elif fault == "bad_table":
        with closing(sqlite3.connect(panel.local)) as db, db:
            db.execute("DROP TABLE deliveries")
    elif fault == "disabled":
        monkeypatch.setattr(runtime, "enabled", lambda: False)
    elif fault == "mismatched_id":
        deal(panel, 700, "42")
        asyncio.run(panel.store.sql("UPDATE parallel_crm_entities SET payload=?", [json.dumps({"id": "700"})]))
    elif fault == "malformed_meta":
        deal(panel, 700, True)
    else:
        meta = {"progress": ("progress_leads", {"page": 2}), "stale": ("cursor_leads", panel.now-1801),
                "skipped": ("deleted_leads", {"skipped": 3}), "partial": ("sync", {"state": "partial"})}
        asyncio.run(panel.store.set_meta(*meta[fault]))
    unavailable(panel)
    if fault == "missing_ledger":
        assert not panel.local.exists()


def test_empty_receipts_and_no_deals_are_real_results_on_fresh_snapshot(panel):
    assert read(panel)["total"] == 0
    add(panel, "631", 100)
    result = read(panel)
    assert result["missing"] == result["total"] == 1
    assert result["matched"] == 0


@pytest.mark.parametrize("change", ["truncated", "changed_lead", "changed_delivery"])
def test_mid_read_change_or_truncation_is_not_a_result(panel, monkeypatch, change):
    add(panel, "42", 700)
    deal(panel, 700, 42)
    deal(panel, 701, 43)
    original = panel.store.sql

    async def unstable(query, params=None):
        rows = await original(query, params)
        if "parallel_crm_entities" in query and "SELECT" in query:
            if change == "truncated":
                return rows[:-1]
            if change == "changed_lead":
                await original("UPDATE parallel_crm_entities SET payload=json_set(payload,'$.name','changed')")
            if change == "changed_delivery":
                with closing(sqlite3.connect(panel.local)) as db, db:
                    db.execute("UPDATE deliveries SET lead_id=701")
        return rows

    monkeypatch.setattr(panel.store, "sql", unstable)
    unavailable(panel)


@pytest.mark.parametrize("bad_field", [None, "synthetic", {}, {"field_id": True},
                                       {"field_id": float(FIELD_META_LEAD_ID), "values": [{"value": "42"}]},
                                       {"field_id": str(FIELD_META_LEAD_ID), "values": [{"value": "42"}]}])
def test_malformed_other_deal_cannot_make_a_match_look_unique(panel, bad_field):
    add(panel, "42", 701)
    deal(panel, 701, "42")
    deal(panel, 702, custom_fields_values=[bad_field])
    unavailable(panel)


def test_partial_delivery_date_cannot_be_read_as_midnight(panel):
    add(panel, "42", 701, stamp="2026-01-01")
    deal(panel, 701, "42")
    result = read(panel)
    assert result["matched"] == 0 and result["invalid"] == 1
