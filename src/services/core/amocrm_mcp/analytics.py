"""Server-side lead analytics for the amoCRM MCP (Code Mode "filter at source").

``analyze_leads`` answers report questions such as "leads created in the last
30 days, by seller" in ONE tool call: the date window is filtered by amoCRM,
paging, seller/status resolution and counting run here, and only the small
aggregate goes back to the model. Without it the model has to page
``search_leads`` (50 leads, several KB of JSON per call) and count by itself.

Read-only: it uses the same allow-listed ``GET /api/v4/leads`` as count_leads.
"""

from __future__ import annotations

import datetime
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from src.services.core.amocrm_mcp.client import AmoReadError
from src.services.core.amocrm_mcp.sellers import seller_resolver

PAGE_SIZE = 250
MAX_PAGES = 40  # 10 000 leads; stops a runaway scan
CACHE_TTL = 300.0
MAX_DAYS = 366
STALE_SECONDS = 14 * 86400
WON, LOST = 142, 143
TASHKENT_OFFSET = 5 * 3600
DATE_FIELDS = ("created", "updated", "closed")
GROUPS = ("seller", "status", "pipeline", "day", "week", "month", "none")
_TIME_GROUPS = {"day", "week", "month"}


def _bucket() -> Dict[str, Any]:
    return {"count": 0, "open": 0, "won": 0, "lost": 0,
            "price_sum": 0, "won_sum": 0, "stale_14d": 0}


def _add(bucket: Dict[str, Any], lead: Dict[str, Any], now: float) -> None:
    status = int(lead.get("status_id") or 0)
    price = int(lead.get("price") or 0)
    is_open = status not in (WON, LOST)
    bucket["count"] += 1
    bucket["open"] += int(is_open)
    bucket["won"] += int(status == WON)
    bucket["lost"] += int(status == LOST)
    bucket["price_sum"] += price
    bucket["won_sum"] += price if status == WON else 0
    bucket["stale_14d"] += int(is_open and now - int(lead.get("updated_at") or 0) >= STALE_SECONDS)


def _local_day(ts: int) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(ts + TASHKENT_OFFSET))


def _time_key(group_by: str, ts: int) -> str:
    local = time.gmtime(ts + TASHKENT_OFFSET)
    if group_by == "day":
        return time.strftime("%Y-%m-%d", local)
    if group_by == "month":
        return time.strftime("%Y-%m", local)
    iso_year, iso_week, _ = datetime.date(local.tm_year, local.tm_mon, local.tm_mday).isocalendar()
    return f"{iso_year}-W{iso_week:02d}"


def _validate(days: int, date_field: str, group_by: str) -> Tuple[int, str, str]:
    try:
        days = int(days)
    except (TypeError, ValueError):
        raise AmoReadError("days must be a whole number") from None
    if not 1 <= days <= MAX_DAYS:
        raise AmoReadError(f"days must be 1..{MAX_DAYS}")
    date_field = (date_field or "created").strip().lower()
    if date_field not in DATE_FIELDS:
        raise AmoReadError("date_field must be one of: " + ", ".join(DATE_FIELDS))
    group_by = (group_by or "none").strip().lower()
    if group_by not in GROUPS:
        raise AmoReadError("group_by must be one of: " + ", ".join(GROUPS))
    return days, date_field, group_by


async def _scan(service: Any, params: List[tuple]) -> Tuple[List[Dict[str, Any]], bool]:
    leads: List[Dict[str, Any]] = []
    for page in range(1, MAX_PAGES + 1):  # sequential, through the shared limiter
        data = await service.client.get("/api/v4/leads", params + [("page", page)])
        batch = data.get("_embedded", {}).get("leads", []) if data else []
        leads.extend(batch)
        if len(batch) < PAGE_SIZE:
            return leads, False
    return leads, True


async def _params(service: Any, field: str, since: int, until: int,
                  pipeline_id: Optional[int], status_id: Optional[int],
                  query: str) -> List[tuple]:
    params: List[tuple] = [("limit", PAGE_SIZE), ("with", "tags"),
                           (f"filter[{field}][from]", since), (f"filter[{field}][to]", until)]
    if query:
        params.append(("query", query))
    if status_id:
        # Won/lost (142/143) live in every pipeline: without pipeline_id keep them all.
        owners = [int(pipeline_id)] if pipeline_id else await _status_owners(service, status_id)
        for i, pid in enumerate(owners):
            params += [(f"filter[statuses][{i}][pipeline_id]", pid),
                       (f"filter[statuses][{i}][status_id]", int(status_id))]
    elif pipeline_id:
        params.append(("filter[pipeline_id]", int(pipeline_id)))
    return params


async def _status_owners(service: Any, status_id: int) -> List[int]:
    pipes = await service.pipelines()
    owners = [pid for pid, p in pipes.items() if int(status_id) in p["statuses"]]
    if not owners:
        raise AmoReadError("unknown status_id")
    return owners


async def _key_fn(service: Any, group_by: str, field: str,
                  leads: List[Dict[str, Any]]) -> Optional[Callable[[Dict[str, Any]], str]]:
    if group_by == "seller":
        return seller_resolver(leads)
    if group_by in _TIME_GROUPS:
        return lambda lead: _time_key(group_by, int(lead.get(field) or 0))
    if group_by in ("status", "pipeline"):
        pipes = await service.pipelines()

        def named(lead: Dict[str, Any]) -> str:
            pipe = pipes.get(int(lead.get("pipeline_id") or 0), {})
            if group_by == "pipeline":
                return pipe.get("name") or str(lead.get("pipeline_id"))
            sid = int(lead.get("status_id") or 0)
            return pipe.get("statuses", {}).get(sid) or str(sid)
        return named
    return None


def _cache_of(service: Any) -> Dict[tuple, tuple]:
    cache = getattr(service, "_analyze_cache", None)
    if cache is None:
        cache = {}
        service._analyze_cache = cache
    return cache


def _shape(total: Dict[str, Any], groups: Dict[str, Dict[str, Any]], group_by: str,
           period: Dict[str, Any], truncated: bool) -> Dict[str, Any]:
    result: Dict[str, Any] = {"period": period, "total": total, "truncated": truncated}
    if total["count"]:
        result["won_pct"] = round(100.0 * total["won"] / total["count"], 1)
    if group_by != "none":
        order = sorted(groups.items()) if group_by in _TIME_GROUPS else \
            sorted(groups.items(), key=lambda kv: -kv[1]["count"])
        result["group_by"] = group_by
        result["groups"] = dict(order)
    return result


async def analyze_leads(service: Any, days: int = 30, date_field: str = "created",
                        group_by: str = "seller", pipeline_id: Optional[int] = None,
                        status_id: Optional[int] = None, query: str = "") -> Dict[str, Any]:
    """Aggregate leads whose created/updated/closed time falls in the last ``days``."""
    days, date_field, group_by = _validate(days, date_field, group_by)
    query = (query or "").strip()
    field = f"{date_field}_at"
    cache = _cache_of(service)
    key = (days, field, group_by, pipeline_id, status_id, query)
    hit = cache.get(key)
    if hit and time.monotonic() - hit[0] < CACHE_TTL:
        return hit[1]

    now = time.time()
    until, since = int(now), int(now) - days * 86400
    params = await _params(service, field, since, until, pipeline_id, status_id, query)
    leads, truncated = await _scan(service, params)
    key_of = await _key_fn(service, group_by, field, leads)
    total, groups = _bucket(), {}
    for lead in leads:
        _add(total, lead, now)
        if key_of is not None:
            _add(groups.setdefault(key_of(lead), _bucket()), lead, now)
    period = {"field": field, "days": days, "from": _local_day(since), "to": _local_day(until)}
    result = _shape(total, groups, group_by, period, truncated)
    cache[key] = (time.monotonic(), result)
    return result
