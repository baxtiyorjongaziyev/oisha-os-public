"""Model javobidagi narx, chegirma, muddat va kafolatni rasmiy shartlar bilan solishtirish.

Oxirgi himoya: shubhali javob mijozga ketmaydi, odamga boradi. Narxlar manbasi `pricing.PRICE_LIST`.
"""
from __future__ import annotations

import re
from typing import Iterable

from src.services.core.business_reply import pricing

_I = re.IGNORECASE
_NUM = (r"(?:\d+|bir|ikki|uch|to.?rt|besh|olti|yetti|sakkiz|to.?qqiz|o.?n|"
        r"бир|икки|уч|тўрт|беш|олти|етти|саккиз|тўққиз|ўн)")
_VALUE = r"\d+(?:[.,]\d+)?"
_AMOUNT = re.compile(
    rf"({_VALUE})(?:\s*[-–—]\s*({_VALUE}))?\s*(mln|million|млн|миллион|ming\b|минг\b|тыс)(?!\w*\.?\s+(?:dona|ta\b|nusxa|дона|шт|экз))", _I)
_LONG_AMOUNT = re.compile(r"(?<![\d+])\d{1,3}(?:[ .,\u00a0]\d{3})*[ .,\u00a0]000(?!\d)|(?<![\d+])\d{3,5}000(?!\d)")
_WORDED = re.compile(rf"\b(?!\d){_NUM}\s+(?:yarim\s+)?(?:million|mln|миллион|млн)", _I)
_PERCENT = re.compile(r"(\d+(?:[.,]\d+)?)\s*(?:%|foiz|фоиз|процент)", _I)
_OFF = r"(?:chegirma|чегирма|скидк|discount|арзон|arzon)"
_DISCOUNT = re.compile(rf"(\d+)\s*(?:%|foiz\w*|фоиз\w*|процент\w*)\s*(?:\w+\s+)?{_OFF}|{_OFF}\w*\s+(?:в\s+)?(\d+)\s*(?:%|процент)", _I)
_SHARES = re.compile(r"\b(\d\d)\s*/\s*(\d\d)\b")
_CURRENCY = re.compile(r"[$€]\s*\d|\d\s*(?:\$|€|usd|dollar|доллар|у\.?\s?е\b)", _I)
_DEADLINE = re.compile(
    rf"\b{_NUM}(?:\s*[-–]\s*\d+)?\s*(?:ish\s+|иш\s+)?(?:kun|hafta|oy|кун|ҳафта|хафта|ой)[iи]?(?:(?:da|да)\b|\s+(?:ichida|ичида))"
    r"|\b(?:за|в\s+течение)\s+(?:\d+\s*(?:[-–]\s*\d+\s*)?|одн\w+\s+|дв\w+\s+|тр\w+\s+|пар\w+\s+)?(?:рабоч\w+\s+)?(?:день|дн|недел|месяц)"
    r"|\b(?:in|within)\s+(?:\d+|a|one|two|three)\s+(?:day|week|month)", _I)
_NOT = r"(?!.{0,40}(?:yo.?q\b|emas|m[ao]ymiz|olmay|mumkin emas|йўқ|эмас|нет\b))"
_GUARANTEE = re.compile(
    rf"kafolat\w*\s+(?:bor|bera(?:man|miz)|beriladi)|kafolatlay(?:man|miz)|100\s*%\s*(?:kafolat|гарант){_NOT}|кафолат\s+берамиз"
    r"|гарантиру(?:ю|ем)|(?:да[её]м|есть)\s+гаранти", _I)
_INSTALMENT = re.compile(
    rf"\b{_NUM}\s*(?:oy|hafta|ой|ҳафта)\w*\s+(?:\w+\s+)?(?:bo.?lib|бўлиб){_NOT}"
    rf"|\b(?:uch|to.?rt|besh|[3-9])\s*(?:qism|marta)\w*\s+(?:\w+\s+)?bo.?lib{_NOT}"
    r"|рассрочк\w*\s+(?:есть|возможн|на\s)", _I)
_CARD = re.compile(r"(?:\d[ -]?){16}")

_PACKING = tuple(range(12, 49, 4))  # 1 ta SKU 12 mln, har qoʻshimchasi 4 mln
_SERVICES = {  # xizmat nomi: narxi, mln soʻm
    re.compile(pattern, _I): prices for pattern, prices in {
        r"\bnom(?:i|ni|ga|ingiz\w*|lash\w*)?\b|naming|neyming|нейминг|назван|номлаш": (10,),
        r"logo|логотип|лого\b|логони": (8,),
        r"firma uslub|identity|фирменн": (18,),
        r"br[ea]nd-?\s?bu|brandbook|брендбук": (24,),
        r"patent|патент|tovar belgi|ro.yxatdan": (5, 7),
        r"qadoq|packag|упаков|этикет|қадоқ": _PACKING,
    }.items()
}
_PACKAGES = {  # paket nomi: narxi va alohida olgandagi yigʻindisi
    re.compile(r"standart|стандарт", _I): {20, 23, 25},
    re.compile(r"premium|премиум", _I): {55, 65, 67},
    re.compile(r"\bvip\b", _I): {70, 85, 87},
}
_ANY_PACKAGE = re.compile(r"paket|пакет", _I)
_QUESTION = re.compile(r"[^.,!?;:\n]*\?")
_CHECKS = {440, *(880 + 440 * extra for extra in range(10))}  # patent tekshiruvi, ming soʻm


def _sums(services: Iterable[tuple[int, ...]]) -> set[int]:
    sums = {0}
    for prices in services:
        sums |= {total + price for total in sums for price in prices}
    return sums


def _named(words: str) -> list[tuple[int, ...]]:
    return [prices for pattern, prices in _SERVICES.items() if pattern.search(words)]


def _packages(words: str) -> set[int]:
    named = [prices for pattern, prices in _PACKAGES.items() if pattern.search(words)]
    if not named and _ANY_PACKAGE.search(words):
        named = list(_PACKAGES.values())
    return set().union(*named)


def _official(text: str, context: str) -> set[int]:
    """Javobda nomi aytilgan xizmatlar narxi; nom aytilmagan boʻlsa suhbatdagi xizmatlar. Ming soʻmda."""
    # «Logongiz bormi?» degan savol boshqa xizmat narxini oʻzgartirmaydi
    text = _QUESTION.sub(lambda m: m[0] if _amounts(m[0]) else " ", text)
    here, before = _named(text), _named(context)
    packages = _packages(text)
    if here or packages:
        extra = _sums(prices for prices in before if prices not in here)
        allowed = {own + other for own in _sums(here) if own for other in extra} | packages
    else:
        allowed = _sums(before) | _packages(context)
        if allowed == {0}:
            allowed = {price for prices in _SERVICES.values() for price in prices} | {20, 55, 70}
    if _PACKING in here or (not here and _PACKING in before):
        allowed.add(4)
    return {n * 1000 for n in allowed if n} | _CHECKS


def _amounts(text: str) -> set[float]:
    found = {float(value.replace(",", ".")) * (1 if unit.lower() in ("ming", "минг", "тыс") else 1000)
             for low, high, unit in _AMOUNT.findall(text) for value in (low, high) if value}
    return found | {n / 1000 for raw in _LONG_AMOUNT.findall(text) if (n := int(re.sub(r"\D", "", raw))) >= 100_000}


def overpromise(text: str, incoming: str = "", history: Iterable[str] = ()) -> str:
    """Boʻsh qator: hammasi joyida. Aks holda javob nega mijozga ketmasligi."""
    context = "\n".join([*list(history)[-12:], incoming])
    if _WORDED.search(text) or _CURRENCY.search(text) or not _amounts(text) <= _official(text, context):
        return "narx rasmiy roʻyxatda yoʻq"
    if (any(n not in ("5", "50", "100") for n in _PERCENT.findall(text))
            or any((a or b) != "5" for a, b in _DISCOUNT.findall(text))):
        return "chegirma rasmiy roʻyxatda yoʻq"
    if (any(int(a) + int(b) == 100 and a != b for a, b in _SHARES.findall(text)) or _CARD.search(text)
            or (_INSTALMENT.search(text) and not pricing.is_deferral(text))):
        return "toʻlov sharti rasmiy roʻyxatda yoʻq"
    return "muddat yoki kafolat vaʼdasi" if _DEADLINE.search(text) or _GUARANTEE.search(text) else ""
