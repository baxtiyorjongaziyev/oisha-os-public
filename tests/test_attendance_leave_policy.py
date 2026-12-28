"""Ruxsatga Oishaning qarori: chegara, kasallik, yetmagan xabar, egasining oʻzgartirishi."""
import asyncio
from datetime import timedelta

import pytest

from src.services.core.attendance import leave_policy as policy, leave_requests as lr, presence_chat as pc
from tests.test_attendance_owner_notice import NOW, Db

RAYXON = pc.Person(111, "rayxona", "Rayxon")


@pytest.fixture
def desk(monkeypatch):
    for kind in policy.LIMITS:
        monkeypatch.delenv(f"ATTENDANCE_LEAVE_LIMIT_{kind.upper()}", raising=False)
    monkeypatch.delenv("ATTENDANCE_LEAVE_AUTO", raising=False)
    db = Db()
    db.staff, db.owner, db.reachable = [], [], True
    yield db
    db.conn.close()


async def ask(db, text, at=NOW, mid=1, now=None):
    request = await lr.record(db, telegram_id=111, text=text, message_id=mid, sent_at=at)
    if request is None:
        return None
    return await policy.answer(db, RAYXON, request, text, now or at,
                               to_employee=lambda _tg, t: db.reachable and not db.staff.append(t),
                               to_owner=lambda t: not db.owner.append(t))


async def stored(db):
    return [r["decision"] for r in await db.execute("SELECT decision FROM attendance_leave_requests ORDER BY day")]


async def test_first_day_off_is_approved_second_is_denied(desk):
    assert await ask(desk, "Bugun ishga bormayman") == lr.APPROVED
    assert (await pc.get(desk, "2026-12-22", 111))["status"] == pc.OFF
    assert await ask(desk, "Bugun ishga bormayman") is None  # takror: ikkinchi javob ketmaydi
    assert await ask(desk, "Bugun ishga bormayman", at=NOW + timedelta(days=1)) == lr.DENIED
    assert await pc.get(desk, "2026-12-23", 111) is None
    assert "ruxsat berildi" in desk.staff[0] and "ruxsat berilmadi" in desk.staff[1] and len(desk.staff) == 2
    assert len(desk.owner) == 2 and all("iltimos" not in t.lower() for t in desk.staff + desk.owner)
    assert await ask(desk, "Bugun ishga bormayman", at=NOW + timedelta(days=12)) == lr.APPROVED  # yangi oy


async def test_illness_over_limit_goes_to_owner(desk):
    await ask(desk, "Bugun ishga bormayman")
    assert await ask(desk, "Mazam yoʻq, bugun ishga bormayman", at=NOW + timedelta(days=1)) == lr.PENDING
    assert len(desk.staff) == 1 and "siz bering" in desk.owner[-1]


async def test_unreachable_employee_and_old_message_stay_open(desk):
    desk.reachable = False
    assert await ask(desk, "Bugun uydan ishlasam boʻladimi") == lr.PENDING
    assert "yoza olmadi" in desk.owner[0]
    desk.reachable = True
    late = NOW + timedelta(days=1)
    assert await ask(desk, "Bugun ishga bormayman", at=late, now=late + timedelta(hours=3)) == lr.PENDING
    assert desk.staff == [] and await stored(desk) == [lr.PENDING, lr.PENDING]


async def test_owner_reply_overrides_but_plain_talk_does_not(desk):
    await ask(desk, "Bugun ishga bormayman", mid=5)
    assert await lr.decide(desk, telegram_id=111, text="yoʻq", sent_at=NOW) is None
    assert await stored(desk) == [lr.APPROVED]
    assert await lr.decide(desk, telegram_id=111, text="yoʻq", sent_at=NOW, reply_to=5) == lr.DENIED
    assert await stored(desk) == [lr.DENIED] and await pc.get(desk, "2026-12-22", 111) is None


async def test_two_requests_at_once_share_one_allowance(desk):
    got = await asyncio.gather(ask(desk, "Bugun ishga bormayman"), ask(desk, "Ertaga ishga bormayman", mid=2))
    assert sorted(got) == [lr.APPROVED, lr.DENIED]
    assert "22.12 kuni" in desk.staff[0] and "23.12 kuni" in desk.staff[1]


async def test_owner_answer_during_send_is_kept(desk):
    request = await lr.record(desk, telegram_id=111, text="Bugun ishga bormayman", message_id=1, sent_at=NOW)
    loop = asyncio.get_running_loop()

    def slow_send(_tg, _text):
        asyncio.run_coroutine_threadsafe(
            lr.decide(desk, telegram_id=111, text="yoʻq", sent_at=NOW, reply_to=1), loop).result(5)
        return True

    got = await policy.answer(desk, RAYXON, request, "", NOW, to_employee=slow_send, to_owner=lambda _t: True)
    assert got == lr.DENIED and await stored(desk) == [lr.DENIED]


async def test_limit_and_switch_from_env(desk, monkeypatch):
    monkeypatch.setenv("ATTENDANCE_LEAVE_LIMIT_REMOTE", "0")
    assert await ask(desk, "Bugun uydan ishlasam boʻladimi") == lr.DENIED
    monkeypatch.setenv("ATTENDANCE_LEAVE_AUTO", "0")
    assert await ask(desk, "Darsdan chiqib boraman") == lr.PENDING
    assert len(desk.staff) == 1
