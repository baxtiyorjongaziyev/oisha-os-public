"""Xodimni ishga olish / ishdan boʻshatish (egasi, 2026-12-11)."""
from __future__ import annotations

import json
import sqlite3

import pytest

from src.services.core.crm import staff_changes
from src.services.core.crm import staff_lifecycle as lc
from src.services.core.crm.team_roster import find_staff, former_staff_tg_ids, get_active_staff

STANDUP = (
    "Soat 18:00. Quyidagi matnni aynan qaytar.\n\n"
    "Jamoa, bugun yakunlagan ishlaringizni yozing:\n\n"
    "1. Tetamura Tetaborova @teta_yordamchi\n"
    "2. Sigmona Sigmayeva @SigmonJonbranding\n"
    "3. Epsigul @jb_moliya\n"
    "4. Baxtiyorjon Gaziyev @baxtiyorjongaziyev"
)


class FakeDB:
    """Davomat uchun oddiy sqlite oʻrami (db_pool interfeysi)."""

    def __init__(self) -> None:
        self.conn = sqlite3.connect(":memory:")
        self.conn.execute("CREATE TABLE employees (id INTEGER PRIMARY KEY, telegram_id INTEGER, name TEXT,"
                          " is_active INTEGER DEFAULT 1)")
        self.conn.execute("CREATE TABLE attendance_audit_logs (actor, action, entity, entity_id, details, ip)")

    async def execute(self, sql, params=()):
        return self.conn.execute(sql, params).fetchall()

    async def commit(self):
        self.conn.commit()


@pytest.fixture()
def paths(tmp_path):
    db = str(tmp_path / "crm_dialer.db")
    jobs = tmp_path / "jobs.json"
    jobs.write_text(json.dumps({"jobs": [{"name": "kechki-sarhisob-18-00", "prompt": STANDUP}]}), encoding="utf-8")
    return db, str(jobs)


def _standup(jobs: str) -> str:
    return json.loads(open(jobs, encoding="utf-8").read())["jobs"][0]["prompt"]


def test_parse_hire_full_sentence():
    cmd = lc.parse_staff_command("Aziza Karimova ishga kirdi, lavozimi sotuv menejeri, @aziza_jb, +998 90 123 45 67")
    assert cmd.kind == "hire" and cmd.name == "Aziza Karimova"
    assert cmd.title == "sotuv menejeri" and cmd.tg_username == "@aziza_jb"
    assert cmd.phone == "+998901234567" and cmd.tg_user_id is None
    assert lc.role_from_title(cmd.title) == "seller"


def test_parse_hire_slash_command_with_id():
    cmd = lc.parse_staff_command("/ishga_ol Jasur Toirov | dizayner | id 123456789")
    assert (cmd.name, cmd.title, cmd.tg_user_id) == ("Jasur Toirov", "dizayner", 123456789)


@pytest.mark.parametrize("text", ["Kappanboy ishdan ketdi", "Kappanboy ishdan boʻshatildi", "/boshat Kappanboy",
                                  "Kappanboy ishdan bo'shatildi"])
def test_parse_fire_variants(text):
    cmd = lc.parse_staff_command(text)
    assert cmd.kind == "fire" and cmd.name == "Kappanboy"


@pytest.mark.parametrize("text", ["Tetamura ishga keldi", "bugun ishga kech qoldim", "salom"])
def test_parse_ignores_other_messages(text):
    assert lc.parse_staff_command(text) is None


async def test_hire_updates_roster_team_and_standup(paths):
    db, jobs = paths
    cmd = lc.parse_staff_command("Aziza Karimova ishga kirdi, lavozimi sotuv menejeri, @aziza_jb, id 555000111")
    result = await lc.apply_hire(cmd, actor="tg:1", db_path=db, jobs_path=jobs, attendance_db=FakeDB())
    assert result.ok and result.member.slug == "aziza"
    staff = {m.slug: m for m in get_active_staff(db_path=db)}
    assert staff["aziza"].role == "seller" and staff["aziza"].tg_user_id == 555000111
    assert find_staff("@aziza_jb", db_path=db).slug == "aziza"
    prompt = _standup(jobs)
    assert "4. Aziza Karimova @aziza_jb\n5. Baxtiyorjon Gaziyev" in prompt
    assert prompt.startswith("Soat 18:00.")


async def test_fire_marks_left_everywhere_and_keeps_records(paths):
    db, jobs = paths
    att = FakeDB()
    await att.execute("INSERT INTO employees (telegram_id, name) VALUES (?, ?)", [7100000002, "Sigmona"])
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE crm_seller_accounts (slug TEXT PRIMARY KEY, name, rep_id, phone, tg, role, pin_hash)")
    conn.execute("CREATE TABLE crm_seller_sessions (token, seller_slug, created_at, expires_at)")
    conn.execute("INSERT INTO crm_seller_accounts VALUES ('sigmona','Sigmona',1,'','','seller','x')")
    conn.execute("INSERT INTO crm_seller_sessions VALUES ('t','sigmona',0,0)")
    conn.commit()
    conn.close()

    found = lc.resolve_for_fire("Sigmona", db_path=db)
    assert found.ok
    preview = "\n".join(lc.fire_preview(found.member))
    assert "web-CRM" in preview and "oʻchirilmaydi" in preview
    result = await lc.apply_fire(found.member, actor="tg:1", db_path=db, jobs_path=jobs, attendance_db=att)

    assert result.ok
    assert "sigmona" not in {m.slug for m in get_active_staff(db_path=db)}
    assert 7100000002 in former_staff_tg_ids(db_path=db)
    assert (await att.execute("SELECT is_active FROM employees"))[0][0] == 0
    assert "Sigmona" not in _standup(jobs) and "3. Baxtiyorjon" in _standup(jobs)
    conn = sqlite3.connect(db)
    assert conn.execute("SELECT COUNT(*) FROM crm_seller_accounts").fetchone()[0] == 0
    conn.close()
    assert staff_changes.read_changes(db)["sigmona"]["action"] == "left"


async def test_rehire_after_leave_restores_member(paths):
    db, jobs = paths
    member = lc.resolve_for_fire("Kappanboy", db_path=db).member
    await lc.apply_fire(member, actor="tg:1", db_path=db, jobs_path=jobs, attendance_db=FakeDB())
    assert lc.resolve_for_fire("Kappanboy", db_path=db).ok is False
    cmd = lc.parse_staff_command("Kappanboy Gaziyev ishga kirdi, lavozimi patent mutaxassisi")
    result = await lc.apply_hire(cmd, actor="tg:1", db_path=db, jobs_path=jobs, attendance_db=FakeDB())
    assert result.ok and result.member.slug == "kappanboy"
    assert "kappanboy" in {m.slug for m in get_active_staff(db_path=db)}
    assert 7100000004 not in former_staff_tg_ids(db_path=db)


def test_owner_cannot_be_fired(paths):
    db, _ = paths
    assert lc.resolve_for_fire("Baxtiyorjon", db_path=db).ok is False


def test_unknown_name_is_not_guessed(paths):
    db, _ = paths
    res = lc.resolve_for_fire("Nodira", db_path=db)
    assert res.ok is False and "topilmadi" in res.lines[0]


async def test_missing_standup_job_is_reported(tmp_path):
    db = str(tmp_path / "crm_dialer.db")
    cmd = lc.parse_staff_command("Olim ishga kirdi")
    result = await lc.apply_hire(cmd, actor="tg:1", db_path=db, jobs_path=str(tmp_path / "none.json"),
                                 attendance_db=FakeDB())
    assert any("topilmadi" in line for line in result.lines)
    assert any("Telegram @username yoki ID berilmagan" in line for line in result.lines)


def test_daily_priority_team_follows_changes(paths, monkeypatch):
    db, _ = paths
    from src.services.core.crm import team_roster
    from src.services.core.daily_priority import team

    monkeypatch.setattr(team_roster, "DEFAULT_DB_PATH", db)
    staff_changes.record_leave(db, slug="sigmona", name="Sigmona Sigmayeva", tg_user_id=7100000002)
    staff_changes.record_hire(db, slug="aziza", name="Aziza Karimova", role="seller", title="sotuv",
                              tg_user_id=555000111, tg_username="@aziza_jb")
    ids = {m["user_id"] for m in team.get_team()}
    assert 7100000002 not in ids and 555000111 in ids


class FakeMsg:
    def __init__(self, text: str = "") -> None:
        self.text = text
        self.from_user = type("U", (), {"id": 1})()
        self.sent: list[tuple[str, object]] = []
        self.edited: list[str] = []

    async def answer(self, text, **kw):
        self.sent.append((text, kw.get("reply_markup")))

    async def edit_text(self, text, **kw):
        self.edited.append(text)


class FakeCallback:
    def __init__(self, data: str, message: FakeMsg) -> None:
        self.data, self.message = data, message
        self.from_user = message.from_user
        self.alerts: list[str] = []

    async def answer(self, text: str = "", **kw):
        self.alerts.append(text)


async def test_fire_needs_confirmation_then_applies(monkeypatch):
    from src.services.core.dispatcher import handlers_staff as hs

    member = find_staff("Kappanboy", db_path="nonexistent.db")
    applied: list[str] = []

    async def fake_apply(m, **kw):
        applied.append(m.slug)
        return lc.StaffResult(True, ["tayyor"], m)

    monkeypatch.setattr(hs.lifecycle, "resolve_for_fire", lambda name: lc.StaffResult(True, member=member))
    monkeypatch.setattr(hs.lifecycle, "apply_fire", fake_apply)
    msg = FakeMsg("Kappanboy ishdan ketdi")
    await hs.handle_staff_message(msg, answer_buttons=lambda token: token)
    text, token = msg.sent[0]
    assert "Tasdiqlaysizmi" in text and not applied

    await hs.handle_staff_decision(FakeCallback(f"staff:no:{token}", msg))
    assert not applied and "hech narsa" in msg.edited[-1]

    await hs.handle_staff_message(msg, answer_buttons=lambda token: token)
    token = msg.sent[-1][1]
    await hs.handle_staff_decision(FakeCallback(f"staff:yes:{token}", msg))
    assert applied == ["kappanboy"] and msg.edited[-1] == "tayyor"

    cb = FakeCallback(f"staff:yes:{token}", msg)
    await hs.handle_staff_decision(cb)
    assert applied == ["kappanboy"] and "muddati" in cb.alerts[-1]


@pytest.mark.parametrize("title,role", [
    ("Loyiha menejeri (PM)", "specialist"), ("SMM menejer", "marketing"), ("Moliya menejeri", "finance"),
    ("sotuv menejeri", "seller"), ("grafik dizayner", "designer"), ("", "specialist"),
])
def test_role_prefers_department_over_manager(title, role):
    assert lc.role_from_title(title) == role


async def test_rehire_of_canonical_applies_new_details(paths):
    db, jobs = paths
    member = lc.resolve_for_fire("Kappanboy", db_path=db).member
    await lc.apply_fire(member, actor="tg:1", db_path=db, jobs_path=jobs, attendance_db=FakeDB())
    cmd = lc.parse_staff_command("Kappanboy Gaziyev ishga kirdi, lavozimi sotuv menejeri, @kappan_new, id 770001011")
    await lc.apply_hire(cmd, actor="tg:1", db_path=db, jobs_path=jobs, attendance_db=FakeDB())
    staff = {m.slug: m for m in get_active_staff(db_path=db)}
    assert staff["kappanboy"].role == "seller" and staff["kappanboy"].tg_user_id == 770001011
    assert staff["kappanboy"].tg_username == "@kappan_new"


async def test_single_word_existing_name_is_not_duplicated(paths):
    db, jobs = paths
    result = await lc.apply_hire(lc.parse_staff_command("Lambdina ishga kirdi"), actor="tg:1", db_path=db,
                                 jobs_path=jobs, attendance_db=FakeDB())
    assert result.ok is False and "allaqachon" in result.lines[0]
    assert [m.slug for m in get_active_staff(db_path=db)].count("lambdina") == 1
    assert not [m for m in get_active_staff(db_path=db) if m.slug.startswith("lambdina") and m.slug != "lambdina"]


def test_unmatched_full_name_is_not_resolved_by_first_name(paths):
    db, _ = paths
    assert lc.resolve_for_fire("Sigmona Boshqafamiliya", db_path=db).ok is False
    assert lc.resolve_for_fire("@SigmonJonbranding", db_path=db).member.slug == "sigmona"


async def test_departed_seller_login_stays_closed_after_reseed(paths):
    db, jobs = paths
    from src.services.core.crm import seller_auth_support as sas

    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    sas.create_seller_schema(conn)
    sas.seed_or_refresh_sellers(conn)
    conn.commit()
    assert conn.execute("SELECT 1 FROM crm_seller_accounts WHERE slug = 'kappanboy'").fetchone()
    conn.close()
    member = lc.resolve_for_fire("Kappanboy", db_path=db).member
    await lc.apply_fire(member, actor="tg:1", db_path=db, jobs_path=jobs, attendance_db=FakeDB())
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    sas.seed_or_refresh_sellers(conn)
    conn.commit()
    assert conn.execute("SELECT 1 FROM crm_seller_accounts WHERE slug = 'kappanboy'").fetchone() is None
    conn.close()


async def test_fire_without_tg_id_finds_linked_attendance_by_exact_name(paths):
    db, jobs = paths
    att = FakeDB()
    await att.execute("INSERT INTO employees (telegram_id, name) VALUES (?, ?)", [909090909, "Olim Karimov"])
    await lc.apply_hire(lc.parse_staff_command("Olim Karimov ishga kirdi, @olim_jb"), actor="tg:1",
                        db_path=db, jobs_path=jobs, attendance_db=att)
    member = lc.resolve_for_fire("Olim Karimov", db_path=db).member
    result = await lc.apply_fire(member, actor="tg:1", db_path=db, jobs_path=jobs, attendance_db=att)
    assert "✅ Davomatda nofaol qilindi" in result.lines
    assert (await att.execute("SELECT is_active FROM employees"))[0][0] == 0
    assert 909090909 in former_staff_tg_ids(db_path=db)


def test_unreadable_changes_fail_closed(paths, monkeypatch):
    db, _ = paths
    staff_changes.record_leave(db, slug="sigmona", name="Sigmona Sigmayeva", tg_user_id=7100000002)
    locker = sqlite3.connect(db)
    locker.execute("BEGIN EXCLUSIVE")
    try:
        with pytest.raises(staff_changes.StaffChangesUnavailable):
            staff_changes.read_changes(db)
        with pytest.raises(staff_changes.StaffChangesUnavailable):
            get_active_staff(db_path=db)
    finally:
        locker.rollback()
        locker.close()
