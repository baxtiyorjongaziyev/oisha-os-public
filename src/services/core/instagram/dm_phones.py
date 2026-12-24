"""Keep additional callback numbers on the verified primary contact."""
import asyncio
import re

import requests

from src.services.core.crm.phone_blacklist import is_excluded_phone

_NUMBER = re.compile(r"(?<![+0-9])(?:[+]?998[ -]?)?[(]?([0-9]{2})[)]?[ -]?([0-9]{3})[ -]?([0-9]{2})[ -]?([0-9]{2})(?![0-9])")
_locks = [asyncio.Lock() for _ in range(32)]


def phones(text):
    return tuple(dict.fromkeys("+998" + "".join(parts) for parts in _NUMBER.findall(text)))


def _key(value):
    digits = re.sub(r"[^0-9]", "", value)
    return "+998" + digits if len(digits) == 9 else "+" + digits


def _values(contact):
    fields = contact.get("custom_fields_values") or []
    return [v for f in fields if f.get("field_code") == "PHONE" for v in f["values"]]


async def append_verified(amo, lead_id, numbers):
    url = f"{amo.base_url}/api/v4"
    response = await amo._request_with_auth(
        requests.get, f"{url}/leads/{lead_id}", params={"with": "contacts"}, timeout=20,
    )
    response.raise_for_status()
    contacts = response.json()["_embedded"]["contacts"]
    if len(contacts) != 1:
        return False
    cid = contacts[0]["id"]
    async with _locks[cid % len(_locks)]:
        read = amo.get_contact_details
        values = _values(await asyncio.to_thread(read, cid))
        known = {_key(v["value"]) for v in values}
        if numbers[0] not in known:
            return False
        extra = [{"value": n, "enum_code": "WORK"} for n in numbers if n not in known and not is_excluded_phone(n)]
        if not extra:
            return True
        keep = [{k: v[k] for k in ("value", "enum_id", "enum_code") if k in v} for v in values]
        field = {"field_code": "PHONE", "values": keep + extra}
        result = await amo._request_with_auth(
            requests.patch, f"{url}/contacts/{cid}", json={"custom_fields_values": [field]}, timeout=20,
        )
        result.raise_for_status()
        saved = _values(await asyncio.to_thread(read, cid))
        work = {_key(v["value"]) for v in saved if v.get("enum_code") == "WORK"}
        return known <= {_key(v["value"]) for v in saved} and all(v["value"] in work for v in extra)
