import pytest
from unittest.mock import AsyncMock, MagicMock
from datetime import datetime

from src.services.core.psychological_automation import PsychologicalAutomationService
from src.schedulers.background_monitor import BackgroundMonitor


def test_generate_morning_boost_fallback_rotates_and_plain():
    from datetime import date

    service = PsychologicalAutomationService()
    a = service.generate_morning_boost(date(2026, 11, 30))
    b = service.generate_morning_boost(date(2026, 12, 1))
    assert a != b
    assert "*" not in a and "*" not in b


@pytest.mark.asyncio
async def test_generate_daily_boost_uses_ai_and_strips_markdown(monkeypatch):
    import src.services.utils.free_ai_router as far

    router = MagicMock()
    router.generate_text = AsyncMock(
        return_value=MagicMock(text="**Xayrli tong!** Bugun *bitta* qiyin qoʻngʻiroqni birinchi qiling.")
    )
    monkeypatch.setattr(far, "get_free_ai_router", lambda: router)
    boost = await PsychologicalAutomationService().generate_daily_boost()
    assert "*" not in boost
    assert "Xayrli tong!" in boost


@pytest.mark.asyncio
async def test_generate_daily_boost_falls_back_on_error(monkeypatch):
    import src.services.utils.free_ai_router as far

    def boom():
        raise RuntimeError("no provider")

    monkeypatch.setattr(far, "get_free_ai_router", boom)
    boost = await PsychologicalAutomationService().generate_daily_boost()
    assert boost in PsychologicalAutomationService._FALLBACK_BOOSTS


@pytest.mark.asyncio
async def test_scan_and_generate_sales_reluctance_interventions():
    amocrm_mock = MagicMock()
    amocrm_mock.get_stagnated_leads = MagicMock(return_value=[
        {"id": 12345, "name": "Akbar aka Mebel", "price": 3500, "responsible_user_id": 999}
    ])
    service = PsychologicalAutomationService(amocrm=amocrm_mock)
    interventions = await service.scan_and_generate_sales_reluctance_interventions(limit=2)

    assert len(interventions) == 1
    assert interventions[0]["lead_id"] == 12345
    assert interventions[0]["client_name"] == "Akbar aka Mebel"
    assert "$3,500" in interventions[0]["deal_value"]
    assert "AVTOMATIK SOTUV PUSH" in interventions[0]["message"]
    assert "Hozir qilsang nima bo'ladi?" in interventions[0]["message"]


@pytest.mark.asyncio
async def test_scan_and_generate_pm_interventions():
    airtable_mock = MagicMock()
    airtable_mock.get_overdue_projects = MagicMock(return_value=[
        {"name": "Payme Rebranding", "manager": "Sardor PM", "deadline": "2026-08-25"}
    ])
    service = PsychologicalAutomationService(airtable=airtable_mock)
    interventions = await service.scan_and_generate_pm_interventions(limit=2)

    assert len(interventions) == 1
    assert interventions[0]["project_name"] == "Payme Rebranding"
    assert interventions[0]["manager"] == "Sardor PM"
    assert "AVTOMATIK PM LOYIHA HIMOYASI" in interventions[0]["message"]


@pytest.mark.asyncio
async def test_deliver_interventions():
    bot_client = MagicMock()
    bot_client.send_message = AsyncMock()
    service = PsychologicalAutomationService(bot_client=bot_client)

    interventions = [
        {"message": "Test push 1"},
        {"message": "Test push 2"},
    ]
    sent = await service.deliver_interventions(interventions, target_chat_id=-100123456, topic_id=77)
    assert sent == 2
    assert bot_client.send_message.await_count == 2


@pytest.mark.asyncio
async def test_background_monitor_psychological_jobs(monkeypatch):
    monkeypatch.setattr(PsychologicalAutomationService, "generate_daily_boost",
                        AsyncMock(return_value="Sales only"))
    bot_client = MagicMock()
    bot_client.send_message = AsyncMock()
    settings = MagicMock()
    settings.AIRTABLE_API_KEY = None
    settings.CRM_GROUP_ID = -100111
    settings.TEAM_GROUP_ID = -100222
    settings.TOPIC_REPORTS_ID = 55
    settings.TOPIC_CRM_ID = 66

    amocrm_mock = MagicMock()
    amocrm_mock.get_stagnated_leads = MagicMock(return_value=[
        {"id": 991, "name": "Test Lead", "price": 2000, "responsible_user_id": 12}
    ])

    monitor = BackgroundMonitor(
        msg_controller=None,
        client=None,
        bot_client=bot_client,
        settings=settings,
    )
    monitor.amocrm = amocrm_mock

    now = datetime(2026, 8, 23, 9, 15)
    await monitor._job_psychological_mindset_boost(now)
    assert bot_client.send_message.await_count == 1

    # Idempotent
    await monitor._job_psychological_mindset_boost(now)
    assert bot_client.send_message.await_count == 1

    # Sales reluctance job
    sales_now = datetime(2026, 8, 23, 11, 30)
    await monitor._job_sales_reluctance_automation(sales_now)
    # PM conflict job
    pm_now = datetime(2026, 8, 23, 11, 45)
    await monitor._job_pm_conflict_automation(pm_now)


@pytest.mark.asyncio
async def test_sales_boost_only_uses_sales_facts(monkeypatch):
    import time as _t
    import src.services.utils.free_ai_router as far

    amocrm = MagicMock()
    amocrm.get_all_leads.return_value = [
        {"id": 1, "name": "Artel", "price": 5000, "status_id": 1, "updated_at": _t.time() - 5 * 86400},
        {"id": 2, "name": "Korzinka", "price": 900, "status_id": 1, "updated_at": _t.time()},
    ]
    airtable = MagicMock()
    airtable.get_overdue_projects.return_value = [{"fields": {"Name": "Logo Uzum"}}]
    router = MagicMock()
    router.generate_text = AsyncMock(return_value=MagicMock(text="Bugun Artel bilan gaplashib, keyingi qadamni kelishing."))
    monkeypatch.setattr(far, "get_free_ai_router", lambda: router)

    await PsychologicalAutomationService(amocrm=amocrm, airtable=airtable).generate_daily_boost()
    prompt = router.generate_text.call_args.args[0]
    assert "Artel" in prompt and "2 ta" in prompt
    assert "Logo Uzum" not in prompt
    airtable.get_overdue_projects.assert_not_called()
