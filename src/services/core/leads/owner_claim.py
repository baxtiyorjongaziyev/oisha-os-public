"""Route owner conversations to one seller. No new CRM deals or copied chat text."""
import asyncio
import html
import json
import logging
import time

from src.handlers.group_lead_crm import _is_seller_ownership_tag
from src.services.call_analytics.sales_control import (
    SELLER_FIELD_ID,
    UNASSIGNED,
    _answered,
    norm_phone,
)
from src.services.call_analytics.seller_ownership import (
    SELLER_ENUMS,
    _is_open_sales_lead,
    _phones,
    seller_slug,
)
from src.services.core.amocrm_mcp.client import ReadOnlyAmoClient
from src.services.core.crm import team_roster
from src.services.core.crm.non_client_filter import is_text_marked_as_non_client
from src.services.core.crm.privacy_exclusions import is_private_contact
from src.services.core.crm.stage_sla import SALES_GROUP_ID, ST_NEW
from src.services.core.leads.ready_leads import _bot_api, _fetch_calls, _sql
from src.services.core.leads.seller_availability import refusal
from src.services.core.business_reply.sales_wait import topic
from src.time_utils import get_local_now, is_quiet_hours

log = logging.getLogger(__name__)
PREFIX = "owner_take:"
FB_PREFIX = "fb_take:"
PHONE_PREFIX = "owner_phone:"


def facebook_button(lid):
    return {"text": "Man olaman", "callback_data": f"{FB_PREFIX}{lid}"}



SCHEMA = """CREATE TABLE IF NOT EXISTS owner_offers (
 lid INTEGER PRIMARY KEY, card TEXT NOT NULL, mid INTEGER, seller TEXT, stamp INTEGER,
 done INTEGER DEFAULT 0)"""
TG = """SELECT DISTINCT l.linked_lead_id lid,l.tg_user_id uid,l.username
 FROM tg_amo_messages m JOIN tg_amo_chat_links l USING(tg_user_id)
 WHERE m.account_key='owner' AND m.direction='tg_out' AND m.created_at>=datetime('now','-24 hours')
 AND l.linked_lead_id IS NOT NULL AND EXISTS (
 SELECT 1 FROM tg_amo_messages i WHERE i.tg_user_id=m.tg_user_id AND i.account_key='owner'
 AND i.direction='tg_in' AND i.created_at BETWEEN datetime(m.created_at,'-24 hours') AND CURRENT_TIMESTAMP)"""


def excluded(phone):
    number = norm_phone(phone)
    return (is_private_contact(phone=phone) or is_private_contact(phone=number)
            or is_private_contact(phone=f"998{number}"))


def eligible(lead, *, phone_offer=False):
    if not _is_open_sales_lead(lead) or (not phone_offer and lead.get("status_id") != ST_NEW):
        return False
    if seller_slug(lead) != UNASSIGNED or is_private_contact(lead_id=lead["id"]):
        return False
    tags = [t["name"] for t in lead["_embedded"]["tags"]]
    return not any(_is_seller_ownership_tag(t) for t in tags) and not is_text_marked_as_non_client(
        " ".join([lead.get("name") or "", *tags]))[0]


def owner_calls(calls):
    owner = team_roster.find_staff("baxtiyorjon")
    for call in calls:
        if not _answered(call) or int(call.get("duration") or 0) <= 0:
            continue
        if norm_phone(call.get("src_number")) != norm_phone(owner.phone):
            continue
        phone = norm_phone(call.get("client_number"))
        if len(phone) >= 9 and not excluded(call["client_number"]):
            yield phone, int(call["start_time"]), int(call.get("duration") or 0)


async def candidates(pool, crm, calls):
    try:
        rows = await _sql(pool, TG)
    except Exception as exc:  # noqa: BLE001 - optional Telegram storage
        log.warning("Owner Telegram discovery: %s", type(exc).__name__)
        rows = []
    for row in rows:
        if not is_private_contact(user_id=row["uid"], username=row["username"]):
            yield int(row["lid"]), "Telegram orqali yozishildi", None
    seen = set()
    for phone, stamp, duration in sorted(owner_calls(calls or []), key=lambda row: -row[1]):
        if phone in seen:
            continue
        seen.add(phone)
        data = await crm.get("/api/v4/contacts", {"query": phone, "with": "leads", "limit": 50})
        if data.get("_links", {}).get("next"):
            continue
        ids = {l["id"] for c in data.get("_embedded", {}).get("contacts", []) if phone in _phones(c)
               for l in c["_embedded"]["leads"]}
        if not ids or len(ids) > 50:
            continue
        data = await crm.get("/api/v4/leads", [("filter[id][]", lid) for lid in ids] + [("limit", 50)])
        leads = [l for l in data.get("_embedded", {}).get("leads", []) if l["id"] in ids and _is_open_sales_lead(l)]
        if len(leads) == 1 and int(leads[0]["created_at"]) <= stamp + 600:
            yield leads[0]["id"], f"Telefon orqali gaplashildi · {duration} soniya", phone


async def card(crm, lead, source, expected):
    contacts = lead["_embedded"]["contacts"]
    if len(contacts) != 1:
        return None
    cid = contacts[0]["id"]
    contact = await crm.get(f"/api/v4/contacts/{cid}")
    phones = _phones(contact)
    if expected and expected not in phones:
        return None
    raw = [v.get("value") for f in contact.get("custom_fields_values") or []
           if f.get("field_code") == "PHONE" for v in f.get("values") or []]
    if is_private_contact(contact_id=cid) or any(excluded(p) for p in [*raw, *phones] if p):
        return None
    name = contact.get("name") or lead["name"]
    if is_text_marked_as_non_client(name)[0]:
        return None
    phone = expected or (phones[0] if phones else "")
    number = f"+998{phone}" if len(phone) == 9 else "Telefonni CRMʼdan tekshiring"
    return (f"<b>{html.escape(name[:100])}</b> · #{lead['id']}\n{number}\n"
            f"Baxtiyorjon · {source}")


def link(lid):
    return {"inline_keyboard": [[{"text": "amoCRMʼda ochish",
            "url": f"https://jonbranding.amocrm.ru/leads/detail/{lid}"}]]}


async def publish(pool, lead, body, *, phone_offer=False):
    lid = lead["id"]
    stored = PHONE_PREFIX + body if phone_offer else body
    if not await _sql(pool, "INSERT OR IGNORE INTO owner_offers(lid,card) VALUES(?,?) RETURNING lid", [lid, stored]):
        return
    payload = {**topic(), "text": f"🙋 <b>Bu kimning mijozi? Kim oladi?</b>\n{body}",
               "reply_markup": {"inline_keyboard": [[
                   {"text": "Mening mijozim", "callback_data": f"{PREFIX}mine:{lid}"},
                   {"text": "Men olaman", "callback_data": f"{PREFIX}{lid}"},
               ], *link(lid)["inline_keyboard"]]}}
    sent = await asyncio.to_thread(_bot_api, "sendMessage", payload)
    if sent and sent.get("message_id"):
        await _sql(pool, "UPDATE owner_offers SET mid=? WHERE lid=?", [sent["message_id"], lid])
    elif sent and sent.get("rejected"):
        await _sql(pool, "DELETE FROM owner_offers WHERE lid=? AND mid IS NULL AND seller IS NULL", [lid])
    else:
        log.error("Owner offer delivery uncertain: %s", lid)


def patch(lead, slug):
    tags = [{"name": t["name"]} for t in lead["_embedded"]["tags"]]
    if not any(t["name"].lower() == slug for t in tags):
        tags.append({"name": slug.capitalize()})
    return {"_embedded": {"tags": tags}, "custom_fields_values": [
        {"field_id": SELLER_FIELD_ID, "values": [{"enum_id": SELLER_ENUMS[slug]}]}]}


async def finish(pool, crm, row):
    lid, slug = row["lid"], row["seller"]
    path = f"/api/v4/leads/{lid}"
    lead = await crm.get(path)
    phone_offer = row["card"].startswith(PHONE_PREFIX)
    if eligible(lead, phone_offer=phone_offer):
        await crm.write("PATCH", path, patch(lead, slug))
        lead = await crm.get(path)
    tags = {t["name"].lower() for t in lead["_embedded"]["tags"]}
    if seller_slug(lead) == slug and slug in tags:
        status = f"✅ {slug.capitalize()} oldi. Suhbatni davom ettiring."
    elif seller_slug(lead) not in (UNASSIGNED, slug) or lead.get("status_id") != ST_NEW or any(
            _is_seller_ownership_tag(t) and t != slug for t in tags):
        status = "Bitim oʻzgargan. Qayta biriktirilmadi."
    else:
        return "Biriktirish tasdiqlanmadi. CRMʼni tekshiring."
    payload = {"chat_id": SALES_GROUP_ID, "message_id": row["mid"]}
    if row["card"].startswith(FB_PREFIX):
        rows = json.loads(row["card"][len(FB_PREFIX):])
        rows.append([{"text": status.split(".")[0], "url": link(lid)["inline_keyboard"][0][0]["url"]}])
        payload["reply_markup"] = {"inline_keyboard": rows}
        edited = await asyncio.to_thread(_bot_api, "editMessageReplyMarkup", payload)
    else:
        payload.update(text=row["card"].removeprefix(PHONE_PREFIX) + "\n" + status, reply_markup=link(lid))
        edited = await asyncio.to_thread(_bot_api, "editMessageText", payload)
    if edited:
        await _sql(pool, "UPDATE owner_offers SET done=1 WHERE lid=?", [lid])
    return status


async def take(pool, crm, lid, uid, chat, mid, *, facebook=None):
    staff = team_roster.find_staff(uid)
    if chat != SALES_GROUP_ID or not staff or staff.role != "seller" or staff.slug not in SELLER_ENUMS:
        return "Faqat sotuv menejeri olishi mumkin."
    if facebook is not None:
        # Telegram clients can submit arbitrary data. Verify the actual bot keyboard.
        rows = facebook["inline_keyboard"]
        if not rows or rows[-1] != [facebook_button(lid)]:
            return "Karta eskirgan."
        reason = await refusal(pool, staff.slug, uid, lid, get_local_now())
        if reason:
            return reason
        await _sql(pool, SCHEMA)
        await _sql(pool, "INSERT OR IGNORE INTO owner_offers(lid,card,mid) VALUES(?,?,?)",
                   [lid, FB_PREFIX + json.dumps(rows[:-1]), mid])
    rows = await _sql(pool, """UPDATE owner_offers SET seller=?,stamp=?
        WHERE lid=? AND mid=? AND seller IS NULL RETURNING *""", [staff.slug, int(time.time()), lid, mid])
    if not rows:
        return "Lid band yoki karta eskirgan."
    return await finish(pool, crm, rows[0])


async def offer(pool, crm, lid, source, phone):
    if await _sql(pool, "SELECT lid FROM owner_offers WHERE lid=?", [lid]):
        return
    lead = await crm.get(f"/api/v4/leads/{lid}", {"with": "contacts"})
    if eligible(lead, phone_offer=bool(phone)):
        body = await card(crm, lead, source, phone)
        if body:
            await publish(pool, lead, body, phone_offer=bool(phone))


async def scan(pool, crm):
    await _sql(pool, SCHEMA)
    for row in await _sql(pool, "SELECT * FROM owner_offers WHERE done=0 AND stamp<? LIMIT 10", [int(time.time())-120]):
        try:
            await finish(pool, crm, row)
        except Exception as exc:  # noqa: BLE001 - stale CRM records must not block other deals
            log.error("Owner offer retry %s: %s", row["lid"], type(exc).__name__)
    from src.services.call_analytics.answered_claim import reconcile

    calls = await asyncio.to_thread(_fetch_calls, int(time.time()) - 86400)
    try:
        await reconcile(pool, crm, calls)
    except Exception as exc:  # noqa: BLE001 - keep Telegram discovery independent
        log.error("Moizvonki claims: %s", type(exc).__name__)
    if is_quiet_hours(get_local_now()):
        return
    async for lid, source, phone in candidates(pool, crm, calls):
        try:
            await offer(pool, crm, lid, source, phone)
        except Exception as exc:  # noqa: BLE001 - isolate an unavailable contact
            log.error("Owner offer %s: %s", lid, type(exc).__name__)


async def _prepare_indexes(pool):
    """An optional bridge may have missed startup while Turso reads were blocked."""
    from src.services.core.crm.tg_amo_bridge.store import OWNER_INDEXES

    try:
        for statement in OWNER_INDEXES:
            await _sql(pool, statement)
    except Exception as exc:
        log.warning("Owner lookup indexes deferred: %s", type(exc).__name__)
        return False
    return True


async def run():
    from src.database_pool import db_pool

    indexes_ready = False
    while True:
        try:
            if not indexes_ready:
                indexes_ready = await _prepare_indexes(db_pool)
            await scan(db_pool, ReadOnlyAmoClient())
        except Exception as exc:  # noqa: BLE001 - keep polling without exposing CRM data
            log.error("Owner offer scan: %s", type(exc).__name__)
        await asyncio.sleep(180)
