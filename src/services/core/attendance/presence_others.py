"""Xodim haqida boshqalar aytgan gap va oldindan maʼlum masofaviy ish (owner, 2026-12-21).

Avval Oisha faqat xodimning oʻz javobini koʻrardi. Rahbar guruhda "Kappanboy hozir
Margʻilonda online ishlayaptilar" deb javob bersa ham, 40 daqiqadan keyin yana
"sizdan xabar yoʻq, tinchlikmi? Bugun ofisdamisiz?" deb soʻrardi. Endi:

* Oishaning savoliga boshqa odam reply qilsa yoki xodim ismini aytib holatini
  yozsa, bu oʻsha xodimning javobi deb yoziladi;
* keyingi savoldan oldin guruhdagi gaplar qayta koʻriladi;
* masofadan ishlaydigan xodimdan "ofisdamisiz" umuman soʻralmaydi.

Holat faqat xodim ismi turgan gapning oʻzidan olinadi. 2026-12-23 da rahbarning uchala
sotuvchiga yozgan "15 daqiqa ichida javob bering" topshirigʻi "yoʻlda" deb tushunilgan va
oʻsha kuni hech kimdan soʻralmagan edi.
"""
from __future__ import annotations

import os
import re
from datetime import datetime
from typing import Optional

from src.private_identity import real_text
from src.services.core.attendance import presence_chat as pc

# Hozir masofadan ishlaydiganlar: slug -> rahbar hisobotidagi izoh.
# ATTENDANCE_REMOTE_STAFF="kappanboy:Margʻilonda online ishlaydi,..." bilan almashtiriladi, "-" — hech kim.
REMOTE_DEFAULT = {real_text("kappanboy"): "Margʻilonda online ishlaydi"}


def remote_staff() -> dict[str, str]:
    raw = os.getenv("ATTENDANCE_REMOTE_STAFF")
    if raw is None:
        return dict(REMOTE_DEFAULT)
    result: dict[str, str] = {}
    for part in raw.split(","):
        slug, _, note = part.partition(":")
        slug = slug.strip().lower()
        if slug and slug != "-":
            result[slug] = note.strip() or "masofadan ishlaydi"
    return result


def is_remote(person: pc.Person) -> bool:
    return person.slug in remote_staff()


def _stems(person: pc.Person) -> list[str]:
    """Ism shakllari: "Tetamurabonu" ham, "Tetamura" ham."""
    names = {person.name.lower(), person.slug.lower()}
    return sorted({n.split()[0][:max(5, len(n.split()[0]) - 4)] for n in names if n.strip()}, key=len)


def mentions(person: pc.Person, text: str) -> bool:
    plain = (text or "").lower()
    return any(re.search(rf"(?<!\w){re.escape(stem)}", plain) for stem in _stems(person))


def said_about(person: pc.Person, texts: list[str]) -> Optional[str]:
    """Boshqalarning gaplaridan shu xodim holatini topadi (soʻnggi gap hal qiladi)."""
    found = None
    for text in texts:
        for sentence in re.findall(r"[^.!?;\n]+[.!?;]*", text or ""):
            if "?" not in sentence and mentions(person, sentence):
                found = pc.clear_status(sentence) or found
    return found


async def whose_answer(db, *, sender_id: int, reply_to: Optional[int], text: str, now: datetime,
                       people: list[pc.Person]) -> Optional[pc.Person]:
    """Boshqa odamning gapi qaysi xodimning savoliga javob boʻlsa, oʻsha xodim."""
    day, ts = now.date().isoformat(), int(now.timestamp())
    for person in people:
        if person.telegram_id == sender_id:
            continue
        row = await pc.get(db, day, person.telegram_id)
        if row is None or row["status"] in pc._FINAL:
            continue
        if reply_to is not None and row["message_id"] is not None and int(row["message_id"]) == reply_to:
            return person
        fresh = ts - int(row["last_ask_at"]) <= pc.FREE_TEXT_S
        if reply_to is None and fresh and said_about(person, [text]) is not None:
            return person
    return None


async def record(db, person: pc.Person, status: str, now: datetime) -> None:
    """Boshqa odam aytgan holatni yozadi; savol qatori boʻlmasa ochadi (keyin soʻralmaydi)."""
    day = now.date().isoformat()
    if await pc.get(db, day, person.telegram_id) is None:
        await pc.claim(db, person, now)
    # Vaqt ham yangilanadi: aks holda bir daqiqadan keyin yana shu xodimga navbat keladi.
    await pc._set(db, day, person.telegram_id, status=status, unclear=0, last_ask_at=int(now.timestamp()))


async def record_reply(db, person: pc.Person, asked: str, text: str, now: datetime,
                       generate: pc.Generate = pc._generate) -> str:
    """Boshqa odamning javobi. Guruhga qisqa minnatdorchilik yoki boʻsh matn qaytaradi."""
    status, _ = await pc.understand(person.name, asked, text, generate)
    if status == pc.UNCLEAR:
        return ""
    await record(db, person, status, now)
    return "Rahmat, tushundim."
