import re
import time
from datetime import datetime
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.services.core.crm.task_notifier import digest
from src.services.core.crm.task_notifier.notifier import AmoCrmTaskNotifier
from src.time_utils import get_local_timezone

NOTIFIER = "src.services.core.crm.task_notifier.notifier"
# Fixed local "now": Monday 2026-12-07 11:00 Tashkent.
NOW_LOCAL = datetime(2026, 12, 7, 11, 0, tzinfo=get_local_timezone())
NOW_TS = NOW_LOCAL.timestamp()


class FakeDB:
    def __init__(self):
        self.store = {}

    async def get_state(self, key, default=None):
        return self.store.get(key, default)

    async def set_state(self, key, value):
        self.store[key] = value


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    digest._reset_state_for_tests()
    monkeypatch.delenv("AMOCRM_TASK_ALERT_MODE", raising=False)
    monkeypatch.setattr(f"{NOTIFIER}._is_working_hours", lambda: True)
    monkeypatch.setattr("src.time_utils.get_local_now", lambda: NOW_LOCAL)

    async def _not_nc(*a, **k):
        return False, ""
    monkeypatch.setattr("src.services.core.crm.non_client_filter.is_lead_marked_as_non_client", _not_nc)
    yield
    digest._reset_state_for_tests()


def make_amocrm(tasks, leads=None):
    leads = leads or {}
    amo = MagicMock()
    amo.subdomain = "jonbranding"
    amo.get_tasks = AsyncMock(return_value=tasks)
    amo.get_leads = AsyncMock(return_value=[{"id": i, **v} for i, v in leads.items()])
    amo.get_lead = AsyncMock(side_effect=lambda lid: ({"id": lid, **leads[lid]} if lid in leads else None))
    return amo


def task(tid, offset, lead_id, text="Qoʻngʻiroq qilish"):
    return {"id": tid, "complete_till": int(NOW_TS + offset), "text": text, "entity_id": lead_id, "entity_type": "leads"}


def sent_text(bot, i=0):
    return bot.send_message.call_args_list[i].kwargs["text"]


@pytest.mark.asyncio
async def test_one_digest_per_day_across_cycles_and_instances():
    tasks = [task(1, -3600, 10), task(2, 3600, 11)]
    amo = make_amocrm(tasks, {10: {"name": "Ali", "status_id": 87609518}, 11: {"name": "Vali", "status_id": 1}})
    bot, db = AsyncMock(), FakeDB()
    for _ in range(3):
        await AmoCrmTaskNotifier(amocrm=amo, db=db, bot_runtime=bot).check_and_notify_due_tasks()
    assert bot.send_message.call_count == 1
    assert db.store.get("amocrm_task_digest:2026-12-07")
    # Process restart: memory lost, DB still says sent.
    digest._reset_state_for_tests()
    await AmoCrmTaskNotifier(amocrm=amo, db=db, bot_runtime=bot).check_and_notify_due_tasks()
    assert bot.send_message.call_count == 1


@pytest.mark.asyncio
async def test_concurrent_cycles_send_once():
    import asyncio
    amo = make_amocrm([task(1, 600, 10)], {10: {"name": "Ali", "status_id": 1}})
    bot = AsyncMock()
    await asyncio.gather(*(AmoCrmTaskNotifier(amocrm=amo, bot_runtime=bot).check_and_notify_due_tasks() for _ in range(3)))
    assert bot.send_message.call_count == 1


@pytest.mark.asyncio
async def test_closed_leads_skipped_and_sections():
    tasks = [
        task(1, -7200, 10, "Eski kechikkan"),
        task(2, -600, 11, "Yangi kechikkan"),
        task(3, 1800, 12, "Bugun ertaroq"),
        task(4, 7200, 13, "Bugun kechroq"),
        task(5, 600, 14, "Yutilgan bitim"),
        task(6, 600, 15, "Yoʻqotilgan bitim"),
        task(7, 2 * 86400, 16, "Ertaga"),
    ]
    leads = {i: {"name": f"Lead{i}", "status_id": 87609518} for i in range(10, 17)}
    leads[14]["status_id"] = 142
    leads[15]["status_id"] = 143
    bot = AsyncMock()
    await AmoCrmTaskNotifier(amocrm=make_amocrm(tasks, leads), bot_runtime=bot).check_and_notify_due_tasks()
    text = sent_text(bot)
    assert "Yutilgan" not in text and "Yoʻqotilgan" not in text and "Ertaga" not in text
    overdue_part, today_part = text.split("Muddati oʻtgan</b>")[1].split("<b>Bugun</b>")
    assert overdue_part.index("Yangi kechikkan") < overdue_part.index("Eski kechikkan")
    assert today_part.index("Bugun ertaroq") < today_part.index("Bugun kechroq")
    assert "Muddati oʻtgan: 2 ta · Bugun: 2 ta" in text
    assert 'href="https://jonbranding.amocrm.ru/leads/detail/12"' in text
    assert "Aloqa" in text
    assert "Пора" not in text and "Просроч" not in text


@pytest.mark.asyncio
async def test_system_prefix_stripped_and_lead_failure_tolerated():
    t = task(1, 600, 99, "🤖 Oisha-OS Keyingi Qadam: Taklif yuborish")
    amo = make_amocrm([t], {})
    amo.get_leads = AsyncMock(side_effect=RuntimeError("boom"))
    amo.get_lead = AsyncMock(side_effect=RuntimeError("boom"))
    bot = AsyncMock()
    await AmoCrmTaskNotifier(amocrm=amo, bot_runtime=bot).check_and_notify_due_tasks()
    text = sent_text(bot)
    assert "🤖 Taklif yuborish" in text
    assert "Keyingi Qadam" not in text
    assert "Bitim #99" in text


@pytest.mark.asyncio
async def test_200_tasks_under_limit_and_well_formed():
    tasks = [task(i, -60 * i if i % 2 else 60 * (i % 600 + 1), 1000 + i, "Juda uzun matn & <tag> " * 20) for i in range(1, 201)]
    leads = {1000 + i: {"name": "Mijoz &amp; <b>" + "x" * 80, "status_id": 1} for i in range(1, 201)}
    bot = AsyncMock()
    await AmoCrmTaskNotifier(amocrm=make_amocrm(tasks, leads), bot_runtime=bot).check_and_notify_due_tasks()
    text = sent_text(bot)
    assert len(text) < 4096
    assert "ta yana" in text
    # No broken entities / tags: strip known tags, then any '&' must start a full entity.
    stripped = re.sub(r'</?b>|<a href="[^"<>]*">|</a>', "", text)
    assert "<" not in stripped and ">" not in stripped
    assert not re.search(r"&(?!(amp|lt|gt|quot|#x27);)", stripped)


@pytest.mark.asyncio
async def test_hostile_text_escaped():
    t = task(1, 600, 10, '<script>alert(1)</script> & "x"')
    leads = {10: {"name": '<a href="evil">Hack</a>', "status_id": 1}}
    bot = AsyncMock()
    await AmoCrmTaskNotifier(amocrm=make_amocrm([t], leads), bot_runtime=bot).check_and_notify_due_tasks()
    text = sent_text(bot)
    assert "<script>" not in text and 'href="evil"' not in text
    assert "&lt;script&gt;" in text and "&lt;a href=" in text


@pytest.mark.asyncio
async def test_failed_send_does_not_mark_day():
    amo = make_amocrm([task(1, 600, 10)], {10: {"name": "Ali", "status_id": 1}})
    bot, db = AsyncMock(), FakeDB()
    bot.send_message.side_effect = [RuntimeError("telegram down"), None]
    await AmoCrmTaskNotifier(amocrm=amo, db=db, bot_runtime=bot).check_and_notify_due_tasks()
    assert not db.store.get("amocrm_task_digest:2026-12-07")
    await AmoCrmTaskNotifier(amocrm=amo, db=db, bot_runtime=bot).check_and_notify_due_tasks()
    assert bot.send_message.call_count == 2
    assert db.store.get("amocrm_task_digest:2026-12-07")


@pytest.mark.asyncio
async def test_empty_digest_sends_nothing_and_does_not_mark():
    amo = make_amocrm([task(1, 600, 10)], {10: {"name": "Ali", "status_id": 142}})
    bot, db = AsyncMock(), FakeDB()
    await AmoCrmTaskNotifier(amocrm=amo, db=db, bot_runtime=bot).check_and_notify_due_tasks()
    assert bot.send_message.call_count == 0
    assert not db.store


@pytest.mark.asyncio
async def test_outside_working_hours_sends_nothing(monkeypatch):
    monkeypatch.setattr(f"{NOTIFIER}._is_working_hours", lambda: False)
    amo = make_amocrm([task(1, 600, 10)], {10: {"name": "Ali", "status_id": 1}})
    bot = AsyncMock()
    await AmoCrmTaskNotifier(amocrm=amo, bot_runtime=bot).check_and_notify_due_tasks()
    assert bot.send_message.call_count == 0
    amo.get_tasks.assert_not_called()


@pytest.mark.asyncio
async def test_digest_mode_silences_due_overdue_but_not_force_or_new():
    amo = MagicMock()
    amo.get_user_name.return_value = "X"
    amo.get_lead = AsyncMock(return_value={"name": "L"})
    amo.get_lead_phone.return_value = None
    amo.get_contact_details_async = AsyncMock(return_value=None)
    bot = AsyncMock()
    n = AmoCrmTaskNotifier(amocrm=amo, bot_runtime=bot)
    t = {"id": 1, "entity_id": 5, "entity_type": "leads", "text": "x", "complete_till": int(time.time())}
    assert await n.send_task_alert(t, alert_type="due") is False
    assert await n.send_task_alert(t, alert_type="overdue") is False
    assert bot.send_message.call_count == 0
    assert await n.send_task_alert(t, alert_type="new") is True
    assert await n.send_task_alert(t, alert_type="due", force=True) is True
    assert bot.send_message.call_count == 2


@pytest.mark.asyncio
async def test_instant_mode_keeps_per_task_alerts(monkeypatch):
    monkeypatch.setenv("AMOCRM_TASK_ALERT_MODE", "instant")
    now = time.time()
    amo = MagicMock()
    amo.get_user_name.return_value = "X"
    amo.get_lead = AsyncMock(return_value={"name": "L"})
    amo.get_lead_phone.return_value = None
    amo.get_contact_details_async = AsyncMock(return_value=None)
    amo.get_tasks = AsyncMock(return_value=[
        {"id": 1, "complete_till": now - 300, "text": "a", "entity_id": 1, "entity_type": "leads"},
        {"id": 2, "complete_till": now - 3600, "text": "b", "entity_id": 2, "entity_type": "leads"},
    ])
    bot = AsyncMock()
    stats = await AmoCrmTaskNotifier(amocrm=amo, bot_runtime=bot).check_and_notify_due_tasks()
    assert stats["due_sent"] == 1 and stats["overdue_sent"] == 1
    assert bot.send_message.call_count == 2


def test_mode_parsing(monkeypatch):
    assert digest.get_task_alert_mode() == "digest"
    monkeypatch.setenv("AMOCRM_TASK_ALERT_MODE", "INSTANT")
    assert digest.get_task_alert_mode() == "instant"
    monkeypatch.setenv("AMOCRM_TASK_ALERT_MODE", "junk")
    assert digest.get_task_alert_mode() == "digest"


@pytest.mark.asyncio
async def test_send_retries_capped_per_day():
    amo = make_amocrm([task(1, 600, 10)], {10: {"name": "Ali", "status_id": 1}})
    bot, db = AsyncMock(), FakeDB()
    bot.send_message.side_effect = RuntimeError("timeout")
    for _ in range(5):
        await AmoCrmTaskNotifier(amocrm=amo, db=db, bot_runtime=bot).check_and_notify_due_tasks()
    assert bot.send_message.call_count == digest.MAX_SEND_ATTEMPTS


@pytest.mark.asyncio
async def test_day_marked_before_send_survives_cancel():
    import asyncio
    amo = make_amocrm([task(1, 600, 10)], {10: {"name": "Ali", "status_id": 1}})
    bot, db = AsyncMock(), FakeDB()
    bot.send_message.side_effect = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        await AmoCrmTaskNotifier(amocrm=amo, db=db, bot_runtime=bot).check_and_notify_due_tasks()
    assert db.store.get("amocrm_task_digest:2026-12-07")
    digest._reset_state_for_tests()  # restart: in-memory state lost
    bot2 = AsyncMock()
    await AmoCrmTaskNotifier(amocrm=amo, db=db, bot_runtime=bot2).check_and_notify_due_tasks()
    assert bot2.send_message.call_count == 0


@pytest.mark.asyncio
async def test_db_read_error_skips_cycle():
    amo = make_amocrm([task(1, 600, 10)], {10: {"name": "Ali", "status_id": 1}})
    bot, db = AsyncMock(), FakeDB()
    db.get_state = AsyncMock(side_effect=RuntimeError("db down"))
    await AmoCrmTaskNotifier(amocrm=amo, db=db, bot_runtime=bot).check_and_notify_due_tasks()
    assert bot.send_message.call_count == 0


@pytest.mark.asyncio
async def test_non_client_by_name_skipped_without_notes_calls():
    amo = make_amocrm(
        [task(1, 600, 10), task(2, 700, 11)],
        {10: {"name": "mijoz emas", "status_id": 1}, 11: {"name": "Vali", "status_id": 1}},
    )
    amo.get_lead_notes = AsyncMock(return_value=[])
    bot = AsyncMock()
    await AmoCrmTaskNotifier(amocrm=amo, bot_runtime=bot).check_and_notify_due_tasks()
    text = sent_text(bot)
    assert "Vali" in text and "mijoz emas" not in text
    amo.get_lead_notes.assert_not_called()


@pytest.mark.asyncio
async def test_string_ids_from_batch_and_company_entity():
    amo = make_amocrm([task(1, 600, 10)])
    amo.get_leads = AsyncMock(return_value=[{"id": "10", "name": "Ali", "status_id": 1}])
    company_task = {"id": 2, "complete_till": int(NOW_TS + 900), "text": "Hisob", "entity_id": 77, "entity_type": "companies"}
    amo.get_tasks = AsyncMock(return_value=[task(1, 600, 10), company_task])
    bot = AsyncMock()
    await AmoCrmTaskNotifier(amocrm=amo, bot_runtime=bot).check_and_notify_due_tasks()
    text = sent_text(bot)
    assert "Ali" in text
    amo.get_lead.assert_not_called()
    assert "companies/detail/77" in text and "contacts/detail/77" not in text


def test_seller_digests_route_by_tag_and_rank_by_price():
    from datetime import datetime as _dt
    from src.services.core.crm.task_notifier import digest as d
    from src.time_utils import get_local_timezone

    now = _dt(2026, 12, 8, 9, 0, tzinfo=get_local_timezone())
    ts = now.timestamp()

    def pair(i, tag, price, delta):
        task = {"id": i, "text": f"t{i}", "complete_till": ts + delta, "entity_type": "leads", "entity_id": i}
        lead = {"id": i, "name": f"L{i}", "price": price, "_embedded": {"tags": [{"name": tag}]}}
        return task, lead

    overdue = [pair(1, "Sigmona", 5, -3600), pair(2, "Sigmona", 9, -30 * 86400), pair(3, "Tetamura", 1, -60)]
    today = [pair(4, "Sigmona", 100, 3600), pair(5, "Boshqa", 50, 3600)]
    out = d.build_seller_digests(overdue, today, now, "jonbranding")
    assert set(out) == {"sigmona", "tetamura"}
    r = out["sigmona"]
    assert "Eng muhim vazifalaringiz" in r and "L4" in r and "L1" in r
    assert "L2" not in r  # 30 kunlik eski qarz kirmaydi
