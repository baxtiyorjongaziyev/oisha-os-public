"""Synthetic staff, curriculum and clock. All writes stay in a temporary DB."""
import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from functools import partial
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from src.handlers import academy_exam as handler
from src.services.core import academy_exam as exam
from src.services.core.crm.staff_changes import record_hire, record_leave


@pytest.fixture
def school(tmp_path, monkeypatch):
    path = str(tmp_path / "dialer.db")
    for uid in (1001, 1002):
        record_hire(path, slug=f"synthetic{uid}", name="Synthetic", role="seller",
                    title="Fixture", tg_user_id=uid)
    state = SimpleNamespace(path=path, ask=partial(exam.practice, path=path), now=1_800_000_000, day=1)
    module = SimpleNamespace(
        released_day=lambda: state.day,
        lesson=lambda day: SimpleNamespace(
            day=day, title=f"Lesson{day}", question="Question?", choices=("A", "B", "C"),
            correct=2, why="Explanation", exercise="Exercise",
        ),
    )
    monkeypatch.setitem(sys.modules, "src.services.core.academy_program", module)
    monkeypatch.setattr(exam, "time", SimpleNamespace(time=lambda: state.now))
    return state


def test_release_gate_and_progress(school):
    ask = partial(school.ask, 1001)
    school.day = 0
    assert "09:00" in ask(1, "/imtihon")
    school.day = 1
    assert "0/1" in ask(2, "/academy")
    assert "Lesson1" in ask(3, "/imtihon")
    assert "Lesson1" in ask(4, "/imtihon")
    assert "Explanation" in ask(5, "/javob 2")
    assert "1/1" in ask(6, "/imtihon")
    assert "0/1" in school.ask(1002, 1, "/academy")
    school.day = 2
    assert "Lesson2" in ask(7, "/imtihon")
    assert ask(5, "/javob 2") is None
    assert "1/2" in ask(8, "/academy")


def test_reteach_failed_lesson_after_24h(school):
    ask = partial(school.ask, 1001)
    assert "Lesson1" in ask(1, "/imtihon")
    assert exam.ANSWER_HELP == ask(2, "/javob 0")
    assert exam.ANSWER_HELP == ask(3, "/javob 1 extra")
    result = ask(4, "/javob 3")
    assert all(token in result for token in ("2. B", "Explanation", "Exercise"))
    assert "Lesson1" not in ask(5, "/imtihon")
    school.day = 2
    assert "Lesson2" in ask(6, "/imtihon")
    ask(7, "/javob 2")
    school.now += 86399
    assert "1/2" in ask(8, "/imtihon")
    school.now += 1
    assert "Takrorlash" in ask(9, "/imtihon")
    assert "Lesson1" in ask(10, "/imtihon")
    ask(11, "/javob 2")
    assert "2/2" in ask(12, "/academy")


def test_concurrent_answer_delivery_records_one_attempt(school):
    ask = partial(school.ask, 1001)
    ask(1, "/imtihon")
    with ThreadPoolExecutor(4) as pool:
        responses = list(pool.map(lambda _: ask(2, "/javob 2"), range(4)))
    assert sum(bool(r) for r in responses) == 1
    assert "/imtihon" in ask(3, "/javob 3")
    with closing(sqlite3.connect(school.path)) as db:
        assert db.execute("SELECT choice,correct FROM academy_attempts").fetchall() == [(2, 1)]


def test_recheck_active_telegram_id_before_every_action(school):
    assert school.ask(9090, 1, "/imtihon") is None
    assert "Lesson1" in school.ask(1001, 1, "/imtihon")
    record_leave(school.path, slug="synthetic1001", name="Synthetic", tg_user_id=1001)
    assert school.ask(1001, 2, "/javob 2") is None
    assert school.ask(1001, 3, "/academy") is None


@pytest.mark.asyncio
async def test_private_command_filter_and_answer(school, monkeypatch):
    monkeypatch.setattr(handler, "practice", school.ask)
    dp = Mock()
    handler.register_academy_exam_handlers(dp)
    handle, matches = dp.message.register.call_args.args
    msg = SimpleNamespace(chat=SimpleNamespace(type="private", id=1001),
                          from_user=SimpleNamespace(id=1001, is_bot=False),
                          text="/IMTIHON", message_id=3, answer=AsyncMock())
    assert matches(msg)
    await handle(msg)
    assert "Lesson1" in msg.answer.await_args.args[0]
    msg.chat.type = "group"
    assert not matches(msg)
    msg.chat.type = "private"
    msg.chat.id = 1002
    assert not matches(msg)
    msg.chat.id = 1001
    msg.from_user.is_bot = True
    assert not matches(msg)
    msg.from_user.is_bot = False
    for text in ("1", None, "/academy2", "/javoblar", "/imtihon@another_bot"):
        msg.text = text
        assert not matches(msg)
    msg.text = "/javob 2"
    msg.forward_origin = object()
    assert not matches(msg)
    msg.forward_origin = None
    msg.business_connection_id = "fixture"
    assert not matches(msg)
