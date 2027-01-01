"""Read-only evidence for the quiet-period checks shared by reminders and ownership."""
from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable
from typing import Any

from src.services.call_analytics.sales_control import _get_paged, _int

CALL_TYPES = ("call_in", "call_out")
CALL_TASK = 1
FOLLOW_UP = re.compile(
    r"\b(?:aloqa\b|boglan|qongiroq|telefon\s+(?:qil|et)|gaplash|call(?:back)?\b|(?:пере|по)?звон|связ)",
    re.IGNORECASE,
)
AUTOMATIC = re.compile(r"^\W*(?:oisha\b|ai\b|vazifa\s*:|stagnatsiya\b|javobsiz qongiroq|salescoach\b)")


def _contact_ids(lead: dict) -> set[int]:
    # "with=contacts" returns an explicit empty list even for an unlinked lead.
    contacts = lead["_embedded"]["contacts"]
    if not isinstance(contacts, list) or any(not _int(c.get("id")) for c in contacts):
        raise ValueError("Incomplete contact links")
    return {_int(c["id"]) for c in contacts}


def _call_times(
    session: Any, base: str, entity: str, since: int, before: int, ids: set[int] | None,
) -> dict[int, list[int]]:
    times = defaultdict(list)
    if ids == set():
        return times
    params = [
        ("limit", 250), ("filter[updated_at][from]", since),
        *[("filter[note_type][]", kind) for kind in CALL_TYPES],
        *[("filter[entity_id][]", i) for i in sorted(ids or ())],
    ]
    notes = _get_paged(session, base, f"/api/v4/{entity}/notes", params, "notes", max_pages=120, strict=True)
    for note in notes:
        if note.get("note_type") not in CALL_TYPES:
            continue
        entity_id, ts = int(note["entity_id"]), int(note["created_at"])
        if not since <= ts < before:
            continue
        call = note["params"]
        # 4 = answered. A later missed attempt never replaces a connected call.
        if int(call["duration"]) > 0 and int(call.get("call_status", 4)) == 4:
            times[entity_id].append(ts)
    return times


def linked_calls(
    session: Any, base: str, leads: Iterable[dict], since: int, before: int, *, scoped: bool = False,
) -> dict[int, list[int]]:
    """Batch the daily scan, scope the hourly check to the single lead and its contacts."""
    links = {_int(lead["id"]): _contact_ids(lead) for lead in leads}
    if not links:
        return {}
    contact_ids = {cid for ids in links.values() for cid in ids}
    calls = _call_times(session, base, "leads", since, before, set(links) if scoped else None)
    contacts = _call_times(session, base, "contacts", since, before, contact_ids if scoped else None)
    return {lid: calls.get(lid, []) + [ts for cid in ids for ts in contacts.get(cid, ())] for lid, ids in links.items()}


def _manual_callback(task: dict) -> bool:
    """A CRM service account can also be a nonzero creator. Require an actual call action."""
    if _int(task.get("task_type_id")) != CALL_TASK or _int(task.get("created_by")) <= 0:
        return False
    text = re.sub(r"['ʻʼ‘’`]", "", str(task.get("text") or "")).strip().lower()
    if text.startswith("🤖") or AUTOMATIC.match(text) or "telefon raqamini aniqlashtirib" in text:
        return False
    return bool(FOLLOW_UP.search(text))


def scheduled_callbacks(session: Any, base: str, at: int, lead_id: int | None = None) -> set[int]:
    """Protect an explicit future callback, never turn a scheduled task into contact evidence."""
    params = [
        ("limit", 250), ("filter[entity_type]", "leads"), ("filter[is_completed]", 0),
        ("filter[complete_till][from]", at),
    ]
    if lead_id:
        params.append(("filter[entity_id][]", lead_id))
    pending = set()
    for task in _get_paged(session, base, "/api/v4/tasks", params, "tasks", max_pages=60, strict=True):
        if task["entity_type"] != "leads" or task["is_completed"] or int(task["complete_till"]) < at:
            continue
        if _manual_callback(task):
            pending.add(int(task["entity_id"]))
    return pending
