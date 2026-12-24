"""Opt-in outcome sync. Use a dedicated exclusion audience per connected account."""

import asyncio
import logging
import os
import time

import requests

from src.services.utils.scan_shutdown import scan_checkpoint
from . import attribution_store, tez_meta

log = logging.getLogger(__name__)


def approved(contact, field_id):
    return any(
        str(field.get("field_id")) == field_id
        and field.get("field_type") == "checkbox"
        and any(v.get("value") is True for v in field.get("values") or [])
        for field in contact.get("custom_fields_values") or []
    )


async def fetch(amo, path, params=None):
    response = await amo._request_with_auth(
        requests.get, f"{amo.base_url}/api/v4/{path}", params=params, timeout=25
    )
    if response.status_code == 204:
        return {}
    if response.status_code != 200:
        raise RuntimeError("CRM read failed")
    return response.json()


def attributed(deal):
    with attribution_store._connection() as conn:
        return bool(
            conn.execute(
                "SELECT 1 FROM lead_attribution WHERE lead_id=? LIMIT 1", (deal,)
            ).fetchone()
        )


async def process(amo, lead, field, currency):
    lost = tez_meta.excluded(lead)
    if not lost and lead.get("status_id") != 142:
        return
    linked = (lead.get("_embedded") or {}).get("contacts") or []
    main = [item for item in linked if item.get("is_main") is True]
    if len(main) != 1 or type(main[0].get("id")) is not int:
        return
    contact = await fetch(amo, f"contacts/{main[0]['id']}")
    if contact.get("id") != main[0]["id"] or not approved(contact, field):
        return
    if lost:
        event = tez_meta.rejection(lead, contact, consent=True)
    else:
        event = tez_meta.purchase(
            lead,
            contact,
            consent=True,
            currency=currency,
            attributed=await asyncio.to_thread(attributed, lead["id"]),
        )
    if event:
        status = await tez_meta.deliver(event)
        if status != "not_due":
            log.info("CRM outcome %s %s", event["event_name"], status)


async def sync(amo):
    field = "1562973"
    start = os.getenv("META_CRM_OUTCOMES_FROM", "1797595986")
    if not start.isdecimal() or int(start) <= 0:
        return
    account = await fetch(amo, "account")
    if account.get("id") != 32681154:
        return
    since = max(int(start), int(time.time()) - 604800)
    page = 1
    while True:
        data = await fetch(
            amo,
            "leads",
            {
                "filter[closed_at][from]": since,
                "with": "contacts",
                "limit": 100,
                "page": page,
            },
        )
        for lead in data.get("_embedded", {}).get("leads", []):
            scan_checkpoint()
            if (lead.get("closed_at") or 0) < since:
                continue
            try:
                await process(amo, lead, field, account.get("currency"))
            except (RuntimeError, ValueError, requests.RequestException, OSError):
                log.warning("CRM outcome deferred")
        if not data.get("_links", {}).get("next"):
            break
        page += 1
