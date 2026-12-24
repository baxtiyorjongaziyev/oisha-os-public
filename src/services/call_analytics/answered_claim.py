"""Resolve answered Moizvonki conversations without requiring a Telegram click."""
import logging
import time

from src.services.call_analytics.moizvonki_roster import load_roster
from src.services.call_analytics.seller_ownership import (
    SELLER_ENUMS,
    UNASSIGNED,
    _is_open_sales_lead,
    _phones,
    contact_blocked,
    hour_conversations,
    ownership_mode,
    seller_slug,
    tag_seller,
)
from src.services.core.crm.privacy_exclusions import is_private_contact
from src.services.core.leads import owner_claim as offers

log = logging.getLogger(__name__)
SCHEMA = """CREATE TABLE IF NOT EXISTS answered_claims (
    lid INTEGER PRIMARY KEY, call_at INTEGER NOT NULL, seller TEXT NOT NULL)"""


def conversations(calls, roster, now):
    accounts = {}
    for member in offers.team_roster.get_active_staff(include_owner=True):
        for account in member.moizvonki_emails:
            if account.lower() in roster and member.role == "seller":
                accounts[account.lower()] = member.slug
    valid = [c for c in calls if not offers.excluded(c.get("client_number"))]
    for phone, (slug, stamp) in hour_conversations(valid, accounts, now - 3600, now + 1, connected_only=True).items():
        yield phone, slug, stamp


def first_chat(events, created, until):
    from src.schedulers.speed_to_lead import BOT_RESPONSIBLE_USER_ID

    sellers = {m.amocrm_user_id: m.slug for m in offers.team_roster.get_active_staff()
               if m.role == "seller" and m.slug in SELLER_ENUMS and m.amocrm_user_id
               and m.amocrm_user_id != BOT_RESPONSIBLE_USER_ID}
    chats = [(int(e["created_at"]), sellers[int(e["created_by"])]) for e in events
             if e.get("type") == "outgoing_chat_message" and int(e.get("created_by") or 0) in sellers
             and created <= int(e.get("created_at") or 0) <= until]
    if not chats:
        return None
    stamp = min(chats)[0]
    names = {slug for ts, slug in chats if ts == stamp}
    return stamp, next(iter(names)) if len(names) == 1 else None


async def claim_chat(amo, lid, rows, stamp):
    if ownership_mode() != "live" or not rows or any(r.get("type") != "outgoing_chat_message" for r in rows):
        return
    match = first_chat(rows, stamp, stamp)
    if not match or not match[1]:
        return
    from src.database_pool import db_pool

    await offers._sql(db_pool, offers.SCHEMA)
    await offers._sql(db_pool, SCHEMA)
    await assign(db_pool, offers.ReadOnlyAmoClient(amo), lid, match[1], stamp)


async def unique_lead(crm, phone, stamp):
    data = await crm.get("/api/v4/contacts", {"query": phone, "with": "leads", "limit": 50})
    if data.get("_links", {}).get("next"):
        return None
    ids = set()
    for contact in data.get("_embedded", {}).get("contacts", []):
        if phone not in _phones(contact):
            continue
        if contact_blocked(contact):
            return None
        ids.update(l["id"] for l in contact["_embedded"]["leads"])
    if not ids or len(ids) > 50:
        return None
    data = await crm.get("/api/v4/leads", [("filter[id][]", lid) for lid in ids] + [("limit", 50)])
    leads = [l for l in data.get("_embedded", {}).get("leads", []) if l["id"] in ids and _is_open_sales_lead(l)]
    if len(leads) != 1 or int(leads[0]["created_at"]) > stamp + 600:
        return None
    return leads[0]["id"]


def can_assign(lead, slug):
    if slug not in SELLER_ENUMS or not _is_open_sales_lead(lead) or seller_slug(lead) not in (UNASSIGNED, slug):
        return False
    if is_private_contact(lead_id=lead["id"]):
        return False
    tags = [t["name"] for t in lead["_embedded"]["tags"]]
    if offers.is_text_marked_as_non_client(" ".join([lead.get("name") or "", *tags]))[0]:
        return False
    return all(not offers._is_seller_ownership_tag(t) or tag_seller(t) == slug for t in tags)


async def assign(pool, crm, lid, slug, stamp):
    if slug not in SELLER_ENUMS:
        return
    sql = offers._sql
    if await sql(pool, "SELECT 1 FROM answered_claims WHERE lid=? AND call_at>=?", [lid, stamp]):
        return
    path = f"/api/v4/leads/{lid}"
    lead = await crm.get(path)
    if not can_assign(lead, slug):
        return
    rows = await sql(pool, "SELECT * FROM owner_offers WHERE lid=?", [lid])
    if rows and not rows[0]["seller"]:
        rows = await sql(pool, """UPDATE owner_offers SET seller=?,stamp=?
            WHERE lid=? AND seller IS NULL AND done=0 RETURNING *""", [slug, int(time.time()), lid])
        if not rows:
            return
    if rows and rows[0]["seller"] != slug:
        return
    if seller_slug(lead) != slug or not any(t["name"].lower() == slug for t in lead["_embedded"]["tags"]):
        await crm.write("PATCH", path, offers.patch(lead, slug))
        lead = await crm.get(path)
    if seller_slug(lead) != slug or not any(t["name"].lower() == slug for t in lead["_embedded"]["tags"]):
        log.warning("Moizvonki seller verification failed for %s", lid)
        return
    await sql(pool, "INSERT OR REPLACE INTO answered_claims(lid,call_at,seller) VALUES(?,?,?)", [lid, stamp, slug])
    if rows and rows[0]["mid"] and not rows[0]["done"]:
        await offers.finish(pool, crm, rows[0])


async def reconcile(pool, crm, calls):
    if not calls or ownership_mode() != "live":
        return
    await offers._sql(pool, SCHEMA)
    for phone, slug, stamp in conversations(calls, load_roster(), int(time.time())):
        try:
            lid = await unique_lead(crm, phone, stamp)
            if lid:
                from src.services.core.marketing.attribution_sync import _fetch_lead_events

                lead = await crm.get(f"/api/v4/leads/{lid}")
                if not can_assign(lead, slug):
                    continue
                if seller_slug(lead) == slug:
                    await assign(pool, crm, lid, slug, stamp)
                    continue
                events = await _fetch_lead_events(crm.amo, lid)
                chat = first_chat(events, int(lead["created_at"]), stamp)
                if chat:
                    if not chat[1] or (chat[0] == stamp and chat[1] != slug):
                        continue
                    stamp, slug = chat
                await assign(pool, crm, lid, slug, stamp)
        except Exception as exc:  # noqa: BLE001 - isolate one CRM lookup
            log.warning("Moizvonki seller reconciliation: %s", type(exc).__name__)
