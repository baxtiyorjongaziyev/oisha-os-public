"""Nom tekshiruvi soʻrovi va uni oʻqish (toʻlov kartasi, #tekshiruv xabari)."""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from typing import List, Optional

from src.private_identity import real_text
from src.handlers.sales_payment_congrats import parse_payment_card
from src.services.core.name_checks.request_text import TAG_RE, read_request

EXPERT = "ekspert"
GENERAL = "umumiy"

_EXPERT_RE = re.compile(r"ekspert|expert|эксперт", re.IGNORECASE)
_TYPE_LINE_RE = re.compile(r"^[^\w]*to.?lov\s+turi\s*:\s*(?P<value>.+)$", re.IGNORECASE)
_SALES_GROUP_INTERNAL = real_text("9000001001")


@dataclass(frozen=True)
class NameCheck:
    key: str
    kind: str
    name: str
    seller: str
    since: datetime
    link: Optional[str] = None
    activity: Optional[str] = None


def expert_card(text: str) -> Optional[dict]:
    """Toʻlov kartasi ekspert tekshiruvi uchun boʻlsa {name, seller} qaytaradi."""
    card = parse_payment_card(text or "")
    if not card or not card.get("project"):
        return None
    for line in (text or "").splitlines():
        match = _TYPE_LINE_RE.match(line.strip())
        if match and _EXPERT_RE.search(match.group("value")):
            return {"name": card["project"].strip(), "seller": (card.get("seller") or "").strip()}
    if _EXPERT_RE.search(card["project"]):
        return {"name": card["project"].strip(), "seller": (card.get("seller") or "").strip()}
    return None


def request_name(text: str) -> Optional[str]:
    """`#tekshiruv` xabaridagi nom (bir nechta boʻlsa, vergul bilan). “Faoliyat: …” nom emas."""
    if not TAG_RE.search(text or ""):
        return None
    return ", ".join(read_request(text).names)[:80] or None


def sales_link(message_id: int) -> str:
    return f"https://t.me/c/{_SALES_GROUP_INTERNAL}/{int(message_id)}"


_STOP_WORDS = frozenset({
    "aka", "opa", "uchun", "ekspert", "expert", "tekshiruv", "tekshiruvi", "jon", "branding",
    "patent", "naming", "logo", "home", "group",
})


def fold(text: str) -> str:
    """Solishtirish uchun: kichik harf, diakritikasiz ("òzboğ" va "ÖZBOĞ" → "ozbog")."""
    decomposed = unicodedata.normalize("NFKD", (text or "").replace("ı", "i"))
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch)).casefold()


def name_tokens(name: str) -> List[str]:
    """Mijoz guruhini topish uchun nomdagi maʼnoli soʻzlar, uzunlari birinchi."""
    words = []
    for word in re.split(r"[^\w]+", fold(name)):
        if len(word) >= 4 and not word.isdigit() and word not in _STOP_WORDS and word not in words:
            words.append(word)
    return sorted(words, key=len, reverse=True)
