"""Synthetic sales only. No live DB, amoCRM request, bot or Telegram session."""
import json
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from src.api import security
from src.api.rbac import Principal, Role
from src.api.crm.routes import parallel_crm as api
from src.services.core.admin_bot import cron_jobs
from src.services.core.crm import team_roster
from src.services.core.crm.parallel.store import Store
from src.services.core.sales_analytics import SalesAnalytics, service, snapshot
from src.services.core.tool_adapters import configure_userbot_group_fallback
from tests.test_parallel_crm import SQLitePool, lead, seller

NOW = int(datetime(2026, 12, 1, 0, 30, tzinfo=snapshot.TASHKENT).timestamp())
DAY = snapshot.DAY


@pytest.fixture(autouse=True)
def synthetic_clock(monkeypatch):
    monkeypatch.setenv("OISHA_CRM_PARALLEL_ENABLED", "1")
    monkeypatch.setenv("OISHA_CRM_SELLER_ENUM_MAP_JSON", '{"11":5,"22":6}')
    monkeypatch.setattr(team_roster, "get_active_staff", lambda: [
        SimpleNamespace(role="seller", tg_user_id=i, name="Synthetic " + str(i)) for i in (11, 22)])
    for module in (snapshot, snapshot.reports):
        monkeypatch.setattr(module, "time", SimpleNamespace(time=lambda: NOW))


def deal(i, enum=5, **changes):
    return lead(i, **{
        "updated_at": NOW - 10, "pipeline_id": snapshot.SALES_PIPELINE_ID,
        "custom_fields_values": seller(enum), **changes,
    })


async def mirror(*items, **meta):
    store = Store(SQLitePool())
    await store.init()
    await store.set_metadata({
        "sync": {"state": "ready"}, "cursor_leads": NOW - 90, "checked_leads": NOW - 30,
        "account": {"currency": "UZS"}, **meta,
    })
    await store.upsert_many("leads", items, NOW)
    return store


@pytest.mark.asyncio
async def test_full_pipeline_across_pages_and_shared_paid_user():
    store = await mirror(
        *(deal(i) for i in range(1, 499)), deal(499, 6, status_id=143),
        deal(500, 6, status_id=142, price=100, closed_at=NOW - 1800),
        deal(501, 6, status_id=142, price=200, closed_at=NOW - 1801),
        deal(502, is_deleted=True), lead(503),
    )
    report = await snapshot.sales_snapshot(store, manager=True)
    team = report["team"]
    assert team["total"] == 501 and team["open"] == 498
    assert team["won"] == 2 and team["lost"] == 1
    assert team["today_won"] == team["month_won"] == 1
    assert team["month_value"] == 100 and team["week_value"] == 300
    assert team["today_updated"] == 498 and report["covered_until"] == NOW - 90
    assert {g["name"]: g["total"] for g in report["groups"]} == {"Synthetic 11": 498, "Synthetic 22": 3}
    assert "responsible_user_id" not in json.dumps(report) and "SYNTHETIC QA" not in json.dumps(report)
    assert "groups" not in await snapshot.sales_snapshot(store)
    analytics = SalesAnalytics()
    for render in (analytics.generate_manager_scorecard, analytics.generate_pipeline_funnel):
        text = render(report)
        assert "Synthetic" not in text and "SYNTHETIC" not in text and "UZS" in text
    assert not analytics.generate_stagnation_alert(report)


@pytest.mark.asyncio
async def test_age_boundaries_and_ambiguous_assignments():
    store = await mirror(
        deal(1, updated_at=NOW - DAY), deal(2, 9, updated_at=NOW - 3 * DAY),
        deal(3, custom_fields_values=seller(5) + seller(6), updated_at=NOW + 1),
        deal(4, custom_fields_values=None, updated_at=0),
        deal(5, updated_at=NOW - DAY + 1),
    )
    report = await snapshot.sales_snapshot(store, manager=True)
    team = report["team"]
    assert team["idle24"] == 2 and team["idle72"] == 1 and team["unknown_updated"] == 2
    assert {g["name"]: g["open"] for g in report["groups"]} == {
        "Synthetic 11": 2, "Sotuvchi tasdiqlanmagan": 1, "Sotuvchi aniq emas": 2,
    }
    text = SalesAnalytics().generate_stagnation_alert(report)
    assert "72" in text and "Synthetic" not in text and "SYNTHETIC QA" not in text


@pytest.mark.asyncio
async def test_undated_wins_missing_prices_and_currency_never_become_zeros():
    store = await mirror(deal(1, status_id=142, price=50, closed_at=0))
    team = (await snapshot.sales_snapshot(store))["team"]
    assert team["won"] == 1 and team["unknown_closed"] == 1
    assert team["week_won"] is team["month_value"] is None
    for price, currency in [(None, "UZS"), (100, None), (100, "<b>")]:
        store = await mirror(deal(1, status_id=142, price=price, closed_at=NOW), account={"currency": currency})
        team = (await snapshot.sales_snapshot(store))["team"]
        assert team["week_won"] == 1 and team["week_value"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("updates", [
    {"sync": {"state": "failed"}}, {"cursor_leads": NOW - 1801}, {"checked_leads": NOW + 1},
    {"progress_leads": {"page": 2}}, {"deleted_leads": {"skipped": True}},
])
async def test_unconfirmed_snapshot_is_never_reported(updates):
    store = await mirror(deal(1), **updates)
    with pytest.raises(snapshot.SalesUnavailable):
        await snapshot.sales_snapshot(store)


@pytest.mark.asyncio
async def test_no_empty_truncated_or_disabled_read(monkeypatch):
    store = await mirror()
    with pytest.raises(snapshot.SalesUnavailable):
        await snapshot.sales_snapshot(store)
    await store.upsert("leads", deal(1), NOW)
    await store.upsert("leads", deal(2), NOW)
    original = store.sql

    async def truncated(*args):
        return (await original(*args))[:-1]

    store.sql = truncated
    with pytest.raises(snapshot.SalesUnavailable):
        await snapshot.sales_snapshot(store)
    monkeypatch.setenv("OISHA_CRM_PARALLEL_ENABLED", "0")
    store.sql = AsyncMock()
    with pytest.raises(snapshot.SalesUnavailable):
        await snapshot.sales_snapshot(store)
    store.sql.assert_not_called()


def test_manager_endpoint_checks_access_before_read_and_fails_closed(monkeypatch):
    current = [Principal("11", Role.SELLER, "test")]
    monkeypatch.setattr(security, "authorize_connection", lambda request: current[0])
    read = AsyncMock(return_value={"groups": [{"name": "Synthetic 22"}]})
    monkeypatch.setattr(snapshot, "sales_snapshot", read)
    app = FastAPI()
    app.include_router(api.router)
    client = TestClient(app)
    path = "/api/crm/parallel/sales-report"
    denied = client.get(path)
    assert denied.status_code == 403 and "Synthetic" not in denied.text
    read.assert_not_called()
    current[0] = Principal("owner", Role.OWNER, "test")
    result = client.get(path)
    assert result.status_code == 200 and result.headers["cache-control"] == "no-store"
    read.assert_awaited_once_with(manager=True)
    assert "Synthetic 22" in result.text
    read.side_effect = snapshot.SalesUnavailable("synthetic error")
    failed = client.get(path)
    assert failed.status_code == 503 and "synthetic error" not in failed.text


@pytest.mark.asyncio
async def test_unknown_delivery_is_never_retried_on_other_account():
    bot = SimpleNamespace(send_message=AsyncMock(side_effect=TimeoutError("synthetic timeout")))
    fallback = SimpleNamespace(send_message=AsyncMock())
    configure_userbot_group_fallback(fallback)
    try:
        with pytest.raises(TimeoutError):
            await SalesAnalytics(bot=bot)._send_report(1, "Synthetic")
        bot.send_message.assert_awaited_once()
        fallback.send_message.assert_not_awaited()
    finally:
        configure_userbot_group_fallback(None)


@pytest.mark.asyncio
async def test_only_confirmed_send_is_recorded_as_delivered(monkeypatch):
    import src.config as config
    import telegram

    monkeypatch.setattr(config, "CRM_GROUP_ID", 1, raising=False)
    monkeypatch.setattr(config, "BOT_TOKEN", None, raising=False)
    bot = SimpleNamespace(send_message=AsyncMock())
    monkeypatch.setattr(telegram, "Bot", lambda token: bot)
    db, ui = SimpleNamespace(set_state=AsyncMock()), MagicMock()
    read = AsyncMock(side_effect=snapshot.SalesUnavailable)
    monkeypatch.setattr(service, "sales_snapshot", read)
    await cron_jobs.run_scorecard_job(db, "test", ui)
    db.set_state.assert_awaited_with("test", "unconfigured")
    monkeypatch.setattr(config, "BOT_TOKEN", "synthetic", raising=False)
    await cron_jobs.run_funnel_job(db, "test", ui)
    db.set_state.assert_awaited_with("test", "unavailable")
    read.side_effect = None
    read.return_value = await snapshot.sales_snapshot(await mirror(deal(1)))
    await cron_jobs.run_stagnation_job(db, "test", ui)
    db.set_state.assert_awaited_with("test", "no_alert")
    bot.send_message.assert_not_awaited()
    for receipt, state in [(None, "unconfirmed"), (SimpleNamespace(message_id=7), "done")]:
        bot.send_message.return_value = receipt
        await cron_jobs.run_scorecard_job(db, "test", ui)
        db.set_state.assert_awaited_with("test", state)
    assert bot.send_message.await_count == 2
