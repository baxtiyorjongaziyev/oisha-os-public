from datetime import datetime, timezone

import pytest

from src.services.core.crm import sales_rnp as r

from src.services.core.sales_analytics.snapshot import TASHKENT


def _lead(seller, price=0, created=0):
    return {"seller": seller, "created": created, "price": price}


def test_bonus_tiers():
    assert r.bonus_for(20_000_000) == 600_000
    assert r.bonus_for(30_000_000) == 900_000
    assert r.bonus_for(40_000_000) == 1_600_000
    assert r.bonus_for(60_000_000) == 3_600_000
    assert r.bonus_for(80_000_000) == 5_600_000
    assert r.bonus_for(100_000_000) == 8_000_000


def test_next_tier():
    assert r.next_tier(35_000_000) == (40_000_000, 5_000_000, 1_600_000)
    assert r.next_tier(120_000_000) is None


def test_compute_and_format():
    now = datetime(2026, 12, 10, 19, 0, tzinfo=TASHKENT)
    today = int(now.replace(hour=0).timestamp())
    month_leads = [_lead("sigmona", created=today), _lead("tetamura", created=today - 1),
                   _lead(None, created=today)]
    won = [_lead("sigmona", 88_000_000), _lead("sigmona", 0), _lead("omeganzerin", 5_000_000)]
    fin = {"sigmona": 20_000_000, "tetamura": 0, "omeganzerin": 0}
    stats = r.compute(month_leads, won, {1: "sigmona", 99: None}, {"sigmona": 60_000_000},
                      now.astimezone(timezone.utc), fin)
    ra = stats["sigmona"]
    assert (ra["leads_today"], ra["talks_today"], ra["won"], ra["revenue"], ra["zero_price"]) == (1, 1, 2, 20_000_000, 1)
    assert ra["pct"] == 33.3 and ra["forecast"] == 62_000_000 and ra["bonus"] == 600_000
    assert stats["tetamura"]["leads_today"] == 0 and stats["tetamura"]["leads_month"] == 1
    assert stats["_none"]["leads_today"] == 1 and stats["_none"]["talks_today"] == 1
    assert stats["omeganzerin"]["pct"] is None and stats["omeganzerin"]["revenue"] == 0
    txt = r.format_group(stats, now)
    assert "Sigmona" not in txt and "20 000 000" not in txt and "600 000" not in txt
    assert "20 000 000" in r.format_personal("sigmona", ra)
    recs = r.airtable_records(stats, now)
    assert recs[0]["fields"]["Kalit"] == "sigmona"
    assert recs[0]["fields"]["Fakt tushum"] == 20_000_000
    assert recs[0]["fields"]["Hozirgi bonus"] == 600_000
    assert recs[1]["fields"]["Bajarilish"] is None


def test_status_after():
    assert r._status_after({"value_after": [{"lead_status": {"id": 87609522}}]}) == 87609522


def test_fin_revenue_overrides_amocrm():
    now = datetime(2026, 12, 10, 19, 0)
    recs = [
        {"fields": {r.FIN_TURI: "Kirim", r.FIN_MONTH: "2026-12", r.FIN_NET: 3_928_000, r.FIN_SELLER: ["recndwD6R8Wk3CNtY"]}},
        {"fields": {r.FIN_TURI: "Kirim", r.FIN_MONTH: "2026-12", r.FIN_NET: 880_000, r.FIN_SELLER: ["rec8fmSHRpZi5Rx9N"]}},
        {"fields": {r.FIN_TURI: "Kirim", r.FIN_MONTH: "2026-11", r.FIN_NET: 9_000_000, r.FIN_SELLER: ["rec8fmSHRpZi5Rx9N"]}},
        {"fields": {r.FIN_TURI: "Chiqim", r.FIN_MONTH: "2026-12", r.FIN_NET: 0, r.FIN_SELLER: ["rec8fmSHRpZi5Rx9N"]}},
        {"fields": {r.FIN_TURI: "Kirim", r.FIN_MONTH: "2026-12", r.FIN_NET: 24_000_000, r.FIN_SELLER: ["reccXjZIGIcRezKgB"]}},
    ]
    for i, rec in enumerate(recs):
        rec["id"] = f"synthetic{i}"
    fin = r.fin_revenue_from_records(recs, "2026-12")
    assert fin == {"sigmona": 0, "omeganzerin": 3_928_000, "tetamura": 880_000}
    won = [_lead("tetamura", price=0)]
    stats = r.compute([], won, {}, {}, now, fin)
    assert stats["tetamura"]["revenue"] == 880_000 and stats["tetamura"]["zero_price"] == 1
    assert "880 000" in r.format_personal("tetamura", stats["tetamura"])


def test_failed_finance_never_uses_a_deal_for_revenue_or_bonus():
    now = datetime(2026, 12, 10, 19, 0)
    won = [_lead("sigmona", price=100_000_000)]
    stats = r.compute([], won, None, {"sigmona": 40_000_000}, now)
    row = stats["sigmona"]
    assert row["won"] == 1 and row["talks_today"] is None
    for key in ("revenue", "pct", "bonus", "next", "forecast", "forecast_pct", "left"):
        assert row[key] is None
    assert "100 000 000" not in r.format_personal("sigmona", row)
    assert "nomaʼlum" in r.format_group(stats, now)
    with pytest.raises(r.ReceiptsUnavailable):
        r.airtable_records(stats, now)
    with pytest.raises(r.ReceiptsUnavailable):
        r.compute([], won, {}, {}, now, {"sigmona": 0})
