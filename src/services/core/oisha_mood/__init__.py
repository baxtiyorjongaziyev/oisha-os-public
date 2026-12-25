"""Oisha oʻz holatini qisqa animatsiya (GIF) bilan bildiradi.

Holatlar: xursand (ish bitdi), xafa (xato chiqdi), zerikdi (javob kutyapti),
ishda, uxlayapti (tun), tinch. GIF alohida xabar boʻlmaydi: matn uning izohi
(caption) boʻlib bitta xabarda ketadi. Faqat egasi va jamoa chatlariga.
Oʻchirish: ``OISHA_MOOD_GIF=0``. Rasmlar manbasi: ``tools/oisha_mood/draw.py``.
"""
from src.services.core.oisha_mood.current import current_mood, wants_mood
from src.services.core.oisha_mood.sender import allowed_chats, send_with_mood
from src.services.core.oisha_mood.store import (
    BUSY, CALM, GLAD, MOODS, SAD, SLEEP, WAITING, MoodStore,
)

__all__ = [
    "BUSY", "CALM", "GLAD", "MOODS", "SAD", "SLEEP", "WAITING",
    "MoodStore", "allowed_chats", "current_mood", "send_with_mood", "wants_mood",
]
