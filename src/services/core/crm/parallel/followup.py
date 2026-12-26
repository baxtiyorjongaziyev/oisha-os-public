"""Manager assignment queue. Rank deals by the earliest unfinished lead task."""
from __future__ import annotations

import json
import logging
import time
from typing import Literal

from . import reports, runtime


Filter = Literal["all", "day", "late", "none", "unknown", "planned"]
_KINDS = ("leads", "tasks")
_GROUPS = ("day", "late", "none", "unknown", "planned")

# One SQLite snapshot for the coverage markers, totals and rows of this page.
# Only the fixed lead predicate is formatted. User values are bound parameters.
_QUERY = """
WITH eligible AS MATERIALIZED (
    SELECT id FROM parallel_crm_entities WHERE {where}
), pending AS MATERIALIZED (
    SELECT e.id, json_type(t.payload,'$.is_completed') AS done,
        CASE WHEN json_type(t.payload,'$.complete_till')='integer'
             AND json_extract(t.payload,'$.complete_till') BETWEEN 1 AND 253402300799
             AND json_type(t.payload,'$.entity_id')='integer'
             THEN json_extract(t.payload,'$.complete_till') END AS due
    FROM eligible e JOIN parallel_crm_entities t
      ON t.kind='tasks' AND json_extract(t.payload,'$.entity_id')=e.id
    WHERE json_extract(t.payload,'$.entity_type')='leads'
      AND NOT COALESCE(json_extract(t.payload,'$.is_deleted'),0)
      AND json_type(t.payload,'$.is_completed') IS NOT 'true'
), deadlines AS (
    SELECT id, MIN(CASE WHEN done='false' THEN due END) AS due,
           MAX(CASE WHEN done IS NOT 'false' OR due IS NULL THEN 1 ELSE 0 END) AS uncertain
    FROM pending GROUP BY id
), ranked AS MATERIALIZED (
    SELECT e.id,
        CASE WHEN d.uncertain=0 OR d.due<=? THEN d.due END AS due,
        CASE WHEN d.id IS NULL THEN 'none'
             WHEN d.due<=? THEN 'day'
             WHEN d.uncertain=1 THEN 'unknown'
             WHEN d.due<? THEN 'late' ELSE 'planned' END AS bucket
    FROM eligible e LEFT JOIN deadlines d ON d.id=e.id
), page AS (
    SELECT id, due, bucket,
        CASE bucket WHEN 'day' THEN 1 WHEN 'late' THEN 2 WHEN 'none' THEN 3
                    WHEN 'unknown' THEN 4 ELSE 5 END AS priority
    FROM ranked WHERE ?='all' OR bucket=?
    ORDER BY priority, due, id DESC LIMIT ? OFFSET ?
)
SELECT key AS label, value AS content, NULL AS due, -1 AS priority, 0 AS lid
FROM parallel_crm_meta WHERE key IN (SELECT value FROM json_each(?))
UNION ALL
SELECT bucket, COUNT(*), NULL, 0, 0 FROM ranked GROUP BY bucket
UNION ALL
SELECT p.bucket, l.payload, p.due, p.priority, p.id FROM page p
JOIN parallel_crm_entities l ON l.kind='leads' AND l.id=p.id
ORDER BY priority, due, lid DESC
"""


async def _ranked(store, active_enums, query, selected, offset, limit):
    where, params = await store.entity_filter("leads", query, None, True, active_enums)
    now = int(time.time())
    keys = ["sync", *reports.freshness_keys(_KINDS)]
    rows = await store.sql(
        _QUERY.format(where=where),
        [*params, now - 86400, now - 86400, now, selected, selected, limit, offset, json.dumps(keys)],
    )
    meta = {r["label"]: json.loads(r["content"]) for r in rows if r["priority"] == -1}
    if not reports.coverage_fresh(meta, _KINDS):
        return None
    counts = dict.fromkeys(_GROUPS, 0)
    counts.update({r["label"]: int(r["content"]) for r in rows if r["priority"] == 0})
    total = sum(counts.values()) if selected == "all" else counts[selected]
    leads, items = [], {}
    for row in rows:
        if row["priority"] > 0:
            leads.append(json.loads(row["content"]))
            items[str(row["lid"])] = {"state": row["label"], "due_at": row["due"]}
    return leads, total, {
        "counts": counts, "selected": selected, "items": items, "as_of": now,
        "checked_at": min(meta["cursor_tasks"], meta["cursor_leads"]),
    }


async def manager_page(store, active_enums, query, selected, offset, limit=200):
    if runtime.enabled():
        try:
            result = await _ranked(store, active_enums, query, selected, offset, limit)
            if result is not None:
                return result
        except Exception as exc:
            logging.getLogger(__name__).warning("Task coverage unavailable: %s", type(exc).__name__)
    leads, total = await store.entities(
        "leads", sales_gaps=True, active_enums=active_enums, query=query, limit=limit, offset=offset,
    )
    return leads, total, None
