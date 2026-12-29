"""Reconcile the 10:30 check, then report verified changes privately."""
from __future__ import annotations

import asyncio
import json
import logging

from telethon.errors import FloodWaitError

from .audit import _inspect, send_verified
from .dispatch import KINDS
from .duplicates import clean
from .policy import AUDIT_MINUTE, ZONE, minute

log = logging.getLogger("AcademyWatch")
LABELS = {"video": "Video", "pdf": "PDF", "quiz": "Test"}


def _snapshot(history, row, job, earlier=None):
    result = {}
    present = {item.id for item in history}
    for kind in KINDS:
        posts, uncertain = _inspect(history, row, kind)
        late = [t.astimezone(ZONE).strftime("%H:%M:%S") for t in posts.values()
                if minute(t, row["day"]) * 60 + t.second > AUDIT_MINUTE * 60]
        # An edited post with a previously seen ID is not proof of deletion.
        known = {job.journal.receipt(row["day"], kind)}
        if earlier:
            known.update(earlier[kind][0] + earlier[kind][1])
        uncertain = sorted(set(uncertain) | ((known & present) - posts.keys()))
        result[kind] = [sorted(posts), uncertain, min(late, default="")]
    return result


def _start(db, day, current):
    db.execute(
        "CREATE TABLE IF NOT EXISTS repair_events("
        "id INTEGER PRIMARY KEY, day INTEGER NOT NULL, initial TEXT NOT NULL,"
        "outcome TEXT, notice TEXT, tried INTEGER, notified INTEGER)"
    )
    last = db.execute(
        "SELECT id,initial,outcome FROM repair_events WHERE day=? ORDER BY id DESC LIMIT 1", (day,)
    ).fetchone()
    if last and last[2] is None:
        return last[0], json.loads(last[1]), False
    # Persist the evidence before any writes to Telegram. No duplicate incident
    # while retrying a failed repair with an unchanged outcome.
    if last and json.loads(last[2]) == current:
        return last[0], current, True
    inserted = db.execute("INSERT INTO repair_events(day,initial) VALUES(?,?)",
                          (day, json.dumps(current)))
    return inserted.lastrowid, current, False


def _details(old, new, earlier):
    ids, uncertain, late = new
    if uncertain:
        return "Mos postni tasdiqlab boʻlmadi.", ids + uncertain
    if not ids:
        return "Hali chiqmadi. Qayta tekshiraman.", []
    if len(ids) > 1:
        return f"{len(ids)} ta nusxa bor. Tozalash tasdiqlanmadi.", ids
    if len(old[0]) > 1 and ids[0] in old[0]:
        return f"{len(old[0]) - 1} ta ortiqcha nusxa oʻchirildi. Bittasi qoldi.", ids
    if not old[0] or earlier:
        return "Yetishmagan post tiklandi.", ids
    if late:
        return f"Kechikib, {late} da chiqdi.", ids
    return "", []


def _notice(job, row, before, after, now, last):
    room = -job.channel.room_id - 10**12
    lines = []
    for kind in KINDS:
        old, new = before[kind], after[kind]
        if last and old == new == last[kind]:
            continue
        recovered = not last and job.journal.db.execute(
            "SELECT message FROM receipts WHERE day=? AND part=? AND tried IS NOT NULL",
            (row["day"], kind),
        ).fetchone()
        earlier = recovered and recovered[0] in new[0]
        text, ids = _details(old, new, earlier)
        if last and old == new and len(new[0]) == 1 and not new[1]:
            text, ids = "Kanalda bitta nusxa tasdiqlandi.", new[0]
        if text:
            lines.append(f"{LABELS[kind]} — {text}")
            lines.extend(f"https://t.me/c/{room}/{mid}" for mid in ids[:5])
    if not lines:
        return ""
    return "\n".join([f"Academy · Pro Sotuvchi · {row['tag']}",
                      f"{now.astimezone(ZONE):%d.%m.%Y, %H:%M} (Toshkent)", "", *lines])


def _finish(job, row, incident, after, now):
    db = job.journal.db
    event, before, previous = incident
    if previous:
        if before == after:
            return
        event = db.execute("INSERT INTO repair_events(day,initial) VALUES(?,?)",
                           (row["day"], json.dumps(before))).lastrowid
    last = db.execute("SELECT outcome FROM repair_events WHERE day=? AND id<? "
                      "ORDER BY id DESC LIMIT 1", (row["day"], event)).fetchone()
    body = _notice(job, row, before, after, now, json.loads(last[0]) if last else None)
    db.execute("UPDATE repair_events SET outcome=?,notice=? WHERE id=?", (json.dumps(after), body, event))
    log.info("[ACADEMY] repair check day=%02d issue=%s", row["day"], bool(body))


async def notify(job, row, now, runtime):
    if not runtime:
        return
    db = job.journal.db
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='repair_events'").fetchone():
        return
    saved = db.execute(
        "SELECT id,notice,tried FROM repair_events WHERE day=? AND notice<>'' "
        "AND notified IS NULL ORDER BY id LIMIT 1", (row["day"],)
    ).fetchone()
    if not saved:
        return
    event, body, tried = saved
    stamp = int(now.timestamp())
    if not db.execute("UPDATE repair_events SET tried=? WHERE id=? AND notified IS NULL "
                      "AND (tried IS NULL OR tried<=?)", (stamp, event, stamp - 120)).rowcount:
        return
    try:
        mid = await asyncio.wait_for(
            send_verified(runtime, job.channel, row["tag"], body, tried), timeout=12,
        )
        db.execute("UPDATE repair_events SET notified=? WHERE id=?", (mid, event))
        log.info("[ACADEMY] repair notice confirmed day=%02d", row["day"])
    except FloodWaitError:
        raise
    except Exception as exc:  # noqa: BLE001 - retry only after checking the owner dialog
        log.warning("[ACADEMY] repair notice deferred reason=%s", type(exc).__name__)


async def reconcile(job, row, state, now, runtime):
    before = _snapshot(state[0], row, job)
    incident = _start(job.journal.db, row["day"], before)
    state = await clean(job, row, state)
    try:
        result = await job.check(row, initial=state, takeover=True, repair=True)
    except FloodWaitError:
        raise
    except Exception as exc:  # noqa: BLE001 - only report the actual published state
        log.warning("[ACADEMY] repair incomplete reason=%s", type(exc).__name__)
        result = ("unknown",) * 3
    if any(len(ids) != 1 or unsure for ids, unsure, _ in before.values()) or "ok" not in result:
        state = await job.channel.snapshot()
    after = _snapshot(state[0], row, job, incident[1])
    _finish(job, row, incident, after, now)
    await notify(job, row, now, runtime)
    return result
