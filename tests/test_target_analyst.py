"""Tests for Stage 3 3-hour Meta Target Analyst."""
from __future__ import annotations

from types import SimpleNamespace

from src.services.core.target_analyst.analyst import (
    evaluate_target_decisions,
    fetch_meta_ad_insights,
    format_target_analyst_report,
    parse_ad_insights,
)


def test_fetch_meta_ad_insights_not_configured(monkeypatch):
    monkeypatch.delenv("META_AD_ACCOUNT_ID", raising=False)
    monkeypatch.delenv("META_ADS_ACCESS_TOKEN", raising=False)
    monkeypatch.delenv("META_ACCESS_TOKEN", raising=False)
    res = fetch_meta_ad_insights()
    assert res == {"ok": False, "reason": "not_configured", "insights": []}


def test_fetch_and_evaluate_target_decisions(monkeypatch):
    monkeypatch.setenv("META_AD_ACCOUNT_ID", "999888")
    monkeypatch.setenv("META_ADS_ACCESS_TOKEN", "tok-123")

    sample_rows = [
        {
            "ad_id": "ad_win",
            "ad_name": "Kreativ B",
            "campaign_name": "Target UZ",
            "spend": "45.5",
            "impressions": "10000",
            "reach": "8000",
            "frequency": "1.25",
            "ctr": "2.1",
            "cpm": "4.55",
            "cpc": "0.21",
            "actions": [{"action_type": "lead", "value": "12"}],
        },
        {
            "ad_id": "ad_tired",
            "ad_name": "Kreativ Old",
            "campaign_name": "Target UZ",
            "spend": "30.0",
            "impressions": "9000",
            "reach": "2500",
            "frequency": "3.6",
            "ctr": "0.65",
            "cpm": "3.33",
            "cpc": "0.51",
            "actions": [{"action_type": "lead", "value": "1"}],
        },
        {
            "ad_id": "ad_dead",
            "ad_name": "Kreativ Zero",
            "campaign_name": "Target UZ",
            "spend": "25.0",
            "impressions": "5000",
            "reach": "4000",
            "frequency": "1.25",
            "ctr": "0.4",
            "cpm": "5.0",
            "cpc": "1.25",
            "actions": [],
        },
    ]

    def fake_get(url, *, params, timeout):
        assert "/act_999888/insights" in url
        return SimpleNamespace(status_code=200, json=lambda: {"data": sample_rows})

    res = fetch_meta_ad_insights(get_fn=fake_get)
    assert res["ok"] is True
    decisions = evaluate_target_decisions(
        res["insights"],
        crm_by_ad={"ad_win": {"won_deals": 2, "qualified_leads": 6}},
    )
    by_id = {d.ad_id: d for d in decisions}
    assert by_id["ad_win"].action == "scale"
    assert by_id["ad_tired"].action == "refresh_creative"
    assert by_id["ad_dead"].action == "pause"

    report = format_target_analyst_report(decisions)
    assert "BYUDJET QOʻSHISH" in report
    assert "KREATIV YANGILASH" in report
    assert "OʻCHIRISH" in report
