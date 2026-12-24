# tests/test_crm_period_scheduler.py
from datetime import datetime

import pytest

from src.services.core.crm.daily_report.models import (
    PeriodType,
    ReportResult,
    PeriodMetrics,
    previous_anchor,
)
from src.schedulers.main_loop import periodic_reports as pr


class _Task:
    pass


class _FakeReporter:
    def __init__(self):
        self.built = []

    async def build(self, ptype, anchor=None):
        self.built.append((ptype, anchor))
        m = PeriodMetrics(period_type=ptype,
                          period_start=datetime(2026, 9, 7).date(),
                          period_end=datetime(2026, 9, 7).date())
        return ReportResult(ptype, m.period_start, m.period_end, m, None, {}, "TEXT-BODY", True)


class _Bot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat, text, **kw):
        self.sent.append((chat, text, kw))


@pytest.mark.asyncio
async def test_send_period_report_dispatches_to_sales_group(monkeypatch):
    bot = _Bot()
    rep = _FakeReporter()
    monkeypatch.setattr(pr.m, "bot_runtime", bot, raising=False)
    monkeypatch.setattr(pr.settings, "CRM_SALES_REPORT_GROUP_ID", -1009000001001, raising=False)
    monkeypatch.setattr(pr.settings, "CRM_SALES_REPORT_TOPIC_ID", 115, raising=False)

    await pr._send_period_report(
        PeriodType.WEEKLY, datetime(2026, 9, 7, 9, 0), _Task(),
        reporter_factory=lambda: rep,
    )
    assert rep.built == [
        (PeriodType.WEEKLY, previous_anchor(PeriodType.WEEKLY, datetime(2026, 9, 7).date()))
    ]
    assert bot.sent == [(-1009000001001, "TEXT-BODY", {"message_thread_id": 115})]


@pytest.mark.asyncio
async def test_send_period_report_skips_when_group_unset(monkeypatch):
    bot = _Bot()
    monkeypatch.setattr(pr.m, "bot_runtime", bot, raising=False)
    monkeypatch.setattr(pr.settings, "CRM_SALES_REPORT_GROUP_ID", None, raising=False)
    await pr._send_period_report(
        PeriodType.DAILY, datetime(2026, 9, 7, 19, 30), _Task(),
        reporter_factory=lambda: _FakeReporter(),
    )
    assert bot.sent == []


@pytest.mark.asyncio
async def test_send_period_report_is_idempotent_per_day(monkeypatch):
    bot = _Bot()
    rep = _FakeReporter()
    monkeypatch.setattr(pr.m, "bot_runtime", bot, raising=False)
    monkeypatch.setattr(pr.settings, "CRM_SALES_REPORT_GROUP_ID", -1, raising=False)
    monkeypatch.setattr(pr.settings, "CRM_SALES_REPORT_TOPIC_ID", None, raising=False)
    task = _Task()
    for _ in range(2):
        await pr._send_period_report(
            PeriodType.DAILY, datetime(2026, 9, 7, 19, 30), task,
            reporter_factory=lambda: rep,
        )
    assert rep.built == [(PeriodType.DAILY, None)]  # built once
    assert len(bot.sent) == 1


@pytest.mark.asyncio
async def test_weekly_report_targets_completed_prior_week(monkeypatch):
    from datetime import date
    from src.services.core.crm.daily_report.models import previous_anchor
    bot = _Bot(); rep = _FakeReporter()
    monkeypatch.setattr(pr.m, "bot_runtime", bot, raising=False)
    monkeypatch.setattr(pr.settings, "CRM_SALES_REPORT_GROUP_ID", -1, raising=False)
    monkeypatch.setattr(pr.settings, "CRM_SALES_REPORT_TOPIC_ID", None, raising=False)
    monday = datetime(2026, 9, 7, 9, 0)  # a Monday
    await pr._send_period_report(PeriodType.WEEKLY, monday, _Task(), reporter_factory=lambda: rep)
    assert rep.built == [(PeriodType.WEEKLY, previous_anchor(PeriodType.WEEKLY, date(2026, 9, 7)))]


@pytest.mark.asyncio
async def test_daily_report_targets_today(monkeypatch):
    bot = _Bot(); rep = _FakeReporter()
    monkeypatch.setattr(pr.m, "bot_runtime", bot, raising=False)
    monkeypatch.setattr(pr.settings, "CRM_SALES_REPORT_GROUP_ID", -1, raising=False)
    monkeypatch.setattr(pr.settings, "CRM_SALES_REPORT_TOPIC_ID", None, raising=False)
    await pr._send_period_report(PeriodType.DAILY, datetime(2026, 9, 7, 19, 30), _Task(), reporter_factory=lambda: rep)
    assert rep.built == [(PeriodType.DAILY, None)]


@pytest.mark.asyncio
async def test_status_notify_routes_to_owner_system_topic_with_html(monkeypatch):
    bot = _Bot()
    monkeypatch.setattr(pr.m, "bot_runtime", bot, raising=False)
    monkeypatch.setattr(pr.settings, "OWNER_ID", 777, raising=False)
    monkeypatch.setenv("OWNER_TOPIC_SYSTEM", "2199294")
    monkeypatch.setenv("STATUS_NOTIFY_OK", "1")

    async def ok_probe():
        return {"status": "ready", "checks": {"database": "ok", "amocrm": "connected", "userbot": "authorized"}, "blocking": []}

    monkeypatch.setattr("src.api.routes.health.production_readiness_probe", ok_probe)

    await pr._check_overdue_and_status(datetime(2026, 11, 23, 13, 0), _Task())

    assert len(bot.sent) == 1
    chat_id, text, kw = bot.sent[0]
    assert chat_id == 777
    assert "<b>Oisha OS: Tizim nazoratda</b>" in text
    assert kw == {"parse_mode": "HTML", "message_thread_id": 2199294}


@pytest.mark.asyncio
async def test_status_notify_failure_does_not_propagate(monkeypatch):
    class _FailingBot:
        async def send_message(self, chat, text, **kw):
            raise RuntimeError("Bad Request: message thread not found")

    monkeypatch.setattr(pr.m, "bot_runtime", _FailingBot(), raising=False)
    monkeypatch.setattr(pr.settings, "OWNER_ID", 777, raising=False)
    monkeypatch.setenv("OWNER_TOPIC_SYSTEM", "2199294")
    monkeypatch.delenv("STATUS_NOTIFY_OK", raising=False)

    async def bad_probe():
        return {"status": "not_ready", "checks": {"database": "timeout", "amocrm": "connected", "userbot": "authorized"}, "blocking": ["database_timeout"]}

    monkeypatch.setattr("src.api.routes.health.production_readiness_probe", bad_probe)

    await pr._check_overdue_and_status(datetime(2026, 11, 23, 13, 0), _Task())
