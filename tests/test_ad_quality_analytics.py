"""Tests for Stage 2 per-ad (ad_id) lead quality & call analytics."""
from __future__ import annotations

from src.services.core.crm.ad_quality_analytics import (
    AdLeadRecord,
    aggregate_by_ad_id,
    format_ad_quality_report,
)


def test_aggregate_by_ad_id_ranks_scale_and_pause():
    records = [
        AdLeadRecord(ad_id="ad_1", ad_name="Kreativ B", stage="Sotuv", call_score=8.5, objection="muddat"),
        AdLeadRecord(ad_id="ad_1", ad_name="Kreativ B", stage="Sifatli", call_score=7.5, objection="muddat"),
        AdLeadRecord(ad_id="ad_1", ad_name="Kreativ B", stage="Sifatli", call_score=8.0),
        AdLeadRecord(ad_id="ad_2", ad_name="Kreativ A", stage="Sifatsiz", call_score=3.0, objection="narx qimmat"),
        AdLeadRecord(ad_id="ad_2", ad_name="Kreativ A", stage="Sifatsiz", call_score=2.0, objection="narx qimmat"),
        AdLeadRecord(ad_id="ad_2", ad_name="Kreativ A", stage="Spam", call_score=1.0),
        AdLeadRecord(ad_id="", ad_name="NoAd", stage="Sifatli"),
    ]
    summaries = aggregate_by_ad_id(records)
    assert [s.ad_id for s in summaries] == ["ad_1", "ad_2"]

    b, a = summaries[0], summaries[1]
    assert b.verdict == "scale"
    assert b.won_deals == 1
    assert b.qualified_leads == 3
    assert b.avg_call_score == 8.0
    assert b.top_objections == ("muddat",)

    assert a.verdict == "pause"
    assert a.junk_leads == 3
    assert a.avg_call_score == 2.0
    assert a.top_objections == ("narx qimmat",)


def test_format_ad_quality_report_outputs_uzbek_card():
    summaries = aggregate_by_ad_id(
        [AdLeadRecord(ad_id="ad_9", ad_name="Video 9", stage="Sotuv", call_score=9.0, objection="kafolat")]
    )
    txt = format_ad_quality_report(summaries)
    assert "Video 9 (ad_9)" in txt
    assert "KUCHAYTIRISH" in txt
    assert "Sotuv: 1" in txt
    assert "kafolat" in txt
