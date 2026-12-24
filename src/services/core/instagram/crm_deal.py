"""Directʼga javobning amoCRM tomoni: mijozning bitimini topish, matnni yuborish, raqamni saqlash.

amoCRMʼda matnni toʻgʻridan-toʻgʻri yuboradigan buyruq yoʻq. Javob bitimning «Oisha javobi» maydoniga yoziladi,
keyin shu nomli bot ishga tushib, uni bitimning asosiy kontaktiga yuboradi.
"""
from __future__ import annotations

import logging

import requests

from ..amocrm_mcp.client import AmoReadError
from ..crm.amocrm_pipeline_config import SALES_PIPELINE_ID, SALES_UNSORTED_STATUS_ID
from ..crm.non_client_filter import is_text_marked_as_non_client
from ..crm.phone_blacklist import is_excluded_phone
from ..crm.privacy_exclusions import is_private_contact
from ..crm.quiet_tag import QUIET_TAG, is_quiet_lead
from . import crm_inbox as inbox
from . import direct_intake
from . import direct_sources as source
from .leadgen_phone import canonical
from .leadgen_quota import _pages

log = logging.getLogger(__name__)
NAME = "Oisha javobi"
_WON, _LOST = 142, 143
_MARKS = str.maketrans("[]", "()", "{}")  # {{lead.price}} oʻrniga amoCRM bitim summasini, [havola] oʻrniga ilova qoʻyadi
_ids: dict[str, int] = {}


class Quiet(Exception):
    """Javob ham, ogohlantirish ham kerak emas."""


class Private(Quiet):
    """Egasi shaxsiy deb belgilagan odam: yozishmasi bazada ham qolmaydi."""


class NoDeal(Exception):
    """Ochiq bitim yoʻq, amoCRM uni kechikib ochishi mumkin. Matn: jamoaga izoh, boʻsh boʻlsa aytilmaydi."""


class Person(Exception):
    """Bu mijozga odam javob beradi. Matn: jamoaga izoh."""


class NotSent(Exception):
    """Xabar mijozga aniq ketmagan, keyin qayta urinsa boʻladi."""


def _ours(name: str | None) -> bool:
    """Botni egasi qoʻlda nomlaydi: katta-kichik harf va ortiqcha boʻshliq farq qilmaydi."""
    return " ".join(str(name or "").split()).casefold() == NAME.casefold()


async def setup(crm) -> tuple[int, int]:
    """Maydon va bot nomi boʻyicha topiladi: sozlamada raqam saqlanmaydi. Biri yetishmasa, LookupError.

    Chiquvchi xabar hodisasi ham shart: usiz jamoa yozganini ham, javobimiz yetganini ham bilib boʻlmaydi."""
    if not direct_intake.sees_replies:
        raise LookupError("amoCRM: outgoing message event is not confirmed")
    if not _ids:
        fields = [row async for row in _pages(crm, "/api/v4/leads/custom_fields", {})]
        bots = await crm._send(requests.get, "/api/v4/bots", params={"limit": 250}, idempotent=True)
        found = {}
        for kind, rows in (("field", fields), ("bot", (bots.get("_embedded") or {}).get("items") or [])):
            ids = [row["id"] for row in rows if _ours(row.get("name"))]
            if len(ids) != 1:
                raise LookupError(f"amoCRM: {kind} found={len(ids)}")
            found[kind] = int(ids[0])
        _ids.update(found)
        log.info("[IG-CRM] ready field=%s bot=%s", found["field"], found["bot"])
    return _ids["field"], _ids["bot"]


def forget_setup() -> None:
    """Maydon yoki bot almashtirilgan boʻlishi mumkin: keyingi safar qaytadan topiladi."""
    _ids.clear()


async def find(talk: inbox.Talk, crm) -> dict:
    """Javob yoziladigan ochiq bitim: avval suhbat kelgani, keyin mijozning boshqa bitimlari (yangisi birinchi)."""
    card = await crm.get(f"/api/v4/contacts/{talk.contact}", {"with": "leads"})
    linked = {row["id"] for row in (card.get("_embedded") or {}).get("leads") or []} - {talk.lead}
    queue = [talk.lead] * bool(talk.lead) + sorted(linked, reverse=True)[:3]
    if _private(card, talk, queue):
        raise Private("private contact")
    second = returned = False
    for lead_id in queue:
        lead = await crm.get(f"/api/v4/leads/{lead_id}", {"with": "contacts"})
        if lead.get("id") != lead_id or lead.get("is_deleted"):
            continue
        if is_quiet_lead(lead):
            raise Person(f"Bu mijozda «{QUIET_TAG}» belgisi bor, Oisha javob bermadi. Oʻqib, javobni siz yozing.")
        if lead.get("pipeline_id") != SALES_PIPELINE_ID:
            continue
        tags = (lead.get("_embedded") or {}).get("tags") or []
        stranger = any(is_text_marked_as_non_client(tag.get("name"))[0] for tag in tags)
        if lead.get("status_id") in (_WON, _LOST):
            returned = returned or (lead["status_id"] == _LOST and not stranger)
            continue
        if stranger:
            raise Quiet("tagged as not a client")
        if not _main_contact(lead, talk):
            second = True
            continue
        if any(is_text_marked_as_non_client(row.get("name"))[0] for row in (lead, card)):
            raise Person("Bitim yoki kontakt nomida mijoz emasligi yozilgan. Mijoz boʻlsa, javobni siz yozing.")
        return lead
    if second:
        raise Person("Bu odam bitimning asosiy kontakti emas, Oisha unga yoza olmaydi. Siz javob bering.")
    if returned:
        raise NoDeal("Bitimi yopilgan mijoz yana yozdi. Unga siz javob bering.")
    raise NoDeal("" if queue else "amoCRMʼda bu mijozga bitim ochilmagan, Oisha yoza olmadi. Siz javob bering.")


def _main_contact(lead: dict, talk: inbox.Talk) -> bool:
    """Bot «Основной контакт»ga yozadi: suhbatdosh aynan shu odam boʻlmasa, xabar begonaga ketadi."""
    people = (lead.get("_embedded") or {}).get("contacts") or []
    if not people:  # qabul qilinmagan bitim kontaktsiz qaytishi mumkin, uni amoCRM suhbatning oʻzi bilan bergan
        return lead["id"] == talk.lead and lead.get("status_id") == SALES_UNSORTED_STATUS_ID
    main = people[0] if len(people) == 1 else next((row for row in people if row.get("is_main")), {})
    return main.get("id") == talk.contact


def _private(card: dict, talk: inbox.Talk, leads: list[int]) -> bool:
    phones = [str(value.get("value") or "") for row in card.get("custom_fields_values") or []
              if row.get("field_code") == "PHONE" for value in row.get("values") or []]
    if any(hidden_phone(phone) or hidden_phone(canonical(phone)) for phone in phones):
        return True
    handle = source.contact_handle(card)
    return any(is_private_contact(contact_id=talk.contact, lead_id=lead, username=handle) for lead in leads or [None])


def hidden_phone(phone: str) -> bool:
    """Egasi CRM va jamoadan yashirgan raqam."""
    return bool(phone) and (is_excluded_phone(phone) or is_private_contact(phone=phone))


async def request_of(lead_id: int, crm) -> str:
    """«Неразобранное»dagi soʻrov raqami. Ism va matnga qaralmaydi: kimga javob berishni `find` hal qilgan."""
    params = {"filter[category][]": "chats", "filter[pipeline_id]": SALES_PIPELINE_ID}
    async for row in _pages(crm, direct_intake._UNSORTED, params):
        if source.one_id(row, "leads") == lead_id:
            return str(row.get("uid") or "")
    return ""


async def _accept(lead: dict, crm) -> None:
    """«Неразобранное»dagi bitimga bot yoza olmaydi: javobdan oldin u «Yangi LEads»ga olinadi.

    amoCRM bot buyrugʻini faqat navbatga oladi (202): xabar ketmasa ham xato qaytmaydi, shu sabab oldindan qilinadi."""
    if lead["status_id"] != SALES_UNSORTED_STATUS_ID:
        return
    if uid := await request_of(lead["id"], crm):
        await crm.accept(uid)
        log.info("[IG-CRM] unsorted deal accepted")
    elif (await crm.get(f"/api/v4/leads/{lead['id']}")).get("status_id") == SALES_UNSORTED_STATUS_ID:
        raise LookupError("unsorted deal has no request")  # shu orada odam qabul qilgan boʻlsa, davom etiladi


async def send(lead: dict, body: str, crm, target: tuple[int, int]) -> None:
    """NotSent: aniq ketmagan. Boshqa xatoda ketgan boʻlishi mumkin, shu sabab hech qachon qayta yuborilmaydi."""
    (field, bot), body = target, body.translate(_MARKS)
    try:
        await _accept(lead, crm)
        await crm.write("PATCH", f"/api/v4/leads/{lead['id']}",
                        {"custom_fields_values": [{"field_id": field, "values": [{"value": body}]}]})
        saved = await crm.get(f"/api/v4/leads/{lead['id']}")
        rows = [row for row in saved.get("custom_fields_values") or [] if row.get("field_id") == field]
        if not rows or inbox.plain(str(rows[0]["values"][0].get("value") or "")) != inbox.plain(body):
            raise ValueError("Unconfirmed field")
    except Exception as exc:  # noqa: BLE001 - bot hali ishga tushmagan
        raise NotSent(f"{type(exc).__name__} {getattr(exc, 'status', '')}".strip()) from exc
    try:
        await crm._send(requests.post, f"/api/v4/bots/{bot}/run",
                        json={"entity_id": lead["id"], "entity_type": "leads"}, idempotent=False)
    except AmoReadError as exc:
        if 400 <= exc.status < 500 and exc.status != 408:  # amoCRM buyruqni rad etdi
            raise NotSent(f"bot refused {exc.status}") from exc
        raise


async def save_phone(talk: inbox.Talk, lead_id: int, phone: str, crm) -> bool:
    """Mijoz bergan raqam kontaktiga qoʻshiladi. Yozilmasa ham, raqam jamoaga xabar boʻlib boradi."""
    from src.database_pool import db_pool

    from ..leads.hunter import HunterWriter
    from .graph_client import InstagramGraphClient

    item = source.Chat("", lead_id, talk.contact, 0, talk.chat, "", "", "")
    try:
        intake = direct_intake.DirectIntake(crm, HunterWriter(crm.amo, db_pool), InstagramGraphClient())
        return bool(await intake._save(item, phone))
    except Exception as exc:  # noqa: BLE001
        log.warning("[IG-CRM] phone not saved: %s", type(exc).__name__)
        return False
