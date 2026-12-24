"""One statement covers the full Oisha sales pipeline and its sync checkpoints."""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from datetime import datetime, timedelta, timezone

from ..crm.amocrm_pipeline_config import SALES_PIPELINE_ID
from ..crm.parallel import reports, runtime
from ..crm.parallel.assignment_review import active_seller_names
from ..crm.parallel.storage import open_store
from ..crm.seller_field import SELLER_FIELD_ID

TASHKENT = timezone(timedelta(hours=5))
DAY = 86400
_QUERY = """WITH sales AS MATERIALIZED (
    SELECT id,payload FROM parallel_crm_entities
    WHERE kind='leads' AND json_extract(payload,'$.pipeline_id')=?
    AND NOT COALESCE(json_extract(payload,'$.is_deleted'),0)
)
SELECT key,value FROM parallel_crm_meta WHERE key IN (SELECT value FROM json_each(?))
UNION ALL SELECT 'count',COUNT(*) FROM sales
UNION ALL SELECT 'lead',json_object(
    'id',id,'seller',{seller},
    'created',CASE WHEN json_type(payload,'$.created_at')='integer' THEN json_extract(payload,'$.created_at') END,
    'status',CASE WHEN json_type(payload,'$.status_id')='integer' THEN json_extract(payload,'$.status_id') END,
    'updated',CASE WHEN json_type(payload,'$.updated_at')='integer' THEN json_extract(payload,'$.updated_at') END,
    'closed',CASE WHEN json_type(payload,'$.closed_at')='integer' THEN json_extract(payload,'$.closed_at') END,
    'price',CASE WHEN json_type(payload,'$.price')='integer' THEN json_extract(payload,'$.price') END
) FROM sales"""


class SalesUnavailable(Exception):
    """No verified sales snapshot. Never turn this into a zero or a partial report."""


async def _read(store):
    keys = ["sync", "account", *reports.freshness_keys(("leads",))]
    rows = await store.sql(
        _QUERY.format(seller=store._SINGLE_ENUM.format(col="payload")),
        [SALES_PIPELINE_ID, json.dumps(keys), SELLER_FIELD_ID],
    )
    meta, leads = {}, []
    for row in rows:
        key, value = row["key"], row["value"]
        if key == "lead":
            leads.append(json.loads(value))
        elif key == "count":
            meta[key] = int(value)
        else:
            meta[key] = json.loads(value)
    if not leads or meta.get("count") != len(leads) or not reports.coverage_fresh(meta, ("leads",)):
        raise SalesUnavailable
    if any(type(item["status"]) is not int or item["status"] <= 0 for item in leads):
        raise SalesUnavailable
    return meta, leads


def _amount(wins, currency):
    if not currency or any(type(row["price"]) is not int or row["price"] < 0 for row in wins):
        return None
    return sum(row["price"] for row in wins)


def _valid(ts, now):
    return type(ts) is int and 0 < ts <= now


def _metrics(leads, now, currency):
    start = datetime.fromtimestamp(now, TASHKENT).replace(hour=0, minute=0, second=0, microsecond=0)
    today, month = int(start.timestamp()), int(start.replace(day=1).timestamp())
    won = [item for item in leads if item["status"] == 142]
    dated = [item for item in won if _valid(item["closed"], now)]
    opened = [item for item in leads if item["status"] not in (142, 143)]
    ages = [now - item["updated"] for item in opened if _valid(item["updated"], now)]
    result = {
        "total": len(leads), "open": len(opened), "won": len(won),
        "lost": len(leads) - len(opened) - len(won), "won_value": _amount(won, currency),
        "unknown_updated": len(opened) - len(ages), "unknown_closed": len(won) - len(dated),
        "today_updated": sum(age <= now - today for age in ages),
        "idle24": sum(age >= DAY for age in ages), "idle72": sum(age >= 3 * DAY for age in ages),
    }
    for period, since in (("today", today), ("month", month), ("week", now - 7 * DAY)):
        wins = [item for item in dated if item["closed"] >= since]
        result[period + "_won"] = len(wins) if len(won) == len(dated) else None
        result[period + "_value"] = _amount(wins, currency) if len(won) == len(dated) else None
    return result


def _breakdown(leads, names, now, currency):
    groups = {}
    for item in leads:
        enum = item["seller"]
        group = "missing" if enum is None else enum if enum in names else "unverified"
        groups.setdefault(group, []).append(item)
    labels = {"missing": "Sotuvchi aniq emas", "unverified": "Sotuvchi tasdiqlanmagan"}
    return [
        {"name": labels.get(key) or names.get(key) or "Sotuvchi nomi nomaʼlum",
         **_metrics(rows, now, currency)}
        for key, rows in groups.items()
    ]


async def sales_rows(store=None):
    """Internal projection. Do not return individual rows in the shared report."""
    if not runtime.enabled():
        raise SalesUnavailable
    try:
        if store is None:
            store = open_store()
        return await _read(store)
    except SalesUnavailable:
        raise
    except Exception as exc:
        logging.getLogger(__name__).warning("Sales read unavailable: %s", type(exc).__name__)
        raise SalesUnavailable from exc


async def sales_snapshot(store=None, *, manager=False):
    meta, leads = await sales_rows(store)
    try:
        currency = (meta.get("account") or {}).get("currency")
        if not isinstance(currency, str) or not re.fullmatch("[A-Z]{3}", currency):
            currency = None
        now = int(time.time())
        result = {
            "as_of": now, "covered_until": meta["cursor_leads"], "currency": currency,
            "team": _metrics(leads, now, currency),
        }
        if manager:
            result["groups"] = _breakdown(leads, await asyncio.to_thread(active_seller_names) or {}, now, currency)
        return result
    except SalesUnavailable:
        raise
    except Exception as exc:
        logging.getLogger(__name__).warning("Sales snapshot unavailable: %s", type(exc).__name__)
        raise SalesUnavailable from exc
