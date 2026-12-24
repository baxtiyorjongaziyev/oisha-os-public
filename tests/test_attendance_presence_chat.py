"""Davomat suhbati: kimdan, qachon va qayerda soʻraladi, guruhdagi javob qanday tushuniladi."""
from datetime import datetime, timedelta
from types import SimpleNamespace as NS

import pytest
from aiogram.exceptions import TelegramForbiddenError

from src.handlers import presence_chat_reply as handler
from src.schedulers import presence_chat_scheduler as scheduler
from src.services.core.attendance import bot_flow, presence_chat as pc, presence_talk as talk
from tests.test_attendance_auto import LAT, TZ5, env, events, loc  # noqa: F401

TETAMURA, SIGMONA, OMEGAN = 7100000001, 111, 7100000003
PEOPLE = [pc.Person(SIGMONA, "sigmona", "Sigmona"), pc.Person(TETAMURA, "tetamura", "Tetamurabonu")]


def at(day, hhmm):
    h, m = map(int, hhmm.split(":"))
    return datetime(2026, 12, day, h, m, tzinfo=TZ5)


async def no_ai(system, prompt):
    raise RuntimeError("AI yoʻq")


def ai(text):
    async def _generate(system, prompt):
        return text
    return _generate


class Bot:
    def __init__(self):
        self.sent, self.blocked = [], set()

    async def me(self):
        return NS(username="jonairobot")

    async def send_message(self, chat_id, text, **kw):
        if chat_id in self.blocked:
            raise TelegramForbiddenError(method=None, message="bot was blocked by the user")
        self.sent.append((chat_id, text, kw))
        return NS(message_id=100 + len(self.sent))


@pytest.fixture
async def cenv(env, monkeypatch):  # noqa: F811
    db, svc, clock, _ = env
    db.conn.execute("INSERT INTO employees VALUES (2, ?, 'Tetamura', 'sales', 1)", [TETAMURA])
    await talk.init_table(db)
    monkeypatch.setattr(pc, "staff", lambda: PEOPLE)

    async def no_context(*_):
        return []
    monkeypatch.setattr(scheduler, "_recent", no_context)
    monkeypatch.setattr(scheduler, "_others_today", no_context)
    owner = []

    async def notify(text):
        owner.append(text)
    bot = Bot()

    async def tick(now):
        return await scheduler.tick(db, bot, now, notify, generate=no_ai)
    return NS(db=db, svc=svc, clock=clock, bot=bot, tick=tick, owner=owner)


async def test_starts_at_nine_in_private_and_waits_for_class(cenv):
    assert await cenv.tick(at(21, "08:59")) is None
    assert await cenv.tick(at(21, "09:00")) == pc.ASKED
    assert await cenv.tick(at(21, "09:06")) is None  # Tetamura darsda, ishi 14:35 dan
    chat_id, text, kw = cenv.bot.sent[0]
    assert len(cenv.bot.sent) == 1 and chat_id == SIGMONA and text.startswith("Sigmona,")
    assert "message_thread_id" not in kw
    await pc._set(cenv.db, "2026-12-21", SIGMONA, status=pc.SICK)
    assert await cenv.tick(at(21, "14:04")) is None
    assert await cenv.tick(at(21, "14:05")) == pc.ASKED
    assert cenv.bot.sent[-1][0] == TETAMURA and "dars" in cenv.bot.sent[-1][1]


async def test_everyone_is_greeted_before_anyone_is_asked_again(cenv):
    asked = [m for m in range(60) if await cenv.tick(at(22, "09:00") + timedelta(minutes=m))]
    assert asked == [0, 5, 20, 25]
    assert [c for c, _, _ in cenv.bot.sent] == [SIGMONA, TETAMURA, SIGMONA, TETAMURA]


async def test_present_person_is_not_asked(cenv):
    cenv.clock.t = at(22, "09:55")
    await loc(cenv.db, cenv.svc, cenv.clock, LAT)
    await cenv.tick(at(22, "10:06"))
    assert [c for c, _, _ in cenv.bot.sent] == [TETAMURA]


async def test_day_off_and_sunday_are_silent(cenv):
    assert await cenv.tick(at(27, "09:35")) is None


async def test_silence_goes_from_greeting_to_own_topic_then_owner(cenv, monkeypatch):
    monkeypatch.setattr(pc, "staff", lambda: PEOPLE[:1])
    start = at(22, "09:00")
    results = {m: r for m in range(0, 230) if (r := await cenv.tick(start + timedelta(minutes=m)))}
    assert results == {0: pc.ASKED, 20: pc.ASKED, 60: pc.ASKED, 100: pc.NO_REPLY}
    greet, ask, topic = cenv.bot.sent
    assert greet[0] == ask[0] == SIGMONA and "ofis" not in greet[1].lower() and "ofis" in ask[1].lower()
    assert topic[0] == pc.DEFAULT_GROUP_ID and topic[2]["message_thread_id"] == 2976
    entity = topic[2]["entities"][0]
    assert (entity.type, entity.user.id, entity.length) == ("text_mention", SIGMONA, 7)
    assert len(cenv.owner) == 1 and "Sigmona" in cenv.owner[0]


async def test_blocked_bot_asks_in_own_topic_at_once(cenv, monkeypatch):
    monkeypatch.setattr(pc, "staff", lambda: PEOPLE[:1])
    cenv.bot.blocked = {SIGMONA}
    results = {m: r for m in range(0, 230) if (r := await cenv.tick(at(22, "09:00") + timedelta(minutes=m)))}
    assert results == {0: pc.ASKED, 40: pc.ASKED, 80: pc.NO_REPLY}
    assert {(c, kw["message_thread_id"]) for c, _, kw in cenv.bot.sent} == {(pc.DEFAULT_GROUP_ID, 2976)}
    first, second = (t for _, t, _ in cenv.bot.sent)
    assert "@jonairobot" in first and "/start" in first and "yozgandim" not in second


def test_every_asked_person_has_own_topic():
    assert set(talk.TOPICS) == set(pc.STAFF_SLUGS) and 1 not in talk.TOPICS.values()


async def test_failed_send_is_not_repeated_immediately(cenv, monkeypatch):
    async def broken(*a, **k):
        raise TimeoutError
    monkeypatch.setattr(cenv.bot, "send_message", broken)
    with pytest.raises(TimeoutError):
        await cenv.tick(at(22, "10:06"))
    assert await cenv.tick(at(22, "10:07")) is None


async def test_words_never_check_in_only_location_does(cenv):
    now = at(22, "10:06")
    await pc.claim(cenv.db, PEOPLE[0], now)
    reply, button = await pc.record_answer(cenv.db, telegram_id=SIGMONA, name="Sigmona", asked="?",
                                           text="ha ofisdaman", now=now, generate=no_ai)
    assert button and "onli lokatsiya" in reply and "«keldingiz»" in reply
    assert events(cenv.db) == []
    cenv.clock.t = now
    assert await loc(cenv.db, cenv.svc, cenv.clock, LAT) == "check_in"


async def test_on_way_is_not_asked_again_before_work_starts(cenv, monkeypatch):
    monkeypatch.setattr(pc, "staff", lambda: PEOPLE[:1])
    await cenv.tick(at(22, "09:00"))
    turn = await talk.listen(cenv.db, PEOPLE[0], "yoʻldaman, 10 da boraman", at(22, "09:02"), generate=no_ai)
    assert turn == talk.Turn(pc._REPLIES[pc.ON_WAY], pc.ON_WAY)
    assert await cenv.tick(at(22, "09:59")) is None
    assert await cenv.tick(at(22, "10:00")) == pc.ASKED
    chat_id, text, kw = cenv.bot.sent[-1]
    assert chat_id == SIGMONA and text.startswith("Sigmona, ofisga yetib keldingizmi? Yetib kelgan boʻlsangiz, jonli")
    assert kw["reply_markup"].keyboard[0][0].request_location
    assert await cenv.tick(at(22, "12:00")) is None and cenv.owner == []


async def test_sick_is_final_and_shown_in_report(cenv):
    now = at(22, "10:06")
    await pc.claim(cenv.db, PEOPLE[0], now)
    await pc.record_answer(cenv.db, telegram_id=SIGMONA, name="Sigmona", asked="?", text="Kasal bo'lib qoldim",
                           now=now, generate=no_ai)
    text = await bot_flow.today_text(cenv.db, now.date())
    assert "Sigmona — kelmagan (kasalman dedi)" in text
    assert "Tetamura — kelmagan\n" in text + "\n"


async def test_unclear_is_clarified_only_once(cenv):
    now = at(22, "10:06")
    await pc.claim(cenv.db, PEOPLE[0], now)
    args = dict(telegram_id=SIGMONA, name="Sigmona", asked="?", text="hmm", now=now, generate=no_ai)
    assert (await pc.record_answer(cenv.db, **args))[0]
    assert await pc.record_answer(cenv.db, **args) == ("", False)


@pytest.mark.parametrize("text,status", [
    ("Ofisdaman", pc.OFFICE), ("yetib keldim", pc.OFFICE), ("ofisda emasman hali", pc.UNCLEAR),
    ("Yo'ldaman", pc.ON_WAY), ("yo‘ldaman", pc.ON_WAY), ("20 minutda boraman", pc.ON_WAY),
    ("bugun uydan ishlayman", pc.REMOTE), ("bugun kelolmayman", pc.OFF), ("mazam yo'q", pc.SICK),
    ("yo'lga chiqdim", pc.ON_WAY), ("hali uydaman", pc.UNCLEAR), ("yo'q, hali yo'lga chiqmadim", pc.UNCLEAR), ("mijozga taklif yubordim", None),
])
def test_rules(text, status):
    assert pc.by_rules(text) == status


async def test_ai_output_is_checked_before_group():
    good = await pc.understand("R", "?", "tushlikdan keyin", ai('{"status":"on_way","reply":"Xoʻp, kutamiz."}'))
    assert good == (pc.ON_WAY, "Xoʻp, kutamiz.")
    bad = await pc.understand("R", "?", "ofisdaman", ai('{"status":"admin","reply":"https://x.uz"}'))
    assert bad == (pc.OFFICE, pc._REPLIES[pc.OFFICE])
    linked = await pc.understand("R", "?", "kasalman", ai('{"status":"sick","reply":"@kim https://x.uz"}'))
    assert linked == (pc.SICK, pc._REPLIES[pc.SICK])


def msg(text, uid=SIGMONA, reply_to=None, chat=pc.DEFAULT_GROUP_ID, **reply_kw):
    reply = NS(message_id=reply_to, text="Ofisdamisiz?", **reply_kw) if reply_to else None
    return NS(text=text, from_user=NS(id=uid, is_bot=False), chat=NS(id=chat), reply_to_message=reply)


async def test_filter_takes_only_answers(cenv, monkeypatch):
    now = at(22, "10:06")
    monkeypatch.setattr(handler, "get_local_now", lambda: now)
    assert not await handler.is_answer(msg("ofisdaman"), cenv.db)  # savol berilmagan
    await cenv.tick(now)  # shaxsiy chatda soʻraldi
    assert await handler.is_answer(msg("ofisdaman"), cenv.db)
    assert not await handler.is_answer(msg("15 daqiqada qoʻngʻiroq qilaman"), cenv.db)
    await pc.set_message(cenv.db, "2026-12-22", SIGMONA, 101)  # oʻz mavzusida ham soʻraldi
    assert await handler.is_answer(msg("15 minut"), cenv.db)
    assert await handler.is_answer(msg("ha", reply_to=101), cenv.db)
    assert await handler.is_answer(msg("ofisdaman"), cenv.db)
    assert await handler.is_answer(msg("ofisdaman", reply_to=5, forum_topic_created=True), cenv.db)
    assert not await handler.is_answer(msg("ofisdaman", reply_to=55), cenv.db)
    assert not await handler.is_answer(msg("mijozga yozdim"), cenv.db)
    assert not await handler.is_answer(msg("ofisdaman", uid=TETAMURA), cenv.db)
    assert not await handler.is_answer(msg("ofisdaman", chat=-5), cenv.db)
    monkeypatch.setenv("ATTENDANCE_PRESENCE_CHAT", "0")
    assert not await handler.is_answer(msg("ofisdaman"), cenv.db)


async def test_link_staff_fills_only_empty_and_is_repeatable(env, monkeypatch):  # noqa: F811
    db, *_ = env
    db.conn.execute("INSERT INTO employees VALUES (2, NULL, 'Tetamura Tetaborova', 'sales', 1)")
    monkeypatch.setattr(pc, "staff", lambda: [
        pc.Person(999, "sigmona", "Sigmona"),  # bu ism boshqa Telegramga ulangan: tegilmaydi
        PEOPLE[1], pc.Person(OMEGAN, "omeganzerin", "Omeganzerin")])
    assert await pc.link_staff(db) == ["Tetamura", "Omeganzerin"]
    assert await pc.link_staff(db) == []
    rows = {r["name"]: r["telegram_id"] for r in db.conn.execute("SELECT name, telegram_id FROM employees")}
    assert rows == {"Sigmona": 111, "Tetamura Tetaborova": TETAMURA, "Omeganzerin": OMEGAN}


def test_real_roster_has_all_four():
    assert {p.slug for p in pc.staff()} == set(pc.STAFF_SLUGS)
