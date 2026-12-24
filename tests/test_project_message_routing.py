"""Synthetic routing checks. Never contact Telegram or Airtable."""
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from src import config
from src.schedulers.background_monitor import BackgroundMonitor
from src.services.core.airtable_sync import AirtableSync
from src.services.core.psychological_automation import PsychologicalAutomationService


@pytest.fixture
def monitor(monkeypatch):
    monkeypatch.setattr(config, "PROJECTS_GROUP_ID", -301)
    monkeypatch.setattr(config, "PROJECTS_TOPIC_ID", 1)
    settings = SimpleNamespace(CRM_GROUP_ID=-201, TEAM_GROUP_ID=-202, TOPIC_REPORTS_ID=115,
                               AIRTABLE_API_KEY=True, OWNER_ID=111)
    bot = SimpleNamespace(send_message=AsyncMock())
    return BackgroundMonitor(msg_controller=None, client=None, bot_client=bot,
                             settings=settings, TN5_GROUP_ID=-200)


@pytest.mark.asyncio
@pytest.mark.parametrize("topic", [1, 77])
async def test_morning_isolates_targets_and_deduplicates(monitor, monkeypatch, topic):
    monkeypatch.setattr(config, "PROJECTS_TOPIC_ID", topic)
    mock = Mock(return_value=[{"fields": {"Name": "Private Project"}}] * 3)
    monkeypatch.setattr(AirtableSync, "get_overdue_projects", mock)
    monkeypatch.setattr(PsychologicalAutomationService, "generate_daily_boost",
                        AsyncMock(return_value="Sales only"))
    now = datetime(2026, 12, 20, 9, 12)
    await monitor._job_psychological_mindset_boost(now)
    await monitor._job_psychological_mindset_boost(now)
    calls = {c.args[0]: c for c in monitor.bot_client.send_message.await_args_list}
    assert set(calls) == {-301, -200}
    assert monitor.bot_client.send_message.await_count == 2
    assert "3 ta loyiha" in calls[-301].args[1]
    assert "Sales only" not in calls[-301].args[1]
    assert calls[-301].kwargs == ({"message_thread_id": 77} if topic == 77 else {})
    assert calls[-200].args[1] == "Sales only"
    assert calls[-200].kwargs == {"message_thread_id": 115}


@pytest.mark.asyncio
async def test_pm_never_uses_team_or_sales_topic(monitor, monkeypatch):
    monkeypatch.setattr(PsychologicalAutomationService, "scan_and_generate_pm_interventions",
                        AsyncMock(return_value=[{"message": "PM"}]))
    await monitor._job_pm_conflict_automation(datetime(2026, 12, 20, 11, 45))
    monitor.bot_client.send_message.assert_awaited_once_with(-301, "PM", parse_mode="markdown")


@pytest.mark.asyncio
async def test_delivery_failure_does_not_redirect_project_message(monitor, monkeypatch):
    monkeypatch.setattr(AirtableSync, "get_overdue_projects", Mock(return_value=[{}]))
    monkeypatch.setattr(PsychologicalAutomationService, "generate_daily_boost",
                        AsyncMock(return_value="Only sales"))

    async def send(chat, text, **kwargs):
        if chat == -301:
            raise RuntimeError("unavailable")

    monitor.bot_client.send_message.side_effect = send
    await monitor._job_psychological_mindset_boost(datetime(2026, 12, 20, 9, 12))
    calls = monitor.bot_client.send_message.await_args_list
    assert len(calls) == 2
    assert [c.args for c in calls if c.args[0] != -301] == [(-200, "Only sales")]


@pytest.mark.asyncio
async def test_workflow_accepts_local_fields_and_linked_pm(monitor, monkeypatch):
    from src.services.core import workflow_manager as wm

    monkeypatch.setattr(wm.asyncio, "sleep", AsyncMock())
    linked = ["rec00000000000000"]
    fields = {"Loyihani nomi?": "Test B", "Holati": "Brief", "PM": linked}
    monkeypatch.setattr(AirtableSync, "get_projects", Mock(return_value=[
        {"fields": fields},
        {"fields": {"Loyiha bosqichi": "Brief", "PM": linked}},
        {"fields": {**fields, "PM": []}},
        {"fields": {**fields, "Holati": "Yakunlangan"}},
    ]))
    resolver = Mock(return_value="Test Manager")
    monkeypatch.setattr(AirtableSync, "resolve_pm_name", resolver)
    manager = wm.WorkflowManager.__new__(wm.WorkflowManager)
    manager.client = monitor.bot_client
    await manager.check_airtable_reminders()
    resolver.assert_called_with(linked)
    sent = manager.client.send_message
    sent.assert_awaited_once()
    group, message = sent.await_args.args
    assert group == -301
    assert "Test B" in message and "Test Manager" in message and "Brief" in message
    assert linked[0] not in message


@pytest.mark.asyncio
async def test_workflow_reminder_uses_projects_thread_once(monitor, monkeypatch):
    from src.services.core import workflow_manager as wm

    monkeypatch.setattr(config, "PROJECTS_TOPIC_ID", 42)
    monkeypatch.setattr(AirtableSync, "get_projects", Mock(return_value=[
        {"fields": {"Project Name": "Test A", "Stage": "Brief", "Responsible": "Test PM"}}
    ]))
    monkeypatch.setattr(wm.asyncio, "sleep", AsyncMock())
    manager = wm.WorkflowManager.__new__(wm.WorkflowManager)
    manager.client = monitor.bot_client
    manager.db = SimpleNamespace(get_user_by_role=AsyncMock(return_value={"user_id": 123}))
    await manager.check_airtable_reminders()
    sent = manager.client.send_message
    sent.assert_awaited_once()
    assert sent.await_args.args[0] == -301
    assert sent.await_args.kwargs == {"reply_to": 42}


def test_today_is_not_overdue(monkeypatch):
    monkeypatch.setattr("src.time_utils.get_local_now", lambda: datetime(2026, 12, 20, 9, 12))
    records = [{"fields": {"END sana": day}} for day in ("2026-12-19", "2026-12-20")]
    monkeypatch.setattr(AirtableSync, "get_projects", Mock(return_value=records))
    assert AirtableSync().get_overdue_projects() == records[:1]


@pytest.mark.asyncio
async def test_empty_projects_skip_reminder(monitor):
    from src.services.core.project_notifications import send_overdue_reminder

    await send_overdue_reminder(monitor.bot_client, SimpleNamespace(get_overdue_projects=Mock(return_value=[])))
    monitor.bot_client.send_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_sales_ai_cannot_reintroduce_project_message(monkeypatch):
    from src.services.utils import free_ai_router

    result = SimpleNamespace(text="Bugun muddati oʻtgan loyihalar haqida hisobot bering.")
    router = SimpleNamespace(generate_text=AsyncMock(return_value=result))
    monkeypatch.setattr(free_ai_router, "get_free_ai_router", lambda: router)
    service = PsychologicalAutomationService()
    text = await service.generate_daily_boost()
    assert text in service._FALLBACK_BOOSTS
    assert all("loyiha" not in item.lower() for item in service._FALLBACK_BOOSTS)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [Mock(status_code=403), Mock(status_code=503), TimeoutError()])
async def test_partial_or_stale_data_never_broadcast(monitor, monkeypatch, failure):
    from src.services.core.project_notifications import send_overdue_reminder

    sync = AirtableSync(api_key="synthetic", base_id="synthetic")
    page = Mock(status_code=200)
    rows = [{"fields": {"END sana": "2000-01-01"}}]
    page.json.return_value = {"records": rows, "offset": "next"}
    monkeypatch.setattr(sync, "_request", Mock(side_effect=[page, failure]))
    monkeypatch.setattr(sync, "_get_cached_records", Mock(return_value=None))
    monkeypatch.setattr(sync, "_get_disk_cached_records", Mock(return_value=rows))
    await send_overdue_reminder(monitor.bot_client, sync)
    assert sync._request.call_count == 2
    monitor.bot_client.send_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_invalid_group_does_not_break_other_workflow_jobs(monitor, monkeypatch):
    from src.services.core import workflow_manager as wm

    monkeypatch.setattr(config, "CRM_GROUP_ID", -301)
    monkeypatch.setattr(AirtableSync, "get_projects", Mock(return_value=[{"fields": {}}]))
    manager = wm.WorkflowManager.__new__(wm.WorkflowManager)
    manager.client = monitor.bot_client
    await manager.check_airtable_reminders()
    manager.client.send_message.assert_not_awaited()
