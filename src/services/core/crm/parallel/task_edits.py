"""Complete, move or reword one existing amoCRM task: one PATCH, then a readback."""
from __future__ import annotations

from typing import Any

from . import write_scope
from .remote import RemoteMissing, RemoteUnavailable, write_receipt
from .schema import baseline

# What the author saw. Any difference in amoCRM means somebody else acted first.
_SEEN = ("text", "complete_till", "is_completed", "updated_at")


def open_task(task: Any, lead_id: int, task_id: int) -> bool:
    return (belongs(task, lead_id, task_id) and not task.get("is_deleted")
            and task.get("is_completed") is False)


def belongs(task: Any, lead_id: int, task_id: int) -> bool:
    return (isinstance(task, dict) and type(task.get("id")) is int and task["id"] == task_id
            and type(task.get("entity_id")) is int and task["entity_id"] == lead_id
            and task.get("entity_type") == "leads")


def snapshot(task: dict) -> dict:
    return {key: task.get(key) for key in _SEEN}


def _same_text(left: Any, right: str) -> bool:
    # amoCRM may trim the ends or store Windows line breaks.
    return isinstance(left, str) and " ".join(left.split()) == " ".join(right.split())


def matches(task: dict, change: dict) -> bool:
    if "result" in change:
        result = task.get("result")
        return (task.get("is_completed") is True and isinstance(result, dict)
                and _same_text(result.get("text"), change["result"]))
    return (task.get("is_completed") is False
            and ("text" not in change or _same_text(task.get("text"), change["text"]))
            and ("complete_till" not in change or task.get("complete_till") == change["complete_till"]))


def body(change: dict) -> dict:
    if "result" in change:
        return {"is_completed": True, "result": {"text": change["result"].strip()}}
    found = {key: change[key] for key in ("text", "complete_till") if key in change}
    if "text" in found:
        found["text"] = found["text"].strip()
    return found


async def _read(remote, lead_id: int, task_id: int) -> dict | None:
    """The live task, or None when it is gone. A malformed answer is an error, not a loss."""
    try:
        task = await remote.request("get", f"/api/v4/tasks/{task_id}")
    except RemoteMissing:
        return None
    if type(task.get("id")) is not int:
        # An empty 204 answer to a single read.
        if task == {"_embedded": {}}:
            return None
        raise RemoteUnavailable("amocrm_invalid_response")
    if not belongs(task, lead_id, task_id) or task.get("is_deleted"):
        return None
    if type(task.get("is_completed")) is not bool or type(task.get("updated_at")) is not int:
        raise RemoteUnavailable("amocrm_invalid_response")
    return task


def _refusal(task: dict, seen: Any, state: str) -> str | None:
    if state != "queued":
        return "ambiguous_write_review_required"
    if task["is_completed"]:
        return "task_closed"
    return None if snapshot(task) == seen else "task_changed"


async def dispatch(sync, operation, lead, patch, seen):
    store, key, state = sync.store, operation["id"], operation["state"]
    change, lead_id = patch["task_update"], lead["id"]
    await sync.renew()
    task = await _read(sync.remote, lead_id, change["id"])
    if task is None:
        await store.transition(key, state, "conflict", "task_missing")
        return
    if not await store.upsert_for_operation("tasks", task, int(sync.clock()), key, state):
        return
    if matches(task, change):
        reason = "matched_before_send" if state == "queued" else "matched_after_uncertain"
        await store.transition(key, state, "applied", reason)
        return
    refusal = _refusal(task, seen, state)
    if refusal:
        await store.transition(key, state, "conflict", refusal)
        return
    if await store.transition(key, "queued", "sending"):
        await _send(sync, operation, lead, change)


async def _send(sync, operation, lead, change):
    store, key, lead_id = sync.store, operation["id"], lead["id"]
    try:
        if not await write_scope.verify(store, operation, "sending"):
            return
        response = await sync.remote.request("patch", f"/api/v4/tasks/{change['id']}", json=body(change))
        # One task may be acknowledged flat, exactly like one lead.
        receipt = write_receipt(response, "tasks" if "_embedded" in response else "leads")
        if receipt["id"] != change["id"]:
            raise RemoteUnavailable("amocrm_invalid_patch_receipt")
        actual = await _read(sync.remote, lead_id, change["id"])
        latest = await sync.remote.lead(lead_id)
        now = int(sync.clock())
        if not await store.upsert_for_operation("leads", latest, now, key, "sending"):
            return
        if actual and not await store.upsert_for_operation("tasks", actual, now, key, "sending"):
            return
        verified = (actual is not None and matches(actual, change) and not latest.get("is_deleted")
                    and baseline(latest)["seller_enum"] == baseline(lead)["seller_enum"])
        if verified and not await write_scope.verify(store, operation, "sending", sent=True):
            return
        await store.transition(key, "sending", "applied" if verified else "conflict",
                               "task_verified_after_send" if verified else "readback_mismatch")
    except Exception:
        await store.transition(key, "sending", "uncertain", "write_outcome_unknown")
        raise
