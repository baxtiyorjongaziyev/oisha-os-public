"""Muddat kelishuvi: yangi vazifalar uchun aʼzodan soʻrash + eslatma/koʻtarish.

Har ``interval_seconds`` da:
1. ``tasks`` jadvalidagi YANGI vazifalar (loop ishga tushgandan keyin qoʻshilgan,
   ``assigned_to`` va ``deadline`` bor, holati Pending) uchun aʼzoga soʻrov yuboradi.
2. ``DeadlineNegotiator.tick`` — eslatma va egaga koʻtarish.

Oʻchirish: ``TEAM_NEGOTIATION_ENABLED=0``.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import logging
import os
from typing import Any, Optional

logger = logging.getLogger(__name__)

_TASKS: set = set()
_NEGOTIATOR: Any = None
DEFAULT_NAME = "Hurmatli hamkasb"


def is_enabled() -> bool:
    """Javoblar Hamroh middleware orqali ushlanadi: Hamroh oʻchiq boʻlsa savol ham bermaymiz."""
    if (os.getenv("TEAM_NEGOTIATION_ENABLED") or "1").strip() == "0":
        return False
    from src.services.core.jamoa_ritm.config import load_config

    return bool(load_config().hamroh_active)


def get_negotiator(bot: Any, *, db: Any = None, group_id: Optional[int] = None,
                   owner_id: Optional[int] = None) -> Any:
    """Handler va loop bitta obyektdan foydalanadi."""
    global _NEGOTIATOR
    if _NEGOTIATOR is not None:
        return _NEGOTIATOR
    from src.services.core.jamoa_ritm.config import load_config
    from src.services.core.team_negotiation import DeadlineNegotiator

    if db is None:
        from src.database_pool import db_pool as db
    cfg = load_config()
    group_id = group_id or cfg.group_id
    owner_id = owner_id or cfg.owner_id

    async def to_group(text: str) -> None:
        await bot.send_message(int(group_id), text, disable_web_page_preview=True)

    async def to_owner(text: str) -> None:
        await bot.send_message(int(owner_id or group_id), text, disable_web_page_preview=True)

    async def to_group_waiting(text: str) -> None:
        from src.services.core.oisha_mood import WAITING, send_with_mood

        if not await send_with_mood(WAITING, int(group_id), text, parse_mode=None):
            await to_group(text)

    _NEGOTIATOR = DeadlineNegotiator(db, to_group, to_owner, wait_fn=to_group_waiting)
    return _NEGOTIATOR


def _row(r: Any, keys: tuple) -> dict:
    from src.services.core.team_negotiation.negotiator import row_values

    return dict(zip(keys, row_values(r, len(keys))))


def _first(rows: Any) -> Any:
    from src.services.core.team_negotiation.negotiator import row_values

    return row_values(rows[0], 1)[0] if rows else None


async def _member_name(db: Any, user_id: int) -> str:
    try:
        rows = await db.execute(
            "SELECT user_name FROM jamoa_xabarlar WHERE user_id = ? AND user_name != '' "
            "ORDER BY id DESC LIMIT 1", [int(user_id)],
        )
    except Exception:
        return DEFAULT_NAME
    return _first(rows) or DEFAULT_NAME


async def max_task_id(db: Any) -> int:
    rows = await db.execute("SELECT COALESCE(MAX(id), 0) FROM tasks")
    return int(_first(rows) or 0)


async def propose_new_tasks(negotiator: Any, db: Any, after_id: int, today: dt.date) -> int:
    """``after_id`` dan keyingi vazifalar uchun soʻrov yuboradi. Oxirgi koʻrilgan id ni qaytaradi."""
    rows = await db.execute(
        "SELECT id, title, assigned_to, deadline, status FROM tasks WHERE id > ? ORDER BY id",
        [int(after_id)],
    )
    last = after_id
    for raw in rows or []:
        t = _row(raw, ("id", "title", "assigned_to", "deadline", "status"))
        last = max(last, int(t["id"]))
        try:
            await _propose_one(negotiator, db, t, today)
        except Exception:  # bitta yomon qator butun skanni toʻxtatmasin
            logger.warning("[NEGOTIATION] Vazifa %s oʻtkazib yuborildi.", t["id"], exc_info=True)
    return last


async def _propose_one(negotiator: Any, db: Any, t: dict, today: dt.date) -> None:
    try:
        assignee = int(t["assigned_to"])
    except (TypeError, ValueError):
        return  # Telegram ID emas (masalan, ism) — soʻrab boʻlmaydi
    if not t["deadline"] or (t["status"] or "Pending") != "Pending":
        return
    from src.services.core.team_negotiation.negotiator import split_deadline

    try:
        deadline, time_part = split_deadline(t["deadline"])
    except ValueError:
        return
    if deadline < today:
        return
    name = await _member_name(db, assignee)
    if os.getenv("OISHA_INTERNAL_NEGOTIATION") == "1":
        from src.services.core.jamoa_ritm.config import load_config
        if assignee <= 0 or assignee == load_config().owner_id or name == DEFAULT_NAME:
            return
    await negotiator.propose(title=t["title"] or "Vazifa", assignee_id=assignee,
                             assignee_name=name, deadline=deadline, task_id=int(t["id"]),
                             deadline_time=time_part)


async def team_negotiation_loop(bot_runtime: Any, *, interval_seconds: int = 300) -> None:
    from src.database_pool import db_pool as db
    from src.time_utils import get_local_now

    last_id: Optional[int] = None
    try:
        last_id = await max_task_id(db)  # baseline: kechikishdan OLDIN, shu orada qoʻshilganlar ham soʻraladi
    except Exception:
        logger.warning("[NEGOTIATION] Baseline olinmadi.", exc_info=True)
    await asyncio.sleep(45)
    logger.info("[NEGOTIATION] Loop ishga tushdi.")
    while True:
        try:
            if is_enabled() and bot_runtime is not None:
                negotiator = get_negotiator(bot_runtime)
                if last_id is None:
                    last_id = await max_task_id(db)  # eski vazifalar boʻyicha soʻramaymiz
                last_id = await propose_new_tasks(negotiator, db, last_id, get_local_now().date())
                await negotiator.tick()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.error("[NEGOTIATION] Loop xatosi.", exc_info=True)
        await asyncio.sleep(interval_seconds)


def start_team_negotiation_loop(bot_runtime: Any) -> "asyncio.Task":
    task = asyncio.create_task(team_negotiation_loop(bot_runtime), name="team_negotiation_loop")
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)
    return task
