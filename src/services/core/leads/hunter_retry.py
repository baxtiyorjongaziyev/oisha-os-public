"""Resume eligible Hunter events through the same intake checks as fresh deliveries."""
import asyncio
import json
import logging
import time

from ..instagram.leadgen_history import LedgerUnavailable
from .hunter import BUSY, Candidate, FAILED, MAX_ATTEMPTS, _RETRY_AFTER_SECONDS
from .meta_replay import claim_retry, pending_rows


async def submit_checked(writer, candidate, attempts, *, followup=None):
    return await writer._submit(candidate, attempts=attempts, followup=followup)


def _local_delivery(row):
    from ..instagram.leadgen_checkpoints import intake_status
    from ..instagram.leadgen_receipts import receipt

    external = row["external_id"] or ""
    if row["source"] != "meta_lead_ads" or not external.startswith("leadgen:"):
        return False
    mid = external[8:]
    return mid.isdigit() and (intake_status(mid) is not None or receipt(mid) is not None)


def _retry_state(row):
    from ..instagram.leadgen_receipts import held_before_retry

    if _local_delivery(row):
        return "retried"
    external = row["external_id"] or ""
    if row["source"] == "meta_lead_ads" and external.startswith("leadgen:"):
        mid = external[8:]
        if mid.isdigit() and held_before_retry(mid, row["changed_at"]):
            return "review"
    return None


async def retry_rows(writer, limit, stats):
    cutoff = int(time.time()) - _RETRY_AFTER_SECONDS
    rows = await pending_rows(writer, cutoff, limit)
    held = await _process(writer, rows, stats)
    if held and len(rows) == limit:
        # A page of unclaimed Meta events must not starve the other sources.
        others = await pending_rows(writer, cutoff, held, non_meta_after=rows[-1]["id"])
        await _process(writer, others, stats)
    return stats


async def _process(writer, rows, stats):
    held = 0
    for row in rows:
        try:
            local_state = await asyncio.to_thread(_retry_state, row)
        except LedgerUnavailable:
            if not held:
                logging.getLogger(__name__).warning("Meta ledger unavailable. Leaving retries unclaimed.")
            held += 1
            continue
        if local_state:
            # The Meta poller owns reconciliation, including uncertain writes.
            await claim_retry(writer, row["id"], local_state)
            continue
        attempts = int(row["attempts"])
        exhausted = attempts >= MAX_ATTEMPTS
        if not await claim_retry(writer, row["id"], FAILED if exhausted else "retried"):
            continue
        if exhausted:
            stats["failed"] += 1
            continue
        followup = row["source"] == "instagram" and row["error"] == "ig_followup"
        result = await submit_checked(writer, Candidate(
            source=row["source"], kind=row["kind"], name=row["name"],
            phone=row["phone"], external_id=row["external_id"], note=row["note"] or "",
            custom_fields=json.loads(row["custom_fields"]) if row["custom_fields"] else None,
            require_sender_match=followup,
        ), attempts=attempts + 1, **({"followup": row} if followup else {}))
        if result.state == BUSY:
            # Contention is not a delivery attempt. Preserve the original retry age.
            await writer._sql(
                "UPDATE hunter_candidates SET state='pending',changed_at=? WHERE id=? AND state='retried'",
                [row["changed_at"], row["id"]],
            )
            continue
        stats["retried"] += 1
        if result.ok:
            stats["sent"] += 1
    return held
