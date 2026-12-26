"""Correct a contact of a deal, or add one more, with a readback from amoCRM."""
from __future__ import annotations

from collections import Counter
from typing import Any

from fastapi import HTTPException

from . import contact_lookup as lookup
from . import write_scope
from .remote import RemoteUnavailable, write_receipt
from .schema import baseline

KEYS = ("contact_update", "contact_add")
_REFUSED = {
    "here": "Bu raqam shu bitimdagi kontaktda bor.",
    "offer": "Bu raqam CRMʼda bor. Mavjud kontaktni biriktiring.",
    "blocked": "Bu raqam CRMʼda boshqa bitimga tegishli. Rahbarga ayting, kontaktni u biriktiradi.",
}


def snapshot(contact: dict) -> dict:
    return {"name": contact.get("name"), "phones": lookup.phone_values(contact)}


def _same(left: Any, right: Any) -> bool:
    return isinstance(left, str) and isinstance(right, str) and left.split() == right.split()


def _phones(items: list[dict], changes: list[dict]) -> list[dict]:
    """Stored phone values with the change applied. Every other value keeps its type."""
    result = []
    for item in items:
        kept = {"value": item["value"]}
        if item.get("enum_id"):
            kept["enum_id"] = item["enum_id"]
        elif item.get("enum_code"):
            kept["enum_code"] = item["enum_code"]
        result.append(kept)
    for change in changes:
        if change["old"] is None:
            result.append({"value": change["new"], "enum_code": "MOB"})
            continue
        target = next((item for item in result if item["value"] == change["old"]), None)
        if target is None:
            raise ValueError("Old phone is gone")
        target["value"] = change["new"]
    return result


def _expected(seen: dict, change: dict) -> Counter:
    items = _phones([{"value": value} for value in seen["phones"]], change["phones"])
    return Counter(item["value"] for item in items)


def matches(contact: dict, change: dict, seen: dict) -> bool:
    return (("name" not in change or _same(contact.get("name"), change["name"]))
            and ("phones" not in change
                 or Counter(lookup.phone_values(contact)) == _expected(seen, change)))


def _moved(contact: dict, change: dict, seen: dict) -> bool:
    now = snapshot(contact)
    return any(now[key] != seen[key] for key in ("name", "phones") if key in change)


async def prepare(store, remote, lead: dict, patch: dict, scope) -> dict:
    """What the author saw, or a refusal. Nothing is written here."""
    if "contact_update" in patch:
        return await _prepare_update(store, lead, patch["contact_update"])
    return await _prepare_add(store, remote, lead, patch["contact_add"], scope)


async def _prepare_update(store, lead, change):
    if change["id"] not in lookup.linked(lead):
        raise HTTPException(409, "Kontakt bu bitimga ulanmagan. Kartani yangilang.")
    contact = await store.get("contacts", change["id"])
    if not contact or contact.get("is_deleted"):
        raise HTTPException(409, "Kontakt topilmadi. Kartani yangilang.")
    if contact.get("updated_at") != change["seen_at"]:
        raise HTTPException(409, "Kontakt yangilangan. Kartani yangilang.")
    try:
        seen = snapshot(contact)
        numbers = _expected(seen, change) if "phones" in change else Counter()
    except (RemoteUnavailable, ValueError) as exc:
        raise HTTPException(409, "Kontaktdagi raqam oʻzgargan. Kartani yangilang.") from exc
    keys = Counter(lookup.overlap_key(value) or value for value in numbers.elements())
    if any(keys[lookup.overlap_key(item["new"])] > 1 for item in change.get("phones", ())):
        raise HTTPException(422, "Bu raqam kontaktda bor.")
    return seen


async def _prepare_add(store, remote, lead, change, scope):
    try:
        found = await lookup.check(store, remote, lead, change["phone"], scope)
        if "contact_id" in change:
            if change["contact_id"] not in {item["id"] for item in found["contacts"]} or found["state"] != "offer":
                raise HTTPException(409, "Bu kontaktni biriktirib boʻlmaydi. Raqamni qayta tekshiring.")
            contact = await lookup.read(remote, change["contact_id"])
            if contact is None:
                raise HTTPException(409, "Kontakt topilmadi. Raqamni qayta tekshiring.")
            return {**snapshot(contact), "deals": lookup.deal_ids(contact)}
    except RemoteUnavailable as exc:
        raise HTTPException(503, "Raqamni amoCRMʼda tekshirib boʻlmadi. Keyinroq qayta urinib koʻring.") from exc
    if found["state"] != "free":
        raise HTTPException(409, _REFUSED[found["state"]])
    return {}


async def dispatch(sync, operation, lead, patch, seen):
    await sync.renew()
    if "contact_update" in patch:
        await _update(sync, operation, lead, patch["contact_update"], seen)
    else:
        await _add(sync, operation, lead, patch["contact_add"], seen)


async def _applied(sync, operation):
    state = operation["state"]
    reason = "matched_before_send" if state == "queued" else "matched_after_uncertain"
    await sync.store.transition(operation["id"], state, "applied", reason)


async def _conflict(sync, operation, reason):
    await sync.store.transition(operation["id"], operation["state"], "conflict", reason)


async def _keep(sync, operation, contact, state) -> bool:
    return await sync.store.upsert_for_operation(
        "contacts", lookup.mirror_copy(contact), int(sync.clock()), operation["id"], state,
        lead_id=operation["lead_id"])


async def _update(sync, operation, lead, change, seen):
    if change["id"] not in lookup.linked(lead):
        return await _conflict(sync, operation, "contact_missing")
    contact = await lookup.read(sync.remote, change["id"])
    if contact is None:
        return await _conflict(sync, operation, "contact_missing")
    if not await _keep(sync, operation, contact, operation["state"]):
        return
    if matches(contact, change, seen):
        return await _applied(sync, operation)
    if operation["state"] != "queued":
        return await _conflict(sync, operation, "ambiguous_write_review_required")
    if _moved(contact, change, seen):
        return await _conflict(sync, operation, "contact_changed")

    body = {}
    if "name" in change:
        body["name"] = change["name"]
    if "phones" in change:
        # amoCRM replaces the whole list, so every number it holds now goes back with it.
        body["custom_fields_values"] = [
            {"field_code": "PHONE", "values": _phones(lookup.phone_items(contact), change["phones"])}]

    async def write():
        response = await sync.remote.request("patch", f"/api/v4/contacts/{change['id']}", json=body)
        # One contact may be acknowledged flat, exactly like one lead.
        receipt = write_receipt(response, "contacts" if "_embedded" in response else "leads")
        if receipt["id"] != change["id"]:
            raise RemoteUnavailable("amocrm_invalid_patch_receipt")
        return change["id"]

    await _send(sync, operation, lead, write, lambda now, _: matches(now, change, seen))


async def _attached(sync, lead, change) -> bool:
    """Is a contact with this number, or the chosen one, on the deal already?"""
    if "contact_id" in change:
        return change["contact_id"] in lookup.linked(lead)
    for contact_id in lookup.linked(lead):
        contact = await lookup.read(sync.remote, contact_id)
        if contact and lookup.has_number(contact, change["phone"]):
            return True
    return False


async def _add(sync, operation, lead, change, seen):
    if await _attached(sync, lead, change):
        return await _applied(sync, operation)
    if operation["state"] != "queued":
        # A second attempt could create a second contact.
        return await _conflict(sync, operation, "contact_link_unclear")
    if "contact_id" in change:
        contact = await lookup.read(sync.remote, change["contact_id"])
        if contact is None:
            return await _conflict(sync, operation, "contact_missing")
        if (not lookup.has_number(contact, change["phone"])
                or {**snapshot(contact), "deals": lookup.deal_ids(contact)} != seen):
            return await _conflict(sync, operation, "contact_changed")
    elif await lookup.find(sync.store, sync.remote, change["phone"]):
        return await _conflict(sync, operation, "contact_exists")

    main = _main(lead)

    async def write():
        contact_id = change.get("contact_id") or await _create(sync.remote, lead, change)
        await sync.remote.request("post", f"/api/v4/leads/{lead['id']}/link", json=[{
            "to_entity_id": contact_id, "to_entity_type": "contacts",
            "metadata": {"is_main": not lookup.linked(lead)}}])
        return contact_id

    def verified(contact, latest):
        return (contact["id"] in lookup.linked(latest) and lookup.has_number(contact, change["phone"])
                and (main is None or _main(latest) == main))

    await _send(sync, operation, lead, write, verified)


def _main(lead):
    refs = (lead.get("_embedded") or {}).get("contacts") or []
    return next((ref.get("id") for ref in refs if isinstance(ref, dict) and ref.get("is_main")), None)


async def _create(remote, lead, change) -> int:
    body = {"name": change["name"], "responsible_user_id": lead["responsible_user_id"],
            "custom_fields_values": [
                {"field_code": "PHONE", "values": [{"value": change["phone"], "enum_code": "MOB"}]}]}
    return write_receipt(await remote.request("post", "/api/v4/contacts", json=[body]), "contacts")["id"]


async def _send(sync, operation, lead, write, verify):
    store, key = sync.store, operation["id"]
    await sync.renew()
    if not await store.transition(key, "queued", "sending"):
        return
    try:
        if not await write_scope.verify(store, operation, "sending"):
            return
        contact_id = await write()
        contact = await lookup.read(sync.remote, contact_id)
        latest = await sync.remote.lead(lead["id"])
        if not await store.upsert_for_operation("leads", latest, int(sync.clock()), key, "sending"):
            return
        if contact and not await _keep(sync, operation, contact, "sending"):
            return
        verified = (contact is not None and not latest.get("is_deleted") and verify(contact, latest)
                    and baseline(latest)["seller_enum"] == baseline(lead)["seller_enum"])
        if verified and not await write_scope.verify(store, operation, "sending", sent=True):
            return
        await store.transition(key, "sending", "applied" if verified else "conflict",
                               "contact_verified_after_send" if verified else "readback_mismatch")
    except Exception:
        await store.transition(key, "sending", "uncertain", "write_outcome_unknown")
        raise
