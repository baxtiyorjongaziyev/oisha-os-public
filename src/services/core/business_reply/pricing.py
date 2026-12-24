"""Jon Branding rasmiy narx roʻyxati va "keyin aytaman" vaʼdalarini aniqlash.

Narxlar egasi (Baxtiyorjon) tasdiqlagan roʻyxat. Model faqat shu roʻyxatdagi standart
narxni aytadi; roʻyxatda yoʻq yoki nostandart savolda vaʼda beradi va egaga xabar ketadi.
"""
from __future__ import annotations

import re

PRICE_LIST = """Xizmatlar (soʻmda, xizmat narxi):
- Naming (nom yaratish): 10 mln
- Logo: 8 mln
- Firma uslubi (visual identity): 18 mln
- Brendbuk: 24 mln
- Qadoq dizayni (packaging): 12 mln 1 ta SKU uchun, har qoʻshimcha SKU 4 mln
- Patent (tovar belgisi roʻyxatdan oʻtkazish): oddiy 5 mln, tezkor 7 mln; davlat bojlari alohida
- Patent tekshiruvi: 880 ming, har qoʻshimcha klass 440 ming
Paketlar:
- STANDART (Naming + Logo + Patent): 20 mln
- PREMIUM (Naming + Logo + Firma uslubi + Brendbuk + Patent): 55 mln
- VIP (PREMIUM + 3 ta SKU qadoq): 70 mln
Toʻlov shartlari:
- Odatda 50% ish boshida, 50% natija tasdiqlangach
- 100% oldindan toʻlovda 5% chegirma
- Boshqa chegirma yoʻq. Uzoqroq muddatga boʻlib toʻlash yoki maxsus shart soʻralsa: vaʼda berma, aniqlab aytishingni ayt."""

# Model javobida "keyinroq aniqlab aytaman" turidagi vaʼda (oʻzbek lotin/kirill, rus).
_DEFER_PATTERNS = (
    r"aniqlab\s+ayt",
    r"aniqlashtirib\s+ayt",
    r"hisoblab\s+(?:ayt|yoz|beraman)",
    r"ko[\u02bb\u02bc\u2018\u2019\x27]rib\s+(?:chiqib\s+)?yozaman",
    r"keyinroq\s+(?:yozaman|aytaman)",
    r"tez\s+orada\s+(?:yozaman|aytaman|xabar)",
    r"аниқлаб\s+айт",
    r"кўриб\s+ёзаман",
    r"(?<!давайте )уточн(?:ю|им)",
    r"посчита(?:ю|ем)",
    r"рассчита(?:ю|ем)",
    r"напиш(?:у|ем)\s+вам",
    r"сообщ(?:у|им)",
    r"верн(?:усь|ёмся|емся)\s+с\s+(?:ответом|расч)",
)
_DEFER_RE = re.compile("|".join(_DEFER_PATTERNS), re.IGNORECASE | re.UNICODE)


def price_list() -> str:
    return PRICE_LIST


def is_deferral(text: str) -> bool:
    """Javob mijozga keyinroq qaytishni vaʼda qiladimi (narx, shart, hisob-kitob)."""
    return bool(_DEFER_RE.search(text or ""))
