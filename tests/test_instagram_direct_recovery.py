"""Synthetic interrupted Instagram deliveries, without live services."""
from unittest.mock import AsyncMock, Mock

import pytest

from src.services.core.instagram import direct_events as events
from src.services.core.instagram import direct_intake as intake
from src.services.core.instagram import dm_manager
from tests import test_instagram_direct_intake as synthetic
from tests.test_instagram_direct_intake import PHONE, SECOND, example, message

service = synthetic.service

pytestmark = pytest.mark.asyncio


async def test_restart_recovers_after_post_read_timeout(service):
    crm = service.crm
    crm.rows[0] = example(client={"igsid": "1234"}, last_message_text=PHONE)
    read = service._lead

    async def interrupt(lid):
        if not crm.rows:
            raise TimeoutError
        return await read(lid)

    service._lead = interrupt
    await service.run()
    assert crm.writes == ["phone", "accept"]
    assert await service.writer._known_lead(["direct:ig:1234"]) is None
    restarted = intake.DirectIntake(crm, service.writer, service.graph)
    await restarted.run()
    assert await service.writer._known_lead(["direct:ig:1234"]) == 51
    events.record_crm(message(SECOND))
    await restarted.run()
    assert crm.writes == ["phone", "accept", "phone"]
    assert not await service.writer._sql("SELECT key FROM hunter_keys WHERE claim_owner IS NOT NULL")


async def test_refusal_under_other_identity_holds_later_number(service):
    service.crm.rows[0] = example(client={"igsid": "1234"}, last_message_text=PHONE)
    await service.run()
    events.record_crm(message(SECOND))
    events.record_meta("1234", "Iltimos telefon qilmang")
    await service.run()
    assert service.crm.numbers() == [PHONE]


async def test_deferred_lead_reaches_existing_notification_once(service, monkeypatch):
    from src.services.core.instagram import lead_qualifier

    service.crm.rows[0] = example(client={"igsid": "1234"}, last_message_text=PHONE)
    monkeypatch.setattr(dm_manager, "_state", {})
    monkeypatch.setattr(dm_manager, "_synced", {})
    monkeypatch.setattr(dm_manager, "generate_reply", AsyncMock(return_value='[LEAD_DATA: {"name":"Demo"}]'))
    monkeypatch.setattr(lead_qualifier, "sync_lead_to_amocrm", AsyncMock(return_value=None))
    notify = Mock()
    monkeypatch.setattr(dm_manager, "notify_lead", notify)
    await dm_manager.handle_dm("1234", PHONE, [])
    notify.assert_not_called()
    await service.run()
    await service.run()
    notify.assert_called_once()
    assert notify.call_args.args[-1] == 51
