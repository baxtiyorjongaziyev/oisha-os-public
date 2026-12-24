"""Egasi tanlagan bitta-ikkita mijoz chatida Oisha oʻzi yozadi (qolganlar qoralama rejimida qoladi).

Roʻyxat `data/business_live_chats.json` (yoki `MRJON_LIVE_CHATS_PATH`):
    {"user_ids": [123], "usernames": ["mijoz_username"]}
Fayl yoʻq, buzuq yoki boʻsh boʻlsa hech kim roʻyxatda emas: hamma chat odatdagidek qoralama.
Oʻchirish: chatni roʻyxatdan olib tashlash yoki egasining /pause_auto buyrugʻi.
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path

logger = logging.getLogger(__name__)

DEFAULT_PATH = Path(__file__).resolve().parents[4] / "data" / "business_live_chats.json"

GUIDANCE = (
    "\nBu mijoz bilan egasi senga oʻzing yozishga ruxsat bergan. Maqsad: qoʻngʻiroq yoki uchrashuv vaqtini kelishish. "
    "Qisqa yoz, odam telefondan yozgandek: 1-2 gap va bitta savol. Bir xabarda bittadan ortiq savol berma. "
    "Vaqt kelishilgach, kelishilgan kun va soatni qisqa takrorla."
)


def _load() -> dict:
    path = Path(os.getenv("MRJON_LIVE_CHATS_PATH") or DEFAULT_PATH)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        logger.error("[BIZ] jonli chatlar roʻyxatini oʻqib boʻlmadi, hech kimga oʻzi yozilmaydi")
        return {}
    return data if isinstance(data, dict) else {}


def allowed(chat_id, username="") -> bool:
    """Har tekshiruvda faylni qayta oʻqiydi: roʻyxatdan olinsa darhol toʻxtaydi."""
    if not chat_id or int(chat_id) <= 0:
        return False
    data = _load()
    ids, names = data.get("user_ids", []), data.get("usernames", [])
    if not isinstance(ids, list) or not isinstance(names, list):
        return False
    if str(int(chat_id)) in {str(item).strip() for item in ids}:
        return True
    name = str(username or "").strip().lower().lstrip("@")
    return bool(name) and name in {str(item).strip().lower().lstrip("@") for item in names}
