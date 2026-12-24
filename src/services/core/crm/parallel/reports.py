"""Use one fresh Oisha snapshot for the whole period, never mix sources."""
import json
import logging
import time

from . import runtime


def freshness_keys(kinds):
    return [prefix + kind for kind in kinds for prefix in ("checked_", "cursor_", "deleted_", "progress_")]


async def mirror_fresh(store, kinds):
    meta = await store.metadata(["sync", *freshness_keys(kinds)])
    return coverage_fresh(meta, kinds)


def coverage_fresh(meta, kinds):
    now = time.time()
    sync = meta.get("sync", {})
    if sync.get("state") != "ready":
        return False
    for kind in kinds:
        # A resumed scan can finish now but only cover changes through its start.
        cursor = meta.get("cursor_" + kind) or 0
        checked = meta.get("checked_" + kind) or 0
        if not now - 1800 <= cursor <= checked <= now:
            return False
        if (meta.get("deleted_" + kind, {})).get("skipped"):
            return False
        if meta.get("progress_" + kind):
            return False
    return True


class ReportUnavailable(RuntimeError):
    def __init__(self):
        super().__init__("CRM maʼlumotlari toʻliq tasdiqlanmadi.")


_PERIOD = """WITH selected AS MATERIALIZED (
    SELECT kind, CASE kind
      WHEN 'leads' THEN json_object(
        'id',id,'created_at',payload->'$.created_at','updated_at',payload->'$.updated_at',
        'closed_at',payload->'$.closed_at','status_id',payload->'$.status_id','price',payload->'$.price',
        'custom_fields_values',(SELECT json_group_array(json_object(
           'field_id',f.value->'$.field_id','values',f.value->'$.values'))
           FROM json_each(e.payload,'$.custom_fields_values') f
           WHERE CASE WHEN f.type='object' THEN json_extract(f.value,'$.field_id') END=?))
      WHEN 'tasks' THEN json_object(
        'created_at',payload->'$.created_at','updated_at',payload->'$.updated_at',
        'entity_id',payload->'$.entity_id','entity_type',payload->'$.entity_type',
        'complete_till',payload->'$.complete_till','is_completed',payload->'$.is_completed')
      WHEN 'notes' THEN json_object(
        'entity_id',payload->'$.entity_id','created_at',payload->'$.created_at',
        'note_type',payload->'$.note_type',
        'duration',COALESCE(json_extract(payload,'$.params.duration'),json_extract(payload,'$.duration')))
      ELSE json_object('created_at',payload->'$.created_at') END AS payload
    FROM parallel_crm_entities AS e
    WHERE COALESCE(json_extract(payload,'$.is_deleted'),0)=0 AND (
        kind IN ('leads','tasks') OR
        (kind IN ('contacts','companies','notes')
         AND json_extract(payload,'$.created_at') BETWEEN ? AND ?
         AND (kind!='notes' OR (json_extract(payload,'$.note_type') IN ('call_in','call_out')
              AND NOT EXISTS (
                  SELECT 1 FROM parallel_crm_entities AS parent
                  WHERE parent.kind='leads' AND parent.id=json_extract(e.payload,'$.entity_id')
                    AND json_extract(parent.payload,'$.is_deleted')=1
              ))))
    )
)
SELECT key AS kind,value AS payload FROM parallel_crm_meta
    WHERE key IN (SELECT value FROM json_each(?))
UNION ALL SELECT 'count',COUNT(*) FROM selected
UNION ALL SELECT kind,payload FROM selected"""


async def period_snapshot(start, end):
    if not runtime.enabled():
        return None
    try:
        store = await runtime.get_store()
        kinds = ("leads", "contacts", "companies", "notes", "tasks")
        keys = ["sync", "account", *freshness_keys(kinds)]
        from ...instagram.leadgen_custom_fields import FIELD_LEAD_TIER
        rows = await store.sql(_PERIOD, [FIELD_LEAD_TIER, start, end, json.dumps(keys)])
        actual, meta = [], {}
        for row in rows:
            if row["kind"] in kinds:
                actual.append(row)
            elif row["kind"] == "count":
                meta["count"] = int(row["payload"])
            else:
                meta[row["kind"]] = json.loads(row["payload"])
        if len(actual) != meta.get("count") or not coverage_fresh(meta, kinds):
            return None
        if (meta.get("account") or {}).get("currency") != "UZS":
            return None
        return partition(actual, start, end)
    except Exception as exc:
        logging.getLogger(__name__).warning("CRM snapshot unavailable: %s", type(exc).__name__)
        return None


async def report_source(start, end):
    """Only installations without the mirror may use the legacy client."""
    snapshot = await period_snapshot(start, end)
    if snapshot is None and runtime.enabled():
        raise ReportUnavailable
    return snapshot


def partition(rows, start, end):
    data = {k: [] for k in ("leads", "contacts", "companies", "notes", "tasks")}
    for row in rows:
        data[row["kind"]].append(json.loads(row["payload"]))

    for lead in data["leads"]:
        required = ["status_id", "created_at", "updated_at"]
        if lead.get("status_id") in (142, 143):
            required.append("closed_at")
        if any(type(lead.get(key)) is not int or lead[key] <= 0 for key in required):
            raise ReportUnavailable
    for task in data["tasks"]:
        if type(task.get("is_completed")) is not bool:
            raise ReportUnavailable
        if not task["is_completed"]:
            due = task.get("complete_till")
            if type(due) is not int or not 0 < due <= 253402300799:
                raise ReportUnavailable

    def within(kind, field="created_at"):
        return [x for x in data[kind] if start <= (x.get(field) or 0) <= end]

    return (
        data["leads"], within("leads"), within("leads", "closed_at"),
        within("contacts"), within("companies"),
        [x for x in within("notes") if x.get("note_type") in ("call_in", "call_out")],
        [x for x in data["tasks"] if x.get("is_completed") is False],
        within("tasks"), [x for x in within("tasks", "updated_at") if x.get("is_completed")],
        {},  # Preserve the existing tuple layout without staff names.
    )


def slice_period(combined, start, end):
    """Split a single verified read by the timestamp relevant to each collection."""
    windows = ("created_at", "closed_at", "created_at", "created_at", "created_at",
               None, "created_at", "updated_at")
    result = [combined[0]]
    for rows, field in zip(combined[1:9], windows, strict=True):
        if field is None:
            result.append(rows)
        else:
            result.append([item for item in rows if start <= (item.get(field) or 0) <= end])
    return (*result, {})
