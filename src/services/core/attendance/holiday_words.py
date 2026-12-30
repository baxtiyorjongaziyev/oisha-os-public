"""Bayram suhbatidagi gaplarni soʻz boʻyicha tushunish (AI ishlamasa ham ishlaydi)."""
from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Optional

from src.services.core.attendance import holidays as hd
from src.services.core.attendance.presence_words import _ABOUT_CLIENT, plain

_NOT_OFF = r"dam\s*(?:ol|ber)ma\w*|dam\s+yoʻ?q"
_OFF = re.compile(r"\bdam\b|\bdamol|\bishlam[ai]|\bv[iy]x[oa]dn")
_WORK = re.compile(rf"{_NOT_OFF}|\bishlay|\bishli[my]|\bish kuni|\bishga\s+(?:kel|chiq)")
_YES = re.compile(r"(?:ha+|xa+|albatta|mayli|boʻ?ladi|ok|okey|xoʻ?p|hoʻ?p|shunday|toʻ?gʻ?ri)\b")
_NO = re.compile(r"yoʻ?q\b")
# Shartli gapni qoida emas, AI tushunadi: "faqat 1-yanvar dam olamiz".
# "Dushanbadan ishlaymiz" ham shunday: u dushanbagacha dam degani.
_TRICKY = re.compile(r"\bfaqat|\bqolgan|\blekin|\bammo|\bagar|\bbalki|\bkerak|\bboshqa|\bemas|\bkimdir|\byarim|\?"
                     rf"|\b(?:{'|'.join(hd.WEEKDAYS)})")

_WHEN = {"bugun": 0, "ertaga": 1, "indinga": 2, "indin": 2}
_DAY = rf"(?:{'|'.join(_WHEN)}|\d{{1,2}}\s*-?\s*(?:{'|'.join(hd.MONTHS)}))"
_NUMBERS = re.compile(rf"((?:\d{{1,2}}(?:\s*[-,]\s*|\s+va\s+|\s+))+|\d{{1,2}})({'|'.join(hd.MONTHS)})(dan|gacha)?")
_TEAM_DAY = re.compile(rf"\b{_DAY}\w*\b.{{0,40}}(?:\bdam\s*ol(?:amiz|inglar|adi|ishadi|ish kuni)|\bdam beraman|\bishlay(?:miz|sizlar)"
                       r"|\bishlama(?:ymiz|ysizlar))")
_STAFF = re.compile(
    r"\b(bugun|ertaga)\b(?:"
    r"[^.!?\n]{0,25}\b(?:bayram|hayit|dam olish kuni)(?:\s*-?\s*(?:ku|mi)|\s+(?:emasmi|edi|ekan))?(?:\s+endi)?\W*$"
    r"|[^.!?\n]{0,15}\b(?:dam\s*ola(?:miz|mizmi|miza|mizku)|ishla(?:y|ma)\w*mizmi|ishlamaymiz|ish bormi"
    r"|ish yoʻqmi|ishga (?:chiqamiz|boramiz|kelamiz)mi)\b)")


def about_team_day(text: str) -> bool:
    """Rahbarning oʻzi aytgan gapi: "ertaga dam olamiz", "2-yanvar ishlaymiz" (savol va mijoz haqida emas)."""
    clean = plain(text)
    return (len(clean) <= 300 and "?" not in clean and _TEAM_DAY.search(clean) is not None
            and _ABOUT_CLIENT.search(clean) is None)


def answer_like(text: str) -> bool:
    """Bayram savoliga javobga oʻxshaydimi (rahbarning shu mavzudagi boshqa gaplari ushlanmaydi)."""
    clean = plain(text)
    return (len(clean) <= 300 and any(rule.search(clean) for rule in (_OFF, _WORK))) or (
        len(clean) <= 40 and any(rule.match(clean) for rule in (_YES, _NO, _NUMBERS)))


def staff_day(text: str, today: date) -> Optional[date]:
    """Xodim "bugun bayram-ku" yoki "ertaga ishlaymizmi?" desa, oʻsha kun ("bugun dam olish kunim" emas)."""
    clean = plain(text)
    found = _STAFF.search(clean)
    if found is None or len(clean) > 120 or _ABOUT_CLIENT.search(clean):
        return None
    return today + timedelta(days=_WHEN[found.group(1)])


def _near(number: int, month: str, today: date) -> Optional[date]:
    """Yil aytilmagan sana: bugunga eng yaqini."""
    found = []
    for year in (today.year - 1, today.year, today.year + 1):
        try:
            found.append(date(year, hd.MONTHS.index(month) + 1, number))
        except ValueError:
            continue
    return min(found, key=lambda day: abs((day - today).days), default=None)


def dates(text: str, today: date) -> Optional[list[date]]:
    """Gapdagi kunlar; raqam bor, lekin sana ekani tushunarsiz boʻlsa None."""
    clean, found, start = plain(text), [], None
    found += [today + timedelta(days=n) for word, n in _WHEN.items() if re.search(rf"\b{word}\b", clean)]
    for numbers, month, edge in _NUMBERS.findall(clean):
        days = [_near(int(n), month, today) for n in re.findall(r"\d+", numbers)]
        if None in days:
            return None
        if edge == "gacha":
            if start is None or start > days[-1]:
                return None  # "3-yanvargacha dam": qaysi kundan ekanini AI tushunadi
            days = list(hd.days_between(start, days[-1]))
        start = days[-1] if edge == "dan" else None
        found += days
    return None if start or re.search(r"\d", _NUMBERS.sub("", clean)) else sorted(set(found))


def by_rules(text: str, asked: list[date], today: date) -> dict[date, str]:
    """Aniq gap uchun kunlar va holat. Ikkilanadigan gapda boʻsh: uni AI yoki qayta savol hal qiladi."""
    clean = plain(text)
    if _TRICKY.search(clean):
        return {}
    work = _WORK.search(clean) is not None
    off = _OFF.search(re.sub(_NOT_OFF, "", clean)) is not None
    if off == work:
        if off or not (_YES.match(clean) or _NO.match(clean)):
            return {}
        off = _YES.match(clean) is not None
    days = dates(text, today)
    if days is None:
        return {}
    return dict.fromkeys(days or asked, hd.OFF if off else hd.WORK)
