"""Read Oisha deals and optional stage transition evidence for the sales scorecard."""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime

from ..sales_analytics.snapshot import SalesUnavailable, TASHKENT, sales_rows
from .parallel.assignment_review import active_sellers
from .stage_sla import SELLER_TOPICS, ST_TALK

logger = logging.getLogger(__name__)
ST_WON = 142


@dataclass(frozen=True)
class ReportData:
    created: list[dict]
    won: list[dict]
    transitions: dict[int, str | None] | None
    covered_until: int
    inconsistent_dates: int


def local_time(now: datetime) -> datetime:
    return now.astimezone(TASHKENT) if now.tzinfo else now.replace(tzinfo=TASHKENT)


def _status_after(event):
    values = event.get("value_after")
    if not isinstance(values, list) or len(values) != 1:
        return None
    item = values[0]
    status = item.get("lead_status") if isinstance(item, dict) else None
    value = status.get("id") if isinstance(status, dict) else None
    return value if type(value) is int and value > 0 else None


def _transition_ids(batch, start, end, seen):
    if not isinstance(batch, list) or not batch:
        raise ValueError("invalid event page")
    transitions = set()
    for event in batch:
        key = event.get("id")
        lead_id, at = event.get("entity_id"), event.get("created_at")
        status = _status_after(event)
        if (not isinstance(key, str) or not key.strip() or key in seen or status is None
                or event.get("type") != "lead_status_changed" or event.get("entity_type") != "lead"
                or type(lead_id) is not int or lead_id < 1 or type(at) is not int or not start <= at <= end):
            raise ValueError("invalid status event")
        seen.add(key)
        if status == ST_TALK:
            transitions.add(lead_id)
    return transitions


async def _talks(amocrm, start, end, owners):
    """Stage changes are not mirrored yet. Never derive conversations from lead updates."""
    if amocrm is None:
        return None
    from src.services.command_center.daily_closing import _amo_request_page

    params = [
        ("limit", 100), ("filter[type]", "lead_status_changed"), ("filter[entity]", "lead"),
        ("filter[created_at][from]", start), ("filter[created_at][to]", end),
    ]
    seen, found = set(), set()
    try:
        for page in range(1, 21):
            response = await _amo_request_page(
                amocrm, amocrm.base_url + "/api/v4/events", [*params, ("page", page)],
            )
            if page == 1 and response.status_code == 204:
                return {}
            if response.status_code != 200:
                return None
            payload = response.json()
            found.update(_transition_ids(payload["_embedded"]["events"], start, end, seen))
            next_link = payload["_links"].get("next")
            if next_link is not None and (not isinstance(next_link, dict) or not next_link.get("href")):
                return None
            if next_link is None:
                return {i: owners[i] for i in found if i in owners}
    except Exception as exc:
        logger.warning("RNP stage history unavailable: %s", type(exc).__name__)
    return None


def _project(rows, mapping, month, end, now):
    created, won, owners = [], [], {}
    inconsistent = 0
    observed = set()
    for row in rows:
        key = row["id"]
        timestamp = row["created"]
        if (type(key) is not int or key < 1 or key in observed
                or type(timestamp) is not int or not 0 < timestamp <= now):
            raise SalesUnavailable
        observed.add(key)
        slug = mapping.get(row["seller"])
        if row["status"] == ST_WON:
            closed = row["closed"]
            if type(closed) is not int or not 0 < closed <= now:
                raise SalesUnavailable
            if closed < timestamp:
                if month <= closed <= end:
                    raise SalesUnavailable
                if month <= timestamp <= end:
                    inconsistent += 1
                continue
            if month <= closed <= end:
                won.append({"seller": slug, "price": row["price"]})
        if timestamp <= end:
            owners[key] = slug
        if month <= timestamp <= end:
            created.append({"seller": slug, "created": timestamp})
    return created, won, owners, inconsistent


async def fetch_data(amocrm, now, *, store=None) -> ReportData:
    now = local_time(now)
    day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    meta, rows = await sales_rows(store)
    end = min(int(now.timestamp()), int(meta["cursor_leads"]))
    if end < day.timestamp() or (meta.get("account") or {}).get("currency") != "UZS":
        raise SalesUnavailable
    roster = await asyncio.to_thread(active_sellers)
    mapping = {key: slug for key, (_, slug) in roster.items() if slug in SELLER_TOPICS}
    if set(mapping.values()) != set(SELLER_TOPICS) or len(mapping) != len(SELLER_TOPICS):
        raise SalesUnavailable
    created, won, owners, inconsistent = _project(
        rows, mapping, int(day.replace(day=1).timestamp()), end, now.timestamp(),
    )
    talks = await _talks(amocrm, int(day.timestamp()), end, owners)
    return ReportData(created, won, talks, end, inconsistent)
