"""Davomat suhbatidagi holatlar va ularni soʻz boʻyicha tanish (AI ishlamasa ham ishlaydi)."""
from __future__ import annotations

import re
from typing import Optional

ASKED, UNCLEAR, NO_REPLY = "asked", "unclear", "no_reply"
OFFICE, ON_WAY, REMOTE, SICK, OFF = "office", "on_way", "remote", "sick", "off"

_RULES = (
    (SICK, r"kasal|betob|mazam yoʻq|shifoxona|isitma"),
    (OFF, r"kelmayman|kelolmayman|kela olmayman|bora olmayman|borolmayman|dam olaman|ruxsat ol"),
    (UNCLEAR, r"hali (?:ham )?uyda|chiqma(?:dim|gan)"),
    (REMOTE, r"uydan|uydaman|masofadan|masofaviy|onlayn|online"),
    (ON_WAY, r"yoʻldaman|yoʻlda|yoʻlga chiq|chiqdim|chiqyapman|yetib bora|boryapman|ketyapman|kelyapman|\d+\s*(?:min|daq)"),
    (UNCLEAR, r"ofisda emas|ishxonada emas|yetib kelmadim|hali kelmadim"),
    (OFFICE, r"ofisdaman|ishxonadaman|ishdaman|yetib keldim|yetib oldim|keldim|shu yerdaman"),
)
# "15 daqiqa ichida javob bering" yoʻldalikni bildirmaydi: yurish feʼli ham boʻlishi kerak.
_MOVES = re.compile(r"yoʻlda|yoʻlga chiq|chiqdi|chiqyap|yetib|kelad|kelam|kelyap|kelayap|borad|boram|boryap|borayap|ketyap")
_WORKS_AWAY = re.compile(r"ishla|uydaman")

_CYR = str.maketrans({
    **dict(zip("абвгдезийклмнопрстуфхцъыэқҳ", "abvgdeziyklmnoprstufxsʻieqh")),
    "ё": "yo", "ж": "j", "ч": "ch", "ш": "sh", "щ": "sh", "ь": "", "ю": "yu", "я": "ya", "ў": "oʻ", "ғ": "gʻ",
})
_ARRIVED = re.compile(r"(?:assalomu alaykum\W+)?(?:men\s+)?(?:ofisga\s+|ishga\s+|ishxonaga\s+)?"
                      r"(?:keldim|yetib keldim|yetib oldim|ofisdaman|ishdaman|ishxonadaman)\W*")
_YES = re.compile(r"(?:ha+|xa+|albatta|shunday)(?:\s+(?:ha|xa|albatta|chiqdim|yetdim))?\W*")
_SMALL_TALK = re.compile(r"\b(?:v?a?assalomu?|salom|alaykum|yaxshi\w*|rahmat|raxmat|xayrli|zoʻr\w*|tinch\w*|joyida"
                         r"|ha+|xa+|yoʻq|hali|hmm+|xoʻp|mayli|oʻzingiz\w*)\b")

_ABOUT_LOCATION = re.compile(r"\bl[oa]ka(?:ts|s|ci)|joylashuv|geolok"
                             r"|\b(?:qanday|qanaqa|qayerdan)\s+(?:qilib\s+)?(?:yubor|yoq|tashla)\w*")
_ABOUT_CLIENT = re.compile(r"mijoz|klient|buyurtmachi|uchrashuv|manzil")


def plain(text: str) -> str:
    """Kirillcha ham, har xil apostrof ham bitta koʻrinishga keladi: "Келдим" == "keldim"."""
    return re.sub(r"[ʼʻ'`‘’]", "ʻ", (text or "").lower().translate(_CYR)).strip()


def arrived(text: str) -> bool:
    """Butun xabar faqat "keldim" / "ofisdaman" degani (mijoz haqidagi gap emas)."""
    return _ARRIVED.fullmatch(plain(text)) is not None


def by_rules(text: str) -> Optional[str]:
    clean = plain(text)
    return next((status for status, pattern in _RULES if re.search(pattern, clean)), None)


def clear_status(text: str) -> Optional[str]:
    """Savolga bogʻlanmagan gapdagi holat: tasodifiy "15 daqiqa" yoki "onlayn" soʻzi hisobga olinmaydi."""
    status, clean = by_rules(text), plain(text)
    if status == UNCLEAR or (status == ON_WAY and not _MOVES.search(clean)):
        return None
    if status == REMOTE and not _WORKS_AWAY.search(clean):
        return None
    return status


def yes_status(asked: str, text: str) -> Optional[str]:
    """Yakka "ha" nimani bildirishi oxirgi savolga bogʻliq."""
    if _YES.fullmatch(plain(text)) is None:
        return None
    question = plain(asked)
    if "yetib" in question or "ofisdamisiz" in question:
        return OFFICE
    return ON_WAY if "yoʻl" in question else None


def about_location(text: str) -> bool:
    """Oʻz lokatsiyasini yuborish haqidagi qisqa gap (mijozning manzili emas): "qanday yuboraman"."""
    clean = plain(text)
    return len(clean) <= 200 and _ABOUT_LOCATION.search(clean) is not None and _ABOUT_CLIENT.search(clean) is None


def small_talk(text: str) -> bool:
    """Salom-alik yoki qisqa tasdiq: suhbat davomi, ish haqidagi alohida soʻrov emas."""
    clean = plain(text)
    return len(clean) <= 60 and _SMALL_TALK.search(clean) is not None
