"""Tell the owner once about each edit that did not reach amoCRM.

A conflict needs a person at once. A queued or uncertain edit is a problem only
after ``WAIT_LIMIT`` seconds of working time: 23:00-07:00 in Tashkent is normal
waiting and is not counted. The message has deal numbers only, no client data,
no author and no edited values.
"""
from __future__ import annotations

import html
import time

from src.time_utils import is_quiet_hours

from .watch import send_owner

WAIT_LIMIT = 45 * 60
ALERTED_KEY = "edit_alerts"
SHOWN = 10
_TASHKENT, _DAY = 5 * 3600, 86400
_OPENS, _WORKDAY = 7 * 3600, 16 * 3600


def _worked(ts: int) -> int:
    days, second = divmod(int(ts) + _TASHKENT, _DAY)
    return days * _WORKDAY + min(max(second - _OPENS, 0), _WORKDAY)


def working_seconds(start: int, end: int) -> int:
    """Time between two moments without the quiet hours."""
    return max(0, _worked(end) - _worked(start))


async def problems(store, now: int) -> dict[str, dict]:
    # Age counts from created_at: every failed retry refreshes changed_at.
    rows = await store.sql(
        """SELECT id,lead_id,state,created_at FROM parallel_crm_outbox
           WHERE state IN ('queued','sending','uncertain','conflict')
           ORDER BY created_at,id""")
    found = {}
    for row in rows:
        if row["state"] == "conflict":
            kind = "conflict"
        elif working_seconds(row["created_at"], now) >= WAIT_LIMIT:
            kind = "waiting"
        else:
            continue
        found[f"{row['id']}:{kind}"] = {"kind": kind, "lead_id": int(row["lead_id"])}
    return found


def _deals(items, source_url) -> str:
    shown = []
    for item in items[:SHOWN]:
        number = f"#{item['lead_id']}"
        if source_url:
            link = html.escape(f"{source_url}/leads/detail/{item['lead_id']}", quote=True)
            number = f'<a href="{link}">{number}</a>'
        shown.append(number)
    more = len(items) - SHOWN
    return ", ".join(shown) + (f" va yana {more} ta" if more > 0 else "")


def alert_text(items, source_url=None) -> str:
    lines = ["⚠️ Oisha CRMʼdagi oʻzgarish amoCRMʼda tasdiqlanmadi"]
    review = [item for item in items if item["kind"] == "conflict"]
    waiting = [item for item in items if item["kind"] == "waiting"]
    if review:
        lines.append(f"Tekshirish kerak: {_deals(review, source_url)}")
        lines.append("Oisha CRMʼda shu bitim kartasini oching, sababini oʻqing va oʻzgarishni bekor qiling. "
                     "Ungacha bitimni Oisha CRMʼda hech kim tahrirlay olmaydi.")
    if waiting:
        lines.append(f"Ish vaqtida {WAIT_LIMIT // 60} daqiqadan koʻp kutmoqda: {_deals(waiting, source_url)}")
        lines.append("Oisha yana urinadi. Shoshilinch boʻlsa, bitimni amoCRMʼda tekshiring.")
    return "\n".join(lines)


async def check(store, *, clock=time.time, sender=send_owner, quiet=is_quiet_hours) -> str:
    """One pass. Returns "ok", "alerted" or "waiting" (night, or the message failed)."""
    current = await problems(store, int(clock()))
    alerted = await store.meta(ALERTED_KEY) or []
    known = [key for key in alerted if key in current]
    fresh = [key for key in current if key not in known]
    result = "ok"
    if fresh:
        result = "waiting"
        if not quiet():
            account = await store.meta("account") or {}
            if await sender(alert_text([current[key] for key in fresh], account.get("source_url"))):
                known += fresh
                result = "alerted"
    if known != alerted:
        await store.set_meta(ALERTED_KEY, known)
    return result
