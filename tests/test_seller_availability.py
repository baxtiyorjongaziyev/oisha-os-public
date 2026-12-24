"""Sotuvchi hozir yangi lid ola oladimi: dam olish vaqti, dars va davomat."""
import sqlite3
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.services.core.leads import owner_claim, ready_leads
from src.services.core.leads import seller_availability as s

MON, TUE, WED, FRI, SUN = 21, 22, 23, 25, 27  # 2026-yil dekabr


def at(day, hour, minute=0):
    return datetime(2026, 12, day, hour, minute)


@pytest.fixture
def office(monkeypatch):
    s._asked.clear()
    mock = AsyncMock(return_value=True)
    monkeypatch.setattr(ready_leads, "in_office", mock)
    return mock


@pytest.mark.parametrize("now, blocked", [
    (at(WED, 0), True), (at(WED, 23, 59), True), (at(FRI, 10, 59), False), (at(FRI, 11), True),
    (at(FRI, 13, 59), True), (at(FRI, 14), False), (at(SUN, 12), False), (at(MON, 12), False),
])
async def test_omeganzerin_days(office, now, blocked):
    assert (await s.refusal(None, "omeganzerin", 1, 42, now) == s.BLOCKED) is blocked
    assert ("@OmeganzerinJonbranding" in s.mentions(now)) is not blocked
    assert "@teta_yordamchi" in s.mentions(now)


# Dushanba darsi 11:00–13:50, demak savol oraligʻi 10:00–14:50.
@pytest.mark.parametrize("now, near", [
    (at(MON, 9, 59), False), (at(MON, 10), True), (at(MON, 12), True),
    (at(MON, 14, 49), True), (at(MON, 14, 50), False), (at(TUE, 12), False),
])
def test_class_window_has_one_hour_margins(now, near):
    assert s.near_class("tetamura", now) is near


async def test_class_time_asks_then_gives_when_at_work(office):
    assert await s.refusal(None, "tetamura", 1, 42, at(MON, 12)) == s.ASK_CLASS
    assert await s.refusal(None, "tetamura", 1, 43, at(MON, 12)) == s.ASK_CLASS  # har bir lid alohida
    assert await s.refusal(None, "tetamura", 1, 42, at(MON, 12)) is None


async def test_question_expires(office, monkeypatch):
    clock = MagicMock(return_value=1000.0)
    monkeypatch.setattr(s.time, "monotonic", clock)
    assert await s.refusal(None, "tetamura", 1, 42, at(MON, 12)) == s.ASK_CLASS
    clock.return_value += s.CONFIRM_SEC + 1
    assert await s.refusal(None, "tetamura", 1, 42, at(MON, 12)) == s.ASK_CLASS


async def test_attendance_decides_even_when_schedule_changed(office):
    office.return_value = False  # seshanba dars yoʻq, lekin imtihonda boʻlishi mumkin
    for now in (at(TUE, 12), at(MON, 12), at(MON, 12)):
        assert await s.refusal(None, "tetamura", 1, 42, now) == s.NOT_IN_OFFICE
    office.return_value = True
    assert await s.refusal(None, "tetamura", 1, 42, at(TUE, 12)) is None


async def test_sigmona_rules_unchanged(office):
    office.return_value = False
    assert await s.refusal(None, "sigmona", 2, 42, at(MON, 12)) is None
    office.assert_not_awaited()


def test_popup_texts_fit_telegram_limit():
    assert all(len(t) <= 200 for t in (s.BLOCKED, s.NOT_IN_OFFICE, s.ASK_CLASS))


async def test_refused_click_leaves_facebook_lead_open(monkeypatch):
    conn = sqlite3.connect(":memory:")
    pool = SimpleNamespace(
        execute=AsyncMock(side_effect=lambda q, p=None: conn.execute(q, p or []).fetchall()), commit=AsyncMock())
    monkeypatch.setattr(owner_claim.team_roster, "find_staff",
                        lambda _: SimpleNamespace(role="seller", slug="omeganzerin"))
    monkeypatch.setattr(owner_claim, "get_local_now", lambda: at(WED, 12))
    crm = AsyncMock()
    keyboard = {"inline_keyboard": [[owner_claim.facebook_button(42)]]}
    text = await owner_claim.take(pool, crm, 42, 1, owner_claim.SALES_GROUP_ID, 7, facebook=keyboard)
    assert text == s.BLOCKED
    pool.execute.assert_not_awaited()
    crm.write.assert_not_awaited()


async def test_auto_assignment_skips_blocked_seller(monkeypatch):
    from src.services.core.leads import assignment

    assigner = assignment.LeadAssigner(None, None)
    monkeypatch.setattr(assigner, "on_duty", AsyncMock(return_value=[
        {"employee_id": 1, "name": "Omeganzerin"}, {"employee_id": 2, "name": "Sigmona"}]))
    monkeypatch.setattr(assigner, "_load_today", AsyncMock(return_value=0))
    monkeypatch.setattr(assignment, "get_local_now", lambda: at(FRI, 12))
    assert (await assigner.pick(assignment.NEW))["name"] == "Sigmona"
    monkeypatch.setattr(assignment, "get_local_now", lambda: at(FRI, 15))
    assert (await assigner.pick(assignment.NEW))["name"] == "Omeganzerin"
