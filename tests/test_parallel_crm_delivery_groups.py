"""Synthetic local Meta delivery groups. No customer data or live requests."""
import asyncio
import json

import pytest

from tests.test_parallel_crm_delivery_links import add, deal, read, unavailable
from tests.test_parallel_crm_delivery_links import enable as enable
from tests.test_parallel_crm_delivery_notes import fresh, note
from tests.test_parallel_crm_meta_review import MID, _check, _hunter
from tests.test_parallel_crm_meta_review import panel as panel


def contact(panel, cid, **changes):
    item = {"id": cid, "name": "Synthetic private name", **changes}
    asyncio.run(panel.store.upsert("contacts", item, panel.now))


def target(panel, lid, status, *ids):
    deal(panel, lid, status_id=status, _embedded={"contacts": [{"id": i} for i in ids]})


def group(panel, mid, *leads, receipt=None):
    add(panel, mid, leads[0] if receipt is None else receipt)
    for i, lid in enumerate(leads):
        note(panel, int(mid) * 10 + i, lid, mid)


def test_multiple_references_count_events_and_include_every_live_target(panel):
    fresh(panel)
    for cid in [100001, 100002, 100003]:
        contact(panel, cid)
    target(panel, 61001, 142, 100001, 100002)
    target(panel, 61002, 143, 100002, 100003)
    target(panel, 61003, 12, 100001, 100003)
    target(panel, 61004, 15, 100002)
    group(panel, "51111", 61001, 61002)
    group(panel, "51112", 61001, 61002, 61003)
    group(panel, "51113", 61003, 61004, receipt=61002)
    group(panel, "51114", 61004, 61001)
    group(panel, "51115", 61003, 61003)
    note(panel, 91, 61001, "51111")
    result = read(panel)
    assert result["notes"]["multiple"] == 4
    assert result["notes"]["groups"] == {
        "all_closed": 1, "one_open": 2, "many_open": 1, "unknown_stage": 0,
        "common": 2, "no_common": 2, "unknown_links": 0,
        "outside": 1, "other_only_open": 1,
    }
    assert all(v not in json.dumps(result) for v in ("61001", "100001", "51111", "Synthetic"))


@pytest.mark.parametrize("broken", [None, 0, True, "1", -1, 2.5])
def test_untyped_status_and_contact_are_unknown(panel, broken):
    fresh(panel)
    contact(panel, 1)
    target(panel, 11, 142, 1)
    target(panel, 12, broken, broken)
    group(panel, "78", 11, 12)
    data = read(panel)["notes"]["groups"]
    assert data["unknown_stage"] == data["unknown_links"] == 1
    assert data["common"] == data["no_common"] == data["one_open"] == 0


@pytest.mark.parametrize("fault", ["deleted", "missing", "empty", "mismatch", "bad_link", "partial"])
def test_unverified_contacts_never_appear_as_disjoint_or_shared(panel, fault):
    fresh(panel)
    contact(panel, 41)
    if fault != "missing":
        contact(panel, 42, is_deleted=fault == "deleted")
    if fault == "mismatch":
        asyncio.run(panel.store.sql(
            "UPDATE parallel_crm_entities SET payload=json_set(payload,'$.id',43) WHERE id=42"
        ))
    target(panel, 11, 142, 41)
    target(panel, 12, 143, 42)
    if fault == "empty":
        target(panel, 12, 143)
    if fault == "bad_link":
        deal(panel, 12, status_id=143, _embedded={"contacts": [True]})
    if fault == "partial":
        target(panel, 12, 143, 41, 88)
    group(panel, "78", 11, 12)
    data = read(panel)["notes"]["groups"]
    assert data["unknown_links"] == data["all_closed"] == 1
    assert data["common"] == data["no_common"] == 0


@pytest.mark.parametrize("fault", ["truncated", "exception", "change"])
def test_unstable_group_snapshot_never_returns_partial_counts(panel, monkeypatch, fault):
    fresh(panel)
    contact(panel, 51)
    target(panel, 11, 142, 51)
    target(panel, 12, 12, 51)
    group(panel, "78", 11, 12)
    original = panel.store.sql

    async def partial(query, params=None):
        rows = await original(query, params)
        if "delivery_group_leads" in query:
            if fault == "truncated":
                return rows[1:]
            if fault == "exception":
                raise RuntimeError("private synthetic exception")
            await original("UPDATE parallel_crm_entities SET payload=json_set(payload,'$.status_id',143) WHERE id=12")
        return rows

    monkeypatch.setattr(panel.store, "sql", partial)
    if fault == "change":
        unavailable(panel)
    else:
        result = read(panel)
        assert result["notes"]["multiple"] == 1
        assert result["notes"]["groups"] is None


def test_pending_event_sees_note_warning_separate_from_field_match(panel):
    fresh(panel)
    _hunter(panel, MID, age=40)
    deal(panel, 12, status_id=142)
    note(panel, 10, 12, MID)
    note(panel, 11, 12, MID)
    item, = _check(panel)["items"]
    assert item["reason"] == "note_seen"
    assert item["deals"] == 0 and item["note_deals"] == 1
