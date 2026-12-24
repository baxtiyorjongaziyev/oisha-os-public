"""Synthetic Meta checkpoint fixtures only."""
import sqlite3

import pytest

from scripts.crm_source_link_audit import checkpoints, summarize


def test_source_links_count_conflicts_in_both_directions_without_ids():
    links = [(" synthetic-a ", 1), ("synthetic-b", 2), ("synthetic-c", 3),
             ("synthetic-d", 4), ("synthetic-e", 5), ("synthetic-f", 5)]
    rows = [{"id": lead, "source_id": key} for lead, key in [
        (1, "synthetic-a"), (1, "synthetic-a"), (2, None), (4, "other"), (5, "synthetic-e"),
    ]]
    assert summarize(links, rows) == {
        "matched": 1, "absent": 1, "missing_field": 1, "conflicting": 3,
        "checkpoints": 6, "mirror_sources": 3, "mirror_only": 1, "multiple_targets": 0,
    }


def test_source_reused_on_another_lead_is_not_a_match():
    rows = [{"id": n, "source_id": "synthetic"} for n in (1, 2)]
    result = summarize([("synthetic", 1)], rows)
    assert result["multiple_targets"] == result["conflicting"] == 1
    assert result["matched"] == 0


def test_checkpoint_reader_never_creates_missing_database(tmp_path):
    path = tmp_path / "missing.db"
    with pytest.raises(sqlite3.OperationalError):
        checkpoints(path)
    assert not path.exists()


def test_invalid_checkpoint_does_not_turn_into_a_clean_report():
    with pytest.raises(ValueError):
        summarize([(" ", 1)], [])


def test_note_evidence_keeps_multiple_sources_and_ignores_free_text():
    from scripts.crm_source_link_audit import note_evidence

    def note(lead, key, prefix=""):
        header = "Facebook Lead Ads orqali avtomatik tushdi."
        return {"lead": lead, "prefix": f"{prefix}{header}\r\nLeadgen ID: {key}\r\nSynthetic"}

    links = [("111", 1), ("222", 2), ("333", 3), ("444", 4), ("555", 5)]
    rows = [{"id": n, "source_id": "999" if n == 3 else None} for n in range(1, 5)]
    notes = [note(1, "111"), note(1, "111"), note(2, "222", "Synthetic\n"), note(2, "888"),
             note(3, "333"), note(3, "999"), note(5, "555"), note(4, "444 extra"),
             {"lead": 4, "prefix": "Leadgen ID: 444"}]
    assert note_evidence(links, rows, notes) == {
        "blank_single_match": 1, "blank_multiple_including_match": 1,
        "differing_ids_both_in_notes": 1,
    }
    assert summarize(links, rows)["matched"] == 0
