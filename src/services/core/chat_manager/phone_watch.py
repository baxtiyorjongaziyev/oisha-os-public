"""Match incoming sales chats to unsorted contacts by Telegram peer ID."""
import asyncio
import logging
import re
import time
from collections import Counter
from datetime import datetime
from zoneinfo import ZoneInfo

from telethon.tl.types import InputPeerUser, PeerUser

from src.services.core.chat_manager import store
from src.services.core.crm.privacy_exclusions import is_private_contact
from src.private_identity import private_list

log = logging.getLogger(__name__)
PREVIOUS = set(private_list("chat_manager.previous_lead_ids"))
START = 1797516000
SERVICE = re.compile(r"\b(?:patent|патент|logotip|логотип|logo|neyming|brending|брендинг|brend nom|бренд ном|qadoq dizayn)\w*", re.I)
INTENT = re.compile(r"narx|narh|qancha|kerak|moqchi|nech[ai]|maslahat|qiziq|қанча|нарх|керак|сколько|стоимость|нужно", re.I)
STOP = re.compile(r"kerak\s*mas|kerak emas|qilmang|yozmang|bermayman|qiziqmay|xohlamay|shart emas|ёзманг|керак эмас|бермайман|не (?:надо|пишите|звоните|нужно)|отказ|stop|spam|taklif qilamiz|xizmatimiz", re.I)
ASK = "Loyihangiz boʻyicha maslahat berish uchun qaysi raqamga qoʻngʻiroq qilsak boʻladi? Yozish qulay boʻlsa, shu yerda ham davom etamiz."
NUMBER = re.compile(r"(?:\+?998[ ()-]*)?((?:20|33|50|55|77|88|9[013-57-9])(?:[ -]*\d){7})")


def target(row):
    m = row.get("metadata") or {}
    links = row.get("_embedded") or {}
    leads, contacts = links.get("leads") or [], links.get("contacts") or []
    if row.get("pipeline_id") != 11162698 or m.get("service") != "amo.ext.32681154":
        return None
    if len(leads) != 1 or len(contacts) != 1 or not str(m.get("to")).isdigit():
        return None
    lid = leads[0]["id"]
    if lid not in PREVIOUS and int(row.get("created_at") or 0) < START:
        return None
    return int(m["to"]), lid, contacts[0]["id"], int(m["received_at"])


def decide(messages, previous, now):
    if not messages or messages[0].out or any(m.fwd_from for m in messages):
        return None
    latest = messages[0]
    age = now - latest.date.timestamp()
    if age < 90 or age > 86400 or latest.date.timestamp() < START:
        return None
    incoming = [m.raw_text or "" for m in messages if not m.out]
    text = "\n".join(incoming)
    if STOP.search(text) or not (previous or SERVICE.search(text) and INTENT.search(text)):
        return None
    clean = re.sub(r"^(?:mening )?(?:telefon|raqam|nomer)(?:im)?[: ]+", "", incoming[0].strip(), flags=re.I)
    number = NUMBER.fullmatch(clean)
    if number:
        return "+998" + re.sub(r"\D", "", number[1])
    if previous or age < 900 or any(m.out or m.media for m in messages):
        return None
    if not (SERVICE.search(incoming[0]) and INTENT.search(incoming[0])):
        return None
    if re.search(r"\d(?:[\s()+-]*\d){6}|https?://|@\w+|faqat yoz|чатда", text, re.I):
        return None
    if not 9 <= datetime.fromtimestamp(now, ZoneInfo("Asia/Tashkent")).hour < 20:
        return None
    return ASK


def claim(peer):
    with store._conn() as db:
        db.execute("CREATE TABLE IF NOT EXISTS phone_asks(peer INTEGER PRIMARY KEY)")
        return db.execute("INSERT OR IGNORE INTO phone_asks VALUES (?)", (peer,)).rowcount == 1


async def rows(crm):
    result = []
    for page in range(1, 21):
        data = await crm.get("/api/v4/leads/unsorted", {"limit": 250, "page": page})
        for row in (data.get("_embedded") or {}).get("unsorted", []):
            item = target(row)
            if item:
                result.append(item)
        if not (data.get("_links") or {}).get("next"):
            counts = Counter(x[0] for x in result)
            return [x for x in result if counts[x[0]] == 1]
    raise RuntimeError("Unsorted pagination limit")


async def phones(crm, cid):
    data = await crm.get(f"/api/v4/contacts/{cid}")
    if data.get("id") != cid or "custom_fields_values" not in data:
        raise ValueError("Contact mismatch")
    return [v["value"] for f in data["custom_fields_values"] or []
            if f.get("field_code") == "PHONE" for v in f["values"] if v.get("value")]


class _Peers:
    """Resolve only exact user IDs. Share one dialog refresh across a polling cycle."""

    def __init__(self, client):
        self.client = client
        self.refreshed = False
        self.unresolved = 0
        self.histories = 0

    async def _lookup(self, peer):
        try:
            return await self.client.get_input_entity(PeerUser(peer))
        except ValueError:
            # A StringSession loses the in-memory peer cache on restart.
            return None

    async def resolve(self, peer):
        entity = await self._lookup(peer)
        if entity is None and not self.refreshed:
            self.refreshed = True
            await self.client.get_dialogs(limit=500)
            entity = await self._lookup(peer)
        if isinstance(entity, InputPeerUser) and entity.user_id == peer:
            return entity
        self.unresolved += 1
        return None


async def process(crm, client, item, now, *, peers=None):
    peer, lid, cid, since = item
    if peer <= 0 or is_private_contact(user_id=peer, lead_id=lid, contact_id=cid):
        return
    peers = peers or _Peers(client)
    entity = await peers.resolve(peer)
    if entity is None:
        return
    history = await client.get_messages(entity, limit=30)
    peers.histories += 1
    recent = [m for m in history if m.date.timestamp() >= since - 30]
    action = decide(recent, lid in PREVIOUS, now)
    if not action or is_private_contact(phone=action if action != ASK else None):
        return
    if await phones(crm, cid) or item not in await rows(crm):
        return
    last = await client.get_messages(entity, limit=1)
    if not last or last[0].id != recent[0].id or last[0].raw_text != recent[0].raw_text:
        return
    if action == ASK:
        if await asyncio.to_thread(claim, peer):
            await client.send_message(entity, ASK, reply_to=last[0].id)
            log.info("phone_watch requested lead=%s", lid)
        return
    if await phones(crm, cid):
        return
    field = {"field_code": "PHONE", "values": [{"value": action, "enum_code": "WORK"}]}
    await crm.write("PATCH", f"/api/v4/contacts/{cid}", {"custom_fields_values": [field]})
    if action[1:] not in [re.sub(r"\D", "", p) for p in await phones(crm, cid)]:
        raise ValueError("Phone readback failed")
    log.info("phone_watch saved lead=%s", lid)


async def run():
    from src.api.routes.state import api_state
    from src.services.core.amocrm_mcp.client import ReadOnlyAmoClient

    client = api_state.user_client
    if client is None:
        return
    crm = ReadOnlyAmoClient()
    items = await rows(crm)
    now = time.time()
    peers = _Peers(client)
    errors = 0
    for item in items:
        if item[1] not in PREVIOUS and now - item[3] > 14 * 86400:
            continue
        try:
            await process(crm, client, item, now, peers=peers)
        except Exception as exc:  # noqa: BLE001
            errors += 1
            log.warning("phone_watch lead=%s error=%s", item[1], type(exc).__name__)
    report = log.warning if peers.unresolved or errors else log.info
    report("phone_watch checked=%s histories=%s refreshed=%s unresolved=%s errors=%s",
           len(items), peers.histories, peers.refreshed, peers.unresolved, errors)

