"""Let scheduled scans finish the current item when the process is draining."""
from __future__ import annotations

import asyncio
import logging
from weakref import WeakSet

_SCANS = frozenset({
    "tg_amo_automerge_loop", "call_analysis_loop",
    "instagram_comment_backfill_loop", "marketing_attribution_loop",
})
_stopping: WeakSet[asyncio.Task] = WeakSet()
logger = logging.getLogger(__name__)


def request_scan_stop(tasks) -> None:
    """Only flag the running scheduler instances, never web requests or future runs."""
    _stopping.update(task for task in tasks if task.get_name() in _SCANS)


def scan_checkpoint() -> None:
    """Call between complete records, outside transactions and retry sequences."""
    if not _stopping:
        return
    task = asyncio.current_task()
    if task is not None and task in _stopping:
        logger.info("[SHUTDOWN] Scan stopped between records: %s", task.get_name())
        raise asyncio.CancelledError
