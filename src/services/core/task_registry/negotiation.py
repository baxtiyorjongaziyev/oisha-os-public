"""Internal bot scheduling. Agree on a work window without claiming completion."""
import datetime as dt
import os

from src.services.core.task_registry.store import TaskRegistryError, check_domain
from src.time_utils import get_local_now


async def schedule(registry, requester, fields, *, now=None):
    payload = fields.get("payload") or {}
    if payload.get("protocol") != "internal-window-v1":
        return await registry.create(created_by=requester, **fields)
    if os.getenv("OISHA_INTERNAL_NEGOTIATION") != "1":
        raise TaskRegistryError("automatic_negotiation_disabled")
    owner, domain = fields["owner"], fields["domain"]
    check_domain(domain, owner)
    key = fields.get("idempotency_key") or ""
    if requester == owner or not key.startswith(f"{requester}:{domain}:") or domain == "general":
        raise TaskRegistryError("invalid_negotiation")
    window = payload.get("days", 1)
    if type(window) is not int or not 1 <= window <= 30:
        raise TaskRegistryError("invalid_window")
    now = now or get_local_now()
    # Each role reserves an extra working day per five active tasks, capped at three.
    pending = await registry.list(owner=owner, viewer=owner, status="active", limit=15)
    extra = len(pending) // 5
    day = now.date()
    left = window + extra
    while left:
        day += dt.timedelta(days=1)
        if day.weekday() < 5:
            left -= 1
    due = dt.datetime.combine(day, dt.time(18), tzinfo=now.tzinfo)
    agreement = {"protocol": "internal-window-v1", "requested_workdays": window,
                 "extra_workdays": extra, "resolution": "counter_accepted" if extra else "accepted"}
    task = await registry.create(created_by=requester, **dict(fields, due_at=due.isoformat(), payload=agreement))
    existing = task.get("payload") or {}
    if (task["owner"] != owner or task["domain"] != domain or task["title"] != fields["title"].strip()
            or existing.get("protocol") != agreement["protocol"] or existing.get("requested_workdays") != window):
        raise TaskRegistryError("idempotency_conflict")
    return task
