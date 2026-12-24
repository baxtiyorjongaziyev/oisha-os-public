import datetime as dt
import sqlite3

import pytest

from src.services.core.team_negotiation import DeadlineNegotiator, classify_reply, parse_date

TZ = dt.timezone(dt.timedelta(hours=5))
TUE = dt.datetime(2026, 12, 1, 12, 0, tzinfo=TZ)  # seshanba
FRI = dt.date(2026, 12, 4)


class FakeDB:
    def __init__(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.execute("CREATE TABLE tasks (id INTEGER PRIMARY KEY, deadline TEXT, "
                          "assigned_to INTEGER, status TEXT DEFAULT 'Pending')")
        self.conn.execute("INSERT INTO tasks (id, deadline, assigned_to) VALUES (7, NULL, 11)")

    async def execute(self, q, p=None):
        # Production DatabasePool kabi SmartRow qaytaradi (tuple() ustun nomlarini beradi!)
        from src.database_pool import SmartRow

        cur = self.conn.execute(q, p or [])
        cols = [d[0] for d in cur.description] if cur.description else []
        return [SmartRow(r, cols) for r in cur.fetchall()]

    async def commit(self):
        self.conn.commit()


class Clock:
    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now


def make(now=TUE, owner_fail=0):
    group, owner = [], []
    fails = {"n": owner_fail}

    async def g(t):
        group.append(t)

    async def o(t):
        if fails["n"] > 0:
            fails["n"] -= 1
            raise RuntimeError("telegram down")
        owner.append(t)

    clock = Clock(now)
    db = FakeDB()
    return DeadlineNegotiator(db, g, o, now_fn=clock), group, owner, clock, db


async def _propose(n):
    return await n.propose(title="Logo eskizi", assignee_id=11, assignee_name="Ali",
                           deadline=FRI, task_id=7)


def test_parse_and_classify():
    today = TUE.date()
    assert parse_date("dushanbaga", today) == dt.date(2026, 12, 7)
    assert parse_date("yakshanba", today) == dt.date(2026, 12, 6)
    assert parse_date("ertaga", today) == dt.date(2026, 12, 2)
    assert parse_date("3 kun", today) == dt.date(2026, 12, 4)
    assert parse_date("15.12", today) == dt.date(2026, 12, 15)
    from src.database_pool import SmartRow
    from src.services.core.team_negotiation.negotiator import row_values

    assert row_values(SmartRow((5, "x"), ["a", "b"]), 2) == (5, "x")
    assert classify_reply("Xo‘p", today) == ("accept", None)
    assert classify_reply("yo‘q, bandman", today)[0] == "decline"
    assert classify_reply("band", today)[0] == "decline"
    assert classify_reply("salom", today)[0] == "unknown"


@pytest.mark.asyncio
async def test_accept_updates_task_deadline():
    n, group, owner, _, db = make()
    await _propose(n)
    assert "juma (04.12)" in group[0]
    assert await n.handle_reply(11, "ha") == "accepted"
    assert db.conn.execute("SELECT deadline FROM tasks WHERE id=7").fetchone()[0] == "2026-12-04"
    assert owner == []


@pytest.mark.asyncio
async def test_small_counter_auto_accepted():
    n, group, owner, _, db = make()
    await _propose(n)
    assert await n.handle_reply(11, "dushanba bo‘ladimi?") == "accepted"
    assert db.conn.execute("SELECT deadline FROM tasks WHERE id=7").fetchone()[0] == "2026-12-07"
    assert owner == []


@pytest.mark.asyncio
async def test_big_counter_and_decline_escalate():
    n, _, owner, _, db = make()
    db.conn.execute("INSERT INTO tasks (id, deadline, assigned_to) VALUES (8, NULL, 11)")
    await _propose(n)
    assert await n.handle_reply(11, "20.12") == "escalated"
    assert "Qaror sizda" in owner[0]
    await n.propose(title="Banner", assignee_id=11, assignee_name="Ali", deadline=FRI, task_id=8)
    assert await n.handle_reply(11, "yoʻq") == "escalated"
    assert len(owner) == 2


@pytest.mark.asyncio
async def test_unknown_or_no_open_is_ignored():
    n, group, _, _, _ = make()
    assert await n.handle_reply(11, "ha") is None
    await _propose(n)
    assert await n.handle_reply(11, "rahmat") is None
    assert len(group) == 1


@pytest.mark.asyncio
async def test_reminder_then_escalation():
    n, group, owner, clock, _ = make()
    await _propose(n)
    clock.now = TUE + dt.timedelta(hours=1)
    assert (await n.tick())["reminded"] == 0
    clock.now = TUE + dt.timedelta(hours=5)
    assert (await n.tick())["reminded"] == 1
    assert "kutyapman" in group[-1]
    clock.now = TUE + dt.timedelta(hours=10)
    assert (await n.tick())["escalated"] == 1
    assert owner and "javob boʻlmadi" in owner[0]


@pytest.mark.asyncio
async def test_quiet_hours_queue_then_send():
    n, group, _, clock, _ = make(now=TUE.replace(hour=23, minute=30))
    await _propose(n)
    assert group == []
    assert (await n.tick())["sent"] == 0
    clock.now = TUE.replace(hour=9) + dt.timedelta(days=1)
    assert (await n.tick())["sent"] == 1
    assert len(group) == 1 and group[0].startswith("Ali, «Logo eskizi»")
    assert await n.handle_reply(11, "ok") == "accepted"


# --- Telegram ulanishi -------------------------------------------------------
from types import SimpleNamespace as NS

from src.handlers.team_negotiation_reply import try_handle_reply
from src.schedulers.team_negotiation_scheduler import max_task_id, propose_new_tasks

GROUP = -100500


OISHA_ID = 777


def _msg(text, uid=11, chat=GROUP, reply_bot=False, is_bot=False, reply_bot_id=OISHA_ID):
    reply = NS(from_user=NS(id=reply_bot_id, is_bot=True)) if reply_bot else None
    return NS(text=text, chat=NS(id=chat), from_user=NS(id=uid, is_bot=is_bot),
              reply_to_message=reply, bot=NS(id=OISHA_ID))


@pytest.mark.asyncio
async def test_reply_router_filters():
    n, group, _, _, _ = make()
    await _propose(n)
    assert not await try_handle_reply(_msg("ha", chat=-1), n, GROUP)       # boshqa chat
    assert not await try_handle_reply(_msg("ha", is_bot=True), n, GROUP)   # bot
    assert not await try_handle_reply(_msg("ha", uid=99), n, GROUP)        # boshqa aʼzo
    long_text = "ha " + "juda uzun gap " * 5
    assert not await try_handle_reply(_msg(long_text), n, GROUP)           # uzun, reply emas
    assert not await try_handle_reply(_msg(long_text, reply_bot=True, reply_bot_id=999), n, GROUP)  # boshqa bot
    assert await try_handle_reply(_msg(long_text, reply_bot=True), n, GROUP)
    assert "Kelishildi" in group[-1]


@pytest.mark.asyncio
async def test_new_tasks_trigger_proposals_only_after_baseline():
    n, group, _, _, db = make()
    db.conn.execute("DROP TABLE tasks")
    db.conn.execute("CREATE TABLE tasks (id INTEGER PRIMARY KEY, title TEXT, assigned_to INTEGER, "
                    "deadline TEXT, status TEXT DEFAULT 'Pending')")
    db.conn.execute("CREATE TABLE jamoa_xabarlar (id INTEGER PRIMARY KEY, user_id INTEGER, user_name TEXT)")
    db.conn.execute("INSERT INTO jamoa_xabarlar (user_id, user_name) VALUES (11, 'Ali')")
    db.conn.execute("INSERT INTO tasks (title, assigned_to, deadline) VALUES ('Eski', 11, '2026-12-04')")
    base = await max_task_id(db)
    db.conn.execute("INSERT INTO tasks (title, assigned_to, deadline) VALUES ('Logo', 11, '2026-12-04 18:00')")
    db.conn.execute("INSERT INTO tasks (title, assigned_to, deadline) VALUES ('Egasiz', NULL, '2026-12-04')")
    db.conn.execute("INSERT INTO tasks (title, assigned_to, deadline) VALUES ('Oʻtgan', 11, '2026-11-01')")
    last = await propose_new_tasks(n, db, base, TUE.date())
    assert last == base + 3
    assert len(group) == 1 and group[0].startswith("Ali, «Logo»")
    assert await propose_new_tasks(n, db, last, TUE.date()) == last
    assert len(group) == 1


@pytest.mark.asyncio
async def test_one_open_question_per_member():
    n, group, _, _, db = make()
    db.conn.execute("INSERT INTO tasks (id, deadline, assigned_to) VALUES (8, NULL, 11)")
    await _propose(n)
    await n.propose(title="Banner", assignee_id=11, assignee_name="Ali",
                    deadline=FRI, task_id=8)
    assert len(group) == 1  # ikkinchisi navbatda
    assert await n.handle_reply(11, "ha") == "accepted"
    assert "Logo eskizi" in group[-1]  # javob birinchi vazifaga tegishli
    await n.tick()
    assert "«Banner»" in group[-1]  # endi ikkinchisi soʻraladi
    assert await n.handle_reply(11, "ha") == "accepted"
    assert db.conn.execute("SELECT deadline FROM tasks WHERE id=8").fetchone()[0] == "2026-12-04"


@pytest.mark.asyncio
async def test_time_of_day_preserved():
    n, _, _, _, db = make()
    await n.propose(title="Logo", assignee_id=11, assignee_name="Ali", deadline=FRI,
                    task_id=7, deadline_time=" 18:00")
    assert await n.handle_reply(11, "ha") == "accepted"
    assert db.conn.execute("SELECT deadline FROM tasks WHERE id=7").fetchone()[0] == "2026-12-04 18:00"


@pytest.mark.asyncio
async def test_night_reply_queued_until_morning():
    n, group, owner, clock, _ = make()
    await _propose(n)
    clock.now = TUE.replace(hour=23, minute=40)
    assert await n.handle_reply(11, "yoq") == "escalated"
    assert len(group) == 1 and owner == []  # tunda hech narsa yuborilmadi
    clock.now = TUE.replace(hour=8) + dt.timedelta(days=1)
    assert (await n.tick())["outbox"] == 2
    assert "yetkazaman" in group[-1] and "Qaror sizda" in owner[0]


@pytest.mark.asyncio
async def test_owner_escalation_retried_after_failure():
    n, _, owner, clock, _ = make(owner_fail=1)
    await _propose(n)
    assert await n.handle_reply(11, "band") == "escalated"
    assert owner == []
    clock.now = TUE + dt.timedelta(minutes=10)
    assert (await n.tick())["outbox"] == 1
    assert owner and "Qaror sizda" in owner[0]


def test_disabled_without_hamroh(monkeypatch):
    from src.schedulers import team_negotiation_scheduler as sch
    from src.services.core.jamoa_ritm import config as cfg

    monkeypatch.setenv("TEAM_NEGOTIATION_ENABLED", "1")
    monkeypatch.setattr(cfg, "load_config", lambda: type("C", (), {"hamroh_active": False})())
    assert sch.is_enabled() is False
    monkeypatch.setattr(cfg, "load_config", lambda: type("C", (), {"hamroh_active": True})())
    assert sch.is_enabled() is True


@pytest.mark.asyncio
async def test_propose_is_idempotent_per_task():
    n, group, _, _, db = make()
    a = await _propose(n)
    b = await _propose(n)
    assert a == b and len(group) == 1
    assert db.conn.execute("SELECT COUNT(*) FROM agent_handoffs").fetchone()[0] == 1


@pytest.mark.asyncio
async def test_closed_or_reassigned_task_cancels_negotiation():
    n, group, owner, clock, db = make()
    await _propose(n)
    db.conn.execute("UPDATE tasks SET status='Completed' WHERE id=7")
    clock.now = TUE + dt.timedelta(hours=5)
    await n.tick()
    assert len(group) == 1 and owner == []  # eslatma ham, koʻtarish ham yoʻq
    assert await n.handle_reply(11, "ha") is None


@pytest.mark.asyncio
async def test_non_numeric_assignee_does_not_block_scan():
    n, group, _, _, db = make()
    db.conn.execute("DROP TABLE tasks")
    db.conn.execute("CREATE TABLE tasks (id INTEGER PRIMARY KEY, title TEXT, assigned_to, "
                    "deadline TEXT, status TEXT DEFAULT 'Pending')")
    db.conn.execute("CREATE TABLE jamoa_xabarlar (id INTEGER PRIMARY KEY, user_id INTEGER, user_name TEXT)")
    db.conn.execute("INSERT INTO tasks (title, assigned_to, deadline) VALUES ('Ism', 'Ali', '2026-12-04')")
    db.conn.execute("INSERT INTO tasks (title, assigned_to, deadline) VALUES ('Logo', 11, '2026-12-04')")
    assert await propose_new_tasks(n, db, 0, TUE.date()) == 2
    assert len(group) == 1 and "«Logo»" in group[0]


@pytest.mark.asyncio
async def test_auto_counter_requires_matching_reply_and_preserves_time(monkeypatch):
    monkeypatch.setenv("OISHA_INTERNAL_NEGOTIATION", "1")
    n, group, owner, clock, db = make()
    await db.execute("UPDATE tasks SET deadline='2026-12-04 18:00'")
    hid = await n.propose(title="Synthetic", assignee_id=11, assignee_name="Demo",
                          deadline=FRI, task_id=7, deadline_time=" 18:00")
    assert group[0].startswith(f"[M{hid}.0]")
    assert await n.handle_reply(11, "ha") is None
    assert await n.handle_reply(11, "yoʻq", reference=f"[M{hid}.0") is None
    assert await n.handle_reply(11, "yoʻq", reference=f"[M{hid}.0]") == "counter"
    assert await n.handle_reply(11, "ha", reference=f"[M{hid}.0]") is None
    assert await n.handle_reply(11, "ha", reference=f"[M{hid}.1]") == "accepted"
    assert db.conn.execute("SELECT deadline FROM tasks").fetchone()[0] == "2026-12-07 18:00"
    assert not owner


@pytest.mark.asyncio
async def test_auto_no_silent_consent_or_owner_approval(monkeypatch):
    monkeypatch.setenv("OISHA_INTERNAL_NEGOTIATION", "1")
    n, group, owner, clock, db = make()
    await db.execute("UPDATE tasks SET deadline='2026-12-04'")
    await _propose(n)
    clock.now += dt.timedelta(hours=4)
    await n.tick()
    clock.now += dt.timedelta(hours=4)
    await n.tick()
    assert db.conn.execute("SELECT status FROM agent_handoffs").fetchone()[0] == "cancelled"
    assert db.conn.execute("SELECT deadline FROM tasks").fetchone()[0] == "2026-12-04"
    assert not owner
