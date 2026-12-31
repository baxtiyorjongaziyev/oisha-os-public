from datetime import datetime

from src.services.core import owner_panel as op

NOW = datetime(2026, 12, 10, 20, 0)
M, P = "2026-12", "2026-11"
TETAMURA = "rec8fmSHRpZi5Rx9N"


def tx(month, turi="Kirim", rev=0, seller=None, project=None, exp=0, cac=0, ads=0, pnl_rev=0, channel=None):
    return {"fields": {
        op.TX_TURI: turi, op.TX_MONTH: month, op.TX_SERVICE: rev, op.TX_PNL_REV: pnl_rev, op.TX_PNL_EXP: exp,
        op.TX_CAC: cac, op.TX_PAID_ADS: ads, op.TX_SELLER: [seller] if seller else [],
        op.TX_PROJECT: [project] if project else [], op.TX_CLIENT_CHANNEL: [channel] if channel else [],
    }}


def prj(start, client, left=0, paid=0, stage="Ishlab chiqarish"):
    return {"fields": {op.PRJ_START: start, op.PRJ_CLIENT: [client] if client else [], op.PRJ_LEFT: left,
                       op.PRJ_PAID: paid, op.PRJ_STAGE: stage}}


def test_prev_month():
    assert op.prev_month("2026-01") == "2025-12"
    assert op.prev_month("2026-12") == "2026-11"


def test_finance_unlinked_and_projects():
    fin = op.finance_by_month([
        tx(M, rev=7_000_000, seller=TETAMURA, project="p1"),
        tx(M, rev=24_000_000, project="p2", channel="Meta Ads (target)"),
        tx(M, rev=1_000_000),
        tx(M, turi="Chiqim", exp=-5_000_000, cac=-2_000_000, ads=-1_000_000),
        tx(P, rev=10_000_000, project="p3"),
        tx("2026-10", rev=99),
    ], (M, P))
    c = fin[M]
    assert c["revenue"] == 32_000_000
    assert c["seller_rev"]["tetamura"] == 7_000_000
    assert c["unlinked_seller_n"] == 2 and c["unlinked_seller"] == 25_000_000
    assert c["no_project_n"] == 1 and c["projects"] == {"p1", "p2"}
    assert c["pnl_exp"] == 5_000_000 and c["cac"] == 2_000_000 and c["ads"] == 1_000_000
    assert c["ad_revenue"] == 24_000_000
    assert fin[P]["revenue"] == 10_000_000


def test_clients_new_and_repeat():
    cli = op.clients_by_month([
        prj("2026-05-01", "c1"), prj("2026-12-03", "c1"),
        prj("2026-12-05", "c2"), prj("2026-11-05", "c3"), prj("2026-12-06", None),
        prj("2026-12-07", "c4", stage="Toʻxtatilgan"),
    ], (M, P))
    assert cli[M] == {"new": 1, "repeat": 1, "total": 2, "no_client": 1, "latest": "2026-12"}
    assert cli[P]["new"] == 1


def test_receivables_only_started_payment():
    total, n = op.receivables([prj("2026-12-01", "c", left=5, paid=1), prj("2026-12-01", "c", left=9, paid=0)])
    assert (total, n) == (5, 1)


def test_crm_conversion_and_cycle():
    b = op.month_bounds(NOW)
    t = b[M][0] + 3600
    leads = [
        {"created_at": t, "status_id": op.ST_WON},
        {"created_at": t, "status_id": op.ST_MEETING_DONE},
        {"created_at": t, "status_id": op.ST_TALK},
        {"created_at": t, "status_id": 143},
    ]
    won = [{"created_at": t - 5 * 86400, "closed_at": t, "price": 0}]
    crm = op.crm_by_month(leads, won, b)[M]
    assert crm["leads"] == 4 and crm["meetings"] == 2 and crm["won_from_leads"] == 1 and crm["qualified"] == 3
    assert crm["zero_price"] == 1 and crm["cycle_days"] == [5.0]
    assert crm["sources"]["Belgilanmagan"] == 4


def test_all_lead_sources_written_including_dropped():
    crm = {
        M: {"leads": 3, "qualified": 0, "meetings": 0, "won_from_leads": 0,
            "sources": {"Asoschi": 1, "Meta Ads": 2}, "ad_qualified": 0, "won": 0,
            "cycle_days": [], "zero_price": 0, "no_source": 0},
        P: {"leads": 10, "qualified": 0, "meetings": 0, "won_from_leads": 0,
            "sources": {"Asoschi": 4, "Belgilanmagan": 6}, "ad_qualified": 0, "won": 0,
            "cycle_days": [], "zero_price": 0, "no_source": 6},
    }
    fin = op.finance_by_month([], (M, P))
    cli = op.clients_by_month([], (M, P))
    by = {m["key"]: m for m in op.build_metrics(M, fin, cli, crm, None, None, {}, NOW, {})}
    assert by["manba_Asoschi"]["cur"] == 1 and by["manba_Asoschi"]["prev"] == 4
    assert by["manba_Meta Ads"]["cur"] == 2 and by["manba_Meta Ads"]["prev"] == 0
    assert by["manba_Belgilanmagan"]["cur"] == 0 and by["manba_Belgilanmagan"]["prev"] == 6


def test_missing_data_never_invented():
    fin = op.finance_by_month([tx(M, rev=24_000_000, project="p")], (M, P))
    cli = op.clients_by_month([], (M, P))
    ms = op.build_metrics(M, fin, cli, None, None, None, {"sigmona": 60e6}, NOW,
                          {"amocrm": "401", "projects": "x", "accounts": "y"})
    by = {m["key"]: m for m in ms}
    assert by["tushum"]["cur"] == 24_000_000
    assert by["chek"]["cur"] == 24_000_000
    assert by["lidlar"]["cur"] is None and "401" in by["lidlar"]["reason"]
    assert by["debitorlik"]["cur"] is None and by["zaxira"]["cur"] is None
    # sotuvchiga bogʻlanmagan kirim bor — 0 koʻrsatilmaydi
    assert by["reja_sigmona"]["cur"] is None and "bogʻlanmagan" in by["reja_sigmona"]["reason"]
    assert by["romi"]["cur"] is None and by["upsell"]["cur"] is None
    fixes = op.fix_list(ms, fin, None, M)
    assert any("Upsell" in f for f in fixes)
    rows = op.airtable_rows(ms, fixes, M, NOW)
    assert all(r["fields"]["Kalit"].startswith(M) for r in rows)
    assert any(r["fields"]["Boʻlim"] == "Tuzatish kerak" for r in rows)
    text = op.format_founder(ms, fixes, M, NOW)
    assert "maʼlumot yoʻq" in text and "Nimani tuzatish kerak" in text


def test_airtable_error_marks_finance_missing():
    fin = op.finance_by_month([], (M, P))
    ms = op.build_metrics(M, fin, op.clients_by_month([], (M, P)), None, (0, 0), (0, []), {}, NOW, {"airtable": "500"})
    assert {m["key"]: m for m in ms}["tushum"]["cur"] is None


def test_cac_falls_back_to_won_deals_when_projects_stale():
    b = op.month_bounds(NOW)
    t = b[M][0] + 3600
    crm = op.crm_by_month([], [{"created_at": t, "closed_at": t, "price": 1}] * 4, b)
    fin = op.finance_by_month([tx(M, turi="Chiqim", cac=-8_000_000, ads=-1_000_000)], (M, P))
    cli = op.clients_by_month([prj("2026-09-01", "c1")], (M, P))
    by = {m["key"]: m for m in op.build_metrics(M, fin, cli, crm, (0, 0), (0, []), {}, NOW, {})}
    assert by["cac"]["cur"] == 2_000_000 and "yutilgan bitim" in by["cac"]["title"]
    assert by["takroriy"]["cur"] is None and "2026-09" in by["takroriy"]["reason"]
    assert by["yangi"]["cur"] is None
    assert by["romi"]["cur"] is None and "Meta Ads" in by["romi"]["reason"]
