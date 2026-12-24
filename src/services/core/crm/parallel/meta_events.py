"""Match the whole Meta event key across all non-deleted deals, including closed deals."""
import json


_MATCHES = """
WITH wanted AS (SELECT key external_id,value idx FROM json_each(?)),
hits AS (
    SELECT u.idx,COUNT(DISTINCT m.id) AS deals
      FROM parallel_crm_entities m, json_each(m.payload,'$.custom_fields_values') f,
           json_each(f.value,'$.values') v
      JOIN wanted u ON u.external_id='leadgen:'||trim(CAST(json_extract(v.value,'$.value') AS TEXT))
     WHERE m.kind='leads' AND NOT COALESCE(json_extract(m.payload,'$.is_deleted'),0)
       AND json_extract(f.value,'$.field_id')=?
       AND json_type(v.value,'$.value') IN ('text','integer')
     GROUP BY u.idx
)
SELECT w.idx,COALESCE(h.deals,0) AS deals FROM wanted w LEFT JOIN hits h USING(idx)
"""


async def deal_counts(store, refs):
    from src.services.core.instagram.leadgen_custom_fields import FIELD_META_LEAD_ID

    rows = await store.sql(_MATCHES, [json.dumps(refs), FIELD_META_LEAD_ID])
    counts = {r["idx"]: r["deals"] for r in rows}
    if (len(rows) != len(refs) or set(counts) != set(refs.values())
            or any(type(v) is not int or v < 0 for v in counts.values())):
        raise ValueError("Incomplete Meta event comparison")
    return counts
