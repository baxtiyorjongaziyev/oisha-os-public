"""Manager-only diagnostics. No changes to seller mappings or lead ownership."""
from __future__ import annotations

import json
import logging

from fastapi import HTTPException

from ..seller_field import SELLER_FIELD_ID, lead_seller_enum


def active_seller_enums():
    return sorted(active_seller_names() or {}) or None


def active_seller_names():
    return {k: v[0] for k, v in active_sellers().items()} or None


def active_sellers():
    """Only consider unique mappings for active sellers. Never expose staff IDs."""
    from src.api.rbac import Principal, Role
    from ..seller_field import seller_enum
    from ..team_roster import get_active_staff

    try:
        verified, ambiguous = {}, set()
        for member in get_active_staff():
            if member.role != "seller" or not member.tg_user_id:
                continue
            try:
                enum = seller_enum(Principal(str(member.tg_user_id), Role.SELLER, "session"))
            except HTTPException:
                continue
            if type(enum) is int and enum > 0:
                if enum in verified:
                    ambiguous.add(enum)
                verified[enum] = (getattr(member, "name", None), getattr(member, "slug", None))
        return {k: v for k, v in verified.items() if k not in ambiguous}
    except Exception as exc:
        logging.getLogger(__name__).warning("Seller roster unavailable: %s", type(exc).__name__)
        return {}


def assignment_status(lead, active_enums):
    fields = lead.get("custom_fields_values")
    if fields is None or (isinstance(fields, list) and all(
            isinstance(f, dict) and type(f.get("field_id")) is int
            and f["field_id"] != SELLER_FIELD_ID for f in fields)):
        return "absent"
    enum = lead_seller_enum(lead)
    if enum is None:
        return "invalid"
    if active_enums is not None and enum not in active_enums:
        return "unmapped"
    return None


async def review_counts(store, active_enums):
    """Keep missing or ambiguous fields separate from unverifiable roster links."""
    from ..amocrm_pipeline_config import SALES_PIPELINE_ID
    from src.services.core.instagram.leadgen_custom_fields import FIELD_META_LEAD_ID

    # Only the fixed seller predicate is interpolated. All values are bound below.
    query = """WITH open_leads AS MATERIALIZED (
           SELECT json_extract(l.payload,'$.pipeline_id') AS pipeline,
                  {seller} AS seller FROM parallel_crm_entities l
           WHERE l.kind='leads' AND NOT COALESCE(json_extract(l.payload,'$.is_deleted'),0)
             AND json_extract(l.payload,'$.status_id') NOT IN (142,143))
           SELECT COUNT(CASE WHEN seller IS NULL THEN 1 END) AS assignment_gaps,
             COUNT(CASE WHEN pipeline=? AND seller IS NULL THEN 1 END) AS sales_assignment_gaps,
             COUNT(CASE WHEN pipeline=? AND seller IS NOT NULL
               AND seller NOT IN (SELECT value FROM json_each(?)) THEN 1 END) AS sales_unmapped,
             (SELECT COUNT(*) FROM (
                SELECT 1 FROM parallel_crm_entities m,
                    json_each(m.payload,'$.custom_fields_values') f,
                    json_each(CASE WHEN f.type='object' THEN f.value END,'$.values') v
                WHERE m.kind='leads' AND NOT COALESCE(json_extract(m.payload,'$.is_deleted'),0)
                  AND CASE WHEN f.type='object' THEN json_extract(f.value,'$.field_id') END=?
                  AND CASE WHEN v.type='object' THEN json_type(v.value,'$.value') END IN ('text','integer')
                  AND CASE WHEN v.type='object' THEN trim(CAST(json_extract(v.value,'$.value') AS TEXT)) END <> ''
                GROUP BY trim(CAST(json_extract(v.value,'$.value') AS TEXT))
                HAVING COUNT(DISTINCT m.id)>1
             )) AS meta_id_overlaps
           FROM open_leads"""
    rows = await store.sql(
        query.format(seller=store._SINGLE_ENUM.format(col="l.payload")),
        [SELLER_FIELD_ID, SALES_PIPELINE_ID, SALES_PIPELINE_ID,
         json.dumps(active_enums or []), FIELD_META_LEAD_ID],
    )
    counts = {key: rows[0][key] for key in ("assignment_gaps", "sales_assignment_gaps", "meta_id_overlaps")}
    if active_enums is not None:
        counts["sales_unmapped"] = rows[0]["sales_unmapped"]
    return counts
