"""Compare Meta delivery checkpoints with the Oisha mirror. Aggregate, read-only."""
from __future__ import annotations

import asyncio
import json
import re
import sqlite3
import sys
from collections import defaultdict
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def checkpoints(path: Path):
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        return conn.execute("SELECT leadgen_id,lead_id FROM deliveries").fetchall()


def summarize(links, rows):
    targets = defaultdict(set)
    sources = defaultdict(set)
    for raw, lead in links:
        key = str(raw or "").strip()
        if not key or type(lead) is not int or lead <= 0:
            raise ValueError("invalid_checkpoint")
        targets[key].add(lead)
        sources[lead].add(key)
    mirrored = defaultdict(set)
    reverse = defaultdict(set)
    for row in rows:
        lead = row["id"]
        mirrored.setdefault(lead, set())
        key = str(row["source_id"] or "").strip()
        if key:
            mirrored[lead].add(key)
            reverse[key].add(lead)
    counts = dict(matched=0, absent=0, missing_field=0, conflicting=0)
    for key, leads in targets.items():
        if len(leads) != 1:
            counts["conflicting"] += 1
            continue
        lead = next(iter(leads))
        if len(sources[lead]) > 1 or reverse.get(key, set()) - {lead}:
            counts["conflicting"] += 1
        elif lead not in mirrored:
            counts["absent"] += 1
        elif not mirrored[lead]:
            counts["missing_field"] += 1
        elif mirrored[lead] != {key}:
            counts["conflicting"] += 1
        else:
            counts["matched"] += 1
    return dict(counts, checkpoints=len(targets), mirror_sources=len(reverse),
                mirror_only=len(reverse.keys() - targets.keys()),
                multiple_targets=sum(len(ids) > 1 for ids in reverse.values()))


def note_evidence(links, rows, notes):
    """Corroborating notes never override the checkpoint or the custom field."""
    fields = defaultdict(set)
    for row in rows:
        values = fields[row["id"]]
        key = str(row["source_id"] or "").strip()
        if key:
            values.add(key)
    observed = defaultdict(set)
    header = "Facebook Lead Ads orqali avtomatik tushdi."
    for row in notes:
        lines = str(row["prefix"] or "").splitlines()
        for i in (0, 1):
            if len(lines) <= i + 1 or lines[i] != header or len(lines[0]) > 80:
                continue
            match = re.fullmatch(r"Leadgen ID: ([0-9]{1,32})", lines[i + 1])
            if match:
                observed[row["lead"]].add(match.group(1))
    counts = dict(blank_single_match=0, blank_multiple_including_match=0,
                  differing_ids_both_in_notes=0)
    for raw, lead in set(links):
        key = str(raw).strip()
        if lead not in fields or key not in observed[lead]:
            continue
        if not fields[lead]:
            if observed[lead] == {key}:
                counts["blank_single_match"] += 1
            else:
                counts["blank_multiple_including_match"] += 1
        elif key not in fields[lead] and fields[lead] <= observed[lead]:
            counts["differing_ids_both_in_notes"] += 1
    return counts


async def audit():
    from src.services.core.crm.parallel.storage import open_store
    from src.services.core.crm.parallel.reports import mirror_fresh
    from src.services.core.instagram.leadgen_custom_fields import FIELD_META_LEAD_ID
    from src.services.core.instagram.leadgen_delivery import _DB_PATH

    store = open_store()
    if not await mirror_fresh(store, ("leads",)):
        raise RuntimeError("stale_mirror")
    links = checkpoints(_DB_PATH)
    rows = await store.sql(
        """SELECT m.id, json_extract(v.value,'$.value') AS source_id
           FROM parallel_crm_entities m
           LEFT JOIN json_each(m.payload,'$.custom_fields_values') f
             ON json_extract(f.value,'$.field_id')=?
           LEFT JOIN json_each(f.value,'$.values') v ON TRUE
           WHERE m.kind='leads' AND NOT COALESCE(json_extract(m.payload,'$.is_deleted'),0)""",
        [FIELD_META_LEAD_ID])
    if not rows or not links:
        raise RuntimeError("empty_source")
    report = summarize(links, rows)
    if await mirror_fresh(store, ("notes",)):
        notes = await store.sql(
            """SELECT json_extract(payload,'$.entity_id') AS lead,
                      substr(json_extract(payload,'$.params.text'),1,200) AS prefix
               FROM parallel_crm_entities WHERE kind='notes'
               AND NOT COALESCE(json_extract(payload,'$.is_deleted'),0)
               AND json_extract(payload,'$.params.text') LIKE '%Leadgen ID:%'""")
        report["note_evidence"] = note_evidence(links, rows, notes)
    else:
        report["note_evidence"] = None
    return report


if __name__ == "__main__":
    try:
        report = asyncio.run(audit())
    except Exception as exc:
        print(json.dumps({"error": type(exc).__name__}))
        sys.exit(2)
    print(json.dumps(report))
    sys.exit(int(report["matched"] != report["checkpoints"] or bool(report["multiple_targets"])))
