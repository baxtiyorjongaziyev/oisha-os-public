"""Find deals the way a seller looks for a client: phone, contact, deal name or deal number.

The query is matched here, never in SQL, so a searched phone number cannot reach a
statement or a database error. Access is not decided here: callers pass the returned IDs
through ``Store.entity_filter``, which applies the seller scope to rows and totals alike.
"""
from __future__ import annotations

import asyncio
import json
import re
import unicodedata

from ..amocrm.phone_format import normalize_amocrm_phone

MIN_PHONE_DIGITS = 4
# A deal is often named after a phone. Shorter numbers in a name are years, prices or IDs.
MIN_NAME_PHONE = 7
_APOSTROPHES = re.compile("['`\u00b4\u02bb\u02bc\u2018\u2019]")
_PHONE_QUERY = re.compile(r"[0-9 +().\-\u00a0\u202f]+")
# NFKC has already turned the numero sign into "no".
_DEAL_QUERY = re.compile(r"(?:bitim\s*)?(?:#|no)\s*([0-9]{1,18})")
# Several numbers may share one field: split at other characters and before each plus.
_PHONE_PARTS = re.compile(r"[^0-9+() .\-\u00a0\u202f]+|(?=\+)")

_ROWS = """SELECT kind, id, json_extract(payload,'$.name') AS name,
    CASE kind WHEN 'leads' THEN json_extract(payload,'$._embedded.contacts')
              ELSE json_extract(payload,'$.custom_fields_values') END AS extra
    FROM parallel_crm_entities
    WHERE kind IN ('leads','contacts') AND CASE WHEN json_valid(payload)
        THEN COALESCE(json_extract(payload,'$.is_deleted'),0)=0 ELSE 0 END"""


def _text(value):
    if not isinstance(value, str):
        return ""
    return _APOSTROPHES.sub("", unicodedata.normalize("NFKC", value)).casefold()


def _digits(value):
    return re.sub(r"[^0-9]", "", normalize_amocrm_phone(value))


def _numbers(value, shortest):
    if not isinstance(value, str):
        return
    for part in _PHONE_PARTS.split(value):
        number = _digits(part)
        if len(number) >= shortest:
            yield "998" + number if len(number) == 9 else number


def _objects(encoded):
    try:
        items = json.loads(encoded) if isinstance(encoded, str) else None
    except ValueError:
        return []
    return [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []


def _phones(fields):
    for field in _objects(fields):
        if field.get("field_code") != "PHONE" or not isinstance(field.get("values"), list):
            continue
        for item in field["values"]:
            if isinstance(item, dict):
                yield from _numbers(str(item.get("value") or ""), MIN_PHONE_DIGITS)


class _Query:
    def __init__(self, query):
        text = _text(query).strip()
        deal = _DEAL_QUERY.fullmatch(text)
        phone = _digits(text) if _PHONE_QUERY.fullmatch(text) else ""
        self.phone = phone if len(phone) >= MIN_PHONE_DIGITS else ""
        self.deal = int(deal[1]) if deal else int(text) if re.fullmatch(r"[0-9]{1,18}", text) else None
        # Words may come in any order. The groups of a phone number may not.
        self.words = [text] if self.phone or deal else text.split()

    def number(self, number):
        wanted = self.phone
        # Four digits in the middle of a number would match far too many clients.
        return (len(wanted) > MIN_PHONE_DIGITS and wanted in number
                or number.endswith(wanted) or number.startswith((wanted, "998" + wanted)))

    def phones(self, name, fields=None):
        return bool(self.phone) and (
            any(map(self.number, _numbers(name, MIN_NAME_PHONE)))
            or any(map(self.number, _phones(fields))))


def _match(rows, query):
    wanted = _Query(query)
    contacts = {row["id"]: row for row in rows if row["kind"] == "contacts"}
    names = {key: _text(row["name"]) for key, row in contacts.items()}
    called = {key for key, row in contacts.items() if wanted.phones(row["name"], row["extra"])}
    found = []
    for row in rows:
        if row["kind"] != "leads":
            continue
        links = [ref["id"] for ref in _objects(row["extra"]) if type(ref.get("id")) is int]
        haystack = "\n".join([_text(row["name"]), *(names.get(key, "") for key in links)])
        if (row["id"] == wanted.deal or not called.isdisjoint(links) or wanted.phones(row["name"])
                or all(word in haystack for word in wanted.words)):
            found.append(row["id"])
    return found


async def matching_leads(store, query):
    """Every live deal that fits, in all pipelines, open or closed. Not yet access checked."""
    rows = await store.sql(_ROWS)
    return await asyncio.to_thread(_match, rows, query)
