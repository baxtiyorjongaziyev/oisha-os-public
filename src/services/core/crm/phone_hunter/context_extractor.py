"""Context-aware phone extraction and owner classification for Telegram/CRM dialogs."""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from typing import Any, List, Optional, Sequence

from src.services.core.crm.phone_blacklist import is_excluded_phone
from src.services.core.crm.privacy_exclusions import is_private_contact
from src.services.core.crm.tg_amo_bridge.analyzer import (
    is_internal_team_phone,
    normalize_uz_phone,
)

logger = logging.getLogger("OishaPhoneHunter")

OWNER_SELF = "self"
OWNER_DEAL_CONTACT = "deal_contact"
OWNER_OTHER_CARD = "other_card"
OWNER_IGNORE = "ignore"

_CARD_16_RE = re.compile(
    r"(?<!\d)(?:8600|9860|5614|6262|4\d{3}|5[1-5]\d{2})(?:[\s\-]*\d{4}){3}(?!\d)"
)
_EXPLICIT_PHONE_RE = re.compile(
    r"(?<!\d)(?:\+?998[\s\-()]*)(?:20|33|50|55|6[125679]|7[0-9]|8[78]|9[012345789])"
    r"[\s\-()]*\d{3}[\s\-()]*\d{2}[\s\-()]*\d{2}(?!\d)"
)
_LOCAL_PHONE_RE = re.compile(
    r"(?<!\d)(?:20|33|50|55|71|77|8[78]|9[012345789])"
    r"[\s\-()]*\d{3}[\s\-()]*\d{2}[\s\-()]*\d{2}(?!\d)"
)
_INTL_PHONE_RE = re.compile(r"(?<!\d)\+[1-9]\d[\d\s\-()]{7,15}\d(?!\d)")
# Whole-word labels only, so names ending in "id" (Vohid, Rashid) keep their phone.
_NON_PHONE_LABEL_RE = re.compile(
    r"(?:#|(?<![^\W_])(?:stir|inn|инн|mfo|h/r|hisob\w*|karta\w*|card|summa\w*|narx\w*|"
    r"chek|id|user|lead|sdelka\w*|bitim\w*))(?:\s+raqam\w*)?[\s:=\-]*$",
    re.IGNORECASE,
)
_MONEY_SUFFIX_RE = re.compile(r"\s*(?:soʻm|so['‘’`]?m|sum|сум|uzs|usd|\$)(?!\w)", re.IGNORECASE)

_MONEY_PREFIX_RE = re.compile(r"(?:\$|€|(?<!\w)(?:usd|uzs|sum|soʻm))\s*$", re.IGNORECASE)


def _is_non_phone_number(text: str, start: int, end: int) -> bool:
    """True for labelled IDs (STIR/karta/#) and money sums, which can be 9 digits too."""
    before = text[max(0, start - 24) : start]
    if _NON_PHONE_LABEL_RE.search(before) or _MONEY_PREFIX_RE.search(before):
        return True
    raw = text[start:end]
    return (len(raw) == 9 and raw.endswith("00000")) or _MONEY_SUFFIX_RE.match(text, end) is not None


_PHONE_ASK_RE = re.compile(
    r"(?:telefon|raqam|nomer|aloqa|bogʻlan|bogʼlan|bog\x27lan|qoʻngʻiroq|qongiroq)",
    re.IGNORECASE,
)
_THIRD_PARTY_CUE_RE = re.compile(
    r"\b(?:direktor\w*|rahbar\w*|sherig\w*|hamkor\w*|yordamchi\w*|menejer\w*|"
    r"buxgalter\w*|marketolog\w*|masʼul|masʻul|masul|boshqa\s+loyiha|boshqa\s+mijoz)\b",
    re.IGNORECASE,
)
_SELF_FILLER_RE = re.compile(
    r"mening raqamim|raqamim|telefon|nomerim|shu raqam\w*|tel|mana",
    re.IGNORECASE,
)
_SELF_DIGITS_ONLY_RE = re.compile(r"[\s+0-9()\-.,:;]*")


def _is_self_only_text(text: str) -> bool:
    """True for a bare number message, optionally with a short filler like `raqamim`."""
    collapsed = " ".join((text or "").split())
    stripped = _SELF_FILLER_RE.sub("", collapsed, count=1)
    return _SELF_DIGITS_ONLY_RE.fullmatch(stripped) is not None
_JSON_OBJ_RE = re.compile(r"\{.*\}", re.DOTALL)


@dataclass(frozen=True)
class ChatTurn:
    role: str  # "client" | "manager"
    text: str
    sender_name: str = ""


@dataclass(frozen=True)
class SharedContactMeta:
    phone: str
    first_name: str = ""
    last_name: str = ""
    user_id: Optional[int] = None

    @property
    def full_name(self) -> str:
        return " ".join(p for p in (self.first_name.strip(), self.last_name.strip()) if p).strip()


@dataclass(frozen=True)
class PhoneOwnership:
    phone: str
    owner_kind: str  # "self" | "deal_contact" | "other_card" | "ignore"
    person_name: str
    target_hint: str = ""
    role_note: str = ""
    source: str = "chat_context"
    confidence: str = "high"


def format_e164_uz(raw: Any) -> str:
    """Normalize a candidate phone to `+998...` / `+<digits>` and reject internal/excluded numbers."""
    norm = normalize_uz_phone(raw)
    if not norm:
        return ""
    formatted = f"+{norm}"
    if is_internal_team_phone(norm) or is_excluded_phone(formatted) or is_private_contact(phone=formatted):
        return ""
    return formatted


def has_potential_phone_signal(text: str, message: Any = None) -> bool:
    """Fast pre-check so normal text messages cost zero extra work."""
    if message is not None and extract_shared_contact(message) is not None:
        return True
    digits = sum(ch.isdigit() for ch in (text or ""))
    return digits >= 9


def extract_shared_contact(message: Any) -> Optional[SharedContactMeta]:
    """Extract Telegram shared contact card from Telethon or Aiogram message objects."""
    if message is None:
        return None
    contact = getattr(message, "contact", None)
    if contact is None:
        media = getattr(message, "media", None)
        if media is not None and getattr(media, "phone_number", None):
            contact = media
    if contact is None:
        return None
    raw_phone = getattr(contact, "phone_number", None) or getattr(contact, "phone", None)
    clean_phone = format_e164_uz(raw_phone)
    if not clean_phone:
        return None
    uid = getattr(contact, "user_id", None)
    return SharedContactMeta(
        phone=clean_phone,
        first_name=str(getattr(contact, "first_name", "") or ""),
        last_name=str(getattr(contact, "last_name", "") or ""),
        user_id=int(uid) if uid else None,
    )


def extract_candidate_phones(text: str) -> List[str]:
    """Extract valid E.164 phone numbers from free text while ignoring cards and IDs."""
    if not text:
        return []
    scrubbed = _CARD_16_RE.sub(" ", str(text))
    found: List[str] = []
    seen_tails: set[str] = set()
    for pattern in (_EXPLICIT_PHONE_RE, _LOCAL_PHONE_RE, _INTL_PHONE_RE):
        for match in pattern.finditer(scrubbed):
            if _is_non_phone_number(scrubbed, match.start(), match.end()):
                continue
            formatted = format_e164_uz(match.group(0))
            if not formatted:
                continue
            tail = re.sub(r"\D+", "", formatted)[-9:]
            if tail not in seen_tails:
                seen_tails.add(tail)
                found.append(formatted)
    return found


def _heuristic_classify(
    phone: str,
    current_text: str,
    recent_turns: Sequence[ChatTurn],
    sender_id: Optional[int],
    sender_name: str,
    shared_contact: Optional[SharedContactMeta],
) -> Optional[PhoneOwnership]:
    """Fast deterministic classification for unambiguous self or shared-contact cases."""
    clean_sender = (sender_name or "").strip() or "Mijoz"
    if shared_contact and shared_contact.phone == phone:
        c_name = shared_contact.full_name or clean_sender
        if shared_contact.user_id and sender_id and int(shared_contact.user_id) == int(sender_id):
            return PhoneOwnership(phone, OWNER_SELF, c_name, source="shared_contact", role_note="shaxsiy kontakt")
        if shared_contact.user_id and sender_id and int(shared_contact.user_id) != int(sender_id):
            if not (current_text or "").strip():
                return PhoneOwnership(
                    phone, OWNER_DEAL_CONTACT, c_name, source="shared_contact", role_note="ulashilgan kontakt"
                )
            return None

    stripped = (current_text or "").strip()
    if _is_self_only_text(stripped) and not _THIRD_PARTY_CUE_RE.search(stripped):
        asked = any(t.role == "manager" and _PHONE_ASK_RE.search(t.text or "") for t in recent_turns[-4:])
        conf = "high" if asked or len(re.sub(r"\D+", "", stripped)) >= 9 else "medium"
        return PhoneOwnership(
            phone, OWNER_SELF, clean_sender, source="chat_reply" if asked else "chat_text", confidence=conf
        )
    return None


def _build_ai_prompt(
    phones: Sequence[str],
    recent_turns: Sequence[ChatTurn],
    sender_name: str,
    shared_contact: Optional[SharedContactMeta],
) -> str:
    transcript = "\n".join(
        f"[{'Menejer' if t.role == 'manager' else (t.sender_name or sender_name)}]: {(t.text or '')[:350]}"
        for t in recent_turns[-8:]
    )
    contact_line = (
        f"\nUlashilgan Telegram kontakt: ism={shared_contact.full_name!r}, tel={shared_contact.phone}"
        if shared_contact else ""
    )
    return (
        "Suhbat kontekstiga qarab yuborilgan telefon raqam(lar) kimniki ekanini aniqla.\n"
        f"Suhbatdosh (mijoz): {sender_name}{contact_line}\n"
        f"Topilgan raqamlar: {', '.join(phones)}\n"
        f"Suhbat:\n{transcript}\n\n"
        "Faqat JSON qaytar: {\"items\": [{\"phone\": \"+998...\", "
        "\"owner_kind\": \"self|deal_contact|other_card|ignore\", "
        "\"person_name\": \"ism\", \"target_hint\": \"agar other_card boʻlsa kompaniya/sdelka nomi\", "
        "\"role_note\": \"qisqa izoh\"}]}\n"
        "Qoidalar:\n"
        "- self: raqam suhbatdoshning oʻziniki.\n"
        "- deal_contact: shu mijoz loyihasiga aloqador boshqa shaxs (direktor, sherik, yordamchi).\n"
        "- other_card: suhbatda aniq aytilgan BOSHQA mijoz/kompaniya kartochkasiga tegishli raqam.\n"
        "- ignore: toʻlov rekviziti, tasodifiy raqam yoki mijozga aloqasi yoʻq."
    )


async def _classify_with_ai(
    phones: Sequence[str],
    recent_turns: Sequence[ChatTurn],
    sender_name: str,
    shared_contact: Optional[SharedContactMeta],
    gemini_api_key: str,
) -> Optional[List[PhoneOwnership]]:
    """Use Gemini with failover to classify whose phone number(s) were shared in context."""
    if not gemini_api_key:
        return None
    try:
        from google import genai
        from src.services.utils.gemini_failover.engine import generate_content_with_fallback
        from src.settings import settings

        prompt = _build_ai_prompt(phones, recent_turns, sender_name, shared_contact)
        client = genai.Client(api_key=gemini_api_key)
        resp, _ = await generate_content_with_fallback(
            client,
            primary_model=getattr(settings, "GEMINI_CALL_MODEL", "gemini-3.5-flash"),
            contents=prompt,
            log_prefix="[PHONE-HUNTER]",
        )
        match = _JSON_OBJ_RE.search(getattr(resp, "text", "") or "")
        if not match:
            return None
        results: List[PhoneOwnership] = []
        for item in json.loads(match.group(0)).get("items") or []:
            ph = format_e164_uz(item.get("phone"))
            kind = str(item.get("owner_kind") or "").strip().lower()
            if ph and kind in {OWNER_SELF, OWNER_DEAL_CONTACT, OWNER_OTHER_CARD, OWNER_IGNORE}:
                results.append(
                    PhoneOwnership(
                        phone=ph,
                        owner_kind=kind,
                        person_name=str(item.get("person_name") or "").strip() or sender_name or "Mijoz",
                        target_hint=str(item.get("target_hint") or "").strip(),
                        role_note=str(item.get("role_note") or "").strip(),
                        source="ai_context",
                    )
                )
        return results or None
    except Exception as exc:
        logger.debug("[PHONE-HUNTER] AI kontekst tahlili ishlamadi: %s", type(exc).__name__)
        return None


def _confirmed_items(items, candidates, text, shared, sender_id):
    # The model assigns roles, never new numbers. Conflicting roles need review.
    verified = []
    for phone in dict.fromkeys(candidates):
        choices = {item for item in items if item.phone == phone}
        if len(choices) != 1:
            continue
        item = choices.pop()
        if item.owner_kind == OWNER_IGNORE:
            continue
        card = shared if shared and shared.phone == phone else None
        if card and (item.owner_kind == OWNER_SELF) != (card.user_id == sender_id):
            continue
        if item.owner_kind in (OWNER_OTHER_CARD, OWNER_DEAL_CONTACT):
            evidence = (text or "") + (" " + card.full_name if card else "")
            words = [item.person_name.strip()]
            if item.owner_kind == OWNER_OTHER_CARD:
                words.append(item.target_hint.strip())
            if not all(word and re.search(r"(?<!\w)" + re.escape(word) + r"(?!\w)", evidence, re.I)
                       for word in words):
                continue
        verified.append(item)
    return verified


async def classify_phones_in_context(
    *,
    current_text: str,
    recent_turns: Sequence[ChatTurn],
    sender_id: Optional[int],
    sender_name: str,
    shared_contact: Optional[SharedContactMeta] = None,
    gemini_api_key: str = "",
) -> List[PhoneOwnership]:
    """Extract and classify all phone numbers in a message using chat context."""
    candidates = extract_candidate_phones(current_text)
    if shared_contact:
        candidates = [number for number in candidates if number != shared_contact.phone]
        if all(type(uid) is int and uid > 0 for uid in (sender_id, shared_contact.user_id)):
            if shared_contact.user_id == sender_id or shared_contact.full_name:
                candidates.insert(0, shared_contact.phone)
    if not candidates:
        return []

    if len(candidates) == 1:
        fast = _heuristic_classify(
            candidates[0], current_text, recent_turns, sender_id, sender_name, shared_contact
        )
        if fast is not None:
            return [] if fast.owner_kind == OWNER_IGNORE else [fast]

    ai_items = await _classify_with_ai(
        candidates, recent_turns, sender_name or "Mijoz", shared_contact, gemini_api_key
    )
    if ai_items is not None:
        return _confirmed_items(ai_items, candidates, current_text, shared_contact, sender_id)

    fallback: List[PhoneOwnership] = []
    clean_sender = (sender_name or "").strip() or "Mijoz"
    has_third_party = bool(_THIRD_PARTY_CUE_RE.search(current_text or ""))
    for ph in candidates:
        if shared_contact and shared_contact.phone == ph and shared_contact.full_name:
            kind = OWNER_DEAL_CONTACT if (shared_contact.user_id and sender_id and shared_contact.user_id != sender_id) else OWNER_SELF
            fallback.append(PhoneOwnership(ph, kind, shared_contact.full_name, source="shared_contact"))
        elif has_third_party:
            fallback.append(
                PhoneOwnership(ph, OWNER_DEAL_CONTACT, clean_sender, role_note="qoʻshimcha kontakt", confidence="medium")
            )
        else:
            fallback.append(PhoneOwnership(ph, OWNER_SELF, clean_sender, source="chat_text", confidence="medium"))
    return fallback


async def scan_chat_history_for_phones(
    turns: Sequence[ChatTurn],
    *,
    sender_id: Optional[int],
    sender_name: str,
    gemini_api_key: str = "",
) -> List[PhoneOwnership]:
    """Scan chronological DM history turns and return deduplicated PhoneOwnership records."""
    by_tail: dict[str, PhoneOwnership] = {}
    for idx, turn in enumerate(turns):
        if turn.role != "client":
            continue
        if not has_potential_phone_signal(turn.text):
            continue
        window = turns[max(0, idx - 4) : min(len(turns), idx + 2)]
        resolved = await classify_phones_in_context(
            current_text=turn.text,
            recent_turns=window,
            sender_id=sender_id,
            sender_name=turn.sender_name or sender_name,
            gemini_api_key=gemini_api_key,
        )
        for item in resolved:
            tail = re.sub(r"\D+", "", item.phone)[-9:]
            by_tail[tail] = item
    return list(by_tail.values())
