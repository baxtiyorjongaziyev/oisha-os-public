"""Rahbarning erkin gapidan xodim oʻzgarishini tushunish (egasi, 2026-12-14).

"Aziza bugundan bizda ishlaydi, sotuvda" yoki "Jasur bilan xayrlashdik" kabi
gaplar aniq ibora (``staff_lifecycle.parse_staff_command``) ga tushmaydi. Bu yerda
avval arzon kalit-soʻz filtri, keyin LLM gapdan amal, ism, lavozim va @username ni
ajratadi. Natija faqat taklif: handler har doim tasdiq soʻraydi.

LLM uydirmasidan himoya: ism gap matnida boʻlishi shart, @username va ID ham
faqat matnda boʻlsa olinadi.
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any, Awaitable, Callable, Optional

from src.services.core.crm.staff_lifecycle import StaffCommand, _HANDLE_RE, _PHONE_RE

logger = logging.getLogger(__name__)

LLMFn = Callable[[str, str], Awaitable[str]]

_HINT_RE = re.compile(
    r"(?i)(ishga|ishdan|xodim|lavozim|bo.?shat|haydad|qabul\s+qil|jamoa(ga|dan|mizga|mizdan)|"
    r"bizda\s+ishla|bizda\s+ishlamay|xayrlash|ketib\s+qoldi|ketdi|stajyor|stajirovka|probatsiya|"
    r"sinov\s+muddat|ishlay\s+boshla|ish\s+boshla|kelmaydi\s+endi|yangi\s+(sotuvchi|menejer|dizayner|xodim))"
)

SYSTEM_PROMPT = (
    "Sen Jon Branding agentligi rahbarining xabarini tahlil qilasan. Vazifa: xabarda xodimni "
    "ishga olish (hire) yoki ishdan boʻshatish/ketishi (fire) haqida aniq xabar bormi, aniqlash. "
    "Faqat JSON qaytar: {\"action\": \"hire\"|\"fire\"|\"none\", \"name\": \"\", \"title\": \"\"}. "
    "name: xabardagi ism-familiya aynan yozilganidek (oʻzingdan qoʻshma). title: lavozim (agar aytilsa). "
    "Savol, reja, taxmin, mijoz yoki boshqa kompaniya xodimi haqida boʻlsa action=none. "
    "Bugun ishga (ofisga) kelgani, kechikkani yoki dam olishi hire/fire emas: action=none. "
    "Ishonching komil boʻlmasa action=none."
)


def looks_like_staff_message(text: str) -> bool:
    text = (text or "").strip()
    return 5 <= len(text) <= 600 and not text.startswith("/") and bool(_HINT_RE.search(text))


async def _default_llm(system: str, prompt: str) -> str:
    from src.services.utils.free_ai_router import get_free_ai_router

    result = await get_free_ai_router().generate_text(prompt, system=system, max_tokens=200, temperature=0.0)
    return str(getattr(result, "text", "") or "")


def _parse_json(raw: str) -> dict[str, Any]:
    match = re.search(r"\{.*\}", raw or "", re.S)
    if not match:
        return {}
    try:
        data = json.loads(match.group(0))
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _words(text: str) -> list[str]:
    return re.findall(r"[^\W\d_][\wʻʼ'’`-]*", text.lower())


def _name_in_text(name: str, text: str) -> bool:
    """Ismning har bir soʻzi matnda toʻliq soʻz sifatida boʻlishi shart ("Kappanboy" ≠ "Kappanboybek")."""
    words = _words(name)
    present = set(_words(text))
    return bool(words) and all(w in present for w in words)


_EXPLICIT_ID_RE = re.compile(r"(?i)\b(?:tg\s*)?id\s*[:=]?\s*(\d{6,12})\b")


async def extract_staff_intent(text: str, llm: Optional[LLMFn] = None) -> Optional[StaffCommand]:
    """Erkin gapdan ``StaffCommand`` (kind hire/fire) yoki None."""
    if not looks_like_staff_message(text):
        return None
    try:
        raw = await (llm or _default_llm)(SYSTEM_PROMPT, f"Xabar:\n{text.strip()}")
    except Exception:
        logger.warning("[STAFF] LLM niyatni aniqlay olmadi", exc_info=True)
        return None
    data = _parse_json(raw)
    action = str(data.get("action") or "").lower()
    name = " ".join(str(data.get("name") or "").replace("@", " ").split()).strip(" .,")
    if action not in ("hire", "fire") or not name or not _name_in_text(name, text):
        return None
    if action == "fire":
        return StaffCommand("fire", name)
    handle = _HANDLE_RE.search(text)
    phone = _PHONE_RE.search(text)
    tg_id = _EXPLICIT_ID_RE.search(text)  # oylik yoki boshqa son ID deb olinmasin
    title = " ".join(str(data.get("title") or "").split())[:80]
    return StaffCommand(
        "hire", name, title=title,
        tg_username=f"@{handle.group(1)}" if handle else "",
        tg_user_id=int(tg_id.group(1)) if tg_id else None,
        phone=re.sub(r"[\s-]", "", phone.group(0)) if phone else "",
    )
