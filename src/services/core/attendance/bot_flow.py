"""Davomatni to'liq Telegram ichida yuritish: ulanish so'rovi, owner tasdig'i, hisobotlar.

Sayt va Telegram Login widget kerak emas: xodim botga ``/ulanish Ism Familiya`` yozadi,
owner'ga tugmali xabar keladi. Hisobotlar faqat vaqt va holatni ko'rsatadi.
"""
from __future__ import annotations

import html
from datetime import date, datetime
from zoneinfo import ZoneInfo

from src.services.core.attendance import bootstrap, holidays, linking, repo, reports, rules
from src.services.core.attendance.schema import init_attendance_tables
from src.services.core.attendance.service import AttendanceError

_TZ = ZoneInfo("Asia/Tashkent")
CB_APPROVE, CB_REJECT = "att_link:ok:", "att_link:no:"

LIVE_HOWTO = (
    "Har kuni ofisga kelganda telefoningizdan /keldim yozing va «📍 Keldim» tugmasini bosing. "
    "Ixtiyoriy: jonli lokatsiyani yoqsangiz, ofisdan ketganingiz ham oʻzi belgilanadi."
)

_ERRORS = {
    "already_linked": "Siz allaqachon ulangansiz. " + LIVE_HOWTO,
    "name_required": "Ism-familiyani yozing: /ulanish Ism Familiya",
    "request_not_found": "So'rov topilmadi yoki allaqachon ko'rib chiqilgan.",
    "employee_not_linkable": "Bu xodimni ulab bo'lmaydi.",
}


def error_text(exc: AttendanceError) -> str:
    return _ERRORS.get(exc.code, f"Xatolik: {exc.code}")


async def link_state_text(db, telegram_id: int) -> str | None:
    """Ulangan yoki soʻrovi kutilayotgan xodimga javob matni; yangi odam uchun None."""
    await init_attendance_tables(db)
    if await repo.employee_by_telegram(db, str(telegram_id)) is not None:
        return _ERRORS["already_linked"]
    if await linking.status(db, telegram_id) == "pending":
        return "⏳ Soʻrovingiz yuborilgan, rahbar tasdigʻini kutmoqda. Qayta yuborish shart emas."
    return None


async def request_link(db, telegram_id: int, full_name: str) -> dict:
    await init_attendance_tables(db)
    return await linking.request(db, telegram_id=telegram_id, full_name=full_name)


def owner_request_text(name: str, username: str | None) -> str:
    who = html.escape(name) + (f" (@{html.escape(username)})" if username else "")
    return f"🆕 <b>Davomatga ulanish so'rovi</b>\n👤 {who}\nTasdiqlaysizmi?"


def owner_buttons(request_id: int) -> dict:
    return {"inline_keyboard": [[
        {"text": "✅ Tasdiqlash", "callback_data": f"{CB_APPROVE}{request_id}"},
        {"text": "❌ Rad etish", "callback_data": f"{CB_REJECT}{request_id}"},
    ]]}


async def decide(db, *, actor: str, data: str) -> tuple[str, int | None]:
    """Owner tugmasi. (owner'ga matn, xodimning telegram_id si yoki None)."""
    approve = data.startswith(CB_APPROVE)
    request_id = int(data.split(":")[-1])
    rows = await db.execute("SELECT telegram_id, full_name FROM attendance_link_requests WHERE id = ?",
                            [request_id])
    if not rows:
        raise AttendanceError("request_not_found", 404)
    tg, name = int(rows[0]["telegram_id"]), str(rows[0]["full_name"])
    if approve:
        await linking.approve(db, actor=actor, request_id=request_id)
        await bootstrap.run(db)  # ism team_schedules'ga mos bo'lsa grafik qo'yiladi
        return f"✅ {html.escape(name)} davomatga ulandi.", tg
    await linking.reject(db, actor=actor, request_id=request_id)
    return f"❌ {html.escape(name)} so'rovi rad etildi.", tg


def _is_owner(telegram_id) -> bool:
    """Owner davomat hisobotida koʻrsatilmaydi (owner qarori, 2026-11-23)."""
    from src.settings import settings

    owner = int(getattr(settings, "OWNER_ID", 0) or 0)
    return bool(owner) and telegram_id is not None and str(telegram_id) == str(owner)


def _local(ts: str) -> str:
    return datetime.fromisoformat(ts).astimezone(_TZ).strftime("%H:%M")


def _absent_line(
    name: str,
    telegram_id,
    shift: rules.Shift,
    day: date,
    cal: rules.Calendar,
    override: str | None,
) -> str:
    safe = html.escape(name)
    if telegram_id is None:
        return f"▫️ {safe} — ulanish kutilmoqda"
    if override == rules.APPROVED_LEAVE:
        return f"🗓️ {safe} — ruxsatli"
    if override == rules.DAY_OFF or not rules.is_required_day(shift, day, cal):
        return f"🌴 {safe} — dam olish kuni"
    if override == rules.ON_TIME:
        return f"✅ {safe} — tasdiqlangan"
    return f"▫️ {safe} — kelmagan"


async def has_scheduled_or_present(db, day: date) -> bool:
    """Shu kuni kamida bitta ulangan xodimning ish kuni yoki keldi/ketdi belgisi bormi."""
    await init_attendance_tables(db)
    iso, cal = day.isoformat(), await holidays.calendar(db, day)
    roster = await repo.office_roster(db)
    office_ids = {int(r["id"]) for r in roster}
    if any(int(e["employee_id"]) in office_ids for e in await repo.events_between(db, iso, iso)):
        return True
    shifts = await repo.shifts_for_day(db, iso)
    overrides = {
        int(c["employee_id"]): str(c["new_status"])
        for c in await repo.day_corrections(db, iso, iso)
    }
    for r in roster:
        if r["telegram_id"] is None or _is_owner(r["telegram_id"]):
            continue
        emp_id = int(r["id"])
        if overrides.get(emp_id) in (rules.DAY_OFF, rules.APPROVED_LEAVE):
            continue
        if rules.is_required_day(rules.shift_from_row(shifts.get(emp_id)), day, cal):
            return True
    return False


async def today_lines(db, day: date, *, public: bool = False, only: int | None = None) -> list[str]:
    """Har xodimga bitta qator. ``public`` — guruh uchun (kasallik aytilmaydi), ``only`` — bitta odam."""
    await init_attendance_tables(db)
    iso, cal = day.isoformat(), await holidays.calendar(db, day)
    board = await reports.dashboard(db, day, cal)
    by_emp: dict[int, dict] = {}
    for e in board["events"]:
        by_emp.setdefault(int(e["employee_id"]), {})[e["kind"]] = e
    roster = await repo.office_roster(db)
    shifts = await repo.shifts_for_day(db, iso)
    overrides = {
        int(c["employee_id"]): str(c["new_status"])
        for c in await repo.day_corrections(db, iso, iso)
    }
    from src.services.core.attendance import presence_chat

    said = await presence_chat.notes(db, iso, public=public)
    lines: list[str] = []
    roster = [r for r in roster if not _is_owner(r["telegram_id"])
              and (only is None or str(r["telegram_id"]) == str(only))]
    for r in roster:
        emp_id, name = int(r["id"]), str(r["name"])
        ev = by_emp.get(emp_id, {})
        cin, cout = ev.get("check_in"), ev.get("check_out")
        if cin is None:
            shift = rules.shift_from_row(shifts.get(emp_id))
            line = _absent_line(name, r["telegram_id"], shift, day, cal, overrides.get(emp_id))
            note = said.get(int(r["telegram_id"])) if r["telegram_id"] is not None else None
            lines.append(f"{line} ({note})" if note and line.endswith("kelmagan") else line)
            continue
        late = f", {cin['minutes_late']} daq kech" if cin["minutes_late"] else ""
        out = f", ketdi {cout['local_time']}" if cout else ", hali ishda"
        lines.append(f"{'⏰' if cin['minutes_late'] else '✅'} {html.escape(name)} — keldi {cin['local_time']}{late}{out}")
    return lines


async def today_text(db, day: date | None = None) -> str:
    day = day or datetime.now(_TZ).date()
    lines = await today_lines(db, day) or [
        "Hali hech kim ulanmagan. Xodimlar botga /ulanish Ism Familiya yozsin."]
    from src.services.core.attendance import leave_requests

    lines += await leave_requests.month_lines(db, day)
    return "\n".join([f"📋 <b>Davomat — {day.isoformat()}</b>", *lines])


async def month_text(db, today: date | None = None) -> str:
    from src.services.core.attendance import summary

    await init_attendance_tables(db)
    today = today or datetime.now(_TZ).date()
    start = today.replace(day=1)
    rows = await summary.period_summary(db, start, today, today=today)
    lines = [f"📊 <b>Davomat — {start.isoformat()} … {today.isoformat()}</b>"]
    for r in rows:
        lines.append(f"• {html.escape(str(r['name']))}: {r['present_days']}/{r['scheduled_days']} kun, "
                     f"kech {r['late_days']} marta ({r['late_minutes']} daq), kelmagan {r['absent_days']}")
    if not rows:
        lines.append("Hali ma'lumot yo'q.")
    return "\n".join(lines)
