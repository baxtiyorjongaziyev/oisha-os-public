"""Xodim haqida boshqalar aytgan gap. Soxta guruh, Telegramga hech narsa yuborilmaydi."""
from datetime import timedelta

from src.handlers import presence_chat_reply as handler
from src.schedulers import presence_chat_scheduler as scheduler
from src.services.core.attendance import presence_chat as pc
from src.services.core.attendance import presence_others as po
from tests.test_attendance_auto import env  # noqa: F401
from tests.test_attendance_presence_chat import PEOPLE, SIGMONA, at, cenv, msg, no_ai  # noqa: F401

OWNER = 999


class Reply:
    def __init__(self, base):
        self.base, self.replies = base, []

    def __getattr__(self, name):
        return getattr(self.base, name)

    async def reply(self, text, **kw):
        self.replies.append(text)


def test_online_means_remote():
    assert pc.by_rules("Kappanboy hozir Margʻilonda online ishlayaptilar") == pc.REMOTE


def test_name_forms():
    tetamura = pc.Person(1, "tetamura", "Tetamurabonu")
    assert po.mentions(tetamura, "Tetamura bugun kasal")
    assert po.mentions(tetamura, "Tetamurabonuga aytdim")
    assert not po.mentions(tetamura, "Sigmona kasal")


async def test_owner_reply_is_taken_and_nudge_skipped(cenv, monkeypatch):  # noqa: F811
    monkeypatch.setattr(pc, "staff", lambda: PEOPLE[:1])
    monkeypatch.setenv("ATTENDANCE_REMOTE_STAFF", "-")
    now = at(22, "10:06")
    monkeypatch.setattr(handler, "get_local_now", lambda: now + timedelta(minutes=5))
    cenv.bot.blocked = {SIGMONA}  # shaxsiy chat yopiq: savol oʻz mavzusida
    assert await cenv.tick(now) == pc.ASKED
    answer = msg("Sigmona hozir Margʻilonda online ishlayaptilar", uid=OWNER, reply_to=101)
    assert await handler.is_answer(answer, cenv.db)
    wrapped = Reply(answer)
    await handler.handle_answer(wrapped, cenv.db)
    assert wrapped.replies == ["Rahmat, tushundim."]
    assert (await pc.get(cenv.db, now.date().isoformat(), SIGMONA))["status"] == pc.REMOTE
    assert await cenv.tick(at(22, "10:50")) is None and len(cenv.bot.sent) == 1


async def test_owner_free_text_naming_person(cenv, monkeypatch):  # noqa: F811
    monkeypatch.setattr(pc, "staff", lambda: PEOPLE[:1])
    monkeypatch.setenv("ATTENDANCE_REMOTE_STAFF", "-")
    now = at(22, "10:06")
    monkeypatch.setattr(handler, "get_local_now", lambda: now + timedelta(minutes=5))
    await cenv.tick(now)
    assert not await handler.is_answer(msg("mijozga yozdim", uid=OWNER), cenv.db)
    assert await handler.is_answer(msg("Sigmona bugun kasal", uid=OWNER), cenv.db)


async def test_group_talk_is_read_before_asking(cenv, monkeypatch):  # noqa: F811
    monkeypatch.setattr(pc, "staff", lambda: PEOPLE[:1])
    monkeypatch.setenv("ATTENDANCE_REMOTE_STAFF", "-")

    async def talk(now):
        return ["Sigmona bugun uydan ishlaydi"]
    monkeypatch.setattr(scheduler, "_others_today", talk)
    assert await cenv.tick(at(22, "10:06")) == pc.REMOTE
    assert cenv.bot.sent == []
    assert await cenv.tick(at(22, "11:00")) is None


TASK_FOR_ALL = (
    "Tetamura, Sigmona, bugun yangi lidga tez bogʻlanishni sinaymiz.\n\n"
    "Maqsad: 15 daqiqa ichida javob, egasiz lid boʻlmasin. Sigmona, mijozga onlayn taklif yuboring.")


async def test_owner_task_for_all_is_not_a_status(cenv, monkeypatch):  # noqa: F811
    """2026-12-23: shunday topshiriq "yoʻlda" deb olinib, hech kimdan soʻralmagan edi."""
    async def talk(now):
        return [TASK_FOR_ALL, "Sigmona uydan ishlayaptimi?"]
    monkeypatch.setattr(scheduler, "_others_today", talk)
    assert await cenv.tick(at(22, "09:00")) == pc.ASKED
    assert await cenv.tick(at(22, "09:05")) == pc.ASKED
    assert len(cenv.bot.sent) == 2


async def test_known_status_does_not_block_the_queue(cenv, monkeypatch):  # noqa: F811
    async def talk(now):
        return ["Sigmona yoʻlda, kelyapti"]
    monkeypatch.setattr(scheduler, "_others_today", talk)
    got = {m: r for m in range(0, 90) if (r := await cenv.tick(at(22, "09:00") + timedelta(minutes=m)))}
    assert got[0] == pc.ON_WAY and got[5] == pc.ASKED  # keyingi odamga navbat keladi
    texts = [t for c, t, _ in cenv.bot.sent if c == SIGMONA]
    assert len(texts) == 1 and texts[0].startswith("Sigmona, ofisga yetib keldingizmi?")


async def test_remote_staff_never_asked_and_noted(cenv, monkeypatch):  # noqa: F811
    monkeypatch.setattr(pc, "staff", lambda: PEOPLE[:1])
    monkeypatch.setenv("ATTENDANCE_REMOTE_STAFF", "sigmona:Margʻilonda online ishlaydi")
    for m in range(0, 230, 5):
        await cenv.tick(at(22, "10:06") + timedelta(minutes=m))
    assert cenv.bot.sent == [] and cenv.owner == []
    assert (await pc.notes(cenv.db, "2026-12-22"))[SIGMONA] == "Margʻilonda online ishlaydi"


def test_kappanboy_is_remote_by_default(monkeypatch):
    monkeypatch.delenv("ATTENDANCE_REMOTE_STAFF", raising=False)
    assert po.is_remote(pc.Person(5, "kappanboy", "Kappanboy"))
    assert not po.is_remote(PEOPLE[0])
