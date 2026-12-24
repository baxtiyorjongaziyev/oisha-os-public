"""Sotuvchilarning haftalik dars/ish jadvali (Asia/Tashkent).

Jadvali bor sotuvchiga soatlik check-in faqat ofis bloklarida yoziladi; dars va yoʼl
(MDIST -> U-Enter, ~45 daqiqa) vaqtida Oisha yozmaydi va javob kutmaydi. Jadval matni
Oishaʼning AI promptlariga ham qoʼshiladi, rejani darslar atrofida tuzsin.

Tetamura jadvali: owner tasdiqlagan, 2026-12-16.
"""
from __future__ import annotations

from datetime import datetime, time
from typing import Dict, List, Optional, Tuple
from src.private_identity import real_text

Block = Tuple[str, str, str]  # (kind, "HH:MM", "HH:MM"); kind: "office" | "class"

WEEKDAY_NAMES = ["Dushanba", "Seshanba", "Chorshanba", "Payshanba", "Juma", "Shanba", "Yakshanba"]

SCHEDULES: Dict[str, Dict[int, List[Block]]] = {
    real_text("tetamura"): {
        0: [("class", "11:00", "13:50"), ("office", "14:35", "19:00")],
        1: [("office", "10:00", "19:00")],
        2: [("office", "10:00", "13:15"), ("class", "14:00", "16:50"), ("office", "17:35", "19:00")],
        3: [("office", "10:00", "19:00")],
        4: [("office", "10:00", "11:45"), ("class", "12:30", "15:20"), ("office", "16:05", "19:00")],
        5: [("class", "11:00", "13:50"), ("office", "14:35", "17:00")],
    },
}

SCHEDULE_NOTES: Dict[str, List[str]] = {
    real_text("tetamura"): [
        "MDIST 3-kurs talabasi; ofis U-Enterʼda, darsdan ofisgacha jamoat transportida ~45 daqiqa.",
        "Mijoz bilan uchrashuvlar Seshanba va Payshanba kunlari.",
        "Dars paytida xabarga javob kutilmaydi.",
        "18:00–19:00 kun yakuni: amoCRMʼni tartiblash va ertangi reja.",
    ],
}


def _t(hhmm: str) -> time:
    h, m = hhmm.split(":")
    return time(int(h), int(m))


def has_schedule(rep_key: str) -> bool:
    return rep_key in SCHEDULES


def is_in_office(rep_key: str, now: datetime) -> bool:
    """Ofis blokidami (oxiri ham kiradi: 19:00 check-in qoladi). Jadvalsiz rep uchun True."""
    days = SCHEDULES.get(rep_key)
    if days is None:
        return True
    cur = now.time().replace(second=0, microsecond=0)
    return any(
        kind == "office" and _t(start) <= cur <= _t(end)
        for kind, start, end in days.get(now.weekday(), [])
    )


def current_block(rep_key: str, now: datetime) -> Optional[Block]:
    cur = now.time().replace(second=0, microsecond=0)
    for block in SCHEDULES.get(rep_key, {}).get(now.weekday(), []):
        if _t(block[1]) <= cur < _t(block[2]):
            return block
    return None


def _fmt_day(blocks: List[Block]) -> str:
    label = {"office": "ofis", "class": "dars"}
    return ", ".join(f"{label[k]} {s}–{e}" for k, s, e in blocks) or "dam olish"


def schedule_prompt(rep_key: str, now: Optional[datetime] = None) -> str:
    """AI promptiga qoʼshiladigan jadval matni; jadvalsiz rep uchun boʼsh satr."""
    days = SCHEDULES.get(rep_key)
    if days is None:
        return ""
    lines = ["Menejerning haftalik jadvali:"]
    lines += [f"- {WEEKDAY_NAMES[d]}: {_fmt_day(days.get(d, []))}" for d in range(7)]
    lines += [f"- {n}" for n in SCHEDULE_NOTES.get(rep_key, [])]
    if now is not None:
        block = current_block(rep_key, now)
        state = {"office": "ofisda", "class": "darsda"}.get(block[0], "") if block else "ofisda emas (yoʼlda yoki ishdan tashqari)"
        lines.append(f"Hozir ({WEEKDAY_NAMES[now.weekday()]} {now:%H:%M}): {state}.")
        lines.append("Vazifa va uchrashuvlarni shu jadvalga moslab taklif qil, dars vaqtiga qoʼyma.")
    return "\n".join(lines)
