"""One POST per journal entry, including when the result is ambiguous."""
from . import write_scope
from .remote import safe_note, write_receipt
from .schema import baseline, moved


async def publish(remote, lead, patch):
    lead_id = lead["id"]
    if "note" in patch:
        kind = "notes"
        path = f"/api/v4/leads/{lead_id}/notes"
        body = {"note_type": "common", "params": {"text": patch["note"]}}
    else:
        kind, path = "tasks", "/api/v4/tasks"
        body = dict(patch["task"], entity_id=lead_id, entity_type="leads",
                    responsible_user_id=lead["responsible_user_id"])
    response = await remote.request("post", path, json=[body])
    entity_id = write_receipt(response, kind)["id"]
    actual = await remote.request("get", f"{path}/{entity_id}")
    if (type(actual.get("id")) is not int or actual["id"] != entity_id
            or type(actual.get("entity_id")) is not int or actual["entity_id"] != lead_id
            or actual.get("is_deleted")):
        raise ValueError("Activity identity mismatch")
    if kind == "notes":
        if actual.get("note_type") != "common" or actual["params"].get("text") != patch["note"]:
            raise ValueError("Note mismatch")
        actual = safe_note(actual)
    elif any(type(actual.get(k)) is not type(v) or actual[k] != v for k, v in body.items()):
        raise ValueError("Task mismatch")
    return kind, actual


async def dispatch_activity(sync, operation, lead, patch):
    key = operation["id"]
    if operation["state"] != "queued":
        await sync.store.transition(key, "uncertain", "conflict", "manual_review_required")
        return
    if "task" in patch:
        from ..non_client_filter import is_lead_marked_as_non_client
        client = sync.remote.client
        blocked = lead["status_id"] in client.CLOSED_LEAD_STATUS_IDS
        if not blocked:
            blocked, _ = await is_lead_marked_as_non_client(client, lead["id"], lead_data=lead)
        if blocked:
            await sync.store.transition(key, "queued", "conflict", "task_not_allowed")
            return
        await sync.renew()
        latest = await sync.remote.lead(lead["id"])
        if latest.get("is_deleted") or moved(baseline(lead), baseline(latest), patch):
            await sync.store.upsert_for_operation("leads", latest, int(sync.clock()), key, "queued")
            await sync.store.transition(key, "queued", "conflict", "remote_changed")
            return
    if not await sync.store.transition(key, "queued", "sending"):
        return
    try:
        if not await write_scope.verify(sync.store, operation, "sending"):
            return
        kind, actual = await publish(sync.remote, lead, patch)
        # A note or task can advance updated_at. Only recheck who owns the lead.
        latest = await sync.remote.lead(lead["id"])
        now = int(sync.clock())
        if not await sync.store.upsert_for_operation("leads", latest, now, key, "sending"):
            return
        if latest.get("is_deleted") or baseline(latest)["seller_enum"] != baseline(lead)["seller_enum"]:
            await sync.store.transition(key, "sending", "conflict", "readback_mismatch")
            return
        if not await write_scope.verify(sync.store, operation, "sending", sent=True):
            return
        if not await sync.store.upsert_for_operation(kind, actual, now, key, "sending"):
            return
    except Exception:
        await sync.store.transition(key, "sending", "uncertain", "write_outcome_unknown")
        raise
    if await write_scope.verify(sync.store, operation, "sending", sent=True):
        reason = "note_verified_after_send" if kind == "notes" else "task_verified_after_send"
        await sync.store.transition(key, "sending", "applied", reason)
