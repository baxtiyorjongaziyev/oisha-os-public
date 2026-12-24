"""Qaysi Business xabarga umuman qoralama kerak emas: jamoa, botlar, qisqa tasdiqlar."""
from __future__ import annotations

import logging
import re
from typing import Any, Dict

logger = logging.getLogger(__name__)

# Javob talab qilmaydigan qisqa gaplar (lotin va kirill). Kichik harfda, tinish belgilarisiz.
_ACKS = {
    "rahmat", "raxmat", "rahmat katta", "katta rahmat", "rahmat aka", "raxmat aka", "ok", "okay", "ok rahmat",
    "xop", "xoʻp", "xoʼp", "hop", "mayli", "boʻpti", "bopti", "tushunarli", "ha", "ha mayli", "xop aka",
    "рахмат", "раҳмат", "рахмат катта", "катта рахмат", "рахмат ака", "раҳмат ака", "хоп", "хўп", "хоп ака", "майли", "бўпти", "тушунарли",
    "ха", "ҳа", "ок", "спасибо", "спс", "хорошо", "понял", "поняла", "ладно",
}
_NOISE = re.compile("[^\\w\\s\u0027ʻʼ]+", re.UNICODE)


def is_ack(text: str) -> bool:
    """"Rahmat", "Хоп", faqat emoji kabi xabarlar: javob kutilmaydi."""
    if "?" in (text or ""):
        return False  # "?" yoki "???" — javob kutilyapti
    clean = " ".join(_NOISE.sub(" ", (text or "").lower()).split()).replace("\u0027", "ʼ")
    return not clean or clean in _ACKS


def _is_bot(sender: Dict[str, Any]) -> bool:
    username = str(sender.get("username") or "").lower()
    return bool(sender.get("is_bot")) or username.endswith("bot")


def _is_staff(sender: Dict[str, Any]) -> bool:
    try:
        from src.services.core.crm.team_roster import find_staff

        for key in (sender.get("id"), sender.get("username")):
            if key and find_staff(key) is not None:
                return True
    except Exception:
        logger.debug("[BIZ] jamoa roʻyxatini oʻqib boʻlmadi", exc_info=True)
    return False


is_team = _is_staff


def skip_reason(message: Dict[str, Any]) -> str:
    """Boʻsh satr: qoralama yoziladi. Aks holda oʻtkazib yuborish sababi."""
    sender = message.get("from") or {}
    if _is_bot(sender):
        return "bot"
    if _is_staff(sender):
        return "team_member"
    from .media import kind

    if not kind(message) and is_ack(str(message.get("text") or message.get("caption") or "")):
        return "short_ack"
    return ""


def is_staff_phone(phone: str) -> bool:
    if len(phone or "") < 9:
        return False
    try:
        from src.services.core.crm.team_roster import find_staff

        return find_staff(phone) is not None
    except Exception:
        return False
