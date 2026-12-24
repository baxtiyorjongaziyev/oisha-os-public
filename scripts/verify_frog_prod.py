"""Archive legacy demo tasks and dry-run the Frog brief on deploy (no Telegram send)."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

# The deploy runs this file by path, so the repository root is not importable yet.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


async def verify_prod_frog() -> int:
    from src.database import get_db
    from src.schedulers.frog_scheduler import archive_demo_tasks, preview_daily_frog_brief
    from src.services.core.notification_quality import is_demo_task

    try:
        archived = await archive_demo_tasks()
        msg, sel = await preview_daily_frog_brief()
    finally:
        # An open connection keeps its worker thread, and so the process, alive.
        await get_db().close()

    # The brief names real clients and deal sums: keep it out of the deploy log.
    source = sel.get("source") if sel else None
    print(f"[FROG-VERIFY] archived_demo_rows={archived}, brief_ready={bool(msg)}, source={source}")
    if sel and is_demo_task(sel.get("title"), sel.get("description")):
        print("[FROG-VERIFY] ERROR: demo task selected", file=sys.stderr)
        return 1
    return 0


def main() -> int:
    return asyncio.run(verify_prod_frog())


if __name__ == "__main__":
    raise SystemExit(main())
