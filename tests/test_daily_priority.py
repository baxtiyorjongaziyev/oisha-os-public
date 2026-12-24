import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from src.schedulers import daily_priority_checkin as sched
from src.services.core.daily_priority import composer, engine, gatherer
from src.services.core.daily_priority import state as st

TZ = timezone(timedelta(hours=5))
NOW = datetime(2026, 11, 17, 9, 30, tzinfo=TZ)  # seshanba

TEAM = [
    {"key": "sigmona", "name": "Sigmona", "user_id": 1, "role": "sales"},
    {"key": "omeganzerin", "name": "Omeganzerin", "user_id": 2, "role": "sales"},
    {"key": "epsigul", "name": "Epsigul", "user_id": 3, "role": "finance"},
]


class FakeBot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text, **_):
        self.sent.append((chat_id, text))


async def no_ai(*_args, **_kwargs):
    raise RuntimeError("AI yoʻq")


def _lead(lead_id, price, status_id, days_idle=0):
    lead = {
        "id": lead_id, "name": f"Mijoz {lead_id}", "price": price, "status_id": status_id,
        "updated_at": int(NOW.timestamp()) - days_idle * 86400,
    }
    sellers = {10: "Sigmon", 11: "Sigmon", 12: "Omeganzerin", 13: "Omeganzerin"}
    if lead_id in sellers:
        lead["custom_fields_values"] = [
            {"field_name": "Sotuvchi", "values": [{"value": sellers[lead_id]}]}
        ]
    return lead


async def fake_fetch(pipeline_id, status_id):
    data = {
        88871066: [_lead(10, 5_000_000, 88871066, 3), _lead(11, 9_000_000, 88871066, 1),
                   _lead(12, 1_000_000, 88871066)],
        87609546: [_lead(13, 7_000_000, 87609546)],
        87609550: [_lead(20, 4_000_000, 87609550)],
        86306514: [_lead(21, 6_000_000, 86306514, 10)],
    }
    return data.get(status_id, [])


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("DAILY_PRIORITY_STATE_FILE", str(tmp_path / "state.json"))
    monkeypatch.setattr("src.services.core.daily_priority.engine.get_team", lambda: TEAM)
    monkeypatch.setattr("src.services.core.daily_priority.team.get_team", lambda: TEAM)


def test_gather_splits_sales_pool_without_duplicates_and_ranks_by_money():
    result = asyncio.run(gatherer.gather_tasks(TEAM, fetch=fake_fetch, now_ts=NOW.timestamp()))
    sigmona = [t["lead_id"] for t in result["sigmona"]]
    omegan = [t["lead_id"] for t in result["omeganzerin"]]
    assert sigmona[0] == 11 and omegan[0] == 13  # eng qimmat ikkitasi birinchi
    assert not set(sigmona) & set(omegan)
    assert [t["lead_id"] for t in result["epsigul"]] == [21, 20]


@pytest.mark.parametrize("text,expected", [
    ("Ha, shu", st.STATUS_ACCEPTED),
    ("xop", st.STATUS_ACCEPTED),
    ("Toʻladi, avans oldim", st.STATUS_DONE),
    ("to\x27ladi", st.STATUS_DONE),  # ASCII apostrof bilan yozilgan javob
    ("yo\x27q", st.STATUS_DECLINED),
    ("Yoʻq, bugun Akmal aka bilan uchrashuvim bor", st.STATUS_CHANGED),
    ("Bugun Sardor akaga KP yuboraman", st.STATUS_CHANGED),
    ("Shartnoma imzolandi", st.STATUS_DONE),
])
def test_classify_reply(text, expected):
    assert composer.classify_reply(text) == expected


@pytest.mark.parametrize("text", [
    "Qoʻngʻiroq qildim, lekin hali toʻlamadi",
    "Mijozga qoʻngʻiroq qildim, hali toʻlov qilmadi",
    "Uchrashuvga bordim, pul oldim emas",
    "Hali bajarilmagan",
])
def test_partial_progress_is_never_done(text):
    assert composer.classify_reply(text) != st.STATUS_DONE


def test_reply_during_morning_send_is_not_lost():
    class ReplyingBot(FakeBot):
        async def send_message(self, chat_id, text, **_):
            await super().send_message(chat_id, text)
            if chat_id == 2:  # Omeganzeringa yuborilayotganda Sigmona javob beradi
                await engine.handle_reply(1, "ha", NOW, generate=no_ai)

    asyncio.run(engine.run_morning(ReplyingBot(), NOW, fetch=fake_fetch, generate=no_ai))
    entry = st.get_entry(st.load(), NOW.strftime("%Y-%m-%d"), "sigmona")
    assert entry["status"] == st.STATUS_ACCEPTED and entry["reply"] == "ha"


def test_reply_during_followup_compose_is_not_lost():
    bot = FakeBot()
    asyncio.run(engine.run_morning(bot, NOW, fetch=fake_fetch, generate=no_ai))
    asyncio.run(engine.handle_reply(1, "ha", NOW, generate=no_ai))
    asyncio.run(engine.handle_reply(3, "ha", NOW, generate=no_ai))

    async def slow_ai(prompt, **_):
        # Epsigulga matn yozilayotganda Sigmona ishni tugatadi.
        if "Epsigul" in prompt:
            await engine.handle_reply(1, "Bajarildi, avans oldim", NOW, generate=no_ai)
        raise RuntimeError

    asyncio.run(engine.run_followup(bot, NOW.replace(hour=15, minute=0), generate=slow_ai))
    day = NOW.strftime("%Y-%m-%d")
    assert st.get_entry(st.load(), day, "sigmona")["status"] == st.STATUS_DONE


def _msg(text, user_id=1, chat_type="private"):
    from types import SimpleNamespace

    return SimpleNamespace(
        text=text, caption=None,
        chat=SimpleNamespace(type=chat_type),
        from_user=SimpleNamespace(id=user_id, is_bot=False),
    )


def test_handler_skips_commands_and_respects_disable_switch(monkeypatch):
    from src.handlers import daily_priority_reply as handler

    asyncio.run(engine.run_morning(FakeBot(), NOW, fetch=fake_fetch, generate=no_ai))
    monkeypatch.setattr("src.time_utils.get_local_now", lambda: NOW)
    assert asyncio.run(handler._is_daily_reply(_msg("ha"))) is True
    assert asyncio.run(handler._is_daily_reply(_msg("/start"))) is False
    assert asyncio.run(handler._is_daily_reply(_msg("ha", chat_type="group"))) is False
    assert asyncio.run(handler._is_daily_reply(_msg("ha", user_id=999))) is False
    # Javob berilgach keyingi DM team-DM'ga oʻtadi (kun boʻyi yutilmaydi).
    asyncio.run(engine.handle_reply(1, "ha", NOW, generate=no_ai))
    assert asyncio.run(handler._is_daily_reply(_msg("vazifalarimni ber"))) is False
    # Kunduzgi soʻrov ketgach yana bitta javob kutiladi.
    asyncio.run(engine.run_followup(FakeBot(), NOW.replace(hour=15, minute=0), generate=no_ai))
    assert asyncio.run(handler._is_daily_reply(_msg("Bajarildi"))) is True
    asyncio.run(engine.handle_reply(1, "Bajarildi", NOW, generate=no_ai))
    assert asyncio.run(handler._is_daily_reply(_msg("rahmat"))) is False
    monkeypatch.setenv("DAILY_PRIORITY_ENABLED", "0")
    assert asyncio.run(handler._is_daily_reply(_msg("ha"))) is False


def test_default_fetch_reads_all_pages(monkeypatch):
    calls = []

    class FakeAmo:
        async def get_leads(self, status_id=None, limit=None, page=None, **kwargs):
            calls.append(page)
            if page == 1:
                return [{"id": i} for i in range(250)]
            if page == 2:
                return [{"id": 999, "price": 99}]
            return []

    monkeypatch.setattr("src.services.api_server.helpers._get_amocrm_instance", lambda: FakeAmo())
    leads = asyncio.run(gatherer._default_fetch(11162698, 88871066))
    assert calls == [1, 2] and len(leads) == 251


def test_full_day_flow():
    bot = FakeBot()
    sent = asyncio.run(engine.run_morning(bot, NOW, fetch=fake_fetch, generate=no_ai))
    assert sent == 3
    assert "Mijoz 11" in bot.sent[0][1]  # Sigmonaga aniq bitim taklif qilindi
    # Takror ishga tushsa hech kimga ikkinchi marta ketmaydi.
    assert asyncio.run(engine.run_morning(bot, NOW, fetch=fake_fetch, generate=no_ai)) == 0

    # Sigmona rozi, Epsigul oʻz ishini aytdi, Omeganzerin jim.
    reply = asyncio.run(engine.handle_reply(1, "ha", NOW, generate=no_ai))
    assert reply and "Sigmon!" in reply
    asyncio.run(engine.handle_reply(3, "Bugun Sharq loyihasidan qarzni undiraman", NOW, generate=no_ai))
    assert asyncio.run(engine.handle_reply(999, "salom", NOW, generate=no_ai)) is None

    later = NOW.replace(hour=11)
    assert asyncio.run(engine.run_nudge(bot, later, generate=no_ai)) == 1  # faqat Omeganzerin
    assert asyncio.run(engine.run_nudge(bot, later, generate=no_ai)) == 0

    afternoon = NOW.replace(hour=15, minute=0)
    assert asyncio.run(engine.run_followup(bot, afternoon, generate=no_ai)) == 2  # Sigmona + Epsigul
    asyncio.run(engine.handle_reply(1, "Bajarildi, avans oldim", afternoon, generate=no_ai))

    data = st.load()
    day = NOW.strftime("%Y-%m-%d")
    assert data[day]["sigmona"]["status"] == st.STATUS_DONE
    assert data[day]["epsigul"]["task"].startswith("Bugun Sharq")

    evening = NOW.replace(hour=18, minute=30)
    assert asyncio.run(engine.run_owner_summary(bot, evening, owner_id=42)) is True
    summary = bot.sent[-1][1]
    assert bot.sent[-1][0] == 42
    assert "Bajarildi: 1/2" in summary and "Javob bermaganlar: Omeganzerin" in summary
    assert asyncio.run(engine.run_owner_summary(bot, evening, owner_id=42)) is False


def test_morning_mentions_yesterday_commitment():
    bot = FakeBot()
    asyncio.run(engine.run_morning(bot, NOW, fetch=fake_fetch, generate=no_ai))
    asyncio.run(engine.handle_reply(1, "ha", NOW, generate=no_ai))
    captured = {}

    async def spy(prompt, **_):
        captured.setdefault("prompt", prompt)
        raise RuntimeError

    tomorrow = NOW + timedelta(days=1)
    asyncio.run(engine.run_morning(FakeBot(), tomorrow, fetch=fake_fetch, generate=spy))
    assert "Kecha" in captured["prompt"]


def test_schedule_slots():
    assert sched.slot_for(NOW) == "morning"
    assert sched.slot_for(NOW.replace(hour=18, minute=30)) == "summary"
    assert sched.slot_for(NOW.replace(minute=31)) is None
    sunday = NOW + timedelta(days=5)
    assert sunday.weekday() == 6 and sched.slot_for(sunday) is None


@pytest.mark.parametrize("message", ["Sigmonajon emasman man", "ismimga hech qanday qoʻshimcha qoʻshma umuman"])
def test_address_feedback_preserves_task(message):
    async def bad_name(*args, **kwargs):
        return "Sigmona‑jon, bugun shu ishni bajaramizmi?"

    bot = FakeBot()
    asyncio.run(engine.run_morning(bot, NOW, fetch=fake_fetch, generate=bad_name))
    assert "Sigmona‑jon" not in bot.sent[0][1]
    day = NOW.date().isoformat()
    original = st.load()[day]["sigmona"]["task"]
    asyncio.run(engine.handle_reply(1, message, NOW, generate=no_ai))
    entry = st.load()[day]["sigmona"]
    assert entry["task"] == original and engine.is_awaiting_reply(entry)
    assert entry["status"] == st.STATUS_PROPOSED
    assert "Tasdiqlangan vazifa yoʻq" in composer.compose_owner_summary(day, TEAM, st.load()[day])
    asyncio.run(engine.handle_reply(1, "ha", NOW, generate=no_ai))
    assert st.load()[day]["sigmona"]["status"] == st.STATUS_ACCEPTED


def test_failed_delivery_and_call_record():
    class MissingChat(FakeBot):
        async def send_message(self, chat_id, text):
            if chat_id == 3:
                raise RuntimeError("chat not found")
            await super().send_message(chat_id, text)

    async def fetch(*args):
        leads = await fake_fetch(*args)
        for lead in leads:
            if lead["id"] == 13:
                lead["name"] = "Звонок на +000 (Не дозвонился)"
        return leads

    assert asyncio.run(engine.run_morning(MissingChat(), NOW, fetch=fetch, generate=no_ai)) == 2
    day = NOW.date().isoformat()
    entries = st.load()[day]
    assert entries["omeganzerin"]["lead_id"] == 12
    assert not engine.is_awaiting_reply(entries["epsigul"])
    assert "Telegram chatni topmadi" in composer.compose_owner_summary(day, TEAM, entries)
    assert asyncio.run(engine.run_morning(FakeBot(), NOW, fetch=fetch, generate=no_ai)) == 1
    assert engine.is_awaiting_reply(st.load()[day]["epsigul"])
    assert composer.classify_reply("Menga vazifalarimni ber") is None
