"""Unit tests for the 15-metric business scorecard and financial check-up."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.handlers.msg_pipeline.admin_commands import process_admin_commands
from src.schedulers.business_scorecard_scheduler import (
    business_scorecard_due,
    business_scorecard_weekly_loop,
    scorecard_month,
    send_weekly_business_scorecard,
)
from src.services.core.finance.business_scorecard import (
    BusinessScorecard,
    _fetch_panel_metrics,
    compute_business_scorecard,
)
from src.services.core.finance.business_scorecard_format import format_scorecard_html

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
        {"id": "recC1", "fields": {"LTV (real tushum)": 20_000_000, "Loyiha soni": 2}},
        {"id": "recC2", "fields": {"LTV (real tushum)": 10_000_000, "Loyiha soni": 1}},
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
    return pnl, projects, clients, accounts, liabilities


def test_compute_business_scorecard_15_metrics_and_checkup():
    pnl, projects, clients, accounts, liabilities = _sample_records()
    card = compute_business_scorecard(
        pnl_records=pnl,
        project_records=projects,
        client_records=clients,
        account_records=accounts,
        liability_records=liabilities,
        leads=100,
        today="2026-12-30",
        month="2026-12",
    )
    assert isinstance(card, BusinessScorecard)
    assert card.deals_count == 2
    assert card.avg_check_uzs == pytest.approx(10_000_000.0)
    assert card.avg_deal_size_usd == pytest.approx(10_000_000.0 / 12_000.0)
    assert card.conversion_pct == pytest.approx(2.0)
    assert card.cac_uzs == pytest.approx(2_000_000.0)
    assert card.cpl_uzs == pytest.approx(30_000.0)
    assert card.cost_per_deal_uzs == pytest.approx(6_000_000.0)
    assert card.romi_pct is None
    assert card.ltv_uzs == pytest.approx(15_000_000.0)
    assert card.repeat_purchase_rate_pct == pytest.approx(50.0)
    # No client was active in the earlier window, so retention and churn stay unknown.
    assert card.retention_rate_pct is None
    assert card.churn_rate_pct is None
    assert card.gross_margin_pct == pytest.approx(90.0)
    assert card.net_profit_margin_pct == pytest.approx(-54.0)
    assert card.roi_pct == pytest.approx(-36.0)
    assert card.cycle_days_avg == pytest.approx(20.0)
    assert card.cycle_days_median == pytest.approx(20.0)

    assert card.cash_airtable_uzs == pytest.approx(3_500_000.0)
    assert card.cash_fakt_uzs == pytest.approx(4_500_000.0)
    assert card.receivables_active_uzs == pytest.approx(5_000_000.0)
    assert card.receivables_stopped_uzs == pytest.approx(10_000_000.0)
    # Old unpaid debts count in full until Airtable closes them.
    assert card.liabilities_open_uzs == pytest.approx(10_500_000.0)
    assert card.liabilities_overdue_uzs == pytest.approx(9_000_000.0)
    assert card.net_liquid_uzs == pytest.approx(-1_000_000.0)


def test_missing_gross_profit_or_kurs_stays_unknown():
    projects = [
        {"id": "p1", "fields": {"Start sana": "2026-12-05", "Jami loyiha narxi (UZS)": 10_000_000}},
    ]
    card = compute_business_scorecard(
        pnl_records=[],
        project_records=projects,
        client_records=[],
        account_records=[],
        liability_records=[],
        month="2026-12",
    )
    assert card.gross_margin_pct is None
    assert card.usd_rate is None
    assert card.avg_deal_size_usd is None
    assert "$" not in format_scorecard_html(card)


def test_zero_and_negative_actual_cash_balances_are_retained():
    zero_acc = [{"id": "a1", "fields": {"Joriy balans (UZS)": 1_000_000, "Fakt qoldiq (UZS ekvivalenti)": 0}}]
    neg_acc = [{"id": "a2", "fields": {"Joriy balans (UZS)": 1_000_000, "Fakt qoldiq (UZS ekvivalenti)": -250_000}}]
    c_zero = compute_business_scorecard(
        pnl_records=[], project_records=[], client_records=[],
        account_records=zero_acc, liability_records=[], month="2026-12",
    )
    c_neg = compute_business_scorecard(
        pnl_records=[], project_records=[], client_records=[],
        account_records=neg_acc, liability_records=[], month="2026-12",
    )
    assert c_zero.cash_fakt_uzs == pytest.approx(0.0)
    assert c_zero.net_liquid_uzs == pytest.approx(0.0)
    assert c_neg.cash_fakt_uzs == pytest.approx(-250_000.0)
    assert c_neg.net_liquid_uzs == pytest.approx(-250_000.0)


def _card(**overrides):
    args = dict(pnl_records=[], project_records=[], client_records=[], account_records=[], liability_records=[],
                month="2026-12", today="2026-12-30")
    return compute_business_scorecard(**{**args, **overrides})


def test_liabilities_ignore_debtors_cancelled_and_flag_missing_rate():
    rows = [
        {"fields": {"Yo‘nalish": "Kreditor — biz to‘laymiz", "Qoldiq (UZS)": 1_000, "Muddat": "2026-12-30"}},
        {"fields": {"Yo‘nalish": "Debitor — bizga to‘laydi", "Qoldiq (UZS)": 5_000, "Muddat": "2026-09-01"}},
        {"fields": {"Holat": "Bekor qilindi", "Qarz — hisobiy holat": "MUDDATIDAN O‘TGAN", "Qoldiq (UZS)": 7_000}},
        {"fields": {"Yo‘nalish": "Kreditor — biz to‘laymiz", "Qoldiq": 50, "Qoldiq (UZS)": 0}},
        {"fields": {"Yo‘nalish": "Kreditor — biz to‘laymiz", "Qoldiq (UZS)": 200}},
    ]
    card = _card(liability_records=rows)
    assert card.liabilities_open_uzs == pytest.approx(1_200.0)
    assert card.liabilities_overdue_uzs == 0.0
    assert card.liabilities_without_rate == 1
    assert "Hisobga kirmagan qarz: 1 ta" in format_scorecard_html(card)


def test_foreign_cash_without_rate_is_reported_not_guessed():
    rows = [
        {"fields": {"Valyuta": "USD", "Fakt saldo (hisob valyutasida)": 1_400, "Joriy balans (hisob valyutasida)": 1_300}},
        {"fields": {"Valyuta": "UZS", "Joriy balans (UZS)": 1_000}},
    ]
    card = _card(account_records=rows)
    assert card.net_liquid_uzs == pytest.approx(1_000.0)
    assert card.cash_unconverted == (("USD", 1_400.0),)
    assert "Hisobga kirmagan pul: 1 400 USD (kurs yoʻq)" in format_scorecard_html(card)


def test_retention_compares_two_six_month_windows():
    def project(client, start, price=1_000):
        return {"fields": {"Mijoz nomi": [client], "Start sana": start, "Jami loyiha narxi (UZS)": price}}

    rows = [
        project("back", "2026-01-01"), project("back", "2026-07-01"),
        project("gone", "2026-06-30"),
        project("free", "2026-02-01"), project("free", "2026-08-01", price=0),
        project("late", "2026-03-01"), project("late", "2027-01-01"),
        project("old", "2025-12-31"), project("old", "2026-12-31"),
        project("new", "2026-10-01"),
    ]
    card = _card(project_records=rows)
    assert card.retention_rate_pct == pytest.approx(25.0)
    assert card.churn_rate_pct == pytest.approx(75.0)
    # Across the year boundary: base Feb-Jul 2026, latest Aug 2026-Jan 2027.
    assert _card(project_records=rows, month="2027-01").retention_rate_pct == pytest.approx(25.0)
    assert _card(project_records=rows, month="2025-06").retention_rate_pct is None


def test_romi_is_already_a_percentage():
    assert _card(romi_pct=53.3).romi_pct == pytest.approx(53.3)


@pytest.mark.asyncio
async def test_panel_metrics_pick_the_reporting_month(monkeypatch):
    now = datetime.now(TASHKENT)
    current = now.strftime("%Y-%m")
    previous = (now.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")
    metrics = [{"key": "lidlar", "cur": 30, "prev": 200}, {"key": "romi", "cur": None, "prev": 12.5}]
    collect = AsyncMock(return_value={"metrics": metrics})
    monkeypatch.setattr("src.services.core.owner_panel.collect", collect)
    assert await _fetch_panel_metrics("amo", current) == (30, None)
    assert await _fetch_panel_metrics("amo", previous) == (200, 12.5)
    assert await _fetch_panel_metrics("amo", "2020-01") == (None, None)
    collect.side_effect = RuntimeError("amoCRM down")
    assert await _fetch_panel_metrics("amo", current) == (None, None)


def test_partial_actual_cash_falls_back_to_ledger_per_account():
    accounts = [
        {"id": "a1", "fields": {"Joriy balans (UZS)": 100, "Fakt qoldiq (UZS ekvivalenti)": 150}},
        {"id": "a2", "fields": {"Joriy balans (UZS)": 900}},
        {"id": "a3", "fields": {"Joriy balans (UZS)": 0}},
    ]
    card = compute_business_scorecard(
        pnl_records=[], project_records=[], client_records=[],
        account_records=accounts, liability_records=[], month="2026-12",
    )
    assert card.cash_airtable_uzs == pytest.approx(1_000.0)
    assert card.cash_fakt_uzs == pytest.approx(150.0)
    assert card.net_liquid_uzs == pytest.approx(1_050.0)
    assert card.cash_fakt_missing == 1
    assert "fakt kiritilmagan hisoblar: 1 ta" in format_scorecard_html(card)


@pytest.mark.parametrize(
    ("day", "expected"),
    [
        (datetime(2027, 1, 4, 9, 5, tzinfo=TASHKENT), "2026-12"),
        (datetime(2027, 1, 7, 9, 5, tzinfo=TASHKENT), "2026-12"),
        (datetime(2027, 1, 11, 9, 5, tzinfo=TASHKENT), "2027-01"),
        (datetime(2027, 3, 1, 9, 5, tzinfo=TASHKENT), "2027-02"),
    ],
)
def test_scorecard_month_reports_closed_month_in_first_week(day, expected):
    assert scorecard_month(day) == expected


@pytest.mark.asyncio
async def test_weekly_loop_sends_closed_month_on_first_monday(monkeypatch):
    mod = "src.schedulers.business_scorecard_scheduler"
    send = AsyncMock()
    monkeypatch.setattr(f"{mod}.send_weekly_business_scorecard", send)
    monkeypatch.setattr(f"{mod}._claim_week", lambda _key: True)
    monkeypatch.setattr("src.time_utils.get_local_now", lambda: datetime(2027, 1, 4, 9, 5, tzinfo=TASHKENT))
    # Startup delay passes, then the first post-send sleep stops the endless loop.
    monkeypatch.setattr(f"{mod}.asyncio", SimpleNamespace(sleep=AsyncMock(side_effect=[None, asyncio.CancelledError])))
    with pytest.raises(asyncio.CancelledError):
        await business_scorecard_weekly_loop("bot")
    send.assert_awaited_once_with(bot_client="bot", month="2026-12")


def test_format_scorecard_html_is_bounded_and_clean():
    pnl, projects, clients, accounts, liabilities = _sample_records()
    card = compute_business_scorecard(
        pnl_records=pnl, project_records=projects, client_records=clients,
        account_records=accounts, liability_records=liabilities,
        month="2026-12",
    )
    html = format_scorecard_html(card)
    assert "Biznes metrikalar" in html
    assert "15 metrika" not in html
    assert "fakt kiritilmagan" not in html
    assert "Moliyaviy Chek-up" in html
    assert "nomaʼlum" in html
    assert "recPrj1" not in html
    assert len(html) <= 3950


def test_business_scorecard_due_30min_monday_retry_window():
    assert business_scorecard_due(datetime(2026, 12, 28, 9, 4, tzinfo=TASHKENT)) is False
    assert business_scorecard_due(datetime(2026, 12, 28, 9, 5, tzinfo=TASHKENT)) is True
    assert business_scorecard_due(datetime(2026, 12, 28, 9, 34, tzinfo=TASHKENT)) is True
    assert business_scorecard_due(datetime(2026, 12, 28, 9, 35, tzinfo=TASHKENT)) is False
    assert business_scorecard_due(datetime(2026, 12, 29, 9, 5, tzinfo=TASHKENT)) is False


@pytest.mark.asyncio
async def test_send_weekly_business_scorecard_sends_to_owner_only(monkeypatch):
    pnl, projects, clients, accounts, liabilities = _sample_records()
    sample_card = compute_business_scorecard(
        pnl_records=pnl, project_records=projects, client_records=clients,
        account_records=accounts, liability_records=liabilities,
        month="2026-12",
    )
    monkeypatch.setattr(
        "src.schedulers.business_scorecard_scheduler.fetch_and_build_scorecard",
        AsyncMock(return_value=sample_card),
    )
    monkeypatch.setattr("src.schedulers.business_scorecard_scheduler.shared_amocrm_client", lambda: None)
    bot = MagicMock()
    bot.send_message = AsyncMock()
    html = await send_weekly_business_scorecard(bot_client=bot, target_chat_id=123456)
    assert html is not None
    bot.send_message.assert_awaited_once()
    args, kwargs = bot.send_message.call_args
    assert args[0] == 123456
    assert kwargs.get("parse_mode") == "HTML"


@pytest.mark.asyncio
async def test_admin_commands_routes_biznes_15_for_owner_only(monkeypatch):
    import src.config as cfg

    pnl, projects, clients, accounts, liabilities = _sample_records()
    sample_card = compute_business_scorecard(
        pnl_records=pnl, project_records=projects, client_records=clients,
        account_records=accounts, liability_records=liabilities,
        month="2026-12",
    )
    monkeypatch.setattr(cfg, "OWNER_ID", 999001, raising=False)
    monkeypatch.setattr(cfg, "WHITELIST_IDS", [999002], raising=False)
    fetch = AsyncMock(return_value=sample_card)
    monkeypatch.setattr("src.services.core.finance.business_scorecard.fetch_and_build_scorecard", fetch)

    def _make_event(sender_id: int, text: str):
        ev = SimpleNamespace(is_private=True, sender_id=sender_id, message=SimpleNamespace(text=text))
        ev.respond = AsyncMock()
        return ev

    common = dict(
        client=None, bot_client=None, msg_controller=SimpleNamespace(crm=SimpleNamespace(amocrm="amo")), settings=None,
        meeting_scheduler=None, get_surgical_integration=None, _negotiation_int=None,
        lead_scraper=None, audit_agent=None, auto_lead_agent=None, admin_bot=None,
        TN5_GROUP_ID=None, TN5_TOPIC_ID=None,
    )

    owner_ev = _make_event(999001, "/biznes_15")
    assert await process_admin_commands(owner_ev, **common) is True
    assert owner_ev.respond.await_count == 2
    fetch.assert_awaited_once_with(amocrm="amo")
    assert "Biznes metrikalar" in owner_ev.respond.await_args_list[1].args[0]

    staff_ev = _make_event(999002, "/scorecard")
    assert await process_admin_commands(staff_ev, **common) is False
    assert staff_ev.respond.await_count == 0


def test_shared_amocrm_client_comes_from_message_controller(monkeypatch):
    from types import SimpleNamespace

    from src.context import app_ctx
    from src.schedulers.business_scorecard_scheduler import shared_amocrm_client

    crm = object()
    controller = SimpleNamespace(crm=SimpleNamespace(amocrm=crm))
    monkeypatch.setattr(app_ctx, "msg_controller", controller, raising=False)
    assert shared_amocrm_client() is crm
    monkeypatch.setattr(app_ctx, "msg_controller", None, raising=False)
    assert shared_amocrm_client() is None
