"""Open tasks of visible deals, grouped by Tashkent calendar day."""
from __future__ import annotations

import json
import time
from typing import Literal

from .fields import seller_name
from .lead_identity import LINK_STATUS

Group = Literal["overdue", "today", "tomorrow", "later"]
GROUPS = ("overdue", "today", "tomorrow", "later")
LIMIT = 50
_DAY, _TASHKENT = 86400, 5 * 3600

# Only fixed SQL fragments are interpolated; every value is a bound parameter.
_OPEN = """
WITH open_tasks AS MATERIALIZED (
    SELECT id, payload, json_extract(payload,'$.entity_id') AS lead_id,
           CASE WHEN json_type(payload,'$.complete_till')='integer'
                THEN json_extract(payload,'$.complete_till') END AS due
    FROM parallel_crm_entities
    WHERE kind='tasks' AND json_type(payload,'$.is_completed')='false'
      AND COALESCE(json_extract(payload,'$.is_deleted'),0)=0
      AND json_extract(payload,'$.entity_type')='leads'
      AND json_type(payload,'$.entity_id')='integer'
), visible AS MATERIALIZED (
    SELECT t.id, t.payload, t.due, l.id AS lead_id, l.payload AS lead,
           CASE WHEN t.due<? THEN 'overdue' WHEN t.due<? THEN 'today'
                WHEN t.due<? THEN 'tomorrow' ELSE 'later' END AS due_group
    FROM open_tasks t CROSS JOIN parallel_crm_entities l
      ON l.kind='leads' AND l.id=t.lead_id
    WHERE ({live})='matched' {seller}
)
"""
# Fresh overdue tasks first: the oldest ones are mostly abandoned robot tasks.
_ROWS = """
SELECT id, payload, due, lead_id, lead FROM visible WHERE due_group=?
ORDER BY CASE WHEN due_group='overdue' THEN -due ELSE COALESCE(due,9e18) END, id LIMIT ? OFFSET ?
"""
_COUNTS = "SELECT due_group, COUNT(*) AS n FROM visible GROUP BY due_group"


def day_bounds(now: int) -> list[int]:
    """Now, the next Tashkent midnight and the one after it."""
    midnight = (now + _TASHKENT) // _DAY * _DAY - _TASHKENT
    return [now, midnight + _DAY, midnight + 2 * _DAY]


def _item(row, with_seller):
    task, lead = json.loads(row["payload"]), json.loads(row["lead"])
    item = {"id": row["id"], "text": str(task.get("text") or ""), "due": row["due"],
            "lead_id": row["lead_id"], "lead_name": str(lead.get("name") or ""),
            "closed": lead.get("status_id") in (142, 143)}
    if with_seller:
        item["seller"] = seller_name(lead)
    return item


async def page(store, field_enum, group: Group, offset: int, *, with_seller=False, now=None):
    clause, params = store._field_clause("l.payload", field_enum)
    query = _OPEN.format(live=LINK_STATUS, seller=clause)
    bound = [*day_bounds(int(now or time.time())), *params]
    counts = {name: 0 for name in GROUPS}
    counts.update({row["due_group"]: row["n"] for row in await store.sql(query + _COUNTS, bound)})
    rows = await store.sql(query + _ROWS, [*bound, group, LIMIT, offset])
    return {"group": group, "counts": counts, "offset": offset, "limit": LIMIT,
            "items": [_item(row, with_seller) for row in rows]}
