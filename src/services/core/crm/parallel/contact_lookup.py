"""Find who already has a phone number, and what a seller may learn about it."""
from __future__ import annotations

import asyncio
import json

from ..privacy_exclusions import is_private_contact
from ..seller_field import lead_seller_enum
from . import lead_identity
from .duplicates import overlap_key, phone_snapshot
from .remote import RemoteMissing, RemoteUnavailable

_LIMIT = 250
_FROM_MIRROR = 10


def phone_items(contact: dict) -> list[dict]:
    """Every stored phone value. An unreadable contact is an error, never "no phones"."""
    if "custom_fields_values" not in contact:
        raise RemoteUnavailable("amocrm_invalid_response")
    fields = contact["custom_fields_values"]
    if fields is None:
        return []
    if not isinstance(fields, list) or any(not isinstance(field, dict) for field in fields):
        raise RemoteUnavailable("amocrm_invalid_response")
    found = [field.get("values") for field in fields if field.get("field_code") == "PHONE"]
    if len(found) > 1 or any(
            not isinstance(values, list) or any(
                not isinstance(item, dict) or not isinstance(item.get("value"), str) for item in values)
            for values in found):
        raise RemoteUnavailable("amocrm_invalid_response")
    return found[0] if found else []


def phone_values(contact: dict) -> list[str]:
    return [item["value"] for item in phone_items(contact)]


def has_number(contact: dict, phone: str) -> bool:
    return overlap_key(phone) in {overlap_key(value) for value in phone_values(contact)}


def deal_ids(contact: dict) -> list[int]:
    rows = (contact.get("_embedded") or {}).get("leads")
    if not isinstance(rows, list) or any(
            not isinstance(row, dict) or type(row.get("id")) is not int for row in rows):
        raise RemoteUnavailable("amocrm_invalid_response")
    return sorted({row["id"] for row in rows})


def linked(lead: dict) -> list[int]:
    refs = (lead.get("_embedded") or {}).get("contacts") or []
    return [ref["id"] for ref in refs if isinstance(ref, dict) and type(ref.get("id")) is int]


def mirror_copy(contact: dict) -> dict:
    """The mirror holds contacts as a page returns them, without their deals."""
    embedded = {key: value for key, value in (contact.get("_embedded") or {}).items() if key != "leads"}
    return {**contact, "_embedded": embedded}


async def read(remote, contact_id: int) -> dict | None:
    """The live contact with its deals, or None when it is gone."""
    try:
        contact = await remote.request("get", f"/api/v4/contacts/{contact_id}", params={"with": "leads"})
    except RemoteMissing:
        return None
    if contact == {"_embedded": {}}:
        return None
    if (type(contact.get("id")) is not int or contact["id"] != contact_id
            or type(contact.get("updated_at")) is not int):
        raise RemoteUnavailable("amocrm_invalid_response")
    if contact.get("is_deleted"):
        return None
    phone_items(contact)
    deal_ids(contact)
    return contact


async def _search(remote, phone: str) -> dict[int, dict]:
    digits = phone.lstrip("+")
    queries = [digits] + ([digits[-9:]] if digits.startswith("998") else [])
    found = {}
    for query in queries:
        data = await remote.request("get", "/api/v4/contacts",
                                    params={"query": query, "with": "leads", "limit": _LIMIT})
        rows = (data.get("_embedded") or {}).get("contacts", [])
        # A cut-off or unreadable list cannot prove that the number is new.
        if not isinstance(rows, list) or (data.get("_links") or {}).get("next"):
            raise RemoteUnavailable("amocrm_invalid_collection")
        for row in rows:
            if not isinstance(row, dict) or type(row.get("id")) is not int:
                raise RemoteUnavailable("amocrm_invalid_collection")
            if not row.get("is_deleted") and has_number(row, phone):
                deal_ids(row)
                found[row["id"]] = row
    return found


async def find(store, remote, phone: str) -> list[dict]:
    """Live contacts with this number. The mirror covers a delay in amoCRM's search."""
    found = await _search(remote, phone)
    numbers, _, _, _ = await phone_snapshot(store, None)
    missed = sorted(numbers.get(overlap_key(phone), set()) - set(found), reverse=True)
    if len(missed) > _FROM_MIRROR:
        raise RemoteUnavailable("amocrm_invalid_collection")
    for contact_id in missed:
        contact = await read(remote, contact_id)
        if contact and has_number(contact, phone):
            found[contact_id] = contact
    return [found[key] for key in sorted(found)]


async def _relation(store, contact: dict, scope) -> str:
    """"own", "free" (no deal at all) or "hidden"."""
    if scope is None:
        return "own"
    if await asyncio.to_thread(is_private_contact, contact_id=contact["id"]):
        return "hidden"
    deals = deal_ids(contact)
    if not deals:
        return "free"
    rows = await store.sql(
        """SELECT payload FROM parallel_crm_entities WHERE kind='leads'
           AND id IN (SELECT value FROM json_each(?))""", [json.dumps(deals)])
    leads = [json.loads(row["payload"]) for row in rows]
    own = any(lead_identity.current(lead, lead.get("id")) and lead_seller_enum(lead) == scope[1]
              for lead in leads)
    return "own" if own else "hidden"


async def check(store, remote, lead: dict, phone: str, scope, skip: int | None = None) -> dict:
    """free / here / offer / blocked. A seller never gets the name of a client they cannot see."""
    here, offers, hidden = [], [], False
    for contact in await find(store, remote, phone):
        if contact["id"] == skip:
            continue
        item = {"id": contact["id"], "name": contact.get("name") or None, "deals": len(deal_ids(contact))}
        if contact["id"] in linked(lead):
            here.append(item)
            continue
        relation = await _relation(store, contact, scope)
        if relation == "hidden":
            hidden = True
        else:
            offers.append(item if relation == "own" else {**item, "name": None})
    if here:
        return {"state": "here", "contacts": here}
    if offers:
        return {"state": "offer", "contacts": sorted(offers, key=lambda item: item["name"] is None)[:5]}
    return {"state": "blocked" if hidden else "free", "contacts": []}


async def other_deals(store, lead: dict) -> dict[int, int]:
    """How many other deals use each contact of this one. Only counts, never which."""
    ids = linked(lead)
    if not ids:
        return {}
    rows = await store.sql(
        """SELECT json_extract(link.value,'$.id') AS contact, COUNT(DISTINCT l.id) AS n
           FROM parallel_crm_entities l, json_each(l.payload,'$._embedded.contacts') link
           WHERE l.kind='leads' AND l.id!=? AND NOT COALESCE(json_extract(l.payload,'$.is_deleted'),0)
             AND json_extract(link.value,'$.id') IN (SELECT value FROM json_each(?))
           GROUP BY 1""", [lead["id"], json.dumps(ids)])
    return {int(row["contact"]): row["n"] for row in rows}
