"""Ruxsat soʻrovlari: tanish, egasining javobi va oylik hisob (sintetik maʼlumot)."""
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from src.services.core.attendance import leave_requests as lr, presence_chat as pc
from tests.test_attendance_owner_notice import Db

NOW = datetime(2026, 12, 22, 10, tzinfo=timezone(timedelta(hours=5)))


@pytest.fixture
def db(monkeypatch):
    monkeypatch.setattr(pc, "staff", lambda: [pc.Person(111, "rayxona", "Rayxon"), pc.Person(222, "shahnoza", "Shahnoza")])
    monkeypatch.setenv("ATTENDANCE_PRESENCE_CHAT", "1")
    db = Db()
    yield db
    db.conn.close()


@pytest.mark.parametrize("text, kind", [
    ("Bugun uydan ishlab tursam boʻladimi", lr.REMOTE),
    ("ikkalamiz ham uydan ishlab tursek bo’ladimi", lr.REMOTE),
    ("Ассалому алейкум бугун ишга боромиман", lr.OFF),
    ("Bugun ishga kelolmayman", lr.OFF),
    ("Ертага выходной омокчейдим", lr.OFF),
    ("Darsim bor edi. Darsdan chiqib boraman", lr.LATE),
    ("Bugun biroz kech qolaman demoqchi edim ishga", lr.LATE),
    ("ертага обедда борсам буладими", lr.LATE),
    ("ертага 11 лада бораман ишга", lr.LATE),
    ("соат 12.30лада кетвурсам буладими", lr.EARLY),
])
def test_requests_are_recognised(text, kind):
    assert lr.classify(text) == kind


@pytest.mark.parametrize("text", [
    "", "Rahmat", "Mijoz bugun ofisga kelolmayman dedi", "Mijoz kech kelaman dedi", "Soat 17:00 da taqdimot qilamiz",
    "Yakuniy darsimiz", "Taqdimotga qoʻshilasizmi", "Hozir telefon qilaman", "Uydagilar yaxshimi",
    "Bugun 9 da boraman", "Bugun 10 da ishga boraman", "Indinga ishga bormayman", "Dushanba kuni ishga bormayman",
    "Kecha ishga borolmadim", "5-yanvar ishga bormayman",
    "Bugun ofisga keladigan mijozlar bor", "https://example.com bugun ishga bormayman"])
def test_other_messages_are_ignored(text):
    assert lr.classify(text) is None


@pytest.mark.parametrize("text, decision", [
    ("Boʻladi", lr.APPROVED), ("aha ok", lr.APPROVED), ("Aha hop Alloh shifo bersin", lr.APPROVED),
    ("yo'q", lr.DENIED), ("Bo'lmaydi", lr.DENIED), ("Tinchlikmi?", None), ("Alloh shifo bersin", None),
    ("Va alaykum assalom", None), ("Hali", None),
    ("Ruxsat bermayman", lr.DENIED), ("Ruxsat", lr.APPROVED), ("Ruxsat beraman", lr.APPROVED),
    ("Ruxsat masalasini keyin gaplashamiz", None)])
def test_owner_answer(text, decision):
    assert lr.decision_of(text) == decision


async def ask(db, text, tg=111, at=NOW):
    return await lr.record(db, telegram_id=tg, text=text, message_id=1, sent_at=at)


async def test_approval_links_to_last_request_and_stops_bot_question(db):
    await ask(db, "Bugun uydan ishlasam boʻladimi")
    assert await lr.decide(db, telegram_id=222, text="Boʻladi", sent_at=NOW) is None
    assert await lr.decide(db, telegram_id=111, text="Boʻladi", sent_at=NOW + timedelta(hours=1)) == lr.APPROVED
    assert (await pc.get(db, "2026-12-22", 111))["status"] == pc.REMOTE
    assert await lr.decide(db, telegram_id=111, text="yoʻq", sent_at=NOW + timedelta(hours=2)) is None


async def test_reply_goes_to_the_quoted_request(db):
    for mid, text in ((1, "Bugun ishga bormayman"), (2, "Ertaga uydan ishlasam boʻladimi")):
        await lr.record(db, telegram_id=111, text=text, message_id=mid, sent_at=NOW)
    await lr.decide(db, telegram_id=111, text="Boʻladi", sent_at=NOW, reply_to=1)
    rows = {r["message_id"]: r["decision"] for r in await db.execute("SELECT * FROM attendance_leave_requests")}
    assert rows == {1: lr.APPROVED, 2: lr.PENDING}


async def test_late_answer_and_denial(db):
    await ask(db, "Bugun ishga bormayman")
    assert await lr.decide(db, telegram_id=111, text="Boʻladi", sent_at=NOW + timedelta(hours=13)) is None
    assert await lr.decide(db, telegram_id=111, text="Boʻlmaydi", sent_at=NOW + timedelta(hours=1)) == lr.DENIED
    await pc.init_table(db)
    assert await pc.get(db, "2026-12-22", 111) is None


async def test_month_lines_count_and_limit(db):
    assert await lr.month_lines(db, NOW.date()) == []
    await ask(db, "Bugun ishga bormayman", at=NOW - timedelta(days=5))
    await ask(db, "Bugun ishga bormayman")
    await ask(db, "Bugun ishga bormayman")  # shu kuni takror yozilsa ham bitta
    await ask(db, "Ertaga ishga bormayman", tg=222)
    await ask(db, "Bugun ishga bormayman", tg=222, at=datetime(2026, 11, 30, 10, tzinfo=NOW.tzinfo))
    text = "\n".join(await lr.month_lines(db, NOW.date()))
    assert "Rayxon: ishga kelmaslik 2 ⚠️" in text and "bugun: ishga kelmaslik, javob topilmadi" in text
    assert "Shahnoza" not in text
    assert "Shahnoza: ishga kelmaslik 1" in "\n".join(await lr.month_lines(db, date(2026, 12, 23)))


async def test_only_staff_private_chat_is_read_and_text_is_not_stored(db, monkeypatch):
    import src.database_pool as pool

    monkeypatch.setattr(pool, "db_pool", db)

    def event(**kw):
        message = SimpleNamespace(message="Kasalman, bugun ishga bormayman", id=7, date=NOW, fwd_from=None)
        return SimpleNamespace(**{"is_private": True, "chat_id": 111, "out": False, "message": message, **kw})

    async def no_answer(*_a, **_k):
        return lr.PENDING

    monkeypatch.setattr("src.services.core.attendance.leave_policy.answer", no_answer)
    await lr.init_table(db)
    for bad in (event(is_private=False), event(chat_id=999)):
        await lr.on_private_message(bad)
    assert await db.execute("SELECT * FROM attendance_leave_requests") == []
    await lr.on_private_message(event())
    row = dict((await db.execute("SELECT * FROM attendance_leave_requests"))[0])
    assert row["kind"] == lr.OFF and "asal" not in str(row)


async def test_evening_report_shows_requests(db, monkeypatch):
    from src.services.core.attendance import bot_flow

    async def lines(*_a, **_k):
        return ["Rayxon — kelmagan"]

    monkeypatch.setattr(bot_flow, "today_lines", lines)
    await ask(db, "Bugun uydan ishlasam boʻladimi")
    text = await bot_flow.today_text(db, NOW.date())
    assert "Rayxon — kelmagan" in text and "uydan ishlash 1" in text
