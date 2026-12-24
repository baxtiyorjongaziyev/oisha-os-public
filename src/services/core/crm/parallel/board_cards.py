"""What a board card shows beyond the lead itself: main contact and next open task."""
from __future__ import annotations

import json

from .reports import coverage_fresh, freshness_keys

BOARD_LIMIT = 1000
CARD_KINDS = ("leads", "tasks")
CARD_META = freshness_keys(CARD_KINDS)


def _main_contact(lead):
    refs = (lead.get("_embedded") or {}).get("contacts") or []
    refs = [ref for ref in refs if isinstance(ref, dict) and isinstance(ref.get("id"), int)]
    main = next((ref for ref in refs if ref.get("is_main")), refs[0] if refs else None)
    return main["id"] if main else None


async def _contact_names(store, ids):
    rows = await store.sql(
        """SELECT id, json_extract(payload,'$.name') AS name FROM parallel_crm_entities
           WHERE kind='contacts' AND id IN (SELECT value FROM json_each(?))""",
        [json.dumps(sorted(ids))])
    return {row["id"]: row["name"] for row in rows if isinstance(row["name"], str)}


async def _next_tasks(store, ids):
    rows = await store.sql(
        """SELECT json_extract(payload,'$.entity_id') AS lead_id,
                  MIN(json_extract(payload,'$.complete_till')) AS due
           FROM parallel_crm_entities
           WHERE kind='tasks' AND json_extract(payload,'$.entity_id') IN (SELECT value FROM json_each(?))
             AND json_extract(payload,'$.entity_type')='leads'
             AND COALESCE(json_extract(payload,'$.is_deleted'),0)=0
             AND COALESCE(json_extract(payload,'$.is_completed'),0)=0
           GROUP BY 1""", [json.dumps(ids)])
    return {row["lead_id"]: row["due"] for row in rows}


async def card_details(store, leads, metadata):
    """``due_at`` is absent when task coverage is stale: no dot is better than a wrong one."""
    contacts = {lead["id"]: _main_contact(lead) for lead in leads}
    names = await _contact_names(store, {ref for ref in contacts.values() if ref})
    fresh = coverage_fresh(metadata, CARD_KINDS)
    due = await _next_tasks(store, list(contacts)) if fresh else {}
    return {str(lead_id): {"contact": names.get(ref),
                           **({"due_at": due.get(lead_id)} if fresh else {})}
            for lead_id, ref in contacts.items()}
