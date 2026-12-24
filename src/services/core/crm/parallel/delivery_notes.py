"""Supplementary Meta markers in mirrored deal notes, never delivery receipts."""
from __future__ import annotations

import json
import logging
from collections import defaultdict
from datetime import datetime

from . import delivery_groups
from .lead_identity import LINK_STATUS
from .reports import coverage_fresh, freshness_keys

_MARKER = "\nFacebook Lead Ads orqali avtomatik tushdi.\nLeadgen ID: "
# The notes mirror is sourced from /leads/notes. Some payloads omit entity_type.
# Keep free text inside SQLite. Only accept a single complete formatted ID line.
_MARKERS = """
WITH constants AS (SELECT ? AS marker),
candidates AS MATERIALIZED (
    SELECT CASE WHEN id>0 AND json_type(payload,'$.id')='integer'
                     AND json_extract(payload,'$.id')=id
                     AND COALESCE(json_type(payload,'$.is_deleted'),'false')='false'
                     AND json_type(payload,'$.entity_id')='integer'
                     AND json_extract(payload,'$.entity_id')>0
                THEN json_extract(payload,'$.entity_id') END AS lid,
           char(10)||replace(json_extract(payload,'$.params.text'),char(13)||char(10),char(10))
                   ||char(10) AS lines
    FROM parallel_crm_entities
    WHERE kind='notes' AND json_extract(payload,'$.note_type')='common'
      AND json_type(payload,'$.is_deleted') IS NOT 'true'
      AND COALESCE(json_extract(payload,'$.entity_type'),'leads')='leads'
      AND (? OR json_type(payload,'$.entity_id')='integer')
      AND json_type(payload,'$.params.text')='text'
      AND instr(json_extract(payload,'$.params.text'),'Leadgen ID:')>0
      AND instr(json_extract(payload,'$.params.text'),char(0))=0
), tails AS (
    SELECT lid,substr(lines,instr(lines,marker)+length(marker)) AS tail
    FROM candidates, constants WHERE instr(lines,marker)>0
      AND length(lines)-length(replace(lines,'Leadgen ID:',''))=length('Leadgen ID:')
), ids AS (
    SELECT lid,substr(tail,1,instr(tail,char(10))-1) AS mid FROM tails
), markers AS (
    SELECT DISTINCT 'note' AS kind, mid AS key, lid AS value FROM ids
    WHERE mid<>'' AND mid NOT GLOB '*[^0-9]*'
)
"""
_EVIDENCE = """
, evidence AS (
    SELECT kind,key,value FROM markers
    UNION ALL
    SELECT 'meta',key,value FROM parallel_crm_meta
    WHERE key IN (SELECT value FROM json_each(?))
      AND NOT EXISTS (SELECT 1 FROM parallel_crm_lease WHERE id=1)
)
SELECT kind,key,value,COUNT(*) OVER () AS total FROM evidence
"""


# Check only keys supplied by the intake or unresolved-receipt reader. Positive
# evidence is a reason to pause, never a success receipt or customer selection.
_EVENTS = """
, wanted AS (SELECT key external_id,value idx FROM json_each(?)),
matched AS (
    SELECT w.idx,r.value AS lid,({status}) AS state
    FROM wanted w JOIN markers r ON 'leadgen:'||r.key=w.external_id
    LEFT JOIN parallel_crm_entities l ON l.kind='leads' AND l.id=r.value
)
SELECT w.idx,COUNT(DISTINCT CASE WHEN m.state='matched' THEN m.lid END) AS deals,
       COUNT(*) FILTER (WHERE m.state='invalid') AS uncertain
FROM wanted w LEFT JOIN matched m ON m.idx=w.idx GROUP BY w.idx
"""
# Only fixed SQL fragments are assembled here. Caller values use bound parameters.
_REFERENCES = _MARKERS + _EVIDENCE
_MATCHES = _MARKERS + _EVENTS.format(status=LINK_STATUS)


async def reference_counts(store, refs):
    """Existing local markers can veto writes even when note coverage is partial."""
    # Keep malformed parents as NULL during intake. They cannot prove a match
    # and must not silently disappear before the exact-key veto.
    rows = await store.sql(_MATCHES, [_MARKER, 1, json.dumps(refs)])
    counts = {r["idx"]: r["deals"] for r in rows}
    if (len(rows) != len(refs) or set(counts) != set(refs.values())
            or any(r["uncertain"] for r in rows)
            or any(type(v) is not int or v < 0 for v in counts.values())):
        raise ValueError("Incomplete Meta note comparison")
    return counts


def _counts(rows, records, live, groups):
    if not rows or len(rows) != rows[0]["total"]:
        return None
    meta, targets = {}, defaultdict(set)
    for row in rows:
        if row["kind"] == "meta":
            meta[row["key"]] = json.loads(row["value"])
        elif row["value"] is None:
            return None
        elif row["value"] in live:
            targets[row["key"]].add(row["value"])
    cursor = meta.get("cursor_notes")
    if type(cursor) is not int or not coverage_fresh(meta, ("notes",)):
        return None
    counts = dict(same=0, multiple=0, elsewhere=0, absent=0, same_without_key=0)
    for mid, lid, updated in records:
        if datetime.fromisoformat(updated).timestamp() >= cursor:
            return None
        hits = targets.get(mid)
        if not hits:
            counts["absent"] += 1
        elif len(hits) > 1:
            counts["multiple"] += 1
            groups.append((lid, hits))
        elif lid not in hits:
            counts["elsewhere"] += 1
        else:
            counts["same"] += 1
            if not live[lid]:
                counts["same_without_key"] += 1
    return dict(counts, covered_until=cursor)


async def summary(store, records, live):
    """Read the note projection and its sync metadata in one SQLite snapshot."""
    keys = ["sync", *freshness_keys(("notes",))]
    try:
        rows = await store.sql(_REFERENCES, [_MARKER, 0, json.dumps(keys)])
        groups = []
        counts = _counts(rows, records, live, groups)
        if counts and groups:
            counts["groups"] = await delivery_groups.summary(store, groups)
        return counts
    except Exception as exc:
        logging.warning("CRM delivery note comparison unavailable (%s)", type(exc).__name__)
        return None
