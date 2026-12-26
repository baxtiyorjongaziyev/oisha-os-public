"""Page the scoped journal and keep visible card locks independent of the page."""
from __future__ import annotations

import json

from .lead_identity import LIVE_ENTITY

LIMIT = 100
_FIELDS = ("id", "lead_id", "state", "reason", "created_at", "changed_at")
_OPEN = "('queued','sending','uncertain','conflict')"


def public_operation(operation):
    return {key: operation.get(key) for key in _FIELDS}


async def current(store, lead_id, access):
    where, params = store._operation_scope(**access)
    query = f"""SELECT o.id,o.lead_id,o.state,o.reason,o.created_at,o.changed_at
                FROM parallel_crm_outbox o WHERE o.lead_id=? AND o.state IN {_OPEN}"""  # nosec B608
    rows = await store.sql(query + where + " LIMIT 2", [lead_id, *params])
    if len(rows) > 1:
        raise ValueError("Ambiguous operation lock")
    return public_operation(rows[0]) if rows else None


# Only fixed predicates from Store are interpolated. All caller input is bound.
_QUERY = """
WITH visible AS MATERIALIZED (
    SELECT o.id,o.lead_id,o.state,o.reason,o.created_at,o.changed_at,
           o.state IN {active} AS pending,
           CASE WHEN o.state='applied' THEN CASE o.reason
               WHEN 'lead_verified_after_send' THEN 'leads'
               WHEN 'unsorted_accept_verified' THEN 'leads'
               WHEN 'unsorted_decline_verified' THEN 'leads'
               WHEN 'contact_verified_after_send' THEN 'leads'
               WHEN 'note_verified_after_send' THEN 'notes'
               WHEN 'task_verified_after_send' THEN 'tasks'
               WHEN 'matched_before_send' THEN 'already_matched'
               WHEN 'matched_after_uncertain' THEN 'recovered'
               WHEN 'verified_by_readback' THEN 'legacy'
           END END AS evidence
    FROM parallel_crm_outbox o WHERE 1=1 {scope}
), totals AS (
    SELECT COUNT(*) total,COUNT(*) FILTER (WHERE pending) active,
           COUNT(*) FILTER (WHERE state IN ('conflict','uncertain')) review,
           COUNT(evidence) verified, MAX(changed_at) FILTER (WHERE evidence IS NOT NULL) last_verified,
           COUNT(*) FILTER (WHERE evidence='leads') leads,
           COUNT(*) FILTER (WHERE evidence='notes') notes,
           COUNT(*) FILTER (WHERE evidence='tasks') tasks,
           COUNT(*) FILTER (WHERE evidence='already_matched') already_matched,
           COUNT(*) FILTER (WHERE evidence='recovered') recovered,
           COUNT(*) FILTER (WHERE evidence='legacy') legacy,
           MAX(changed_at) FILTER (WHERE evidence IN ('leads','notes','tasks')) last_sent,
           min(?,max(0,(COUNT(*)-1)/{limit})*{limit}) AS start_at,
           EXISTS(SELECT 1 FROM parallel_crm_entities e WHERE e.kind='leads' AND e.id=?
                  AND {live} {lead_scope}) focus_visible
    FROM visible
), ranked AS (
    SELECT *, ROW_NUMBER() OVER (ORDER BY pending DESC,
              CASE WHEN pending THEN created_at END, created_at DESC, id) pos,
           pending AND lead_id IN (SELECT value FROM json_each(?)) AS on_card,
           lead_id=? AND id=? AS tracked
    FROM visible
)
SELECT totals.*,ranked.*,COUNT(*) OVER () AS returned FROM totals LEFT JOIN ranked
  ON (pos>start_at AND pos<=start_at+{limit}) OR on_card OR tracked
ORDER BY pos
"""


async def page(store, access, leads=(), *, offset=0, focus_id=None, tracked=None):
    scope, values = store._operation_scope(**access)
    lead_scope, lead_values = store._field_clause("e.payload", access["field_enum"])
    ids = [lead["id"] for lead in leads]
    if focus_id is not None:
        ids.append(focus_id)
    query = _QUERY.format(active=_OPEN, limit=LIMIT, scope=scope, lead_scope=lead_scope, live=LIVE_ENTITY)
    rows = await store.sql(query, [*values, offset, focus_id, *lead_values, json.dumps(ids),
                                  focus_id, str(tracked) if tracked else None])
    if not rows or len(rows) != rows[0]["returned"]:
        raise ValueError("Incomplete CRM journal")
    head = rows[0]
    start = head["start_at"]
    summary = {key: head[key] for key in ("total", "active", "review", "verified", "last_verified")}
    # Legacy and recovered matches establish agreement, not a confirmed send.
    keys = ("leads", "notes", "tasks", "last_sent", "already_matched", "recovered", "legacy")
    summary["delivery"] = {key: head[key] for key in keys}
    summary["delivery"]["sent"] = head["leads"] + head["notes"] + head["tasks"]
    history, cards, watched = [], [], None
    for row in rows:
        if row["pos"] is None:
            continue
        op = public_operation(row)
        if start < row["pos"] <= start + LIMIT:
            history.append(op)
        if row["on_card"]:
            cards.append(op)
        if row["tracked"] and head["focus_visible"]:
            watched = op
    return {"operations": history, "active_operations": cards, "tracked_operation": watched,
            "focus_visible": bool(head["focus_visible"]) if focus_id is not None else None,
            "operation_page": dict(summary, offset=start, limit=LIMIT)}


async def board(store, principal, access, leads, *, offset, focus_id, tracked):
    """Reject a mixed seller response if a visible lead moved mid-request."""
    from fastapi import HTTPException

    from .runtime import seller_scope

    result = await page(store, access, leads, offset=offset, focus_id=focus_id, tracked=tracked)
    scope = access["field_enum"]
    if scope is None:
        return result
    ids = {lead["id"] for lead in leads}
    ids.update(op["lead_id"] for op in result["operations"])
    if result["focus_visible"]:
        ids.add(focus_id)
    if ids:
        where, params = store._field_clause("e.payload", scope)
        rows = await store.sql(
            """SELECT COUNT(*) AS n FROM parallel_crm_entities e
               WHERE e.kind='leads' AND e.id IN (SELECT value FROM json_each(?))
                 AND """ + LIVE_ENTITY + where,  # nosec B608
            [json.dumps(list(ids)), *params],
        )
        if not rows or rows[0]["n"] != len(ids):
            raise HTTPException(403, "Bitimlar roʻyxati oʻzgardi. Sahifani yangilang.")
    if seller_scope(principal) != scope[1]:
        raise HTTPException(403, "Bitimlar roʻyxati oʻzgardi. Sahifani yangilang.")
    return result


async def card(store, principal, access, lead):
    from fastapi import HTTPException

    from .runtime import owned_lead, seller_scope

    op = await current(store, lead["id"], access)
    scope = access["field_enum"]
    if scope is not None:
        latest = await owned_lead(store, lead["id"], principal)
        if seller_scope(principal) != scope[1] or latest != lead:
            raise HTTPException(404, "Bitim topilmadi")
    return op
