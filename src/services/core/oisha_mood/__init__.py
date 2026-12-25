"""Oisha oʻz holatini qisqa animatsiya (GIF) bilan bildiradi.

Holatlar: xursand (ish bitdi), xafa (xato chiqdi), zerikdi (javob kutyapti),
ishda, uxlayapti (tun), tinch. GIF alohida xabar boʻlmaydi: matn uning izohi
(caption) boʻlib bitta xabarda ketadi. Oʻzicha yuborilgani faqat egasi va jamoaga,
"kayfiyating qanday?" degan savolga javob esa har kimga (mijozga ichki ish aytilmaydi).
GIFʼni ``finder`` Telegram qidiruvidan topadi, topilmasa Oishaning chizilgan GIFʼi ketadi.
Oʻchirish: ``OISHA_MOOD_GIF=0``. Chizilgan rasmlar manbasi: ``tools/oisha_mood/draw.py``.
"""
from src.services.core.oisha_mood.current import current_mood, names_oisha, wants_mood
from src.services.core.oisha_mood.sender import MoodDeliveryUnknown, allowed_chats, send_with_mood
from src.services.core.oisha_mood.store import (
    BUSY, CALM, GLAD, MOODS, SAD, SLEEP, WAITING, MoodStore,
)

__all__ = [
    "BUSY", "CALM", "GLAD", "MOODS", "SAD", "SLEEP", "WAITING",
    "MoodDeliveryUnknown", "MoodStore", "allowed_chats", "current_mood", "names_oisha", "send_with_mood", "wants_mood",
]
