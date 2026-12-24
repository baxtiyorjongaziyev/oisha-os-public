"""Tests for closed-loop Target Analyst pipeline (Meta + CRM + Call AI -> TZ)."""
from __future__ import annotations

import asyncio
import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

from src.schedulers.marketing_attribution_scheduler import _run_target_analyst_if_enabled
from src.services.core.target_analyst.pipeline import (
    load_ad_lead_records,
    run_target_analyst_cycle,
)


def _seed_dbs(tmp_path: Path) -> tuple[Path, Path]:
    attr_db = tmp_path / "meta_ad_attribution.db"
    with sqlite3.connect(attr_db) as conn:
        conn.execute(
            """
            CREATE TABLE lead_attribution (
                leadgen_id TEXT PRIMARY KEY,
                lead_id INTEGER,
                campaign_id TEXT,
                campaign_name TEXT,
                ad_id TEXT,
                form_id TEXT,
                created_at TEXT,
                lead_price REAL,
                lead_won INTEGER,
                revenue_synced_at TEXT,
                loss_reason_id INTEGER,
                status_id INTEGER
            )
            """
        )
        conn.executemany(
            """
            INSERT INTO lead_attribution
                (leadgen_id, lead_id, campaign_id, campaign_name, ad_id, form_id,
                 created_at, lead_price, lead_won, revenue_synced_at, loss_reason_id, status_id)
            VALUES (?, ?, ?, ?, ?, '', datetime('now'), ?, ?, datetime('now'), ?, ?)
            """,
            [
                ("lg1", 101, "camp1", "Branding", "ad_win", 5_000_000.0, 1, None, 142),
                ("lg2", 102, "camp1", "Branding", "ad_win", 0.0, None, None, 777),
                ("lg3", 103, "camp1", "Branding", "ad_tired", 0.0, 0, 21860098, 143),
            ],
        )

    call_db = tmp_path / "oisha.db"
    with sqlite3.connect(call_db) as conn:
        conn.execute(
            """
            CREATE TABLE call_analyses (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                lead_id INTEGER,
                overall_score INTEGER,
                objections TEXT
            )
            """
        )
        conn.executemany(
            "INSERT INTO call_analyses (lead_id, overall_score, objections) VALUES (?, ?, ?)",
            [
                (101, 9, json.dumps(["narx qimmat tuyuldi"])),
                (102, 8, json.dumps(["muddat qancha?"])),
            ],
        )
    return attr_db, call_db


def test_closed_loop_pipeline_joins_meta_crm_and_calls(tmp_path, monkeypatch):
    attr_db, call_db = _seed_dbs(tmp_path)
    monkeypatch.setenv("META_AD_ACCOUNT_ID", "112233")
    monkeypatch.setenv("META_ADS_ACCESS_TOKEN", "tok-test")
    monkeypatch.setenv("META_CAPI_QUALIFIED_STATUS_IDS", "777")
    monkeypatch.delenv("OISHA_CAPI_TALK_SINCE", raising=False)

    sample_rows = [
        {
            "ad_id": "ad_win",
            "ad_name": "Kreativ Gʻolib",
            "campaign_name": "Branding",
            "spend": "40.0",
            "impressions": "12000",
            "reach": "9000",
            "frequency": "1.3",
            "ctr": "2.4",
            "cpm": "3.33",
            "cpc": "0.14",
            "actions": [{"action_type": "lead", "value": "8"}],
        },
        {
            "ad_id": "ad_tired",
            "ad_name": "Kreativ Eski",
            "campaign_name": "Branding",
            "spend": "35.0",
            "impressions": "9000",
            "reach": "2200",
            "frequency": "4.1",
            "ctr": "0.55",
            "cpm": "3.89",
            "cpc": "0.71",
            "actions": [{"action_type": "lead", "value": "1"}],
        },
    ]

    def fake_get(url, *, params, timeout):
        return SimpleNamespace(status_code=200, json=lambda: {"data": sample_rows})

    sent_messages: list[str] = []
    res = run_target_analyst_cycle(
        date_preset="last_3d",
        lookback_days=14,
        brief_limit=3,
        get_fn=fake_get,
        attribution_db_path=attr_db,
        call_db_path=call_db,
        send_fn=sent_messages.append,
    )

    assert res.ok is True
    assert res.ads_with_crm_match == 2
    assert res.calls_matched == 2
    by_id = {d.ad_id: d for d in res.decisions}
    assert by_id["ad_win"].action == "scale"
    assert by_id["ad_win"].won_deals == 1
    assert by_id["ad_tired"].action == "refresh_creative"
    assert len(res.briefs) >= 2
    assert any("narx" in b.target_objection.lower() for b in res.briefs)
    assert len(sent_messages) == 1
    assert "CRM bogʻlangan: 2" in sent_messages[0]
    assert "Kopirayter Agent" in sent_messages[0]


def test_pipeline_reports_honest_zero_crm_coverage_when_dbs_missing(tmp_path, monkeypatch):
    monkeypatch.setenv("META_AD_ACCOUNT_ID", "112233")
    monkeypatch.setenv("META_ADS_ACCESS_TOKEN", "tok-test")
    rows = [
        {
            "ad_id": "ad_1",
            "ad_name": "Yangi Video",
            "campaign_name": "Test",
            "spend": "25.0",
            "impressions": "4000",
            "reach": "3500",
            "frequency": "1.1",
            "ctr": "0.4",
            "cpm": "6.25",
            "cpc": "1.5",
            "actions": [],
        }
    ]
    res = run_target_analyst_cycle(
        get_fn=lambda url, *, params, timeout: SimpleNamespace(
            status_code=200, json=lambda: {"data": rows}
        ),
        attribution_db_path=tmp_path / "missing_attr.db",
        call_db_path=tmp_path / "missing_calls.db",
    )
    assert res.ok is True
    assert res.ads_with_crm_match == 0
    assert res.calls_matched == 0
    assert "CRM/zapis bogʻlamasi hali topilmadi" in res.report_text


def test_pipeline_does_not_send_on_meta_error(tmp_path, monkeypatch):
    monkeypatch.delenv("META_AD_ACCOUNT_ID", raising=False)
    monkeypatch.delenv("META_ADS_ACCESS_TOKEN", raising=False)
    monkeypatch.delenv("META_ACCESS_TOKEN", raising=False)
    sent: list[str] = []
    res = run_target_analyst_cycle(
        attribution_db_path=tmp_path / "none.db",
        call_db_path=tmp_path / "none2.db",
        send_fn=sent.append,
    )
    assert res.ok is False
    assert res.reason == "not_configured"
    assert sent == []


def test_load_ad_lead_records_handles_empty_missing_dbs(tmp_path):
    records, calls = load_ad_lead_records(
        attribution_db_path=tmp_path / "no.db",
        call_db_path=tmp_path / "no2.db",
    )
    assert records == []
    assert calls == 0


def test_scheduler_hook_skips_when_disabled(monkeypatch):
    monkeypatch.setenv("TARGET_ANALYST_ENABLED", "0")
    asyncio.run(_run_target_analyst_if_enabled())
