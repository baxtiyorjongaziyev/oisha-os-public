"""Incoming amoCRM requests ("Неразобранное"): a full mirrored list and checked accept or decline.

The list is short, so every sync reads all of it and replaces one metadata value at once.
A request handled in amoCRM therefore disappears here without deletion bookkeeping.
"""
from __future__ import annotations

import json
import logging
import re

from . import write_scope
from .remote import RemoteMissing, RemoteUnavailable

logger = logging.getLogger(__name__)
PATH = "/api/v4/leads/unsorted"
META = "unsorted"
UID = r"[A-Za-z0-9_-]{1,128}"
MAX_PAGES = 20
LOST_STATUS_ID = 143
_CATEGORIES = {"forms": "Sayt formasi", "sip": "Qoʻngʻiroq", "mail": "Pochta"}
# Our own Telegram bridge writes to amoCRM as an "amo.ext." channel.
_SERVICES = (("instagram_business_comments", "Instagram izohi"), ("instagram", "Instagram"),
             ("amo.ext.", "Telegram"), ("telegram", "Telegram"), ("whatsapp", "WhatsApp"),
             ("facebook", "Facebook"))


def _object(value):
    return value if isinstance(value, dict) else {}


def _text(value, limit):
    return " ".join(value.split())[:limit] if isinstance(value, str) else ""


def _source(category, meta, source_name):
    service = str(meta.get("service") or source_name or "").lower()
    if category in _CATEGORIES:
        return _CATEGORIES[category]
    return next((label for key, label in _SERVICES if key in service), "Suhbat")


def parse(row):
    """Only what the card shows. Avatars, IP addresses, links and chat IDs are not kept."""
    row = _object(row)
    uid = row.get("uid")
    if not isinstance(uid, str) or not re.fullmatch(UID, uid):
        return None
    meta = _object(row.get("metadata"))
    sender = meta.get("from")
    name = _object(meta.get("client")).get("name") or (
        _object(sender).get("name") or _object(sender).get("email") if isinstance(sender, dict)
        else sender) or meta.get("form_name") or meta.get("phone")
    leads = _object(row.get("_embedded")).get("leads")
    ids = [item.get("id") for item in leads if isinstance(item, dict)] if isinstance(leads, list) else []
    created = row.get("created_at")
    return {
        "uid": uid, "pipeline_id": row.get("pipeline_id"),
        "lead_id": ids[0] if len(ids) == 1 and type(ids[0]) is int and ids[0] > 0 else None,
        "source": _source(row.get("category"), meta, row.get("source_name")),
        "name": _text(str(name or ""), 120),
        "text": _text(meta.get("last_message_text") or meta.get("subject"), 200),
        "created_at": created if type(created) is int else None,
    }


async def _page(remote, params):
    data = await remote.request("get", PATH, params=params)
    embedded = data.get("_embedded")
    if not isinstance(embedded, dict) or (embedded and META not in embedded):
        raise RemoteUnavailable("amocrm_invalid_collection")
    rows = embedded.get(META, [])
    if not isinstance(rows, list):
        raise RemoteUnavailable("amocrm_invalid_collection")
    return rows, bool(_object(data.get("_links")).get("next"))


async def pull(sync):
    """Replace the list after a complete read. A failure keeps the last list and its older time."""
    items = {}
    now = int(sync.clock())
    await sync.renew()
    try:
        for page in range(1, MAX_PAGES + 1):
            rows, more = await _page(sync.remote, {
                "page": page, "limit": 250, "order[created_at]": "desc"})
            for row in rows:
                item = parse(row)
                if item is None:
                    raise RemoteUnavailable("amocrm_invalid_collection")
                items[item["uid"]] = item
            if not more:
                break
        else:
            raise RemoteUnavailable("unsorted_page_limit")
    except Exception as exc:
        logger.warning("CRM unsorted list unavailable: %s", type(exc).__name__)
        return
    await sync._checkpoint({META: {"checked_at": now, "items": list(items.values())}})


async def _open_operations(store):
    from .journal import public_operation

    rows = await store.sql(
        """SELECT * FROM parallel_crm_outbox
           WHERE state IN ('queued','sending','uncertain','conflict')
           AND json_type(patch,'$.unsorted')='object'""")
    return {json.loads(row["patch"])["unsorted"]["uid"]: public_operation(row) for row in rows}


def stages(pipeline):
    """The inbox stage and the stage an accepted request enters, in amoCRM order."""
    rows = _object(_object(pipeline).get("_embedded")).get("statuses") or []
    inbox = next((row for row in rows if row.get("type") == 1), None)
    ordered = sorted((row for row in rows if row.get("type") != 1 and row["id"] not in (142, 143)),
                     key=lambda row: row.get("sort") or 0)
    return inbox, ordered[0] if ordered else None


async def board(store, pipeline_id, query=""):
    """None until the first successful read: a missing list must not look like zero requests."""
    saved = await store.meta(META)
    if not saved:
        return None
    needle = query.strip().casefold()
    items = [item for item in saved["items"] if item["pipeline_id"] == pipeline_id
             and needle in item["name"].casefold()]
    operations = await _open_operations(store)
    _, target = stages(await store.get("pipelines", pipeline_id))
    return {"checked_at": saved["checked_at"], "total": len(items),
            "target": target.get("name") if target else None,
            "items": [{**item, "operation": operations.get(item["uid"])} for item in items]}


async def find(store, uid):
    saved = await store.meta(META) or {"items": []}
    return next((item for item in saved["items"] if item["uid"] == uid), None)


def is_decision(operation):
    return "unsorted" in json.loads(operation["patch"])


async def _listed(sync, uid):
    await sync.renew()
    rows, _ = await _page(sync.remote, {"filter[uid]": uid, "limit": 250})
    return next((item for item in map(parse, rows) if item and item["uid"] == uid), None)


async def _lead(sync, lead_id):
    """The live lead, or None once amoCRM has moved it to the trash."""
    await sync.renew()
    try:
        data = await sync.remote.request("get", f"/api/v4/leads/{lead_id}")
    except RemoteMissing:
        return None
    if "id" not in data or data.get("is_deleted") is True:
        return None
    if data["id"] != lead_id or type(data.get("status_id")) is not int:
        raise RemoteUnavailable("amocrm_lead_id_mismatch")
    return data


async def _done(sync, lead_id, decision):
    """Both records must agree: the request left the inbox and the lead has the expected fate."""
    if await _listed(sync, decision["uid"]):
        return False
    lead = await _lead(sync, lead_id)
    if decision["action"] == "decline":
        return lead is None or lead["status_id"] == LOST_STATUS_ID
    # An amoCRM automation may move the lead further at once, so any working stage is a success.
    return lead is not None and lead["status_id"] != decision["inbox_id"]


async def _send(sync, decision):
    path = f"{PATH}/{decision['uid']}/"
    if decision["action"] == "accept":
        receipt = await sync.remote.request("post", path + "accept",
                                            json={"status_id": decision["status_id"]})
    else:
        receipt = await sync.remote.request("delete", path + "decline", json={})
    if receipt.get("uid") != decision["uid"]:
        raise RemoteUnavailable("amocrm_invalid_write_receipt")


async def dispatch(sync, operation, decision):
    """Check, send once, read back. An unclear outcome is only read again, never repeated."""
    key, lead_id, store = operation["id"], operation["lead_id"], sync.store
    if operation["state"] == "uncertain":
        done = await _done(sync, lead_id, decision)
        if await write_scope.verify(store, operation, "uncertain"):
            await store.transition(key, "uncertain", "applied" if done else "conflict",
                                   "matched_after_uncertain" if done else "ambiguous_write_review_required")
        return
    live = await _listed(sync, decision["uid"])
    if live is None:
        # Somebody handled it in amoCRM first. Nothing was sent and nothing is left to review.
        await store.transition(key, "queued", "discarded", "unsorted_gone")
        return
    if live["lead_id"] != lead_id or live["pipeline_id"] != decision["pipeline_id"]:
        await store.transition(key, "queued", "conflict", "remote_changed")
        return
    await sync.renew()
    if not await store.transition(key, "queued", "sending"):
        return
    try:
        if not await write_scope.verify(store, operation, "sending"):
            return
        await _send(sync, decision)
        if not await _done(sync, lead_id, decision):
            raise RemoteUnavailable("amocrm_stale_unsorted_readback")
        if await write_scope.verify(store, operation, "sending", sent=True):
            await store.transition(key, "sending", "applied",
                                   "unsorted_" + decision["action"] + "_verified")
    except Exception:
        await store.transition(key, "sending", "uncertain", "write_outcome_unknown")
        raise
