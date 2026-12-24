"""Manual lead creation requires a matching contact, remote deal and local receipt."""
from __future__ import annotations

import asyncio
import json
import time

from ..seller_field import lead_seller_enum
from .remote import write_receipt


class ManualIntakeUnverified(RuntimeError):
    """No customer-facing ID or additional write is safe."""


def created_id(body, kind, *, strict):
    if not strict:
        return body.get("_embedded", {}).get(kind, [{}])[0].get("id")
    # Unlike an edit, collection creation cannot return a flat PATCH response.
    if not isinstance(body, dict) or "_embedded" not in body:
        raise ManualIntakeUnverified
    return write_receipt(body, kind)["id"]


def verify(lead, remote_id, contact_id, payload):
    if (type(lead.get("id")) is not int or lead["id"] != remote_id
            or lead.get("is_deleted") or type(contact_id) is not int or contact_id <= 0):
        raise ManualIntakeUnverified
    links = (lead.get("_embedded") or {}).get("contacts")
    if (not isinstance(links, list) or len(links) != 1 or not isinstance(links[0], dict)
            or type(links[0].get("id")) is not int or links[0]["id"] != contact_id):
        raise ManualIntakeUnverified
    pipeline = payload.get("pipeline_id")
    if pipeline is not None and (type(lead.get("pipeline_id")) is not int or lead["pipeline_id"] != pipeline):
        raise ManualIntakeUnverified
    fields = payload.get("custom_fields")
    if fields:
        expected = lead_seller_enum({"custom_fields_values": fields})
        if expected is None or lead_seller_enum(lead) != expected:
            raise ManualIntakeUnverified


async def confirm(store, key, lead, contact_id, payload):
    """Never overwrite an intervening mirror update. Commit against the exact version inspected."""
    remote_id = lead["id"]
    await store.sql(
        """INSERT INTO parallel_crm_entities(kind,id,owner_id,payload,observed_at)
           SELECT 'leads',?,?,?,? WHERE EXISTS (
               SELECT 1 FROM parallel_crm_intake WHERE fingerprint=? AND state='sending')
           ON CONFLICT(kind,id) DO NOTHING""",
        [remote_id, lead.get("responsible_user_id"), json.dumps(lead, ensure_ascii=False), int(time.time()), key],
    )
    rows = await store.sql(
        "SELECT payload FROM parallel_crm_entities WHERE kind='leads' AND id=?", [remote_id],
    )
    if len(rows) != 1:
        raise ManualIntakeUnverified
    raw = rows[0]["payload"]
    current = json.loads(raw)
    verify(current, remote_id, contact_id, payload)
    if current["updated_at"] < lead["updated_at"]:
        raise ManualIntakeUnverified
    receipt = await store.sql(
        """UPDATE parallel_crm_intake SET state='verified',remote_id=?,payload='{}'
           WHERE fingerprint=? AND state='sending'
             AND EXISTS (SELECT 1 FROM parallel_crm_entities WHERE kind='leads' AND id=? AND payload=?)
           RETURNING remote_id""", [remote_id, key, remote_id, raw],
    )
    if len(receipt) != 1 or receipt[0]["remote_id"] != remote_id:
        raise ManualIntakeUnverified


async def add_note(client, lead_id, text):
    """An unconfirmed note must never turn a verified deal into a retryable creation."""
    try:
        result = await asyncio.to_thread(client.add_lead_note, lead_id, text)
        write_receipt(result, "notes")
        return True
    except Exception:
        return False
