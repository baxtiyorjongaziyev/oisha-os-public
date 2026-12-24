"""Archive legacy demo tasks and print a dry-run Frog brief preview on deploy."""
from __future__ import annotations

import asyncio
import sys


async def verify_prod_frog() -> int:
    from src.schedulers.frog_scheduler import archive_demo_tasks, preview_daily_frog_brief
    from src.services.core.notification_quality import is_demo_task

    archived = await archive_demo_tasks()
    msg, sel = await preview_daily_frog_brief()
    title = sel.get("title") if sel else None
    source = sel.get("source") if sel else None
    print(f"[FROG-VERIFY] archived_demo_rows={archived}, selected={title!r}, source={source}")
    if sel and is_demo_task(sel.get("title"), sel.get("description")):
        print(f"[FROG-VERIFY] ERROR: demo task selected: {sel!r}", file=sys.stderr)
        return 1
    if msg:
        print(msg)
    return 0


def main() -> int:
    return asyncio.run(verify_prod_frog())


if __name__ == "__main__":
    raise SystemExit(main())
