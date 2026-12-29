"""Select concrete sales actions. A task is never proof of a payment."""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta

from src.services.call_analytics.seller_ownership import ENUM_SLUGS
from src.services.core.crm import stage_sla as stages
from src.services.core.crm.non_client_filter import (
    is_private_contact,
    is_text_marked_as_non_client,
)
from src.services.core.crm.quiet_tag import is_quiet_lead
from src.services.core.crm.task_notifier import digest
from src.services.core.crm.team_roster import StaffMember
from src.services.core.daily_priority.ownership import resolve_seller_key

# Ignore generated coaching, data-entry work and statements that reverse the action.
_ADVICE = re.compile(r"\n\s*[^\w\n]*(?:Konversiya tavsiyasi|Tavsiya|Kelishilgan vaqt|Muddat|Deadline)\s*[:：]", re.IGNORECASE)
_SKIP = re.compile(
    r"\b(?:majburiy maydon|etapni tekshir|dublikat|dubl bitim|tinch qoy|boglanmang|yozmang|"
    r"rad etdi|bekor qil|tolamay|tolov (?:olindi|qilindi|tushdi)|avans (?:tushdi|olindi)|"
    r"pul tushdi|tolan(?:di|gan)|toladi|tolab boldi|soramang|tolay olmay|pul yoq|"
    r"оплачен|оплата получена|отказал|не звонить|kiritilmagan|qabul qilindi|boglanmaslik)"
)
_PAYMENT = re.compile(
    r"\b(?:avans|bonak|predoplata|rekvizit|invoice|hisob faktura|shartnoma\w* (?:imzo|tuz|kelish|yubor)|"
    r"tolov(?:ni|i|ini|ga)? (?:sana|vaqt|muddat|kun|holat|tasdiq|olin|olish|undir|qil|kelish|havola)|"
    r"tola(?:ydi|ymiz|yman|sh (?:kun|muddat|sana))|счет на оплату|предоплат|договор|оплат)"
)
_DECISION = re.compile(r"\b(?:qaror(?! qabul qiluvchi)|javobini|tanlov|roziligi|tasdiqlashi|fikrini|yakuniy javob|решени)")
_OFFER = re.compile(r"\b(?:tijoriy taklif|taklif|kp\b|кп\b|предложени|narx|paket|smeta)")
_FOLLOW_UP = re.compile(
    r"\b(?:yubor|oling|olish|sorang|sorash|kelish|aniqla|tasdiqla|boglan|qongiroq|imzola|undir|"
    r"tekshir|tolay|tolash|отправ|позвон|соглас|уточн|подпис|получить|подтверд)"
)
_ACTION_STAGES = (stages.ST_TALK, stages.ST_MEETING_AGREED, stages.ST_MEETING_DONE, stages.ST_PROPOSAL)


@dataclass(frozen=True)
class Card:
    task: dict
    lead: dict
    member: StaffMember
    action: str
    reason: str
    rank: tuple

    @property
    def ids(self) -> list[int]:
        return [int(self.task["id"]), int(self.lead["id"])]


def _owner(lead: dict, members: dict[str, StaffMember]) -> StaffMember | None:
    sellers = [{"key": m.slug, "name": m.name} for m in members.values()]
    fields = []
    for field in lead.get("custom_fields_values") or []:
        if str(field.get("field_id")) != str(stages.SELLER_FIELD_ID):
            fields.append(field)
            continue
        values = []
        for item in field.get("values") or []:
            if item.get("enum_id"):
                slug = ENUM_SLUGS.get(int(item["enum_id"]))
                if slug not in members:
                    return None
                values.append({"value": slug})
            if item.get("value"):
                values.append(item)
        fields.append({"field_name": "Sotuvchi", "values": values})
    slug = resolve_seller_key({**lead, "custom_fields_values": fields}, sellers)
    return members.get(slug)


def _action(task: dict, member: StaffMember, members: dict[str, StaffMember]) -> str:
    from src.services.core.crm.task_drills import original_task

    original = str(original_task(task).get("text") or "")
    raw = _ADVICE.split(original, maxsplit=1)[0]
    text = re.sub(r"^[^\w\[]*(?:(?:Oisha-OS Keyingi Qadam|VAZIFA):\s*)?", "", raw, flags=re.IGNORECASE)
    # An explicit assignment may be stale after reassignment. Never route by free text.
    match = re.match(r"(?:\[([^\]]+)\]|(@?\w+)\s*[:,])\s*", text)
    if match:
        label = (match[1] or match[2]).casefold().lstrip("@")
        owners = {m.slug for m in members.values() if label in {
            name.casefold().lstrip("@") for name in (m.slug, m.name, m.tg_username or "", *m.aliases)
        }}
        if (owners and owners != {member.slug}) or (match[1] and not owners):
            return ""
        if owners:
            text = text[match.end():]
    return " ".join(text.split())


def _intent(action: str, status: int) -> tuple[int, str] | None:
    text = re.sub(r"['\x60´ʻʼ‘’]", "", action.casefold()).replace("ö", "o")
    if status not in _ACTION_STAGES or not _FOLLOW_UP.search(text) or _SKIP.search(text):
        return None
    if is_text_marked_as_non_client(action)[0]:
        return None
    late = status in (stages.ST_PROPOSAL, stages.ST_MEETING_DONE)
    if _PAYMENT.search(text):
        if "rozi bolgan bolsa" in text or "kundan beri tolov kutilmoqda" in text or "rozilik bolsa" in text:
            return (2, "Kelishuv holatini aniqlang") if late else None
        return 5, "Toʻlov yoki shartnoma holatini aniqlang"
    if _DECISION.search(text) and (late or status == stages.ST_MEETING_AGREED or _OFFER.search(text)):
        return 4, "Mijozning qarorini oling"
    if _OFFER.search(text) and late:
        return 3, "Tijoriy taklif boʻyicha javob oling"
    return None


def _eligible(task: dict, start: float, end: float) -> bool:
    try:
        raw_type = task.get("entity_type") or task.get("element_type")
        return bool(
            raw_type in ("leads", "2", 2) and int(task["id"]) > 0 and not task.get("is_completed")
            and int(task.get("entity_id") or task.get("element_id")) > 0
            and start <= float(task["complete_till"]) < end and str(task.get("text") or "").strip()
        )
    except (KeyError, TypeError, ValueError, OverflowError):
        return False


def _candidate(task, lead, members, now) -> Card | None:
    if not lead or int(lead["id"]) != digest._entity(task)[1] or lead.get("closed_at"):
        return None
    if int(lead["pipeline_id"]) != stages.PIPELINE_ID or is_quiet_lead(lead):
        return None
    contacts = (lead.get("_embedded") or {}).get("contacts") or []
    if any(is_private_contact(contact_id=c.get("id")) for c in contacts):
        return None
    member = _owner(lead, members)
    if not member:
        return None
    action = _action(task, member, members)
    status = int(lead["status_id"])
    intent = _intent(action, status)
    if not intent:
        return None
    priority, reason = intent
    deadline = float(task["complete_till"])
    # Prefer today's actions and fresh overdue work within each commercial tier.
    proximity = -abs(deadline - now.timestamp())
    rank = (priority, _ACTION_STAGES.index(status), proximity, digest._lead_price((task, lead)), int(task["id"]))
    return Card(task, lead, member, action, reason, rank)


async def ranked_cards(amo, tasks: list, now: datetime, members: dict) -> list[Card]:
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    start = (midnight - timedelta(days=digest.SELLER_OVERDUE_DAYS)).timestamp()
    end = (midnight + timedelta(days=1)).timestamp()
    rows = [t for t in tasks if isinstance(t, dict) and _eligible(t, start, end)]
    leads = await digest.fetch_leads(amo, [digest._entity(t)[1] for t in rows], with_contacts=True)
    candidates = []
    for task in rows:
        lid = digest._entity(task)[1]
        lead = leads.get(lid)
        try:
            card = _candidate(task, lead, members, now)
            if card and not await digest._is_non_client(amo, lid, lead):
                candidates.append(card)
        except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
            continue
    return sorted(candidates, key=lambda c: c.rank, reverse=True)
