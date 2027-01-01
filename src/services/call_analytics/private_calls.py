"""Egasining shaxsiy qoʻngʻiroqlari guruhga ham, amoCRM kartasiga ham yozilmasin.

Egasining telefoni ham Moizvonkiʼga ulangan: notanish raqam bilan har suhbat uchun yangi karta
ochiladi va u mijoz suhbati kabi tahlil qilinardi. Suhbat faqat uchala shart birga bajarilsa
shaxsiy hisoblanadi:

1. tahlil uni "Shaxsiy"/"Oila" yoki "Boshqa" va biznesga "Mos emas" deb topgan;
2. telefon xodimniki emas (xodim suhbatlari avvalgidek yoziladi);
3. kontakt kartalarida mijozlik izi yoʻq: summa, sotuv, toʻldirilgan maydon yoki reklama tegi.

Suhbat aynan egasining telefonidan ekani aniq boʻlsa, karta sotuvdan alohida voronkaga oʻtadi.
Shaxsiy suhbatdan kartada faqat "Shaxsiy" tegi, bazada esa qoʻngʻiroq IDsi qoladi (qayta tahlil
qilinmasligi uchun). Mijozlik izi bor kartada shaxsiy gap guruhga chiqmaydi, kartaga yoziladi.

Jamoa ichidagi suhbat ham sotuvchilarga koʻrinmaydi: xodim raqami bilan va kartasida ikkala jamoa
tegi bor kishi bilan suhbat umuman tahlil qilinmaydi; egasining boshqa "Jamoa" suhbati faqat
kartada qoladi. Ishga nomzod bilan suhbat bunga kirmaydi.
"""
from __future__ import annotations

import asyncio
import logging
import re
from typing import Any, Dict, List, Optional

from src.services.call_analytics.contact_routing import PRIVATE_CATEGORIES, dispatch_flags
from src.services.call_analytics.helpers import _maybe_await
from src.services.call_analytics.sales_control import (
    PIPELINE_ID, SELLER_FIELD_ID, STATUS_WON, _int,
)
from src.services.call_analytics.suppressed_calls import mark_suppressed
from src.services.core.crm.amocrm_pipeline_config import HR_PIPELINE_ID, PRIVATE_PIPELINE_ID, PRIVATE_STATUS_ID

logger = logging.getLogger(__name__)

PRIVATE_TAG = "Shaxsiy"
OWNER_ROLE = "admin"
RETRY_SECONDS = 2
TEAM_CATEGORY = "Jamoa"
_TEAM_TAGS = frozenset({"jamoa", "hamkor/jamoa"})  # suhbat tahlili va CRM auditi alohida qoʻyadi
_AD_TAG = re.compile(r"lead\s*ads|reklama|instagram", re.IGNORECASE)


def sounds_private(category: str, analysis: Dict[str, Any]) -> bool:
    if category in PRIVATE_CATEGORIES:
        return True
    return category == "Boshqa" and str(analysis.get("biznes_mosligi") or "").strip().casefold() == "mos emas"


def is_team_talk(category: str, analysis: Dict[str, Any]) -> bool:
    return category == TEAM_CATEGORY and not analysis.get("hr_nomzod")


def is_team_phone(phone: str) -> bool:
    """Raqam hozir ishlayotgan xodimniki yoki egasinikimi."""
    from src.services.core.crm.team_roster import find_staff

    digits = re.sub(r"\D", "", phone or "")
    return len(digits) >= 9 and find_staff(digits[-9:]) is not None


def _tag_names(lead: Dict[str, Any]) -> List[str]:
    return [str(tag.get("name") or "").strip() for tag in (lead.get("_embedded") or {}).get("tags") or []]


def is_team_card(lead: Dict[str, Any]) -> bool:
    if _int(lead.get("pipeline_id")) == HR_PIPELINE_ID or is_client_lead(lead):
        return False
    return _TEAM_TAGS <= {name.casefold() for name in _tag_names(lead)}


def is_client_lead(lead: Dict[str, Any]) -> bool:
    """Kartada mijozlik izi bormi. AI qoʻygan "Mijoz"/"Iliq" teglari va "Sotuvchi" maydoni hisob emas."""
    if _int(lead.get("price")) > 0:
        return True
    if _int(lead.get("status_id")) == STATUS_WON and _int(lead.get("pipeline_id")) == PIPELINE_ID:
        return True
    for field in lead.get("custom_fields_values") or []:
        if _int(field.get("field_id")) == SELLER_FIELD_ID or field.get("field_code") == "PHONE":
            continue
        if any(str(item.get("value") or "").strip() for item in field.get("values") or []):
            return True
    return any(map(_AD_TAG.search, _tag_names(lead)))


async def _phone_role(note: Dict[str, Any]) -> str:
    """Suhbat qilingan telefon egasining roli; aniqlanmasa boʻsh satr."""
    from src.schedulers.speed_to_lead_touch import call_staff

    try:
        staff = await asyncio.to_thread(call_staff, note)
    except Exception as exc:
        logger.warning("[CALL-PRIVATE] Telefon egasi aniqlanmadi: %s", type(exc).__name__)
        return ""
    return str(staff.role).lower() if staff is not None else ""


async def _move_out_of_sales(amocrm: Any, lead: Dict[str, Any]) -> None:
    """Sotuv voronkasidagi kartani shaxsiy voronkaga oʻtkazadi; boshqa voronkadagisiga tegmaydi."""
    if _int(lead.get("pipeline_id")) != PIPELINE_ID:
        return
    for _attempt in range(3):
        try:
            if await _maybe_await(amocrm.update_lead_status(
                _int(lead.get("id")), PRIVATE_STATUS_ID, pipeline_id=PRIVATE_PIPELINE_ID,
            )):
                return
        except Exception as exc:
            logger.warning("[CALL-PRIVATE] Koʻchirish xatosi: %s", type(exc).__name__)
        await asyncio.sleep(RETRY_SECONDS)
    logger.error("[CALL-PRIVATE] Karta koʻchmadi: lead_id=%s", lead.get("id"))


async def _contact_ids(amocrm: Any, note: Dict[str, Any], lead_id: int) -> Optional[List[int]]:
    """Qoʻngʻiroq kontaktlari. Izoh kartaning oʻziga yozilgan boʻlsa, kartadan olinadi."""
    contact_id = _int(note.get("entity_id"))
    if str(note.get("element_type") or "").lower() in {"1", "contact", "contacts"}:
        contact_id = _int(note.get("element_id"))
    if contact_id and contact_id != int(lead_id):
        return [contact_id]
    from src.services.core.crm.phone_hunter.amo_binder import _fetch_lead_with_contacts

    lead = await _fetch_lead_with_contacts(amocrm, lead_id)
    if not lead:
        return None
    return [_int(item.get("id")) for item in (lead.get("_embedded") or {}).get("contacts") or []]


async def _contact_leads(amocrm: Any, note: Dict[str, Any], lead_id: int) -> Optional[List[Dict[str, Any]]]:
    """Shu karta va kontaktning boshqa kartalari; bittasi ham oʻqilmasa None."""
    try:
        contact_ids = await _contact_ids(amocrm, note, lead_id)
        if contact_ids is None:
            return None
        ids = {int(lead_id)}
        for contact_id in contact_ids:
            linked = await _maybe_await(amocrm.get_contact_linked_leads(contact_id))
            if not linked:
                return None
            ids |= {_int(item.get("id")) for item in linked}
        leads = [await _maybe_await(amocrm.get_lead(item)) for item in sorted(ids) if item]
    except Exception as exc:
        logger.warning("[CALL-PRIVATE] Karta oʻqilmadi: %s", type(exc).__name__)
        return None
    return leads if all(leads) else None


async def skip_team_call(analyzer: Any, lead_id: int, call_id: str) -> bool:
    """Xodim kartasidagi suhbat tahlilga ham berilmaydi. Karta oʻqilmasa, keyingi skanda qayta koʻriladi."""
    if analyzer.amocrm is None:
        return False
    try:
        lead = await _maybe_await(analyzer.amocrm.get_lead(lead_id))
    except Exception as exc:
        logger.warning("[CALL-PRIVATE] Jamoa teglari oʻqilmadi: %s", type(exc).__name__)
        lead = None
    if not lead:
        logger.warning("[CALL-PRIVATE] Lead unavailable, call left for the next scan")
        return True
    if not is_team_card(lead):
        return False
    await mark_suppressed(analyzer.db, call_id)
    return True


async def write_flags(
    analyzer: Any, note: Dict[str, Any], lead_id: int, call_id: str, category: str, analysis: Dict[str, Any],
) -> Optional[Dict[str, bool]]:
    """Tahlilni yozish belgilari; ``None`` boʻlsa hech qayerga hech narsa yozilmaydi."""
    flags = dispatch_flags(note, category)
    team_talk = is_team_talk(category, analysis)
    if not team_talk and not sounds_private(category, analysis):
        return flags
    role = await _phone_role(note)
    if role and role != OWNER_ROLE:  # nomaʼlum boʻlsa maxfiylik ustun
        return flags
    if not role and not isinstance(note.get("params"), dict):
        logger.info("[CALL-PRIVATE] Webhook note has no phone account, call left for the next scan")
        return None
    if team_talk:
        return {**flags, "card_only": True}
    leads = await _contact_leads(analyzer.amocrm, note, lead_id)
    if leads is None:
        logger.warning("[CALL-PRIVATE] Lead unavailable, call left for the next scan")
        return None
    if any(is_client_lead(lead) for lead in leads):
        return {**flags, "card_only": True} if category in PRIVATE_CATEGORIES else flags
    try:
        await _maybe_await(analyzer.amocrm.add_lead_tag(lead_id, PRIVATE_TAG))
    except Exception as exc:
        logger.warning("[CALL-PRIVATE] Teg qoʻyilmadi: %s", type(exc).__name__)
    if role == OWNER_ROLE:
        await _move_out_of_sales(analyzer.amocrm, next(x for x in leads if _int(x.get("id")) == int(lead_id)))
    await mark_suppressed(analyzer.db, call_id)
    logger.info("[CALL-PRIVATE] Private call kept out of the group and CRM: lead_id=%s", lead_id)
    return None
