"""Phone overlap is a warning only. Scope leads before matching contacts."""
import re
from collections import defaultdict

from ..amocrm.phone_format import has_phone_syntax, normalize_amocrm_phone


class IncompleteSnapshot(RuntimeError):
    """The phone list and its count from the same SQL statement did not agree."""


def _number(value):
    if not has_phone_syntax(value):
        return ""
    number = re.sub(r"[^0-9]", "", normalize_amocrm_phone(value))
    return "998" + number if len(number) == 9 else number


def digits(value):
    """Preserve strict keys used for remote contact lookup and callback validation."""
    number = _number(value)
    return number if 10 <= len(number) <= 15 else ""


def overlap_key(value):
    """Warning only. Imports can include 00 before a full international number."""
    number = _number(value)
    if number.startswith("00") and 12 <= len(number) <= 17 and number[2] != "0":
        return number[2:]
    return number if 10 <= len(number) <= 15 else ""


async def phone_index(store, scope):
    contacts, deals, _, _ = await phone_snapshot(store, scope)
    return contacts, deals


async def phone_snapshot(store, scope):
    clause, params = store._field_clause("l.payload", scope)
    # One statement keeps assignment and phone data on the same SQLite snapshot.
    # Numeric affinity lets SQLite index the materialized join. Retain the
    # original comparison too so malformed IDs cannot create a match.
    visible = """WITH visible AS MATERIALIZED (
             SELECT l.id AS lead_id, json_extract(l.payload,'$.pipeline_id') AS pipeline_id,
                    CAST(json_extract(link.value,'$.id') AS NUMERIC) AS lookup_id,
                    json_extract(link.value,'$.id') AS contact_id
             FROM parallel_crm_entities l, json_each(l.payload,'$._embedded.contacts') link
             WHERE l.kind='leads' AND NOT COALESCE(json_extract(l.payload,'$.is_deleted'),0)
             AND json_extract(l.payload,'$.status_id') NOT IN (142,143)
             """
    phones = """), matches AS MATERIALIZED (
           SELECT c.id, visible.lead_id, visible.pipeline_id, json_extract(v.value,'$.value') AS phone
           FROM parallel_crm_entities c
           LEFT JOIN visible ON visible.lookup_id=c.id AND visible.contact_id=c.id
           CROSS JOIN json_each(c.payload,'$.custom_fields_values') f
           CROSS JOIN json_each(f.value,'$.values') v
           WHERE c.kind='contacts' AND NOT COALESCE(json_extract(c.payload,'$.is_deleted'),0)
           AND (? OR visible.lead_id IS NOT NULL)
           AND json_extract(f.value,'$.field_code')='PHONE')
           SELECT NULL AS id,NULL AS lead_id,NULL AS pipeline_id,NULL AS phone,COUNT(*) AS total FROM matches
           UNION ALL SELECT id,lead_id,pipeline_id,phone,NULL AS total FROM matches"""
    rows = await store.sql(visible + clause + phones, [*params, int(scope is None)])
    if not rows or rows[0]["total"] != len(rows) - 1:
        raise IncompleteSnapshot
    contacts, deals = defaultdict(set), defaultdict(set)
    pipelines = {}
    linked_leads = defaultdict(set)
    for row in rows[1:]:
        number = overlap_key(row["phone"])
        if number:
            contacts[number].add(row["id"])
            if row["lead_id"] is not None:
                deals[number].add(row["lead_id"])
                linked_leads[row["id"]].add(row["lead_id"])
                if type(row["pipeline_id"]) is int:
                    pipelines[row["lead_id"]] = row["pipeline_id"]
            else:
                deals.setdefault(number, set())
    common = {
        number for number, ids in deals.items()
        if len(ids) > 1 and any(ids <= linked_leads[cid] for cid in contacts[number])
    }
    return contacts, deals, pipelines, common
