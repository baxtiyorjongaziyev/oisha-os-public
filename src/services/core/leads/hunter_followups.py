"""Durable, append-only retries for different Instagram notes arriving together."""
import asyncio
import hashlib
import json
import time

from .hunter import BUSY, INBOUND, INSTAGRAM, WriteResult, identity_keys, normalize_phone


def stamp(candidate):
    """Only single-phone requests fully reconstructible from the journal qualify."""
    sender = candidate.external_id or ""
    if (candidate.source != INSTAGRAM or candidate.kind != INBOUND or not candidate.note
            or not sender.startswith("ig:") or not sender[3:].strip()
            or not normalize_phone(candidate.phone) or candidate.username
            or candidate.custom_fields or candidate.require_sender_match):
        return ""
    intent = [sender, normalize_phone(candidate.phone), (candidate.name or "").strip(), candidate.note]
    return ":ig:" + hashlib.sha256(json.dumps(intent).encode()).hexdigest()


async def enqueue(writer, candidate, name, phone, day, signature):
    # Capture evidence of the holder in the INSERT itself. A different sender, a
    # different number, a restricted payload or a released lease cannot qualify.
    keys = identity_keys(candidate)
    now = int(time.time())
    rows = await writer._sql(
        """INSERT INTO hunter_candidates
           (dedup_key,source,kind,name,phone,external_id,note,state,lead_id,
            attempts,error,day,created_at,changed_at)
           SELECT ?,?,?,?,?,?,?,
                  CASE WHEN eligible THEN 'pending' ELSE 'review' END,
                  CASE WHEN eligible THEN target END,0,
                  CASE WHEN eligible THEN 'ig_followup' ELSE 'ig_overlap_unverified' END,?,?,?
           FROM (
               SELECT count(*)=2 AND count(claim_owner)=2 AND count(DISTINCT claim_owner)=1
                      AND count(DISTINCT lead_id)<=1 AND max(claim_owner) GLOB '*:ig:*' AS eligible,
                      max(lead_id) AS target, max(claim_owner) AS holder
               FROM hunter_keys WHERE key IN (?,?)
           )
           WHERE NOT coalesce(eligible AND substr(holder,-length(?))=?,0)
              AND NOT EXISTS (
                  SELECT 1 FROM hunter_candidates WHERE source='instagram' AND state='pending'
                  AND external_id=? AND phone=? AND name=? AND note=? AND kind='inbound'
                  AND custom_fields IS NULL
              )
           RETURNING id""",
        [keys[0], INSTAGRAM, INBOUND, name, phone, candidate.external_id, candidate.note,
         day, now, now, *keys, signature, signature, candidate.external_id, phone, name, candidate.note],
    )
    return bool(rows)


async def _expected(writer, row):
    rows = await writer._sql(
        """SELECT lead_id,name,note FROM hunter_candidates WHERE id>? AND external_id=?
           AND phone=? AND source='instagram' AND state IN ('duplicate','sent')
           AND lead_id>0 ORDER BY id""", [row["id"], row["external_id"], row["phone"]],
    )
    if any(r["note"] == row["note"] and r["name"] == row["name"] for r in rows):
        return "delivered"
    ids = {r["lead_id"] for r in rows}
    if row["lead_id"]:
        ids.add(row["lead_id"])
    return ids.pop() if len(ids) == 1 else None


async def _verified(writer, candidate, claim, expected):
    from .hunter import _CLOSED_STATUSES
    from ..crm.amocrm_pipeline_config import SALES_PIPELINE_ID

    if type(expected) is not int or expected <= 0:
        return False
    for key in claim.keys:
        if await writer._known_lead([key]) != expected:
            return False
    lead = await writer.amocrm.get_lead(expected)
    if (not lead or type(lead.get("id")) is not int or lead["id"] != expected
            or lead.get("is_deleted") or type(lead.get("status_id")) is not int
            or lead["status_id"] <= 0 or lead["status_id"] in _CLOSED_STATUSES):
        return False
    active = await asyncio.to_thread(
        writer.amocrm.find_active_lead_by_phone, normalize_phone(candidate.phone), SALES_PIPELINE_ID,
    )
    return bool(active and type(active.get("id")) is int and active["id"] == expected)


async def deliver(writer, candidate, claim, log, row):
    expected = await _expected(writer, row)
    if expected == "delivered":
        return WriteResult(False, "superseded")
    if not await _verified(writer, candidate, claim, expected):
        await log("review", error="ig_followup_unverified")
        return WriteResult(False, "review", error="ig_followup_unverified")
    return await writer._append(candidate, claim, expected, log)


async def busy(writer, candidate, claim, log, name, phone, day, attempts, signature):
    if not (signature and claim is None and attempts == 1
            and await enqueue(writer, candidate, name, phone, day, signature)):
        await log(BUSY, error="in_flight")
    return WriteResult(False, BUSY, error="in_flight")
