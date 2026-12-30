"""Unit tests for the 15-metric business scorecard and financial check-up."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.services.core.finance.business_scorecard import (
    BusinessScorecard,
    compute_business_scorecard,
    format_scorecard_html,
)
from src.schedulers.business_scorecard_scheduler import (
    business_scorecard_due,
    send_weekly_business_scorecard,
)

TASHKENT = timezone(timedelta(hours=5))


def _sample_records():
    pnl = [
        {
            "id": "recPnlDec",
            "fields": {
                "P&L — Oy kaliti": "2026-12-01",
                "P&L — Daromad (UZS) [sof]": 40_000_000,
                "P&L — Xarajat (UZS) [sof]": 60_000_000,
                "Hisobiy sof foyda (UZS)": -21_600_000,
                "Sof foyda marjasi (%)": -0.54,
                "CAC — Jami acquisition (UZS)": 12_000_000,
                "CAC — Paid Ads (UZS)": 3_000_000,
                "CAC — yangi mijozlar (proksi soni)": 6,
            },
        },
        {
            "id": "recPnlNov",
            "fields": {
                "P&L — Oy kaliti": "2026-11-01",
                "P&L — Daromad (UZS) [sof]": 80_000_000,
                "P&L — Xarajat (UZS) [sof]": 50_000_000,
                "Hisobiy sof foyda (UZS)": 26_800_000,
                "Sof foyda marjasi (%)": 0.335,
                "CAC — Jami acquisition (UZS)": 8_000_000,
                "CAC — Paid Ads (UZS)": 2_000_000,
                "CAC — yangi mijozlar (proksi soni)": 4,
            },
        },
    ]
    projects = [
        {
            "id": "recPrj1",
            "fields": {
                "Start sana": "2026-12-05",
                "Jami loyiha narxi (UZS)": 15_000_000,
                "Loyiha Yalpi Foydasi (UZS)": 13_500_000,
                "Qoldiq to‘lov (UZS)": 5_000_000,
                "Jarayon bosqichi (V2)": "Mijozda / feedback",
                "Loyiha Davomiyligi": "20 kun",
                "Kurs": 12_000,
            },
        },
        {
            "id": "recPrj2",
            "fields": {
                "Start sana": "2026-12-12",
                "Jami loyiha narxi (UZS)": 5_000_000,
                "Loyiha Yalpi Foydasi (UZS)": 4_500_000,
                "Qoldiq to‘lov (UZS)": 0,
                "Jarayon bosqichi (V2)": "Yakunlangan",
                "Loyiha Davomiyligi": "10 kun",
                "Kurs": 12_000,
            },
        },
        {
            "id": "recPrj3",
            "fields": {
                "Start sana": "2026-11-10",
                "Jami loyiha narxi (UZS)": 20_000_000,
                "Loyiha Yalpi Foydasi (UZS)": 18_000_000,
                "Qoldiq to‘lov (UZS)": 10_000_000,
                "Jarayon bosqichi (V2)": "To‘xtatilgan",
                "Loyiha Davomiyligi": "30 kun",
                "Kurs": 12_000,
            },
        },
    ]
    clients = [
        {"id": "recC1", "fields": {"LTV (real tushum)": 20_000_000, "Loyiha soni": 2, "Marketing kanali": "Meta Ads (target)"}},
        {"id": "recC2", "fields": {"LTV (real tushum)": 10_000_000, "Loyiha soni": 1, "Marketing kanali": "Referal (tavsiya)"}},
        {"id": "recC3", "fields": {"LTV (real tushum)": 0, "Loyiha soni": 0}},
    ]
    accounts = [
        {"id": "recA1", "fields": {"Joriy balans (UZS)": 3_000_000, "Fakt qoldiq (UZS ekvivalenti)": 4_000_000}},
        {"id": "recA2", "fields": {"Joriy balans (UZS)": 500_000, "Fakt qoldiq (UZS ekvivalenti)": 500_000}},
    ]
    liabilities = [
        {"id": "recL1", "fields": {"Qoldiq (UZS)": 2_000_000, "Muddat": "2026-12-25", "Qarz — hisobiy holat": "MUDDATIDAN O‘TGAN"}},
        {"id": "recL2", "fields": {"Qoldiq (UZS)": 1_500_000, "Muddat": "2027-01-05", "Qarz — hisobiy holat": "TO‘LOV KUTILMOQDA"}},
        {"id": "recL3", "fields": {"Qoldiq (UZS)": 7_000_000, "Muddat": "2026-09-25", "Qarz — hisobiy holat": "MUDDATIDAN O‘TGAN"}},
        {"id": "recL4", "fields": {"Qoldiq (UZS)": 0, "Muddat": "2026-12-10", "Qarz — hisobiy holat": "YOPILGAN"}},
    ]
    dashboard = [
        {"id": "recD1", "fields": {"Kalit": "2026-12|Sotuv|lidlar", "Qiymat": 100}},
        {"id": "recD2", "fields": {"Kalit": "2026-12|Marketing|romi", "Qiymat": None}},
    ]
    return pnl, projects, clients, accounts, liabilities, dashboard


def test_compute_business_scorecard_15_metrics_and_checkup():
    pnl, projects, clients, accounts, liabilities, dashboard = _sample_records()
    card = compute_business_scorecard(
        pnl_records=pnl,
        project_records=projects,
        client_records=clients,
        account_records=accounts,
        liability_records=liabilities,
        dashboard_records=dashboard,
        month="2026-12",
    )
    assert isinstance(card, BusinessScorecard)
    assert card.month == "2026-12"
    assert card.deals_count == 2
    assert card.avg_check_uzs == pytest.approx(10_000_000.0)
    assert card.avg_deal_size_usd == pytest.approx(10_000_000.0 / 12_000.0)
    assert card.conversion_pct == pytest.approx(2.0)  # 2 deals / 100 leads
    assert card.cac_uzs == pytest.approx(2_000_000.0)  # 12M / 6 new clients
    assert card.cpl_uzs == pytest.approx(30_000.0)  # 3M / 100 leads
    assert card.cost_per_deal_uzs == pytest.approx(6_000_000.0)  # 12M / 2 deals
    assert card.romi_pct is None  # missing Meta Ads attributed revenue -> never fabricated
    assert card.ltv_uzs == pytest.approx(15_000_000.0)  # (20M + 10M) / 2 paying clients
    assert card.repeat_purchase_rate_pct == pytest.approx(50.0)
    assert card.retention_rate_pct == pytest.approx(50.0)
    assert card.churn_rate_pct == pytest.approx(50.0)
    assert card.gross_margin_pct == pytest.approx(90.0)  # 18M / 20M
    assert card.net_profit_margin_pct == pytest.approx(-54.0)
    assert card.roi_pct == pytest.approx(-36.0)  # -21.6M / 60M
    assert card.cycle_days_avg == pytest.approx(20.0)
    assert card.cycle_days_median == pytest.approx(20.0)

    # Financial Check-up (M#778)
    assert card.cash_airtable_uzs == pytest.approx(3_500_000.0)
    assert card.cash_fakt_uzs == pytest.approx(4_500_000.0)
    assert card.receivables_active_uzs == pytest.approx(5_000_000.0)
    assert card.receivables_stopped_uzs == pytest.approx(10_000_000.0)
    assert card.liabilities_current_uzs == pytest.approx(3_500_000.0)
    assert card.liabilities_stale_uzs == pytest.approx(7_000_000.0)
    assert card.net_liquid_conservative_uzs == pytest.approx(6_000_000.0)  # 4.5M + 5M - 3.5M


def test_missing_sources_reported_as_none_never_zero():
    card = compute_business_scorecard(
        pnl_records=[],
        project_records=[],
        client_records=[],
        account_records=[],
        liability_records=[],
        dashboard_records=[],
        month="2026-12",
    )
    assert card.avg_check_uzs is None
    assert card.conversion_pct is None
    assert card.cac_uzs is None
    assert card.cpl_uzs is None
    assert card.romi_pct is None
    assert card.ltv_uzs is None
    assert card.gross_margin_pct is None
    assert card.net_profit_margin_pct is None

    html = format_scorecard_html(card)
    assert "nomaʼlum" in html
    assert len(html) <= 3950


def test_format_scorecard_html_is_bounded_and_clean():
    pnl, projects, clients, accounts, liabilities, dashboard = _sample_records()
    card = compute_business_scorecard(
        pnl_records=pnl,
        project_records=projects,
        client_records=clients,
        account_records=accounts,
        liability_records=liabilities,
        dashboard_records=dashboard,
        month="2026-12",
    )
    html = format_scorecard_html(card)
    assert "15 metrika" in html
    assert "Moliyaviy Chek-up" in html
    assert "recPrj1" not in html
    assert "recPnlDec" not in html
    assert len(html) <= 3950


def test_business_scorecard_due_monday_0905():
    mon_0905 = datetime(2026, 12, 28, 9, 5, tzinfo=TASHKENT)
    mon_0906 = datetime(2026, 12, 28, 9, 6, tzinfo=TASHKENT)
    tue_0905 = datetime(2026, 12, 29, 9, 5, tzinfo=TASHKENT)
    assert business_scorecard_due(mon_0905) is True
    assert business_scorecard_due(mon_0906) is False
    assert business_scorecard_due(tue_0905) is False


@pytest.mark.asyncio
async def test_send_weekly_business_scorecard_sends_to_owner_only(monkeypatch):
    pnl, projects, clients, accounts, liabilities, dashboard = _sample_records()
    sample_card = compute_business_scorecard(
        pnl_records=pnl,
        project_records=projects,
        client_records=clients,
        account_records=accounts,
        liability_records=liabilities,
        dashboard_records=dashboard,
        month="2026-12",
    )
    monkeypatch.setattr(
        "src.schedulers.business_scorecard_scheduler.fetch_and_build_scorecard",
        AsyncMock(return_value=sample_card),
    )
    bot = MagicMock()
    bot.send_message = AsyncMock()
    html = await send_weekly_business_scorecard(bot_client=bot, target_chat_id=123456)
    assert html is not None
    bot.send_message.assert_awaited_once()
    args, kwargs = bot.send_message.call_args
    assert args[0] == 123456
    assert kwargs.get("parse_mode") == "HTML"
