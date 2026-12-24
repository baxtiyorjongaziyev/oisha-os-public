"""Scheduler for Daily Frog briefing."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
from html import escape
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.database import get_db
from src.services.ai.frog_agent import FrogAgent
from src.services.core.notification_quality import is_demo_task, notification_is_publishable
from src.services.core.telegram.bot_runtime import BotRuntimePort, TelethonBotRuntime

logger = logging.getLogger(__name__)
STATE_FILE = Path("data/frog_brief_state.json")


def _as_bot_runtime(bot_client) -> BotRuntimePort | None:
    if bot_client is None:
        return None
    if hasattr(bot_client, "backend") and hasattr(bot_client, "send_message"):
        return bot_client
    return TelethonBotRuntime(bot_client)


def _frog_signature(task: Dict[str, Any], profit_estimate: int) -> str:
    title = " ".join(str(task.get("title") or "").split())
    raw = f"{task.get('id')}|{title}|{profit_estimate}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _load_state() -> Dict[str, str]:
    try:
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_state(today_str: str, signature: str) -> None:
    try:
        STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        STATE_FILE.write_text(
            json.dumps({"last_sent_date": today_str, "last_signature": signature}),
            encoding="utf-8",
        )
    except OSError as exc:
        logger.warning("[FROG] Could not persist frog brief state: %s", exc)


async def _sync_composio_tasks(conn: Any) -> None:
    from src.services.core.composio_tasks import ComposioTaskService

    logger.info("[FROG] Fetching tasks from Composio...")
    composio_service = ComposioTaskService()
    fetched_tasks = await composio_service.fetch_tasks()
    if not fetched_tasks:
        logger.warning("[FROG] No tasks fetched from Composio.")
        return

    for t in fetched_tasks:
        cur = await conn.execute(
            "SELECT id FROM tasks WHERE external_task_id=?",
            (t["external_task_id"],),
        )
        row = await cur.fetchone()
        if row:
            await conn.execute(
                "UPDATE tasks SET title=?, description=?, priority=?, profit_estimate=?, status='Pending' WHERE id=?",
                (t["title"], t["description"], t["priority"], t["profit_estimate"], row[0]),
            )
        else:
            await conn.execute(
                "INSERT INTO tasks (title, description, priority, profit_estimate, external_task_id, source_manager, status) VALUES (?, ?, ?, ?, ?, ?, 'Pending')",
                (t["title"], t["description"], t["priority"], t["profit_estimate"], t["external_task_id"], t["source_manager"]),
            )
    await conn.commit()
    logger.info("[FROG] Synced %d tasks from Composio to DB.", len(fetched_tasks))


async def _load_publishable_tasks(conn: Any) -> List[Dict[str, Any]]:
    cursor = await conn.execute(
        "SELECT id, title, description, priority, profit_estimate FROM tasks WHERE status='Pending'"
    )
    rows = await cursor.fetchall()
    if not rows:
        return []
    tasks = [
        {
            "id": r[0],
            "title": r[1],
            "description": r[2],
            "priority": r[3],
            "profit_estimate": r[4] or 0,
            "currency": "USD",
            "source": "db",
        }
        for r in rows
    ]
    return [
        t for t in tasks
        if notification_is_publishable(t["title"])
        and not is_demo_task(t["title"], t.get("description"))
    ]


def _fmt_uzs(amount: int) -> str:
    return f"{amount:,}".replace(",", " ") + " so\u02bbm"


def _describe_amocrm_candidate(item: Dict[str, Any]) -> str:
    parts = [f"Bosqich: {item.get('stage') or ''}"]
    price = int(item.get("price") or 0)
    if price > 0:
        parts.append(f"Summa: {_fmt_uzs(price)}")
    idle_days = item.get("idle_days")
    if isinstance(idle_days, int) and idle_days > 0:
        parts.append(f"{idle_days} kun harakatsiz")
    return ", ".join(p for p in parts if p)


async def _fetch_live_amocrm_candidates() -> List[Dict[str, Any]]:
    """Fetch real closing/payment stage deals from amoCRM when DB tasks are empty."""
    if os.environ.get("SKIP_LIVE") == "1":
        return []
    try:
        from src.services.core.daily_priority.gatherer import (
            FINANCE_STAGES,
            SALES_STAGES,
            _collect,
            _default_fetch,
        )
        import time

        pool = await _collect([*SALES_STAGES, *FINANCE_STAGES], _default_fetch, time.time())
    except Exception as exc:
        logger.warning("[FROG] Could not load live amoCRM candidates: %s", exc)
        return []

    candidates: List[Dict[str, Any]] = []
    for item in pool:
        name = str(item.get("name") or "").strip()
        lead_id = item.get("lead_id")
        if not lead_id or not notification_is_publishable(name) or is_demo_task(name):
            continue
        price = int(item.get("price") or 0)
        idle_days = item.get("idle_days")
        stage = str(item.get("stage") or "").strip()
        candidates.append(
            {
                "id": int(lead_id),
                "title": f"{name} — {stage}" if stage else name,
                "description": _describe_amocrm_candidate(item),
                "priority": "High" if price > 0 or (isinstance(idle_days, int) and idle_days >= 3) else "Medium",
                "profit_estimate": price,
                "currency": "UZS",
                "source": "amocrm",
                "idle_days": idle_days,
            }
        )
    return candidates[:15]


def _format_frog_message(selected: Dict[str, Any], profit: int) -> str:
    if selected.get("source") == "amocrm":
        meta = (
            f"Bitim summasi (amoCRM): {_fmt_uzs(profit)}"
            if profit > 0
            else "Manba: amoCRM"
        )
        idle = selected.get("idle_days")
        if isinstance(idle, int) and idle > 0:
            meta += f" · {idle} kun harakatsiz"
        return (
            f"🐸 <b>Qurbaqani yeymiz!</b>\n\n{escape(selected['title'])}\n\n"
            f"<i>{escape(meta)}</i>"
        )
    meta = f"Daromad prognozi: ${profit}" if profit > 0 else "Manba: vazifalar bazasi"
    return (
        f"🐸 <b>Qurbaqani yeymiz!</b>\n\n{escape(selected['title'])}\n\n"
        f"<i>{meta}</i>"
    )


async def _select_frog(tasks: List[Dict[str, Any]]) -> Optional[tuple[Dict[str, Any], int]]:
    frog = await FrogAgent().identify_frog(tasks)
    if not frog:
        logger.error("[FROG] Agent failed to identify a frog.")
        return None
    selected = next((t for t in tasks if t["id"] == frog.most_important_task_id), None)
    if selected is None:
        logger.error(
            "[FROG] LLM returned unknown task id %s — not in source tasks; aborting.",
            frog.most_important_task_id,
        )
        return None
    profit = int(selected["profit_estimate"] or 0)
    return selected, profit


async def archive_demo_tasks(conn: Any = None) -> int:
    """Archive legacy demo rows in `tasks` so they no longer clutter queries."""
    if conn is None:
        conn = await get_db().get_connection()
    cursor = await conn.execute(
        "SELECT id, title, description FROM tasks WHERE COALESCE(status, '') != 'Archived'"
    )
    rows = await cursor.fetchall()
    demo_ids = [r[0] for r in (rows or []) if is_demo_task(r[1], r[2])]
    for tid in demo_ids:
        await conn.execute("UPDATE tasks SET status='Archived', is_frog=0 WHERE id=?", (tid,))
    if demo_ids:
        await conn.commit()
    return len(demo_ids)


async def _pick_frog_for_brief(conn: Any, sync_composio: bool = True) -> Optional[tuple[Dict[str, Any], int]]:
    from src.settings import settings

    if sync_composio and getattr(settings, "FROG_SOURCE", "db") == "composio":
        await _sync_composio_tasks(conn)

    tasks = await _load_publishable_tasks(conn) or await _fetch_live_amocrm_candidates()
    if not tasks:
        logger.warning("[FROG] No publishable non-demo tasks or amoCRM deals found.")
        return None
    return await _select_frog(tasks)


async def preview_daily_frog_brief() -> tuple[Optional[str], Optional[Dict[str, Any]]]:
    """Build today's real Frog brief preview without persisting state or sending Telegram."""
    conn = await get_db().get_connection()
    picked = await _pick_frog_for_brief(conn, sync_composio=False)
    if not picked:
        return None, None
    selected, profit = picked
    return _format_frog_message(selected, profit), selected


async def send_daily_frog_brief(bot_client=None, team_group_id=None, *, force: bool = False):
    """Fetches real tasks or live amoCRM deals, finds the frog, and sends to team group.

    The brief is delivered by the @jonairobot bot (``bot_client``), never the
    userbot — the morning motivational message must come from the bot account.
    """
    if os.environ.get("DISABLE_UNSOLICITED_REPORTS") == "1":
        return False
    from src.time_utils import get_local_now

    today_str = get_local_now().strftime("%Y-%m-%d")
    state = _load_state()
    if not force and state.get("last_sent_date") == today_str:
        logger.info("[FROG] Daily frog already sent on %s; skipping.", today_str)
        return False

    logger.info("[FROG] Starting daily frog identification...")
    conn = await get_db().get_connection()
    picked = await _pick_frog_for_brief(conn, sync_composio=True)
    if not picked:
        return False
    selected, profit = picked

    signature = _frog_signature(selected, profit)
    if not force and state.get("last_signature") == signature:
        logger.info("[FROG] Frog task %s unchanged since last brief; skipping duplicate send.", selected["id"])
        return False

    logger.info("[FROG] Found frog %s (%s). Real estimate: %s (%s)", selected["id"], selected["title"], profit, selected.get("currency", "USD"))
    if selected.get("source") == "db":
        await conn.execute("UPDATE tasks SET is_frog=0")
        await conn.execute("UPDATE tasks SET is_frog=1 WHERE id=?", (selected["id"],))
        await conn.commit()

    bot_runtime = _as_bot_runtime(bot_client)
    if bot_runtime and team_group_id:
        try:
            await bot_runtime.send_message(team_group_id, _format_frog_message(selected, profit), parse_mode="HTML")
            _save_state(today_str, signature)
            return True
        except Exception as exc:
            logger.error("[FROG] Failed to send telegram message: %s", exc)
    return False

async def daily_frog_loop(bot_client, team_group_id):
    """Async loop that runs every minute and triggers at 09:00.

    ``bot_client`` is the @jonairobot bot client — the brief is always sent
    from the bot account, not the userbot.
    """
    from src.time_utils import get_local_now
    await asyncio.sleep(10)
    logger.info("[FROG] Daily frog loop started.")
    last_run_date = None

    while True:
        try:
            now = get_local_now()
            today_str = now.strftime("%Y-%m-%d")
            if now.hour == 9 and now.minute == 0 and last_run_date != today_str:
                await send_daily_frog_brief(bot_client, team_group_id)
                last_run_date = today_str
        except Exception as e:
            logger.error(f"[FROG] Error in loop: {e}")
        await asyncio.sleep(30)
