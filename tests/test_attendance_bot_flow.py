"""Davomat Telegram oqimi: ulanish so'rovi, owner tasdig'i, keldi/ketdi xabari, hisobotlar."""
import sqlite3
from datetime import date, datetime, timedelta, timezone

import pytest

from src.services.core.attendance import admin, bot_flow
from src.services.core.attendance.notifier import format_event
from src.services.core.attendance.schema import init_attendance_tables
from src.services.core.attendance.service import Actor, AttendanceError, AttendanceService

LAT, LON = 40.4710, 71.7240
TZ5 = timezone(timedelta(hours=5))


class SqliteDb:
    def __init__(self):
        self.conn = sqlite3.connect(":memory:", check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("CREATE TABLE employees (id INTEGER PRIMARY KEY AUTOINCREMENT, telegram_id INTEGER UNIQUE,"
                          " name TEXT NOT NULL, role TEXT NOT NULL, is_active INTEGER DEFAULT 1)")

    async def execute(self, q, p=None):
        return self.conn.execute(q, p or []).fetchall()

    async def commit(self):
        self.conn.commit()

    async def rollback(self):
        self.conn.rollback()


class EventNotifier:
    def __init__(self):
        self.events, self.reviews = [], []

    async def notify_review(self, text):
        self.reviews.append(text)
        return True

    async def notify_event(self, text):
        self.events.append(text)
        return True


@pytest.fixture
async def db():
    d = SqliteDb()
    await init_attendance_tables(d)
    await admin.configure_office(d, actor="owner", name="Ofis", latitude=LAT, longitude=LON,
                                 radius_m=100, max_accuracy_m=50)
    return d


async def test_link_request_approve_creates_employee(db):
    req = await bot_flow.request_link(db, 777, "Sigmona Sigmayeva")
    text, tg = await bot_flow.decide(db, actor="1", data=f"{bot_flow.CB_APPROVE}{req['id']}")
    assert tg == 777 and "ulandi" in text
    row = db.conn.execute("SELECT name, telegram_id FROM employees").fetchone()
    assert tuple(row) == ("Sigmona Sigmayeva", 777)


async def test_link_reject(db):
    req = await bot_flow.request_link(db, 778, "Begona")
    text, tg = await bot_flow.decide(db, actor="1", data=f"{bot_flow.CB_REJECT}{req['id']}")
    assert "rad" in text and db.conn.execute("SELECT COUNT(*) FROM employees").fetchone()[0] == 0


async def test_double_decision_is_rejected(db):
    req = await bot_flow.request_link(db, 779, "Tetamura Tetaborova")
    await bot_flow.decide(db, actor="1", data=f"{bot_flow.CB_APPROVE}{req['id']}")
    with pytest.raises(AttendanceError):
        await bot_flow.decide(db, actor="1", data=f"{bot_flow.CB_APPROVE}{req['id']}")


async def test_already_linked_cannot_request_again(db):
    req = await bot_flow.request_link(db, 780, "Omeganzerin Omegayodova")
    await bot_flow.decide(db, actor="1", data=f"{bot_flow.CB_APPROVE}{req['id']}")
    with pytest.raises(AttendanceError) as e:
        await bot_flow.request_link(db, 780, "Omeganzerin")
    assert "ulangansiz" in bot_flow.error_text(e.value)


def test_owner_buttons_shape():
    kb = bot_flow.owner_buttons(5)["inline_keyboard"][0]
    assert [b["callback_data"] for b in kb] == ["att_link:ok:5", "att_link:no:5"]


def test_format_event():
    assert format_event("Sigmona", "check_in", "09:58", 0, 0) == "✅ Sigmona keldi — 09:58 (vaqtida)"
    assert format_event("Omegan", "check_in", "10:17", 17, 0) == "⏰ Omegan keldi — 10:17 (17 daq kech)"
    assert format_event("Tetamura", "check_out", "19:05", 0, 0) == "👋 Tetamura ketdi — 19:05"


async def test_auto_punch_sends_event_and_today_report(db):
    req = await bot_flow.request_link(db, 777, "Sigmona Sigmayeva")
    await bot_flow.decide(db, actor="1", data=f"{bot_flow.CB_APPROVE}{req['id']}")
    notifier = EventNotifier()
    clock = lambda: datetime(2026, 10, 22, 10, 12, tzinfo=TZ5)  # noqa: E731
    svc = AttendanceService(db, clock=clock, notifier=notifier)
    await svc.auto_punch(Actor(1, "Sigmona Sigmayeva", "777"), "check_in", "auto-test-0001", "telegram_live_location")
    assert notifier.events == ["⏰ Sigmona Sigmayeva keldi — 10:12 (12 daq kech)"]
    text = await bot_flow.today_text(db, date(2026, 10, 22))
    assert "Sigmona Sigmayeva — keldi 10:12, 12 daq kech, hali ishda" in text


async def test_today_report_without_employees(db):
    assert "/ulanish" in await bot_flow.today_text(db, date(2026, 10, 22))


async def test_month_report(db):
    req = await bot_flow.request_link(db, 777, "Sigmona Sigmayeva")
    await bot_flow.decide(db, actor="1", data=f"{bot_flow.CB_APPROVE}{req['id']}")
    text = await bot_flow.month_text(db, date(2026, 10, 22))
    assert "Sigmona Sigmayeva" in text and "kun" in text


async def test_sunday_shows_day_off_and_respects_individual_schedules(db):
    for tg, name, wd, opt in [
        (701, "Baxtiyorjon", [1, 2, 3, 4, 5, 6], None),
        (702, "Alfatoy", [1, 2, 3, 4, 5, 6, 7], None),
        (703, "Kappanboy", [1, 2, 3, 4, 5, 6], [7]),
    ]:
        req = await bot_flow.request_link(db, tg, name)
        await bot_flow.decide(db, actor="1", data=f"{bot_flow.CB_APPROVE}{req['id']}")
        row = db.conn.execute("SELECT id FROM employees WHERE telegram_id = ?", [tg]).fetchone()
        await admin.set_schedule(
            db, actor="owner", employee_id=int(row["id"]), weekdays=wd,
            optional_weekdays=opt, valid_from="2026-10-01",
        )
    # Yakshanba (2026-11-22): Baxtiyorjon va Kappanboy (ixtiyoriy) dam oladi, Alfatoy ishlaydi
    text = await bot_flow.today_text(db, date(2026, 11, 22))
    assert "Baxtiyorjon — dam olish kuni" in text
    assert "Kappanboy — dam olish kuni" in text
    assert "Alfatoy — kelmagan" in text


async def test_approved_leave_shows_ruxsatli(db):
    req = await bot_flow.request_link(db, 704, "Sigmona")
    await bot_flow.decide(db, actor="1", data=f"{bot_flow.CB_APPROVE}{req['id']}")
    row = db.conn.execute("SELECT id FROM employees WHERE telegram_id = 704").fetchone()
    await admin.apply_correction(
        db, actor="owner", employee_id=int(row["id"]),
        work_date="2026-11-23", new_status="APPROVED_LEAVE", reason="Shaxsiy ruxsat",
    )
    text = await bot_flow.today_text(db, date(2026, 11, 23))
    assert "Sigmona — ruxsatli" in text
    assert "kelmagan" not in text


async def test_summary_scheduler_skips_when_nobody_scheduled_or_present(db):
    from src.schedulers.attendance_summary_scheduler import maybe_send_daily_summary

    req = await bot_flow.request_link(db, 705, "Baxtiyorjon")
    await bot_flow.decide(db, actor="1", data=f"{bot_flow.CB_APPROVE}{req['id']}")
    sent = []

    # Yakshanba (2026-11-22) — hamma Du–Sha grafikda, hech kim kelmagan
    assert await bot_flow.has_scheduled_or_present(db, date(2026, 11, 22)) is False
    assert await maybe_send_daily_summary(db, date(2026, 11, 22), sender=lambda t: sent.append(t) or True) is False
    assert sent == []

    # Dushanba (2026-11-23) — ish kuni, xabar yuboriladi
    assert await bot_flow.has_scheduled_or_present(db, date(2026, 11, 23)) is True
    assert await maybe_send_daily_summary(db, date(2026, 11, 23), sender=lambda t: sent.append(t) or True) is True
    assert len(sent) == 1 and "Baxtiyorjon — kelmagan" in sent[0]


@pytest.mark.asyncio
async def test_daily_summary_not_resent_after_restart(db, monkeypatch):
    from datetime import date

    from src.schedulers import attendance_summary_scheduler as sch

    async def yes(_db, _day):
        return True

    async def txt(_db, _day):
        return "x"

    monkeypatch.setattr(bot_flow, "has_scheduled_or_present", yes)
    monkeypatch.setattr(bot_flow, "today_text", txt)
    sent = []
    day = date(2026, 11, 23)
    await sch.maybe_send_daily_summary(db, day, sender=sent.append)
    assert await sch.maybe_send_daily_summary(db, day, sender=sent.append) is False
    assert len(sent) == 1


async def test_link_state_text_skips_name_prompt(db):
    """/ulanish: ulangan yoki soʻrovi kutilayotgan xodimdan ism qayta soʻralmaydi."""
    assert await bot_flow.link_state_text(db, 901) is None
    req = await bot_flow.request_link(db, 901, "Yangi Xodim")
    assert "kutmoqda" in await bot_flow.link_state_text(db, 901)
    await bot_flow.decide(db, actor="1", data=f"{bot_flow.CB_APPROVE}{req['id']}")
    assert "allaqachon" in await bot_flow.link_state_text(db, 901)


async def test_handle_link_bare_command_does_not_ask_linked_user(db, monkeypatch):
    import sys
    from types import SimpleNamespace

    from src.services.core.dispatcher import handlers_attendance as h

    monkeypatch.setitem(sys.modules, "src.database_pool", SimpleNamespace(db_pool=db))
    answers = []

    async def answer(text, **kw):
        answers.append(text)

    def msg(uid, text):
        return SimpleNamespace(chat=SimpleNamespace(type="private"), from_user=SimpleNamespace(id=uid, username=None),
                               text=text, answer=answer)

    await h.handle_link(msg(902, "/ulanish"))
    assert "Ism-familiyangizni" in answers[-1]  # yangi odam — ism soʻraladi
    req = await bot_flow.request_link(db, 902, "Yana Xodim")
    await h.handle_link(msg(902, "/ulanish"))
    assert "kutmoqda" in answers[-1]
    await bot_flow.decide(db, actor="1", data=f"{bot_flow.CB_APPROVE}{req['id']}")
    await h.handle_link(msg(902, "/ulanish"))
    assert "allaqachon" in answers[-1]


async def test_remote_staff_exempt_from_office_reports(db):
    from src.services.core.attendance import repo

    day = date(2026, 12, 17)
    insert = "INSERT INTO employees (name, telegram_id, role) VALUES (?, ?, 'designer')"
    db.conn.execute(insert, ("Remote example", 7100000009))
    assert not await bot_flow.has_scheduled_or_present(db, day)
    assert len(await repo.employees_active(db)) == 1
    db.conn.execute(insert, ("Office example", 723))
    for report in (bot_flow.today_text, bot_flow.month_text):
        text = await report(db, day)
        assert "Remote example" not in text
        assert "Office example" in text
