"""Read-only manager review of tasks outside the open lead queue."""
from __future__ import annotations

import json
import time
from typing import Literal, get_args

from . import reports

Category = Literal["all", "contacts", "closed", "companies", "missing", "unlinked", "invalid", "unknown"]
_KINDS = ("tasks", "leads", "contacts", "companies")
_LIMIT = 25

# One snapshot for coverage, type-safe parent joins, totals and page rows.
# Do not load task text, customer details or an inferred lead through a contact.
_QUERY = """
WITH tasks AS MATERIALIZED (
    SELECT id, json_type(payload,'$.is_completed') AS done,
        json_extract(payload,'$.entity_type') AS kind,
        CASE WHEN json_type(payload,'$.entity_id')='integer'
              AND json_extract(payload,'$.entity_id') BETWEEN 1 AND 9007199254740991
             THEN json_extract(payload,'$.entity_id') END AS ref,
        json_extract(payload,'$.entity_id') IS NULL AS absent,
        CASE WHEN json_type(payload,'$.complete_till')='integer'
              AND json_extract(payload,'$.complete_till') BETWEEN 1 AND 253402300799
             THEN json_extract(payload,'$.complete_till') END AS due
    FROM parallel_crm_entities
    WHERE kind='tasks' AND NOT COALESCE(json_extract(payload,'$.is_deleted'),0)
      AND json_type(payload,'$.is_completed') IS NOT 'true'
), grouped AS MATERIALIZED (
    SELECT t.id, t.ref, t.due,
        CASE WHEN t.done IS NOT 'false' THEN 'unknown'
             WHEN t.absent THEN 'unlinked'
             WHEN t.ref IS NULL OR t.kind IS NULL OR t.kind NOT IN ('leads','contacts','companies')
                 THEN 'invalid'
             WHEN p.id IS NULL OR json_extract(p.payload,'$.is_deleted') THEN 'missing'
             WHEN json_type(p.payload,'$.id') IS NOT 'integer' OR json_extract(p.payload,'$.id')!=p.id
                 THEN 'invalid'
             WHEN t.kind!='leads' THEN t.kind
             WHEN json_type(p.payload,'$.status_id') IS NOT 'integer'
               OR json_extract(p.payload,'$.status_id')<=0 THEN 'invalid'
             WHEN json_extract(p.payload,'$.status_id') IN (142,143) THEN 'closed'
        END AS category
    FROM tasks t LEFT JOIN parallel_crm_entities p ON p.kind=t.kind AND p.id=t.ref
), review AS MATERIALIZED (
    SELECT id,category,CASE WHEN category IN ('contacts','companies','closed') THEN ref END AS parent,
           CASE WHEN category!='unknown' THEN due END AS due
    FROM grouped WHERE category IS NOT NULL
), selected AS (
    SELECT * FROM review WHERE ?='all' OR category=?
    ORDER BY due IS NULL,due,id LIMIT ? OFFSET ?
), links AS (
    SELECT l.id AS lead_id,
        CASE WHEN link.type='object' THEN
            CASE WHEN json_type(link.value,'$.id')='integer' THEN json_extract(link.value,'$.id') END
        END AS contact_id
    FROM parallel_crm_entities l CROSS JOIN json_each(l.payload,'$._embedded.contacts') link
    WHERE EXISTS (SELECT 1 FROM selected WHERE category='contacts')
      AND l.kind='leads' AND NOT COALESCE(json_extract(l.payload,'$.is_deleted'),0)
      AND json_type(l.payload,'$.id')='integer' AND json_extract(l.payload,'$.id')=l.id
      AND json_type(l.payload,'$.status_id')='integer' AND json_extract(l.payload,'$.status_id')>0
      AND json_extract(l.payload,'$.status_id') NOT IN (142,143)
      AND json_type(l.payload,'$._embedded.contacts')='array'
), result AS (
    SELECT 'meta' AS section, key AS label, value AS val, NULL AS parent, NULL AS due
    FROM parallel_crm_meta WHERE key IN (SELECT value FROM json_each(?))
    AND NOT EXISTS (SELECT 1 FROM parallel_crm_lease WHERE id=1)
    UNION ALL
    SELECT 'group', category, COUNT(*), COUNT(*) FILTER (WHERE due<?),
           COUNT(*) FILTER (WHERE category!='unknown' AND due IS NULL)
    FROM review GROUP BY category
    UNION ALL
    SELECT 'item', category, id, parent, due FROM selected
    UNION ALL
    SELECT 'context', 'contacts', contact_id, COUNT(DISTINCT lead_id),
           CASE WHEN COUNT(DISTINCT lead_id)=1 AND MIN(lead_id) BETWEEN 1 AND 9007199254740991
                THEN MIN(lead_id) END
    FROM links WHERE contact_id IN (SELECT parent FROM selected WHERE category='contacts')
    GROUP BY contact_id
)
SELECT *,COUNT(*) OVER () AS expected FROM result ORDER BY section,due IS NULL,due,val
"""


def _coverage(rows):
    if not rows or len(rows) != rows[0]["expected"]:
        raise reports.ReportUnavailable
    meta = {r["label"]: json.loads(r["val"]) for r in rows if r["section"] == "meta"}
    if not reports.coverage_fresh(meta, _KINDS):
        raise reports.ReportUnavailable
    return min(meta["cursor_" + kind] for kind in _KINDS)


def _item(row, context, now):
    due = row["due"]
    # Task numbers are labels, not JS numbers (SQLite integers can exceed 2**53).
    item = {"id": str(row["val"]), "category": row["label"], "parent_id": row["parent"],
            "due": due, "late": due < now if due is not None else None}
    if row["label"] == "contacts":
        count, lead = context.get(row["parent"], (0, None))
        item.update(related_count=count, related_lead=lead)
    return item


async def page(store, category: Category = "all", offset: int = 0):
    now = int(time.time())
    keys = ["sync", *reports.freshness_keys(_KINDS)]
    rows = await store.sql(_QUERY, [category, category, _LIMIT, offset, json.dumps(keys), now])
    covered = _coverage(rows)
    counts = {kind: 0 for kind in get_args(Category) if kind != "all"}
    context = {r["val"]: (r["parent"], r["due"]) for r in rows if r["section"] == "context"}
    items, overdue, no_deadline = [], 0, 0
    for row in rows:
        kind = row["label"]
        if row["section"] == "group":
            counts[kind] = row["val"]
            if category in ("all", kind):
                overdue += row["parent"]
                no_deadline += row["due"]
        elif row["section"] == "item":
            items.append(_item(row, context, now))
    total = sum(counts.values()) if category == "all" else counts[category]
    if len(items) != min(_LIMIT, max(0, total - offset)):
        raise reports.ReportUnavailable
    return {"category": category, "total": total, "offset": offset, "limit": _LIMIT, "items": items,
            "counts": counts, "overdue": overdue, "no_deadline": no_deadline, "covered_until": covered}
