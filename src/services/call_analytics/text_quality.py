"""Transkript va AI tahlil matni sifat filtrlari (AI rad javobi, begona yozuv)."""
import re


# AI model javob oʻrniga rad etish yoki oʻzini tushuntirish matnini qaytarsa,
# u transkript ham, tahlil ham emas: CRM ga yozilmaydi.
_AI_REFUSAL_MARKERS = (
    "transkripsiya mutaxassisi emasman",
    "audio faylni eshita olmayman",
    "audioni tinglay olmayman",
    "i cannot transcribe",
    "unable to transcribe",
    "as an ai language model",
    "как языковая модель",
    "не могу транскрибировать",
    "xatolik tufayli yakunlanmadi",
)


def looks_like_ai_refusal(text: str) -> bool:
    lowered = (text or "").lower()
    return any(marker in lowered for marker in _AI_REFUSAL_MARKERS)


# Suhbatda faqat lotin, kirill, raqam, tinish belgilari va emoji uchraydi.
# Tibet, arab, xitoy va boshqa yozuvlar: buzilgan STT belgisi.
_ALLOWED_SCRIPT_RE = re.compile(
    "[\u0000-\u024F\u0300-\u036F\u0400-\u052F\u02B0-\u02FF"
    "\u2000-\u206F\u20A0-\u20CF\u2100-\u2BFF\uFE0F\U0001F000-\U0001FAFF]"
)


def has_foreign_script(text: str, max_ratio: float = 0.02) -> bool:
    chars = [ch for ch in (text or "") if not ch.isspace()]
    if not chars:
        return False
    foreign = sum(1 for ch in chars if not _ALLOWED_SCRIPT_RE.match(ch))
    return foreign >= 3 and foreign / len(chars) > max_ratio


def is_unusable_analysis(text: str) -> bool:
    """CRM izohiga yozib boʻlmaydigan tahlil: boʻsh, AI rad javobi yoki buzuq yozuv."""
    if not isinstance(text, str):
        return True
    stripped = text.strip()
    if not stripped:
        return True
    return looks_like_ai_refusal(stripped) or has_foreign_script(stripped)
