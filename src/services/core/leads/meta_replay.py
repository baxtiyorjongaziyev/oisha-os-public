"""Repeated Meta deliveries must not start parallel chains of retries."""
import json
import time

from .hunter import (
    DUPLICATE, FAILED, MAX_ATTEMPTS, PENDING, SALES_NEW_STATUS_ID,
    SALES_PIPELINE_ID, SENT, WriteResult, normalize_phone, retry_state,
)


async def _phone_check(phone, external_id=None):
    from .meta_phone import check

    return await check(phone, external_id=external_id)


async def _hold(log, candidate, reason, prior):
    if prior:
        return prior
    review = reason in ("ambiguous_phone", "event_seen", "identity_conflict")
    state = "review" if review else retry_state(candidate)
    await log(state, error=reason)
    return WriteResult(False, state, error=reason)


async def submit_checked(writer, candidate, attempts=1, *, log, send):
    from ..crm.amocrm.phone_lookup import PhoneLookupError, checked_writes

    prior = None
    phone = normalize_phone(candidate.phone)
    if candidate.source == "meta_lead_ads" and candidate.external_id:
        prior = await prior_result(writer, candidate)
        if prior and (prior.ok or prior.replayed or (attempts == 1 and prior.state != "review")):
            return prior
        if attempts > 1:
            prior = None
        mid = candidate.external_id[8:] if candidate.external_id.startswith("leadgen:") else ""
        event = candidate.external_id if mid.isascii() and mid.isdigit() else None
        reason = await _phone_check(phone, event) if phone or (event and candidate.username) else None
        if reason:
            return await _hold(log, candidate, reason, prior)
    with checked_writes():
        try:
            return await send()
        except PhoneLookupError as exc:
            return await _hold(log, candidate, exc.reason, prior)


async def existing_target(writer, candidate, phone, keys, is_dm):
    import asyncio
    from ..crm.amocrm.phone_lookup import verify_known
    from .hunter import _SALES_ONLY_SOURCES
    from .hunter_identities import resolve

    client = writer.amocrm
    current, error = await resolve(writer, keys, is_dm)
    if error:
        return None, error
    if phone and hasattr(client, "find_active_lead_by_phone"):
        args = (SALES_PIPELINE_ID,) if candidate.source in _SALES_ONLY_SOURCES else ()
        active = await asyncio.to_thread(client.find_active_lead_by_phone, phone, *args)
        if current is not None:
            sender = candidate.external_id or ""
            confirmed = (not active and sender.startswith(("tg:", "ig:")) and bool(sender[3:])
                         and await writer._known_lead([f"ext:{sender}"]) == current
                         and await writer._known_lead([f"phone:{phone}"]) in (None, current))
            verify_known(current, active, phone, confirmed)
        if active and active.get("id"):
            return int(active["id"]), None
    return current, None


async def _removed_brand(writer, candidate, row, stored):
    """Recognize one removed brand mapping while preserving corrected answers."""
    from ..instagram.leadgen_custom_fields import (
        FIELD_BRAND_NAME,
        extract_lead_custom_fields,
    )

    mid = candidate.external_id[8:]
    if (candidate.source != "meta_lead_ads" or not mid.isascii() or not mid.isdigit()
            or not row["phone"] or not (candidate.note or "").strip() or not isinstance(stored, list)):
        return None
    expected = extract_lead_custom_fields({}, mid)
    if candidate.custom_fields != expected or stored[:-1] != expected:
        return None
    last = stored[-1]
    if not isinstance(last, dict) or last.get("field_id") != FIELD_BRAND_NAME:
        return None
    values = last.get("values")
    if not isinstance(values, list) or len(values) != 1 or not isinstance(values[0], dict):
        return None
    brand = values[0].get("value")
    if (not isinstance(brand, str) or not brand.strip()
            or last != {"field_id": FIELD_BRAND_NAME, "values": [{"value": brand}]}):
        return None

    # A second Meta event for the same deal must not start another revenue/CAPI chain.
    history = await writer._sql(
        """SELECT id FROM hunter_candidates WHERE source=? AND state IN ('sent','duplicate')
           AND (external_id=? OR lead_id=?) LIMIT 2""",
        [candidate.source, candidate.external_id, row["lead_id"]],
    )
    if row["state"] != SENT or len(history) != 1 or history[0]["id"] != row["id"]:
        return WriteResult(False, "review", error="event_seen", replayed=True)
    return WriteResult(True, SENT, row["lead_id"], replayed=True)


async def prior_result(writer, candidate):
    if (candidate.username or candidate.require_sender_match
            or not candidate.external_id.startswith("leadgen:") or not candidate.external_id[8:].strip()):
        return None
    rows = await writer._sql(
        """SELECT id,state,error,lead_id,kind,name,phone,note,custom_fields,attempts
           FROM hunter_candidates WHERE source=? AND external_id=?
             AND state NOT IN ('busy','limited')
           ORDER BY id DESC LIMIT 1""",
        [candidate.source, candidate.external_id],
    )
    if not rows:
        return None
    row = rows[0]
    confirmed = row["state"] in (SENT, DUPLICATE) and (row["lead_id"] or 0) > 0
    exhausted = (row["state"] == FAILED and row["error"] == "amocrm_rejected"
                 and row["attempts"] >= MAX_ATTEMPTS and row["phone"])
    no_channel = row["state"] == FAILED and row["error"] == "no_contact_channel"
    if not (confirmed or exhausted or no_channel or row["state"] in (PENDING, "review")):
        return None
    # A corrected submission must remain eligible even after a previous failure.
    if (row["kind"] != candidate.kind or row["phone"] != normalize_phone(candidate.phone)
            or row["name"] != ((candidate.name or "").strip() or "Nomsiz")
            or row["note"] != candidate.note):
        return None
    stored = json.loads(row["custom_fields"] or "null")
    if stored != (candidate.custom_fields or None):
        if confirmed:
            return await _removed_brand(writer, candidate, row, stored)
        return None
    if exhausted:
        from ..crm.parallel.intake import unresolved

        payload = dict(name=row["name"], phone=row["phone"], price=0,
                       pipeline_id=SALES_PIPELINE_ID, status_id=SALES_NEW_STATUS_ID,
                       custom_fields=candidate.custom_fields)
        if not await unresolved(payload):
            return None
    if confirmed:
        # The scheduler may have succeeded before the delivery checkpoint was saved.
        return WriteResult(True, row["state"], row["lead_id"], replayed=True)
    return WriteResult(False, row["state"], row["lead_id"], row["error"])


# Keep history intact. A later delivery may carry corrected contact details.
# Apply the same condition at claim time in case a webhook arrived after selection.
_ELIGIBLE = """
state='pending' AND NOT EXISTS (
    SELECT 1 FROM hunter_candidates newer
    WHERE hunter_candidates.source='meta_lead_ads'
      AND hunter_candidates.external_id GLOB 'leadgen:?*'
      AND newer.source=hunter_candidates.source
      AND newer.external_id=hunter_candidates.external_id
      AND newer.id>hunter_candidates.id
      AND newer.state NOT IN ('busy','limited')
)
"""


async def pending_rows(writer, cutoff, limit, *, non_meta_after=None):
    return await writer._sql(
        "SELECT * FROM hunter_candidates WHERE " + _ELIGIBLE  # nosec B608 - constant predicate
        + " AND changed_at < ? AND (? IS NULL OR (id>? AND source!='meta_lead_ads')) ORDER BY id LIMIT ?",
        [cutoff, non_meta_after, non_meta_after, limit],
    )


async def claim_retry(writer, row_id, state):
    return await writer._sql(
        # A local form hold is not a new attempt. Preserve its precedence over the queued row.
        "UPDATE hunter_candidates SET state=?, "  # nosec B608
        "changed_at=CASE WHEN ?='review' THEN changed_at ELSE ? END WHERE id=? AND "
        + _ELIGIBLE + " RETURNING id", [state, state, int(time.time()), row_id],
    )
