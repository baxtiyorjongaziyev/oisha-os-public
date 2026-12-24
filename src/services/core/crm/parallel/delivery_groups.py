"""Manager-only counts for a Meta form marker appearing on several mirrored deals."""
from __future__ import annotations

import json
import logging
from collections import defaultdict

from .lead_identity import LINK_STATUS, LIVE_ENTITY

# Project only the status and typed contact links for deals with the exact marker.
# Keep a row for an empty or malformed relation, so it cannot imply disjoint sets.
_TEMPLATE = """
WITH delivery_group_leads AS MATERIALIZED (
    SELECT l.id, CASE WHEN json_type(l.payload,'$.status_id')='integer'
                          AND json_extract(l.payload,'$.status_id')>0
                     THEN json_extract(l.payload,'$.status_id') END AS stage,
           CASE WHEN json_type(l.payload,'$._embedded.contacts')='array'
                THEN json_extract(l.payload,'$._embedded.contacts') END AS links
    FROM parallel_crm_entities l WHERE l.kind='leads'
      AND l.id IN (SELECT value FROM json_each(?)) AND ({status})='matched'
), projected AS MATERIALIZED (
    SELECT d.id,d.stage,
           CASE WHEN j.type='object' THEN
             CASE WHEN json_type(j.value,'$.id')='integer' AND json_extract(j.value,'$.id')>0
                  THEN json_extract(j.value,'$.id') END END AS cid
    FROM delivery_group_leads d LEFT JOIN json_each(d.links) j ON 1=1
)
SELECT p.id,p.stage,e.id contact_id,COUNT(*) OVER () AS total
FROM projected p LEFT JOIN parallel_crm_entities e
    ON e.kind='contacts' AND e.id=p.cid AND {live}
"""
_GROUPS = _TEMPLATE.format(status=LINK_STATUS, live=LIVE_ENTITY)


def _stage(totals, target, ids, stages):
    if any(stages[i] is None for i in ids):
        totals["unknown_stage"] += 1
        return
    opened = {i for i in ids if stages[i] not in (142, 143)}
    if not opened:
        totals["all_closed"] += 1
    elif len(opened) > 1:
        totals["many_open"] += 1
    else:
        totals["one_open"] += 1
        if target in ids and target not in opened:
            totals["other_only_open"] += 1


def _links(totals, ids, contacts):
    if any(None in contacts[i] or not contacts[i] for i in ids):
        totals["unknown_links"] += 1
    elif set.intersection(*(contacts[i] for i in ids)):
        totals["common"] += 1
    else:
        totals["no_common"] += 1


async def summary(store, groups):
    """Count events, not pairs. One deal can occur in several event groups."""
    wanted = set().union(*(ids for _, ids in groups))
    try:
        rows = await store.sql(_GROUPS, [json.dumps(sorted(wanted))])
        if not rows or len(rows) != rows[0]["total"]:
            return None
        stages, contacts = {}, defaultdict(set)
        for row in rows:
            stages[row["id"]] = row["stage"]
            contacts[row["id"]].add(row["contact_id"])
        if stages.keys() != wanted:
            return None
        totals = dict(all_closed=0, one_open=0, many_open=0, unknown_stage=0,
                      common=0, no_common=0, unknown_links=0, outside=0, other_only_open=0)
        for target, ids in groups:
            if target not in ids:
                totals["outside"] += 1
            _stage(totals, target, ids, stages)
            _links(totals, ids, contacts)
        return totals
    except Exception as exc:
        logging.warning("CRM delivery group comparison unavailable (%s)", type(exc).__name__)
        return None
