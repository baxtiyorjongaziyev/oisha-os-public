"""Bounded negotiation of internal dates. Only a direct, explicit reply can move a deadline."""
import datetime as dt
import os
import re
from functools import wraps

from . import negotiator as n


def enabled():
    return os.getenv("OISHA_INTERNAL_NEGOTIATION") == "1"


def serialized(fn):
    @wraps(fn)
    async def call(self, *args, **kwargs):
        async with self.serial:
            return await fn(self, *args, **kwargs)
    return call


def marker(row):
    rev = 1 if row.get("note") == "counter" else 0
    return f"[M{row['id']}.{rev}]"


async def matches(obj, row, proposed):
    if not row.get("task_id"):
        return True
    found = await obj._exec("SELECT deadline FROM tasks WHERE id=? AND assigned_to=? "
                            "AND COALESCE(status,'Pending')='Pending'",
                            [row["task_id"], row["assignee_id"]])
    return bool(found and n.row_values(found[0], 1)[0] == proposed)


async def close(obj, row, reason):
    await obj._set(row["id"], n.CANCELLED, note=reason)
    await obj._say("group", f"{row['assignee_name']}, «{row['title']}» uchun yangi muddat "
                   "kelishilmadi. Amaldagi muddat oʻzgarmadi.")
    return n.CANCELLED


async def confirm(obj, row, date, original):
    if row.get("task_id"):
        value = date.isoformat() + row["deadline_time"]
        result = await obj._exec("UPDATE tasks SET deadline=? WHERE id=? AND assigned_to=? "
                                 "AND COALESCE(status,'Pending')='Pending' AND deadline=? RETURNING id",
                                 [value, row["task_id"], row["assignee_id"], original], write=True)
        if not result:
            await obj._set(row["id"], n.CANCELLED, note="stale")
            return n.CANCELLED
    await obj._set(row["id"], n.ACCEPTED, deadline=date.isoformat())
    await obj._say("group", f"✅ «{row['title']}» uchun {n.fmt_date(date)}{row['deadline_time']} kelishildi.")
    return n.ACCEPTED


async def reply(obj, row, text, reference):
    if reference != marker(row):
        return None
    today = obj.now_fn().date()
    base = dt.date.fromisoformat(row["deadline"])
    original = row["deadline"] + row["deadline_time"]
    if not await matches(obj, row, original):
        await obj._set(row["id"], n.CANCELLED, note="stale")
        return n.CANCELLED
    last = base + dt.timedelta(days=obj.max_shift_days)
    counter = row.get("note") == "counter"
    clean = n._norm(text)
    if "?" in text or not clean:
        return None
    if clean in n.ACCEPT_WORDS:
        date = last if counter else base
    elif clean in n.DECLINE_WORDS:
        date = None
    elif re.fullmatch(r"(?:ertaga|indin(?:ga)?|[0-9]{1,2} kun|[0-9]{1,2}[./][0-9]{1,2}|"
                      + "|".join(n.WEEKDAYS) + ")", clean):
        date = n.parse_date(clean, today)
        if not date:
            return None
    else:
        await obj._say("group", f"{marker(row)} {row['assignee_name']}, «{row['title']}» boʻyicha "
                       "shu xabarga «ha», «yoʻq» yoki aniq kun bilan javob bering.")
        return "clarify"
    if date and today <= date <= last:
        if date != today or not row["deadline_time"].strip() or row["deadline_time"].strip() > obj.now_fn().strftime("%H:%M"):
            return await confirm(obj, row, date, original)
    if counter or last < today:
        return await close(obj, row, "no agreement")
    await obj._set(row["id"], n.PROPOSED, note="counter")
    await obj._say("group", f"[M{row['id']}.1] {row['assignee_name']}, «{row['title']}» uchun "
                   f"{n.fmt_date(last)}{row['deadline_time']} mosmi? Shu xabarga javob bering.")
    return "counter"
