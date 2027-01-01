"""Deterministic phone evidence for incoming Instagram chats, independent of the LLM."""
from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass

import phonenumbers

from ..crm.amocrm.phone_format import UZ_PHONE_PREFIXES
from ..crm.amocrm_pipeline_config import SALES_PIPELINE_ID
from ..crm.non_client_filter import is_text_marked_as_non_client

_KEY = re.compile(r"[A-Za-z0-9_-]{1,128}")
_HANDLE = re.compile(r"[a-z0-9_][a-z0-9_.]{0,29}", re.IGNORECASE | re.ASCII)
_INSTAGRAM = re.compile(r"(?:^|[^a-z0-9])(?:instagram|инстаграм)(?![a-z0-9])", re.IGNORECASE)
_OTHER = re.compile(r"telegram|whatsapp|viber|facebook|vk\.com|amo\.ext\.32681154", re.IGNORECASE)
_STOP = re.compile(r"qilmang|yozmang|meniki emas|boshqa odam|не звоните|не пишите|не мой|do not call|stop\b", re.IGNORECASE)
_IGNORE = re.compile(r"\b(?:id|inn|stir|pinfl|jshshir|summa|nar[xh]\w*|kod\w*|budjet|byudjet|karta|заказ|цена|код|бюджет|сум|руб|so.?m|uzs|usd)\b|[$€]", re.IGNORECASE)
_DIGITS = re.compile(r"(?<![\w+@/#.])(?:\+?\d|\(\+?\d)[0-9() \u00a0\u202f-]{7,}\d(?![\w])")
_WA = re.compile(r"(?<![\w./])(?:https?://)?wa\.me/([1-9][0-9]{9,14})(?=[?\s/]|$)", re.IGNORECASE)
_LINK = re.compile(r"(?:https?://|www\.)\S+", re.IGNORECASE)


def stopped(text):
    return bool(_STOP.search(text) or is_text_marked_as_non_client(text)[0])


def _normalize(raw):
    digits = re.sub(r"[^0-9]", "", raw)
    if not raw.startswith("+") and len(digits) == 9:
        digits = "998" + digits
    if digits.startswith("998"):
        if len(digits) == 12 and digits[3:5] in UZ_PHONE_PREFIXES:
            return "+" + digits
    elif raw.startswith("+") and 10 <= len(digits) <= 15:
        try:
            if phonenumbers.is_valid_number(phonenumbers.parse("+" + digits, None)):
                return "+" + digits
        except phonenumbers.NumberParseException:
            return ""
    return ""


def phone_candidates(text, *, for_sales):
    """Privacy checks must also see numbers on price lines and in opt-outs."""
    if not isinstance(text, str) or (for_sales and stopped(text)):
        return ()
    choices = {}
    for line in text.splitlines():
        if for_sales and _IGNORE.search(line):
            continue
        clean = _LINK.sub(" ", _WA.sub(r" +\1 ", line))
        for match in _DIGITS.finditer(clean):
            number = _normalize(match.group())
            if number:
                choices[number] = True
    return tuple(choices)


def listed(text):
    """Distinct numbers in the order the customer wrote them."""
    return phone_candidates(text, for_sales=True)


def numbers(text):
    return set(listed(text))


def phone(text):
    choices = numbers(text)
    return choices.pop() if len(choices) == 1 else ""


def instagram(origin):
    return isinstance(origin, str) and bool(_INSTAGRAM.search(origin)) and not _OTHER.search(origin)


def handle(value, *, explicit=False):
    raw = str(value or "").strip().lower()
    url = re.fullmatch(r"https?://(?:www\.)?instagram\.com/([a-z0-9_.]+)/?(?:\?[^\s]*)?", raw)
    if url:
        raw = url[1]
    elif not explicit and not raw.startswith("@"):
        return ""
    raw = raw.removeprefix("@")
    return raw if _HANDLE.fullmatch(raw) and ".." not in raw and not raw.endswith(".") else ""


def one_id(row, kind):
    links = (row.get("_embedded") or {}).get(kind) or []
    value = links[0].get("id") if len(links) == 1 else None
    return value if type(value) is int and value > 0 else None


@dataclass(frozen=True)
class Chat:
    uid: str
    lead: int
    contact: int
    created: int
    chat: str
    sender: str
    username: str
    text: str

    @property
    def keys(self):
        keys = [f"direct:uid:{self.uid}", f"direct:contact:{self.contact}"]
        if self.chat:
            keys.append(f"direct:chat:{self.contact}:{self.chat}")
        if self.sender:
            keys.append(f"direct:ig:{self.sender}")
        return keys


_FILTER_UID = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.:=-]{0,254}")
_IG_SERVICE = re.compile(r"(?:facebook[._:-])?instagram(?:[._:-]?(?:dm|business|direct))?", re.IGNORECASE)


def _history_id(row, kind):
    links = (row.get("_embedded") or {}).get(kind) or []
    if not isinstance(links, list) or len(links) != 1 or not isinstance(links[0], dict):
        return None
    value = links[0].get("id")
    if isinstance(value, str) and re.fullmatch(r"[1-9][0-9]{0,18}", value):
        value = int(value)
    return value if type(value) is int and value > 0 else None


def audit_shape(row, counts):
    """Count evidence before validation without exposing identifiers or contents."""
    meta = row.get("metadata") or {}
    client = meta.get("client") or {}
    service = str(meta.get("service") or "").lower()
    text = meta.get("last_message_text")
    uid = str(row.get("uid") or "")
    flags = {
        "raw_service_ig": bool(_IG_SERVICE.fullmatch(service)),
        "raw_facebook": "facebook" in service,
        "raw_other": bool(_OTHER.search(service)),
        "raw_external": service.startswith("amo.ext."),
        "raw_bad_uid": not _KEY.fullmatch(uid),
        "raw_no_uid": not _FILTER_UID.fullmatch(uid),
        "raw_missing_lead": not _history_id(row, "leads"),
        "raw_missing_contact": not _history_id(row, "contacts"),
        "raw_string_id": any(_history_id(row, k) and not one_id(row, k) for k in ("leads", "contacts")),
        "raw_stopped": stopped(str(text or "")) or stopped(str(client.get("name") or "")),
        "raw_text": isinstance(text, str) and bool(text.strip()),
        "raw_phone": bool(numbers(text)),
        "raw_chat_id": isinstance(meta.get("origin"), dict) and bool(meta["origin"].get("chat_id")),
        "raw_igsid": bool(client.get("igsid") or meta.get("igsid") or client.get("instagram_scoped_id")),
        "raw_handle": bool(client.get("username") or meta.get("username") or client.get("profile_url")),
        "raw_from_handle": bool(handle(meta.get("from"))),
        "raw_client_handle": bool(handle(client.get("name"))),
    }
    for flag, value in flags.items():
        counts[flag] += int(bool(value))


def parse(row, *, historical=False):
    if row.get("category") != "chats" or row.get("pipeline_id") != SALES_PIPELINE_ID:
        return None
    meta = row.get("metadata") or {}
    origin = meta.get("origin") or {}
    service = str(meta.get("service") or "")
    sources = [service, row.get("source_name"), meta.get("source_name"), origin]
    if not (historical and _IG_SERVICE.fullmatch(service)) and (
            not any(map(instagram, sources)) or _OTHER.search(service)):
        return None
    uid = row.get("uid")
    # History only uses uid as an encoded filter parameter. Accept URLs retain the narrow key guard.
    parser, allowed = (_history_id, _FILTER_UID) if historical else (one_id, _KEY)
    lid, cid = parser(row, "leads"), parser(row, "contacts")
    if not lid or not cid or not isinstance(uid, str) or not allowed.fullmatch(uid):
        return None
    chat = origin.get("chat_id") if isinstance(origin, dict) else None
    client = meta.get("client") or {}
    # "to" identifies the receiving page. Display names and visitor UUIDs are not IGSIDs.
    sender = str(client.get("igsid") or meta.get("igsid") or client.get("instagram_scoped_id") or "")
    names = {handle(client.get("username"), explicit=True), handle(client.get("profile_url")),
             handle(client.get("instagram_url")), handle(meta.get("username"), explicit=True)} - {""}
    if len(names) > 1 or (sender and not re.fullmatch(r"[1-9][0-9]{0,24}", sender)):
        return None
    text = meta.get("last_message_text") or ""
    if type(text) is int:
        text = ""  # Live amoCRM rows put the message timestamp here. The text arrives by webhook.
    if not isinstance(text, str) or stopped(text) or stopped(str(client.get("name") or "")):
        return None
    return Chat(uid, lid, cid, int(row.get("created_at") or 0),
                chat if isinstance(chat, str) and _KEY.fullmatch(chat) else "",
                sender, next(iter(names), ""), text)


def contact_handle(contact):
    names = set()
    for field in contact.get("custom_fields_values") or []:
        for item in field.get("values") or []:
            kind = str(item.get("enum_code") or item.get("enum") or "").lower()
            explicit = (field.get("field_code") == "IM" and kind == "instagram"
                        or field.get("field_code") == "INSTAGRAM")
            raw = str(item.get("value") or "")
            if explicit or (field.get("field_code") == "WEB" and raw.startswith("https://")):
                names.add(handle(raw, explicit=explicit))
    names.discard("")
    return names.pop() if len(names) == 1 else ""


async def sender_handle(graph, sender):
    if not graph.configured or not sender or sender == str(graph.instagram_account_id):
        return ""
    result = await asyncio.to_thread(graph._get_json, sender, params={"fields": "username"})
    if result.get("ok") and str(result.get("id")) == sender:
        return handle(result.get("username"), explicit=True)
    return ""


async def profile_phone(graph, username):
    if not graph.configured or not username or handle(username, explicit=True) != username:
        return ""
    fields = f"business_discovery.username({username}){{username,biography,website}}"
    result = await asyncio.to_thread(graph._get_json, graph.instagram_account_id, params={"fields": fields})
    user = result.get("business_discovery") or {}
    if not result.get("ok") or handle(user.get("username"), explicit=True) != username:
        return ""
    website = str(user.get("website") or "")
    wa = website if _WA.match(website) else ""
    return phone(f"{user.get('biography') or ''}\n{wa}")
