"""Synthetic Oisha report snapshots, no network or live DB."""
import asyncio
import time
from contextlib import nullcontext
from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api.rbac import Principal, Role
from src.api.routes import crm_reports as api
from src.services.core.crm.daily_report import CRMPeriodReporter
from src.services.core.crm.daily_report.models import CRMStats, ManagerRow, PeriodMetrics, PeriodType, report_today
from src.services.core.crm.parallel import reports
from src.services.core.crm.parallel.store import Store
from src.services.core.instagram.leadgen_custom_fields import ENUM_TIER_A, FIELD_LEAD_TIER
from tests.test_parallel_crm import SQLitePool, lead


@pytest.fixture(autouse=True)
def isolated_history(monkeypatch):
    # Default history uses a process-wide pool even when a custom db_path is supplied.
    conn = SQLitePool().conn
    monkeypatch.setattr(CRMPeriodReporter, "_history_conn", lambda self: nullcontext(conn))
    yield
    conn.close()


@pytest.fixture
def mirror(monkeypatch):
    monkeypatch.setattr(reports.runtime, "enabled", lambda: True)
    store = Store(SQLitePool())
    monkeypatch.setattr(reports.runtime, "get_store", AsyncMock(return_value=store))
    now = int(time.time())

    async def init():
        await store.init()
        await store.set_metadata({
            "sync": {"state": "ready"}, "account": {"currency": "UZS"},
            **{key + kind: now for kind in ("leads", "tasks", "companies", "contacts", "notes")
               for key in ("cursor_", "checked_")},
        })
        fields = [{"field_id": FIELD_LEAD_TIER, "values": [{"enum_id": ENUM_TIER_A}]},
                  {"field_id": 321, "values": [{"value": "Synthetic Private"}]}]
        await store.upsert("leads", lead(1, price=50, custom_fields_values=fields, created_at=now, updated_at=now,
                                         closed_at=now, status_id=142), now)
        for i, kind in enumerate(("call_in", "call_out", "common"), 2):
            await store.upsert("notes", {"id": i, "entity_id": 1, "created_by": 7,
                                        "created_at": now, "note_type": kind}, now)
        await store.upsert("tasks", {"id": 8, "entity_type": "leads", "entity_id": 1,
                                     "responsible_user_id": 7, "is_completed": False,
                                     "created_at": now, "complete_till": now + 60}, now)
    asyncio.run(init())
    return store


@pytest.fixture
def portal(mirror, tmp_path, monkeypatch):
    reporter = CRMPeriodReporter(None, str(tmp_path / "synthetic.db"))
    monkeypatch.setattr(api, "CRMPeriodReporter", lambda amocrm: reporter)
    monkeypatch.setattr(api, "_resolve_amocrm", Mock(side_effect=AssertionError("no remote lookup")))
    app = FastAPI()
    app.include_router(api.router)
    app.dependency_overrides[api._principal_dep.dependency] = lambda: Principal("11", Role.SELLER, "test")
    return TestClient(app), reporter


def test_portal_without_amo_hides_current_and_historical_staff(portal):
    client, reporter = portal
    yesterday = report_today() - timedelta(days=1)
    old = PeriodMetrics(PeriodType.DAILY, yesterday, yesterday, new_leads=9,
                        managers=[ManagerRow(123456789, "Synthetic Staff", won_count=2)])
    reporter.save_snapshot(old)
    response = client.get("/api/crm/reports")
    assert response.headers["cache-control"] == "no-store"
    data = response.json()
    assert data["available"] and data["source"] == "oisha"
    assert data["metrics"]["won_amount"] == 50
    assert data["metrics"]["incoming_calls"] == 1 and data["metrics"]["calls_total"] == 2
    assert data["metrics"]["tasks_open"] == 1
    assert data["metrics"]["managers"] == data["previous"]["managers"] == []
    assert data["previous"]["new_leads"] == 0  # Ignore unverifiable pre-migration snapshots.
    assert "active_count" not in data["previous"] and "tasks_open" not in data["deltas"]
    assert "Oisha CRM" in data["telegram_text"] and "amoCRM" not in response.text
    assert "Synthetic Staff" not in response.text and "123456789" not in response.text
    assert "MENEJERLAR" not in response.text and "SYNTHETIC QA" not in response.text


@pytest.mark.parametrize("change", [
    {"cursor_tasks": 1}, {"progress_leads": {"page": 1}},
    {"deleted_notes": {"skipped": True}}, {"account": {"currency": "USD"}},
])
def test_untrusted_snapshot_unavailable_without_history_write(portal, mirror, change):
    client, reporter = portal
    asyncio.run(mirror.set_metadata(change))
    assert client.get("/api/crm/reports").json() == {"available": False, "period": "daily"}
    assert reporter.load_snapshot(PeriodType.DAILY, report_today()) is None


@pytest.mark.asyncio
async def test_truncated_rows_rejected_even_with_fresh_metadata(mirror, monkeypatch):
    sql = mirror.sql

    async def truncated(*args):
        return (await sql(*args))[:-1]

    monkeypatch.setattr(mirror, "sql", truncated)
    with pytest.raises(reports.ReportUnavailable):
        await reports.report_source(0, int(time.time()))


@pytest.mark.asyncio
async def test_daily_weekly_reports_use_mirror_without_remote_or_rankings(portal):
    _, reporter = portal
    stats = await reporter.fetch_stats()
    assert not stats.top_manager and stats.incoming_calls == 1
    assert stats.recorded_tiers == {"A": 1, "B": 0, "C": 0, "unknown": 0}
    snapshot = await reports.report_source(0, int(time.time()))
    assert "Synthetic Private" not in str(snapshot) and "SYNTHETIC QA" not in str(snapshot)
    weekly = await reporter.fetch_weekly_stats(report_today(), report_today())
    assert weekly.won_leads == 1 and weekly.won_amount == 50
    legacy = CRMStats()
    legacy.top_manager = "Synthetic Staff"
    for text in (reporter.format_report(legacy), reporter.format_daily_summary_uz(weekly),
                 reporter.format_weekly_report_uz(weekly)):
        assert "Synthetic Staff" not in text and "amocrm" not in text.lower()
        assert "href=" not in text


def _response(batch, next_page=False):
    body = {"_embedded": {"leads": batch}, "_links": {"next": {"href": "synthetic"}} if next_page else {}}
    return SimpleNamespace(status_code=200, json=lambda: body)


@pytest.mark.asyncio
@pytest.mark.parametrize("second", [
    SimpleNamespace(status_code=503), _response([{"id": 1}]), _response(None),
    _response([{"id": 2}], next_page=True),
])
async def test_legacy_failed_or_incomplete_paging_cannot_publish_partial_totals(tmp_path, second):
    get = AsyncMock(side_effect=[_response([{"id": 1}], True), second])
    client = SimpleNamespace(base_url="https://synthetic.invalid", _request_with_auth=get)
    reporter = CRMPeriodReporter(client, str(tmp_path / "test.db"))
    with pytest.raises(reports.ReportUnavailable):
        await reporter._fetch_amocrm_collection("leads", max_pages=2)
    assert get.await_count == 2


@pytest.mark.asyncio
async def test_successful_empty_period_and_partial_failure_are_distinct(tmp_path, monkeypatch):
    monkeypatch.setattr(reports.runtime, "enabled", lambda: False)
    reporter = CRMPeriodReporter(None, str(tmp_path / "test.db"))
    reporter._fetch_amocrm_collection = AsyncMock(return_value=[])
    day = date(2026, 8, 10)
    result = await reporter.build(PeriodType.DAILY, day)
    assert result.fetch_ok and result.metrics.new_leads == 0

    async def partial(resource, *args):
        if resource == "contacts":
            raise reports.ReportUnavailable
        return []

    reporter._fetch_amocrm_collection = partial
    next_day = day + timedelta(days=1)
    with pytest.raises(reports.ReportUnavailable):
        await reporter.build(PeriodType.DAILY, next_day)
    assert reporter.load_snapshot(PeriodType.DAILY, next_day) is None


def test_two_periods_share_one_verified_query(portal, mirror, monkeypatch):
    from src.services.core.crm.daily_report.models import report_bounds

    client, _ = portal
    yesterday = report_today() - timedelta(days=1)
    first, last = report_bounds(yesterday, yesterday)

    async def prepare():
        await mirror.upsert("leads", lead(99, price=120, created_at=first, closed_at=last, status_id=143), last)
        await mirror.upsert("notes", {"id": 11, "created_at": last, "entity_id": 99, "note_type": "call_out"}, last)

    asyncio.run(prepare())
    sql = AsyncMock(wraps=mirror.sql)
    monkeypatch.setattr(mirror, "sql", sql)
    result = client.get("/api/crm/reports").json()
    assert result["available"] and sql.await_count == 1
    assert result["metrics"]["new_leads"] == result["previous"]["new_leads"] == 1
    assert result["previous"]["lost_count"] == 1 and result["metrics"]["lost_count"] == 0
    assert result["previous"]["calls_total"] == 1 and result["previous"]["incoming_calls"] == 0
    assert result["deltas"]["calls_total"] == 1 and result["deltas"]["lost_count"] == -1


@pytest.mark.parametrize("deadline", [True, "tomorrow", None, 0, 253402300800])
def test_bad_task_deadlines_do_not_become_zero_or_crash(portal, mirror, deadline):
    client, _ = portal
    asyncio.run(mirror.upsert("tasks", {"id": 22, "is_completed": False, "complete_till": deadline}, 1))
    assert client.get("/api/crm/reports").json() == {"available": False, "period": "daily"}


@pytest.mark.asyncio
@pytest.mark.parametrize("summary", [False, True])
async def test_retry_unavailable_read_only_before_first_send(monkeypatch, summary):
    from datetime import datetime
    from src.schedulers.main_loop import periodic_reports as jobs

    now = datetime(2026, 12, 19, 19, 30)
    task = SimpleNamespace()
    bot = SimpleNamespace(send_message=AsyncMock(side_effect=TimeoutError()))
    monkeypatch.setattr(jobs.m, "bot_runtime", bot, raising=False)
    monkeypatch.setattr(jobs.settings, "CRM_SALES_REPORT_GROUP_ID", 1)
    success = SimpleNamespace(fetch_ok=True, telegram_text="Synthetic")
    build = AsyncMock(side_effect=[reports.ReportUnavailable(), success])
    fake = SimpleNamespace(build=build, fetch_weekly_stats=build, format_daily_summary_uz=lambda x: x.telegram_text)

    for _ in range(3):
        if summary:
            await jobs._send_daily_summary(now, task, reporter_factory=lambda: fake)
        else:
            await jobs._send_period_report(PeriodType.DAILY, now, task, reporter_factory=lambda: fake)
    assert build.await_count == 2 and bot.send_message.await_count == 1
