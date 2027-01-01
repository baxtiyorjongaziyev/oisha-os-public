"""Short-lived phone evidence from authenticated customer messages only."""
import asyncio
import logging
import os
import re
import sqlite3
import time
from dataclasses import dataclass

from ..chat_manager import store
from ..crm.phone_blacklist import is_excluded_phone
from ..crm.privacy_exclusions import is_private_chat, is_private_contact
from .direct_sources import instagram, listed, phone_candidates, stopped

log = logging.getLogger(__name__)
_RETENTION = 7 * 86400
MAX_NUMBERS = 3  # a longer list is a price list or an advert, not the customer's own contacts
_FORM = re.compile(r"(message|outgoing_message)\[add\]\[([0-9]+)\]\[([a-z_]+)\](?:\[([a-z_]+)\])?")
_TABLE = """CREATE TABLE IF NOT EXISTS ig_direct_callbacks (
    identity TEXT PRIMARY KEY, number TEXT NOT NULL, received INTEGER NOT NULL)"""


def enabled():
    return os.getenv("INSTAGRAM_DIRECT_UNSORTED", "1").lower() not in ("off", "0", "false")


@dataclass(frozen=True)
class Event:
    key: str
    number: str
    received: int
    extra: tuple[str, ...] = ()  # other numbers from the same message


def stored(text):
    """How the numbers of one message are kept: in order, or empty when there are too many to trust."""
    choices = listed(text)
    return " ".join(choices) if len(choices) <= MAX_NUMBERS else ""


def _record(key, text, when):
    if not isinstance(text, str) or not (time.time() - _RETENTION < when < time.time() + 60):
        return
    if not listed(text) and not stopped(text):
        return
    number = stored(text)
    with store._conn() as db:
        db.execute(_TABLE)
        db.execute("""INSERT INTO ig_direct_callbacks VALUES (?,?,?)
                      ON CONFLICT(identity) DO UPDATE SET number=excluded.number,received=excluded.received
                      WHERE excluded.received>received OR (excluded.received=received AND excluded.number='')""",
                   (key, number, when))


def private_number(text):
    return any(is_excluded_phone(number) or is_private_contact(phone=number)
               for number in phone_candidates(text, for_sales=False))


def _cancel_previous(key, when):
    """Block a pending callback without creating any new row for a private message."""
    with store._conn() as db:
        db.execute(_TABLE)
        db.execute("UPDATE ig_direct_callbacks SET number='',received=? WHERE identity=? AND received<=?",
                   (when, key, when))


def private_direct(sender, text, when=None):
    if is_private_contact(user_id=sender):
        return True
    if not private_number(text):
        return False
    if enabled() and stopped(text):
        _cancel_previous(f"direct:ig:{sender}", int(when or time.time()))
    return True


def record_meta(sender, text, when=None):
    if re.fullmatch(r"[1-9][0-9]{0,24}", sender) and not private_direct(sender, text, when):
        _record(f"direct:ig:{sender}", text, int(when or time.time()))


def _messages(data, event="message"):
    if isinstance(data.get(event), dict):
        return data[event].get("add") or []
    fields = {}
    for name, value in data.items():
        match = _FORM.fullmatch(name)
        if match and match[1] == event:
            entry = fields.setdefault(match[2], {})
            if match[4]:
                entry.setdefault(match[3], {})[match[4]] = value
            else:
                entry[match[3]] = value
    return fields.values()


def lead_of(row):
    for kind, number in (("entity_type", "entity_id"), ("element_type", "element_id")):
        if str(row.get(kind) or "").lower() in {"lead", "leads", "2"}:
            if re.fullmatch(r"[1-9][0-9]{0,18}", str(row.get(number) or "")):
                return int(row[number])
    return 0


def private_crm(chat, name, contact, lead):
    return is_private_chat(chat, name) or is_private_contact(contact_id=contact, lead_id=lead or None)


def record_crm(data):
    for row in _messages(data):
        author = row.get("author")
        if not isinstance(author, dict) or author.get("type") != "external":
            continue
        ours = instagram(row.get("origin"))
        log.info("CRM chat message channel=%s text=%s", "instagram" if ours else "other", bool(row.get("text")))
        if not ours:
            continue
        cid = str(row.get("contact_id") or "")
        chat = str(row.get("chat_id") or "")
        ts = str(row.get("created_at") or "")
        if (re.fullmatch(r"[1-9][0-9]{0,18}", cid) and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", chat)
                and re.fullmatch(r"[0-9]{10}", ts)):
            if private_crm(chat, str(author.get("name") or "")[:120], cid, lead_of(row)):
                continue
            if private_number(row.get("text")):
                if stopped(row["text"]) and time.time() - _RETENTION < int(ts) < time.time() + 60:
                    _cancel_previous(f"direct:chat:{cid}:{chat}", int(ts))
                continue
            _record(f"direct:chat:{cid}:{chat}", row.get("text"), int(ts))


def pending():
    with store._conn() as db:
        db.execute(_TABLE)
        db.execute("DELETE FROM ig_direct_callbacks WHERE received<?", (int(time.time()) - _RETENTION,))
        rows = db.execute("SELECT identity,number,received FROM ig_direct_callbacks").fetchall()
    found = []
    for key, value, received in rows:
        number, *extra = value.split(" ")
        found.append(Event(key, number, received, tuple(extra)))
    return found


def done(event):
    with store._conn() as db:
        db.execute("DELETE FROM ig_direct_callbacks WHERE identity=? AND number=? AND received=?",
                   (event.key, " ".join((event.number, *event.extra)), event.received))


async def capture(sender, text, when=None):
    if enabled():
        try:
            await asyncio.to_thread(record_meta, sender, text, when)
        except (OSError, sqlite3.Error) as exc:
            log.warning("IG Direct receipt unavailable: %s", type(exc).__name__)


def status(lead_id):
    if lead_id:
        return f"AmoCRM lead: {lead_id}"
    if enabled():
        return "amoCRMʼda murojaatni tekshirish kutilmoqda."
    return "AMOCRMʼGA TUSHMADI, qoʻlda kiriting"
