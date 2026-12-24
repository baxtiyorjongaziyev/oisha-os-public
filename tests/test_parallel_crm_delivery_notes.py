"""Synthetic structured note references are evidence only, never a write receipt."""
import asyncio
import json
from datetime import datetime

import pytest

from tests.test_parallel_crm_delivery_links import add, deal, read
from tests.test_parallel_crm_delivery_links import enable as enable
from tests.test_parallel_crm_meta_review import panel as panel


HEADER = "Facebook Lead Ads orqali avtomatik tushdi."


def note(panel, nid, lid, key, **changes):
    item = {"id": nid, "entity_id": lid, "note_type": "common",
            "params": {"text": f"Intro\r\n{HEADER}\r\nLeadgen ID: {key}\r\nSynthetic private details"}}
    asyncio.run(panel.store.upsert("notes", {**item, **changes}, panel.now))


def fresh(panel):
    asyncio.run(panel.store.set_metadata({"checked_notes": panel.now, "cursor_notes": panel.now}))


def test_only_exact_adjacent_note_markers_and_live_deals_count(panel):
    fresh(panel)
    for n in range(1, 7):
        add(panel, str(n).zfill(3), n)
        deal(panel, n, *([] if n != 1 else ["001"]), status_id=142)
    deal(panel, 31, is_deleted=True)
    note(panel, 1, 1, "001")
    note(panel, 2, 1, "001")
    note(panel, 3, 2, "002")
    note(panel, 4, 3, "002")
    note(panel, 5, 4, "003")
    note(panel, 6, 31, "004")
    note(panel, 7, 4, "004", is_deleted=True)
    note(panel, 8, 4, "004", note_type="call_in")
    note(panel, 9, 5, "005")
    note(panel, 10, 5, "005")
    note(panel, 11, 6, "6")
    note(panel, 12, 6, "0067")
    note(panel, 13, 6, "006 extra")
    note(panel, 14, 6, "006", params={"text": "Leadgen ID: 006"})
    note(panel, 15, 6, "006", params={"text": f"{HEADER}\nLeadgen ID: 006\nLeadgen ID: 007"})
    note(panel, 16, 6, "006", params={"text": f"quoted {HEADER}\nLeadgen ID: 006"})
    note(panel, 17, 6, "006", entity_type="contacts")
    note(panel, 18, 6, "006", entity_id="6")
    report = read(panel)
    assert report["matched"] == 1 and report["missing_key"] == 5
    assert report["notes"] == {
        "same": 2, "multiple": 1, "elsewhere": 1, "absent": 2,
        "same_without_key": 1, "covered_until": panel.now,
        "groups": {"all_closed": 1, "one_open": 0, "many_open": 0, "unknown_stage": 0,
                   "common": 0, "no_common": 0, "unknown_links": 1, "outside": 0, "other_only_open": 0},
    }
    assert "Synthetic" not in json.dumps(report)


@pytest.mark.parametrize("changes", [
    {"progress_notes": {"page": 1}}, {"deleted_notes": {"skipped": 4}},
    {"cursor_notes": 1}, {"checked_notes": 1},
])
def test_stale_note_snapshot_keeps_field_results_but_no_note_counts(panel, changes):
    fresh(panel)
    add(panel, "91", 7)
    deal(panel, 7, 91)
    asyncio.run(panel.store.set_metadata(changes))
    report = read(panel)
    assert report["matched"] == 1 and report["notes"] is None


def test_note_cursor_predating_an_event_does_not_turn_into_no_match(panel):
    fresh(panel)
    add(panel, "92", 7, stamp=datetime.fromtimestamp(panel.now - 60).isoformat())
    deal(panel, 7, "92")
    asyncio.run(panel.store.set_meta("cursor_notes", panel.now - 90))
    report = read(panel)
    assert report["matched"] == 1 and report["notes"] is None


def test_corrupt_note_identity_does_not_validate_an_event(panel):
    fresh(panel)
    add(panel, "91", 7)
    deal(panel, 7)
    note(panel, 23, 7, "91")
    asyncio.run(panel.store.sql(
        """UPDATE parallel_crm_entities SET payload=json_set(payload,'$.id',24)
           WHERE kind='notes' AND id=23"""
    ))
    assert read(panel)["notes"] is None


def test_truncated_note_evidence_is_not_a_zero(panel, monkeypatch):
    fresh(panel)
    add(panel, "93", 7)
    deal(panel, 7, "93")
    note(panel, 29, 7, "93")
    original = panel.store.sql

    async def partial(query, params=None):
        rows = await original(query, params)
        if "kind='notes'" in query:
            return rows[1:]
        return rows

    monkeypatch.setattr(panel.store, "sql", partial)
    assert read(panel)["notes"] is None
