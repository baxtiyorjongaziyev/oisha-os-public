"""
Graceful drain and shutdown watcher.
"""
from __future__ import annotations

import asyncio
import logging
import os
import threading
from typing import Any

from src.context import app_ctx
from src.services.utils.scan_shutdown import request_scan_stop
from src.entrypoint.daemon_tasks import _is_shutdown_daemon_task, stop_health_check_api

logger = logging.getLogger("OishaBootstrap")


EXIT_GRACE_SECONDS = 10.0


def _force_exit() -> None:
    logger.warning("[SHUTDOWN] Worker threads still busy after drain; exiting now.")
    logging.shutdown()
    os._exit(0)


def arm_exit_deadline(seconds: float = EXIT_GRACE_SECONDS) -> None:
    """Bound interpreter exit after the drain.

    asyncio.run() joins executor threads, so one hung blocking call (e.g. Google
    Sheets) kept the stopped process alive for 60+ seconds with the API down.
    """
    timer = threading.Timer(seconds, _force_exit)
    timer.daemon = True
    timer.start()


_SCHEDULE_NAMES = frozenset({
    "oisha_moliya_hisobotlari", "hisobchi_gap_report_loop",
    "sales_learning", "oisha_skill_learner", "cockpit_autopilot_loop",
    "session_reconnect_loop", "tg_amo_automerge_loop", "team_negotiation_loop",
    "userbot_owner_heartbeat", "userbot_session_keepalive", "parallel-crm", "capi-platform",
})

# Only unwrap a known schedule boundary. A sleep inside a send or retry is active work.
_SLOT_WRAPPERS = {
    "rop_morning_loop": "_slot_loop",
    "rop_midday_loop": "_slot_loop",
    "rop_evening_loop": "_slot_loop",
    "oisha_skill_learner": "run_skill_learner_loop",
}
_EVENT_LOOPS = {"parallel-crm": "worker", "sales_reminder_loop": "sales_reminder_loop"}


def _between_runs(task: asyncio.Task) -> bool:
    from src.bootstrap.orchestration.schedulers import _BACKGROUND_TASKS

    coro, name = task.get_coro(), task.get_name()
    waiting = getattr(coro, "cr_await", None)
    if name in _EVENT_LOOPS and getattr(coro, "__name__", "") == _EVENT_LOOPS[name]:
        if getattr(waiting, "cr_code", None) is asyncio.wait_for.__code__:
            wake = getattr(waiting, "cr_await", None)
            return getattr(wake, "cr_code", None) is asyncio.Event.wait.__code__
    if name in _SLOT_WRAPPERS and getattr(waiting, "__name__", "") == _SLOT_WRAPPERS[name]:
        waiting = getattr(waiting, "cr_await", None)
    elif task not in _BACKGROUND_TASKS and name not in _SCHEDULE_NAMES:
        if getattr(coro, "__qualname__", "") != "AdminHandlersMixin.register_admin_handlers.<locals>.heartbeat":
            return False
    return getattr(waiting, "cr_code", None) is asyncio.sleep.__code__


async def _stop_idle_schedules(tasks, timeout: float = 1) -> None:
    """Cancel only known idle loops. Some workers catch cancellation and return."""
    idle = [task for task in tasks if not task.done() and not task.cancelling() and _between_runs(task)]
    for task in idle:
        task.cancel()
    if idle:
        stopped, _ = await asyncio.wait(idle, timeout=timeout)
        logger.info("[SHUTDOWN] Idle schedules stopped: %d", len(stopped))


async def _pause_ingress(head) -> None:
    """Stop intake before sampling handlers. Keep the bot session open for replies."""
    pause = getattr(getattr(head, "dispatcher", None), "stop_polling", None)
    if pause is None or not getattr(head, "running", False):
        return
    try:
        await asyncio.wait_for(pause(), timeout=3)
    except Exception as exc:  # noqa: BLE001 - continue to drain even if ingress failed
        logger.warning("[SHUTDOWN] Polling pause failed: %s", type(exc).__name__)


async def _drain_tasks(tasks, timeout: float) -> set:
    """Recheck active schedules when they return to their next idle interval."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    pending = set(tasks)
    request_scan_stop(pending)
    while pending and (remaining := deadline - loop.time()) > 0:
        await _stop_idle_schedules(pending, timeout=min(remaining, 1))
        pending = {t for t in pending if not t.done() and not _is_shutdown_daemon_task(t)}
        if pending:
            _, pending = await asyncio.wait(pending, timeout=min(0.25, max(0, deadline - loop.time())))
    return pending


async def graceful_drain(
    client: Any,
    bot_client: Any,
    msg_controller: Any,
    health_api_task: Any,
    m: Any = None,
) -> None:
    drain_deadline = 25.0
    logger.info(f"[SHUTDOWN] Draining in-flight tasks for up to {drain_deadline}s...")
    await _pause_ingress(app_ctx.aiogram_bot_head)
    current = asyncio.current_task()
    pending = {task for task in asyncio.all_tasks() if task is not current and not task.done()}
    still_pending = await _drain_tasks(pending, drain_deadline)
    if still_pending:
        remaining = sorted({getattr(t.get_coro(), "__qualname__", "unknown") for t in still_pending})
        logger.warning("[SHUTDOWN] %d task(s) exceeded drain deadline. Coroutines: %s",
                       len(still_pending), ", ".join(remaining))
    if client is not None:
        try:
            await client.disconnect()
            logger.info("[SHUTDOWN] Userbot client disconnected.")
        except Exception as e:
            logger.warning(f"[SHUTDOWN] Userbot disconnect error: {e}")
        # Egalik lock'ni bo'shatish — keyingi instance darhol olsin,
        # TTL tugashini kutmasin (normal systemd restart tez bo'lsin).
        try:
            from src.services.core.telegram.session_store import release_session_ownership

            await asyncio.to_thread(release_session_ownership)
        except Exception as e:
            logger.warning(f"[SHUTDOWN] Userbot ownership release error: {e}")
    if app_ctx.aiogram_bot_head is not None:
        try:
            await app_ctx.aiogram_bot_head.stop()
        except Exception as e:
            logger.warning(f"[SHUTDOWN] Aiogram bot head stop error: {e}")
    elif bot_client is not None:
        try:
            await bot_client.disconnect()
            logger.info("[SHUTDOWN] Bot client disconnected.")
        except Exception as e:
            logger.warning(f"[SHUTDOWN] Bot disconnect error: {e}")
    try:
        await msg_controller.db.close()
        logger.info("[SHUTDOWN] DB closed.")
    except Exception as e:
        logger.warning(f"[SHUTDOWN] DB close error: {e}")
    await stop_health_check_api(health_api_task)
    logger.info("[SHUTDOWN] API server stopped.")
