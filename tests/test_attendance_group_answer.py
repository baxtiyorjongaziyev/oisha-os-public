"""Guruhda "kim keldi?" savoli: javob davomat bazasidan, toʻliq roʻyxat faqat rahbarga."""
from datetime import datetime, timedelta, timezone

import pytest

from src.services.core.attendance import bot_flow, group_answer, presence_chat as pc
from src.services.core.attendance.service import Actor, AttendanceService
from src.services.core.jamoa_ritm.brain import _sanitize_hamroh_reply
from src.services.core.jamoa_ritm.store import JamoaStore
from src.handlers.jamoa_hamroh import HamrohService
from tests.test_attendance_bot_flow import db  # noqa: F401
from tests.test_jamoa_ritm import FakeDB, make_brain, make_cfg, make_message

OWNER, SIGMONA, TETAMURA = 1, 777, 778
NOW = datetime(2026, 10, 22, 10, 40, tzinfo=timezone(timedelta(hours=5)))


@pytest.fixture
async def team(db, monkeypatch):  # noqa: F811
    monkeypatch.setattr(bot_flow, "_is_owner", lambda tg: tg is not None and int(tg) == OWNER)
    for tg, name in ((SIGMONA, "Sigmona Sigmayeva"), (TETAMURA, "Tetamura Tetaborova")):
        req = await bot_flow.request_link(db, tg, name)
        await bot_flow.decide(db, actor="1", data=f"{bot_flow.CB_APPROVE}{req['id']}")
    svc = AttendanceService(db, clock=lambda: NOW - timedelta(minutes=50))
    await svc.auto_punch(Actor(1, "Sigmona Sigmayeva", str(SIGMONA)), "check_in", "group-answer-0001", "telegram_live_location")
    await pc.init_table(db)
    await db.execute(
        "INSERT INTO attendance_presence_chat (day, telegram_id, status, last_ask_at) VALUES (?, ?, ?, 0)",
        ["2026-10-22", TETAMURA, pc.SICK])
    return db


@pytest.mark.parametrize("text", [
    "kim keldi?", "Bugun kimlar ofisda?", "kim kechikdi", "Ким келмади?", "Sigmona keldimi?", "davomatni koʻrsat",
    "hamma ishga keldimi", "Tetamura kech qoldimi?", "mijozlar emas, davomat boʻyicha soʻrayapman",
])
def test_attendance_questions_are_recognised(text):
    assert group_answer.about(text)


@pytest.mark.parametrize("text", [
    "", "mijozdan javob keldimi?", "yangi lid keldimi", "toʻlov keldimi?", "loyiha kechikyapti", "logo qachon tayyor?",
])
def test_other_questions_are_not(text):
    assert not group_answer.about(text)


async def test_owner_gets_everyone_without_health_reason(team):
    text = await group_answer.block("kim keldi?", OWNER, db=team, now=NOW)
    assert text.startswith("[DAVOMAT") and "2026-10-22, soat 10:40" in text
    assert "Sigmona Sigmayeva — keldi 09:50, hali ishda" in text
    assert "Tetamura Tetaborova — kelmagan (bugun kelmayman dedi)" in text
    assert "kasal" not in text
    assert "kasalman" in await bot_flow.today_text(team, NOW.date())  # rahbarning shaxsiy hisoboti oʻzgarmadi


async def test_member_gets_only_own_mark(team):
    text = await group_answer.block("kim keldi?", SIGMONA, db=team, now=NOW)
    assert "Sigmona Sigmayeva — keldi 09:50" in text and "Tetamura" not in text
    stranger = await group_answer.block("kim keldi?", 999, db=team, now=NOW)
    assert "/ulanish" in stranger and "Sigmona" not in stranger and "Tetamura" not in stranger


async def test_unrelated_question_reads_nothing():
    assert await group_answer.block("logo qachon tayyor?", OWNER, db=None, now=NOW) == ""


async def test_broken_database_is_said_openly():
    class Broken:
        async def execute(self, *_a):
            raise RuntimeError("db")

    assert "oʻqib boʻlmadi" in await group_answer.block("kim keldi?", OWNER, db=Broken(), now=NOW)


async def test_hamroh_answers_from_the_attendance_block(team):
    calls: list = []

    async def attendance(question, asker_id):
        return await group_answer.block(question, asker_id, db=team, now=NOW)

    service = HamrohService(make_cfg(), JamoaStore(FakeDB()), make_brain("Sigmona 09:50 da keldi.", calls),
                            quiet_check=lambda: False, attendance_fn=attendance)
    question, replies = make_message("@jonairobot kim keldi?")
    question.from_user.id = OWNER
    await service.respond(question)
    assert replies == ["Sigmona 09:50 da keldi."] and "Sigmona Sigmayeva — keldi 09:50" in str(calls)


async def test_hamroh_still_answers_when_attendance_fails():
    async def attendance(*_a):
        raise RuntimeError("x")

    service = HamrohService(make_cfg(), JamoaStore(FakeDB()), make_brain("Javob."), quiet_check=lambda: False,
                            attendance_fn=attendance)
    question, replies = make_message("@jonairobot kim keldi?")
    await service.respond(question)
    assert replies == ["Javob."]


def test_block_header_never_leaks_into_the_group():
    assert _sanitize_hamroh_reply("Hamma keldi.\n[DAVOMAT — manba: baza]\n- Sigmona") == "Hamma keldi."
