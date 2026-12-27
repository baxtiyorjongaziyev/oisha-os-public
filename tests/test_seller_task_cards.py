"""Synthetic lead tasks, real notifier entry point, stub CRM and bot."""
import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.services.core.crm import stage_sla as stages
from src.services.core.crm.task_notifier import digest, reply_followup
from src.services.core.crm.task_notifier.notifier import AmoCrmTaskNotifier
from src.services.core.crm.team_roster import find_staff
from src.time_utils import get_local_timezone

NOW = datetime(2026, 12, 7, 10, 5, tzinfo=get_local_timezone())
SELLER = "sigmona"
OTHER = "tetamura"
DM = find_staff(SELLER).tg_user_id


class State:
    def __init__(self):
        self.values = {digest.digest_key(NOW.date().isoformat()): True}
        self.jobs = set()

    async def get_state(self, key, default=None):
        return self.values.get(key, default)

    async def set_state(self, key, value):
        self.values[key] = value

    async def is_job_run(self, key, day):
        return (key, day) in self.jobs

    async def claim_job_run(self, key, day):
        if (key, day) in self.jobs:
            return False
        self.jobs.add((key, day))
        return True

    async def release_job_run(self, key, day):
        self.jobs.discard((key, day))


@pytest.fixture
def runner(monkeypatch):
    digest._reset_state_for_tests()
    monkeypatch.setattr("src.time_utils.get_local_now", lambda: NOW)
    monkeypatch.setattr(digest, "get_task_alert_mode", lambda: "digest")
    tasks, leads = [], {}
    bot = AsyncMock()
    bot.send_message.side_effect = lambda **kw: SimpleNamespace(message_id=bot.send_message.call_count)
    crm = SimpleNamespace(
        get_tasks=AsyncMock(return_value=tasks),
        get_leads=AsyncMock(side_effect=lambda **kw: list(leads.values())),
        subdomain="example",
    )
    db = State()

    def add(i, text="Toʻlov sanasini oling", stage=stages.ST_PROPOSAL, seller=SELLER, lid=None, days=0):
        lid = lid or i
        task = {"id": i, "entity_type": "leads", "entity_id": lid, "text": text,
                "complete_till": int((NOW + timedelta(days=days, hours=2)).timestamp())}
        lead = {"id": lid, "name": f"Test <{lid}>", "pipeline_id": stages.PIPELINE_ID, "status_id": stage,
                "custom_fields_values": [{"field_id": stages.SELLER_FIELD_ID, "values": [{"value": seller}]}]}
        tasks.append(task)
        leads[lid] = lead
        return task, lead

    def run():
        return AmoCrmTaskNotifier(crm, db, bot).check_and_notify_due_tasks()

    db.crm = crm
    yield add, run, bot, db
    digest._reset_state_for_tests()


@pytest.mark.asyncio
async def test_cards_are_individual_and_replies_reference_one_task_even_after_digest(runner):
    add, run, bot, db = runner
    add(1, "[Sigmon] Toʻlov sanasini oling <&>")
    add(2, "Shartnomani imzolash muddatini kelishing")
    add(3, seller=OTHER)
    await asyncio.gather(run(), run())
    digest._reset_state_for_tests()
    await run()
    calls = [c.kwargs for c in bot.send_message.call_args_list]
    assert len(calls) == 6
    for i, slug in ((1, SELLER), (2, SELLER), (3, OTHER)):
        own = [(j, c) for j, c in enumerate(calls, 1) if f"Test &lt;{i}&gt;" in c["text"]]
        assert len(own) == 2
        assert {(c["chat_id"], c.get("message_thread_id")) for _, c in own} == {
            (find_staff(slug).tg_user_id, None), (stages.SALES_GROUP_ID, digest.SELLER_TOPICS[slug])}
        for mid, call in own:
            assert call["buttons"][0][0]["url"] == f"https://example.amocrm.ru/leads/detail/{i}"
            assert "07.12" in call["text"] and "12:05" in call["text"]
            assert call["parse_mode"] == "HTML"
            if i == 1:
                assert "&lt;&amp;&gt;" in call["text"]
            state = await reply_followup.load_digest(db, call["chat_id"], mid)
            assert state["slug"] == slug and [x["task_id"] for x in state["items"]] == [i]


@pytest.mark.asyncio
async def test_prioritizes_payment_and_decision_over_admin_or_price_and_caps_distinct_leads(runner):
    add, run, bot, _ = runner
    add(1, "Majburiy maydonlarni toʻldiring")[1]["price"] = 500
    add(2, "Kelib tushgan murojaatga qoʻngʻiroq qiling", stages.ST_NEW)[1]["price"] = 900
    add(3, "Taklifni yuboring", stages.ST_MEETING_DONE)
    add(4, "Mijozdan KP boʻyicha qarorini oling")
    add(5, "Toʻlov kunini aniqlang", stages.ST_TALK)
    add(6, "Taklifni yuboring", lid=7)
    add(7, "Avansni tasdiqlang")
    await run()
    dms = [c.kwargs["text"] for c in bot.send_message.call_args_list if c.kwargs["chat_id"] == DM]
    assert len(dms) == 3
    assert "Avansni" in dms[0]
    assert all(any(f"&lt;{i}&gt;" in s for s in dms) for i in [4, 5, 7])


@pytest.mark.asyncio
async def test_do_not_fill_slots_with_unsafe_unowned_closed_or_routine_work(runner):
    add, run, bot, _ = runner
    add(1, "[Tetamura] Toʻlov sanasini oling")
    add(2, seller="Unknown")[1]["_embedded"] = {"tags": [{"name": SELLER}]}
    add(3, seller="")[1]["_embedded"] = {"tags": [{"name": SELLER}, {"name": OTHER}]}
    add(4, stage=142)
    add(5, days=-9)
    add(6, days=1)
    add(7)[1]["_embedded"] = {"tags": [{"name": "Tinch qoʻyilsin"}]}
    add(8)[1]["name"] = "mijoz emas"
    add(9)[0]["is_completed"] = True
    add(10)[0]["entity_type"] = "contacts"
    add(11)[1]["pipeline_id"] = 1
    add(12, "Qayta aloqa")
    add(13, "Toʻlov olindi, tekshiruvni boshlang")
    add(14, "Mijoz toʻlamaydi, avansni soʻramang")
    add(15, "Etapni tekshiring, KP yuborildi")
    add(16, "Raqamni tekshiring.\nKonversiya tavsiyasi: Avansni tasdiqlang")
    add(17, "Avans toʻlandi. Dizaynni tekshiring")
    add(18, "Mijoz emas. Avansni aniqlang")
    add(19, "Оплата получена. Уточнить детали")
    add(20, "Shartnoma raqami kiritilmagan")
    add(21, "Mijoz avansni toʻladi, hujjatlarni yuboring")
    await run()
    bot.send_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_blocked_dm_retries_only_failed_destination_and_adds_new_task(monkeypatch, runner):
    add, run, bot, db = runner
    add(1, "Tijoriy taklifni yuboring")
    bot.send_message.side_effect = lambda **kw: (_ for _ in ()).throw(RuntimeError("blocked")) if (
        kw["chat_id"] == DM) else SimpleNamespace(message_id=7)
    await run()
    assert bot.send_message.await_count == 2
    bot.send_message.side_effect = None
    bot.send_message.return_value = SimpleNamespace(message_id=9)
    add(2)
    add(3, lid=1)
    monkeypatch.setattr("src.time_utils.get_local_now", lambda: NOW + timedelta(minutes=30))
    await run()
    assert bot.send_message.await_count == 5
    assert sum(c.kwargs["chat_id"] == stages.SALES_GROUP_ID for c in bot.send_message.call_args_list) == 2
    assert await reply_followup.load_digest(db, DM, 9)
    assert "Tijoriy taklifni" in bot.send_message.call_args_list[-1].kwargs["text"]


@pytest.mark.asyncio
async def test_same_day_limit_survives_restart_and_timeouts_are_not_replayed(monkeypatch, runner):
    add, run, bot, _ = runner
    for i in range(1, 7):
        add(i)
    bot.send_message.side_effect = TimeoutError()
    await run()
    assert bot.send_message.await_count == 6
    digest._reset_state_for_tests()
    add(7)
    monkeypatch.setattr("src.time_utils.get_local_now", lambda: NOW + timedelta(hours=1))
    await run()
    assert bot.send_message.await_count == 6


@pytest.mark.asyncio
async def test_general_report_does_not_leak_quiet_leads_and_cards_have_buttons(runner):
    add, run, bot, db = runner
    db.values.clear()
    add(1)[1]["_embedded"] = {"tags": [{"name": "Tinch qoʻyilsin"}]}
    add(2)[1]["name"] = "Call to synthetic (No answer)"
    await run()
    messages = [c.kwargs for c in bot.send_message.call_args_list]
    assert len(messages) == 3
    assert all("Test &lt;1&gt;" not in c["text"] for c in messages)
    assert sum(bool(c.get("buttons")) for c in messages) == 2
    assert all("Bitim #2" in c["text"] for c in messages if c.get("buttons"))


@pytest.mark.asyncio
async def test_topic_and_personal_reply_cannot_write_twice_or_as_another_seller(runner):
    from src.handlers.task_digest_reply import handle_digest_reply

    add, run, _, db = runner
    task, lead = add(1)
    await run()
    db.crm.get_task = AsyncMock(return_value=task)
    db.crm.add_lead_note_async = AsyncMock(return_value=True)
    db.crm.update_task_async = AsyncMock(return_value=True)
    router = AsyncMock()
    router.generate_text.return_value = SimpleNamespace(text='[{"lead_id":1,"outcome":"done","note":"OK"}]')

    async def reply(uid, chat, mid):
        msg = SimpleNamespace(
            text="OK", chat=SimpleNamespace(id=chat), reply=AsyncMock(),
            reply_to_message=SimpleNamespace(message_id=mid),
            from_user=SimpleNamespace(id=uid, is_bot=False, first_name="Test"),
        )
        return await handle_digest_reply(msg, db=db, amocrm=db.crm, is_admin=lambda _: False, router=router)

    assert await reply(find_staff(OTHER).tg_user_id, stages.SALES_GROUP_ID, 2) == "not_staff"
    lead["custom_fields_values"][0]["values"][0]["value"] = OTHER
    assert await reply(DM, DM, 1) == "stale_card"
    lead["custom_fields_values"][0]["values"][0]["value"] = SELLER
    assert await reply(DM, DM, 1) == "applied"
    assert await reply(DM, stages.SALES_GROUP_ID, 2) == "stale_card"
    db.crm.add_lead_note_async.assert_awaited_once()
    db.crm.update_task_async.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("note_saved", [False, True])
async def test_unchanged_task_can_retry_on_other_card_without_duplicate_note(runner, note_saved):
    from src.handlers.task_digest_reply import handle_digest_reply

    add, run, _, db = runner
    task, _ = add(1)
    await run()
    db.crm.get_task = AsyncMock(return_value=task)
    db.crm.add_lead_note_async = AsyncMock(side_effect=[note_saved, True])
    db.crm.update_task_async = AsyncMock(side_effect=[False, True])
    router = AsyncMock()
    router.generate_text.return_value = SimpleNamespace(text='[{"lead_id":1,"outcome":"done","note":"OK"}]')
    for mid, chat in [(1, DM), (2, stages.SALES_GROUP_ID), (1, DM)]:
        message = SimpleNamespace(
            text="OK", chat=SimpleNamespace(id=chat), reply=AsyncMock(),
            reply_to_message=SimpleNamespace(message_id=mid),
            from_user=SimpleNamespace(id=DM, is_bot=False, first_name="Test"),
        )
        await handle_digest_reply(message, db=db, amocrm=db.crm, is_admin=lambda _: False, router=router)
    assert db.crm.update_task_async.await_count == 2
    assert db.crm.add_lead_note_async.await_count == (1 if note_saved else 2)
    assert (await reply_followup.load_digest(db, stages.SALES_GROUP_ID, 2))["done_leads"] == [1]


@pytest.mark.asyncio
async def test_repeat_poll_keeps_original_card_unless_crm_deadline_changes(monkeypatch, runner):
    add, run, bot, _ = runner
    task, _ = add(1)
    await run()
    monkeypatch.setattr("src.time_utils.get_local_now", lambda: NOW + timedelta(minutes=30))
    await run()
    assert bot.send_message.await_count == 2
    task["complete_till"] += 3600
    monkeypatch.setattr("src.time_utils.get_local_now", lambda: NOW + timedelta(hours=1))
    await run()
    assert bot.send_message.await_count == 4
    assert "13:05" in bot.send_message.call_args.kwargs["text"]
