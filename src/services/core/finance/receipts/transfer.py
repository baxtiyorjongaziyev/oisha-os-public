"""Oʻz hisoblarimiz orasidagi oʻtkazma: xarajat ham, daromad ham emas. Tarmoqqa chiqmaydi.

Matn bu yerga `draft.plain()` dan oʻtib keladi: kichik harf, apostrofsiz.
Hisoblarning biri aniq boʻlmasa taxmin qilinmaydi, moliyachidan soʻraladi.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

IN, OUT, MOVE = "Kirim", "Chiqim", "Transfer"  # Airtable "Turi" qiymatlari
CATEGORY = ("Ichki oʻtkazma (xarajat emas)", "recgofXUz0f90TCBZ")
SOURCES = ("nbu", "tbc", "bank")
HOW = "Pul qaysi hisobdan qaysi hisobga oʻtganini yozing. Masalan: bankdan korporativ kartaga"
NO_USD = "Dollar qatnashgan oʻtkazmada ikkala summa ham kerak. Uni Airtableʼda qoʻlda kiriting."
_WORD = r"(?:ichki ?)?(?:transfer|tranzaksiya|otkazma)"
TAG_RE = re.compile(rf"#{_WORD}\b")
_WORD_RE = re.compile(_WORD)
_LABELLED_RE = re.compile(rf"{_WORD}\s*[:\-—]")
_ARROW_RE = re.compile(r"→|[-=]>")
_KEYS = ("korp", "tbc", "nbu", "usd", "naqd", "bank")
_NAME_RE = re.compile(
    r"\b(?:(?P<korp>(?:tbc )?korp(?:orativ)?)|(?P<tbc>tbc(?: bank)?)|(?P<nbu>(?:nbu|milliy)(?: bank)?)"
    r"|(?P<usd>(?:naqd )?(?:dollar|usd))|(?P<naqd>naqd)|(?P<bank>bank|firma))"
    r"(?: ?(?:p2p|karta(?:si|miz)?|hisob(?:i|imiz)?|raqam(?:i|imiz)?|som))* ?(?P<way>dan|ga)?\b")


def title(kind: str) -> str:
    return "Oʻtkazma" if kind == MOVE else kind


def _found(text: str) -> List[Tuple[str, str]]:
    """Matndagi hisoblar tartib bilan: [("bank", "dan"), ("korp", "ga")]. "NBU → TBC" ham shu: strelka yoʻnalishni aytadi."""
    matches, arrow = list(_NAME_RE.finditer(text)), _ARROW_RE.search(text)
    ways = [match["way"] or "" for match in matches]
    if arrow:
        before = [i for i, match in enumerate(matches) if match.end() <= arrow.start()]
        after = [i for i, match in enumerate(matches) if match.start() >= arrow.end()]
        if before and after:
            ways[before[-1]], ways[after[0]] = "dan", "ga"
    return [(next(key for key in _KEYS if match[key]), way) for match, way in zip(matches, ways)]


def is_request(line: str) -> bool:
    """ "tranzaksiya", "transfer: TBC", "bankdan korporativ kartaga". "Tranzaksiya foizi uchun" emas."""
    if _WORD_RE.fullmatch(line):
        return True
    found = _found(line)
    ways = {way for _, way in found}
    return {"dan", "ga"} <= ways or bool(found and (_LABELLED_RE.match(line) or (_WORD_RE.match(line) and ways != {""})))


def route(text: str, known: Optional[str] = None, received: bool = False) -> Tuple[Optional[str], Optional[str]]:
    """Qayerdan va qayerga. `known`: belgidan yoki kartadan maʼlum hisob, `received`: pul oʻsha hisobga kelgan."""
    found = _found(text)
    source = next((key for key, way in found if way == "dan"), None)
    dest = next((key for key, way in found if way == "ga"), None)
    names = list(dict.fromkeys(key for key, _ in found))
    others = [key for key in dict.fromkeys([known, *names]) if key and key not in (source, dest)]
    only = others[0] if len(others) == 1 else None
    if source or dest:
        return source or (known if known in others else only), dest or only
    if len(names) == 2 and known in (None, *names):
        first, second = names
    elif known:
        rest = [key for key in others if key != known]
        first, second = known, rest[0] if len(rest) == 1 else None
    else:
        return None, None
    return (second, first) if received else (first, second)


def apply(draft: Dict[str, Any], line: str, caption: str) -> Optional[str]:
    """Qoralamani oʻtkazmaga aylantiradi yoki hisoblarini tuzatadi. Aniq boʻlmasa sababini qaytaradi."""
    known = draft["accounts"][0] if len(draft["accounts"]) == 1 else None
    moving = draft["kind"] == MOVE
    source, dest = (known, draft.get("to")) if moving else route(caption, known, draft["kind"] == IN)
    said = _found(line)
    said_from, said_to = route(line)
    if len(said) == 1 and not (said_from or said_to):
        if moving and dest:
            return HOW  # ikkala tomon ham maʼlum: qaysi biri oʻzgarishi aytilmagan
        said_to = said[0][0]
    source, dest = said_from or source, said_to or dest
    problem = NO_USD if draft.get("currency") == "USD" or "usd" in (source, dest) else \
        HOW if (source and source == dest) or (len(said) > 1 and not (said_from and said_to)) else None
    if not moving:  # komissiya xarajat, koʻchgan pulga qoʻshilmaydi
        fee = draft.get("commission") or 0.0
        if draft.get("amount"):
            draft.update(amount=round(draft["amount"] - fee, 2), fee=fee)
        draft["commission"] = 0.0
    choices = draft["accounts"] if len(draft["accounts"]) > 1 else SOURCES
    draft.update(kind=MOVE, to=None if problem else dest, category_fixed=False, duty=None,
                 accounts=[source] if source else [key for key in choices if key != dest])
    return problem


def settle(draft: Dict[str, Any], kind: str, own: bool, tagged: Optional[str], caption: str) -> None:
    """Yangi chek. `own`: chekda toʻlovchi ham, oluvchi ham oʻzimiz; moliyachining aniq belgisi (`tagged`) undan ustun."""
    if kind == MOVE or (own and tagged is None):
        problem = apply(draft, "", caption)
        draft["notes"] += [problem] if problem else []
    elif own:
        draft["notes"].append("Chekda toʻlovchi va oluvchi bitta. Oʻz hisobimizga oʻtkazma boʻlsa, javobga transfer deb yozing.")


def leave(draft: Dict[str, Any], kind: str) -> None:
    """Oʻtkazma emas ekan: chiqimda komissiya summaga qaytadi, kirimda pul tushgan hisob qoladi."""
    fee, dest = draft.get("fee") or 0.0, draft.get("to")
    if kind == OUT and fee and draft.get("amount"):
        draft.update(amount=round(draft["amount"] + fee, 2), commission=fee)
    if kind == IN and dest:
        draft["accounts"] = [dest]
    draft.update(to=None, fee=0.0)
