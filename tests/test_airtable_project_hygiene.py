"""Regression tests for Airtable project schema sync, deadlines, hygiene, and stagnation."""
from __future__ import annotations

from datetime import date, datetime
from unittest.mock import Mock

from src.services.core.airtable.constants import (
    DONE_STAGES,
    is_done_stage,
    is_inactive_stage,
    sync_stage_fields,
)
from src.services.core.airtable.hygiene import collect_hygiene_issues, format_hygiene_section
from src.services.core.airtable.missing_fields import _join_html_bounded, build_report_message
from src.services.core.airtable_sync import AirtableSync
from src.services.proactive.airtable_stagnation import (
    UNASSIGNED_PM_LABEL,
    _filter_stalled_projects,
)

TODAY = date(2026, 12, 30)
TEAM = {"recPM1": "Alpha PM", "recPM2": "Beta PM"}


def _rec(rid: str, **fields) -> dict:
    return {"id": rid, "fields": fields}


def test_normalize_fields_allows_valid_linked_ids_and_drops_raw_strings():
    sync = AirtableSync(api_key="k", base_id="appTest", table_name="Loyihalar")
    result = sync._normalize_fields_for_table({
        "Project Name": "Synthetic Brand",
        "Budget": 5000000,
        "PM": ["recPM12345678901"],
        "Mijoz nomi": ["recCL12345678901"],
        "Sotuvchi": "raw-name-not-record-id",
        "Jarayon bosqichi (V2)": "Ish jarayonida",
        "Keyingi qadam": "Dizayn yuborish",
        "Client Phone": "+998000000000",
    })
    assert result["Loyiha nomi"] == "Synthetic Brand"
    assert result["Kelishilgan narx"] == 5000000
    assert result["PM"] == ["recPM12345678901"]
    assert result["Mijoz nomi"] == ["recCL12345678901"]
    assert result["Jarayon bosqichi (V2)"] == "Ish jarayonida"
    assert result["Keyingi qadam"] == "Dizayn yuborish"
    assert "Sotuvchi" not in result
    assert "Client Phone" not in result


def test_stage_sync_and_inactive_vs_done_separation():
    assert sync_stage_fields("Ish jarayonida") == {
        "Jarayon bosqichi (V2)": "Ish jarayonida",
        "Loyiha bosqichi": "Ishlab chiqarish",
    }
    assert sync_stage_fields("Yakunlangan") == {
        "Jarayon bosqichi (V2)": "Yakunlangan",
        "Loyiha bosqichi": "Yakunlangan",
    }
    # Stopped/paused stages are inactive for deadlines/hygiene, NEVER successful DONE_STAGES
    assert "Pauza" not in DONE_STAGES
    assert "To\u2018xtatilgan" not in DONE_STAGES
    assert not is_done_stage("Pauza")
    assert not is_done_stage("To\u2018xtatilgan")
    assert is_done_stage("Yakunlangan")
    assert is_inactive_stage("To\u2018xtatilgan")
    assert is_inactive_stage("To\u0027xtatilgan")
    assert is_inactive_stage("Pauza")
    assert is_inactive_stage("Yakunlangan")
    assert not is_inactive_stage("Ish jarayonida")


def test_join_html_bounded_never_splits_anchor_or_bold_tags():
    lines = [f"• <a href=\"https://airtable.com/appX/tblY/rec{i:04d}\">Project {i} Long Name</a> — PM yoʻq" for i in range(80)]
    bounded = _join_html_bounded(["\n".join(lines)], max_chars=800)
    assert len(bounded) <= 800
    assert bounded.count("<a ") == bounded.count("</a>")
    assert bounded.count("<b>") == bounded.count("</b>")
    assert "Airtableʼda" in bounded


def test_upcoming_deadlines_catches_today_and_skips_stopped(monkeypatch):
    monkeypatch.setattr("src.time_utils.get_local_now", lambda: datetime(2026, 12, 30, 10, 0))
    records = [
        _rec("r1", **{"Loyiha nomi": "Due Today", "Jarayon bosqichi (V2)": "Ish jarayonida", "END sana": "2026-12-30"}),
        _rec("r2", **{"Loyiha nomi": "Due Tomorrow", "Jarayon bosqichi (V2)": "Ish jarayonida", "END sana": "2026-12-31"}),
        _rec("r3", **{"Loyiha nomi": "Stopped Today", "Jarayon bosqichi (V2)": "To\u2018xtatilgan", "END sana": "2026-12-30"}),
        _rec("r4", **{"Loyiha nomi": "Past", "Jarayon bosqichi (V2)": "Ish jarayonida", "END sana": "2026-12-29"}),
    ]
    monkeypatch.setattr(AirtableSync, "get_projects", Mock(return_value=records))
    upcoming = AirtableSync(api_key="k", base_id="appTest").get_upcoming_deadlines(hours=24)
    assert [r["id"] for r in upcoming] == ["r1", "r2"]


def test_overdue_projects_respects_v2_and_skips_paused(monkeypatch):
    monkeypatch.setattr("src.time_utils.get_local_now", lambda: datetime(2026, 12, 30, 10, 0))
    records = [
        _rec("r1", **{"Jarayon bosqichi (V2)": "Ish jarayonida", "END sana": "2026-12-17"}),
        _rec("r2", **{"Jarayon bosqichi (V2)": "Pauza", "END sana": "2026-10-01"}),
        _rec("r3", **{"Jarayon bosqichi (V2)": "To\u2018xtatilgan", "END sana": "2026-10-01"}),
        _rec("r4", **{"Jarayon bosqichi (V2)": "Yakunlangan", "END sana": "2026-10-01"}),
    ]
    monkeypatch.setattr(AirtableSync, "get_projects", Mock(return_value=records))
    overdue = AirtableSync(api_key="k", base_id="appTest").get_overdue_projects()
    assert [r["id"] for r in overdue] == ["r1"]


def test_hygiene_detects_all_systemic_defects_and_ignores_clean_done():
    projects = [
        _rec("r_clean", **{
            "Loyiha ID": "PRJ-001", "Loyiha nomi": "Clean Done",
            "Mijoz nomi": ["recC1"], "PM": ["recPM1"],
            "Loyiha bosqichi": "Yakunlangan", "Jarayon bosqichi (V2)": "Yakunlangan",
            "END sana": "2026-01-01", "Jami loyiha narxi (UZS)": 5000000,
            "Sof to\u0027langan (UZS)": 5000000,
        }),
        _rec("r_broken", **{
            "Loyiha ID": "PRJ-262", "Loyiha nomi": "Missing Everything",
            "Sof to\u0027langan (UZS)": 5000000,
        }),
        _rec("r_conflict", **{
            "Loyiha ID": "PRJ-222", "Loyiha nomi": "Stage Drift",
            "Mijoz nomi": ["recC2"],
            "Loyiha bosqichi": "Yakunlangan", "Jarayon bosqichi (V2)": "Ish jarayonida",
            "END sana": "2025-02-28",
        }),
        _rec("r_today", **{
            "Loyiha ID": "PRJ-257", "Loyiha nomi": "Due Today",
            "Mijoz nomi": ["recC3"], "PM": ["recPM1"],
            "Loyiha bosqichi": "Ishlab chiqarish", "Jarayon bosqichi (V2)": "Ish jarayonida",
            "END sana": "2026-12-30", "Keyingi qadam": "Fayl yuborish",
        }),
    ]
    report = collect_hygiene_issues(projects, TEAM, TODAY)
    crit_by_id = {item.record_id: item.problems for item in report.critical}
    assert "r_clean" not in crit_by_id
    assert "Bosqich (V2) boʻsh" in crit_by_id["r_broken"]
    assert "Mijoz yoʻq" in crit_by_id["r_broken"]
    assert "Narx boʻsh, toʻlov bor" in crit_by_id["r_broken"]
    assert "PM yoʻq" in crit_by_id["r_broken"]
    assert "Bosqich ziddiyati (V1/V2)" in crit_by_id["r_conflict"]
    assert "Bugun muddat" in crit_by_id["r_today"]
    assert [item.record_id for item in report.overdue] == ["r_conflict"]
    assert [item.record_id for item in report.missing_deadline] == ["r_broken"]
    assert report.active_total == 3
    assert report.missing_next_step_count == 2

    html_block = format_hygiene_section(report, "appTest")
    assert html_block is not None
    assert "PRJ-262 Missing Everything" in html_block
    assert "Keyingi qadam boʻsh: <b>2/3</b>" in html_block


def test_stagnation_includes_unassigned_pm_and_skips_stopped():
    now = datetime(2026, 12, 30, 11, 0)
    projects = [
        _rec("r_unassigned", **{
            "Loyiha nomi": "Orphan Active",
            "Jarayon bosqichi (V2)": "Ish jarayonida",
            "END sana": "2026-12-10",
        }),
        _rec("r_stopped", **{
            "Loyiha nomi": "Stopped Card",
            "Jarayon bosqichi (V2)": "To\u2018xtatilgan",
            "END sana": "2026-12-10",
        }),
    ]
    stalled = _filter_stalled_projects(projects, now)
    assert len(stalled) == 1
    assert stalled[0]["name"] == "Orphan Active"
    assert stalled[0]["manager"] == UNASSIGNED_PM_LABEL


def test_build_report_message_combines_hygiene_and_active_gaps():
    class _StubClient:
        base_id = "appTest"

        def _table_url(self, table_id: str) -> str:
            return f"https://api.airtable.com/v0/appTest/{table_id}"

        def _request(self, method: str, url: str, params=None):
            class _Resp:
                status_code = 200

                def __init__(self, data):
                    self._data = data

                def json(self):
                    return self._data

            if "tbloj9riNIrGT1cZI" in url:
                return _Resp({"records": [{"id": "recPM1", "fields": {"Ism": "Alpha PM"}}]})
            return _Resp({
                "records": [
                    _rec("r_bad", **{
                        "Loyiha ID": "PRJ-999",
                        "Loyiha nomi": "Incomplete Active",
                        "Jarayon bosqichi (V2)": "Ish jarayonida",
                    })
                ]
            })

    msg = build_report_message(TODAY, client=_StubClient())
    assert msg is not None
    assert "Airtable: loyihalar gigiyenasi" in msg
    assert "PM yoʻq" in msg
    assert len(msg) <= 3950
