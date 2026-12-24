"""Xodimlarning Telegramʼdagi ismi: Oisha murojaat qilganda shu ism ishlatiladi.

Egasi (2026-12-16): ismlar kodda qatʼiy yozilmasin, xodim Telegramʼda oʻzini qanday
nomlagan boʻlsa, Oisha ham shunday murojaat qilsin va ism oʻzgarsa oʻzi yangilansin.

Ism ikki yoʻl bilan yangilanadi:
1. Guruhda xodim yozgan har xabardan (yuboruvchi ismi).
2. Har 6 soatda Telegramʼdan jamoa roʻyxatidagi har bir xodim soʻraladi.

Telegram ismi tozalanadi: emoji va belgilar olib tashlanadi, faqat birinchi soʻz olinadi.
"Jon", "Branding", "Assistant" kabi ish akkaunti soʻzlari ism deb olinmaydi.
Qoʻlda qoʻyilgan ism (`staff_address.ADDRESS_NAMES`) doim ustun turadi.
"""
from __future__ import annotations

import logging
import os
import re
import sqlite3
import time
import unicodedata
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, Optional, Tuple

logger = logging.getLogger(__name__)

_TABLE = (
    "CREATE TABLE IF NOT EXISTS staff_tg_names ("
    "tg_user_id INTEGER PRIMARY KEY, first_name TEXT NOT NULL, seen_at TEXT NOT NULL)"
)

# Ish akkauntlari nomidagi soʻzlar: bular odamning ismi emas.
NOT_A_NAME = frozenset({
    "jon", "jonbranding", "branding", "brand", "assistant", "asisstant", "assistent", "business",
    "biznes", "menejer", "manager", "sotuv", "sales", "finansist", "moliya", "admin", "work",
    "office", "ofis", "agency", "agentlik", "team", "jamoa", "oisha", "bot", "support", "info",
})

_APOSTROPHES = "ʻʼ'‘’`"
_CACHE_TTL_SEC = 60.0
_cache: Dict[str, Tuple[float, Dict[int, str]]] = {}


def clean_first_name(raw: Optional[str]) -> str:
    """Telegram ismidan murojaat uchun bitta toza soʻz; yaroqsiz boʻlsa boʻsh satr."""
    text = unicodedata.normalize("NFC", str(raw or ""))
    for word in text.split():
        kept = "".join(ch for ch in word if unicodedata.category(ch).startswith("L") or ch in _APOSTROPHES + "-")
        kept = kept.strip(_APOSTROPHES + "-")
        if sum(ch.isalpha() for ch in kept) < 3:
            continue
        if kept.lower() in NOT_A_NAME:
            return ""
        if kept.isupper() or kept.islower():
            kept = kept[:1].upper() + kept[1:].lower()
        return kept
    return ""


def record_names(pairs: Iterable[Tuple[Optional[int], Optional[str]]], db_path: str) -> int:
    """(tg_user_id, Telegram ismi) juftlarini tozalab saqlaydi. Yozilganlar soni."""
    rows: Dict[int, str] = {}
    for uid, raw in pairs:
        name = clean_first_name(raw)
        if uid and name:
            rows[int(uid)] = name
    if not rows or not db_path:
        return 0
    try:
        folder = os.path.dirname(db_path)
        if folder:
            os.makedirs(folder, exist_ok=True)
        conn = sqlite3.connect(db_path, timeout=3.0)
        try:
            conn.execute(_TABLE)
            now = datetime.now(timezone.utc).isoformat()
            conn.executemany(
                "INSERT INTO staff_tg_names (tg_user_id, first_name, seen_at) VALUES (?, ?, ?) "
                "ON CONFLICT(tg_user_id) DO UPDATE SET first_name=excluded.first_name, seen_at=excluded.seen_at",
                [(uid, name, now) for uid, name in rows.items()],
            )
            conn.commit()
        finally:
            conn.close()
    except Exception as exc:
        logger.warning("[STAFF_TG_NAMES] saqlab boʻlmadi: %s", exc)
        return 0
    _cache.pop(db_path, None)
    return len(rows)


def read_names(db_path: str) -> Dict[int, str]:
    """tg_user_id -> tozalangan Telegram ismi. Jadval boʻlmasa boʻsh."""
    if not db_path or not os.path.exists(db_path):
        return {}
    hit = _cache.get(db_path)
    if hit and time.monotonic() - hit[0] < _CACHE_TTL_SEC:
        return hit[1]
    try:
        conn = sqlite3.connect(db_path, timeout=3.0)
        try:
            rows = conn.execute("SELECT tg_user_id, first_name FROM staff_tg_names").fetchall()
        finally:
            conn.close()
    except Exception as exc:
        logger.debug("[STAFF_TG_NAMES] oʻqilmadi: %s", exc)
        rows = []
    names = {int(uid): str(name) for uid, name in rows if uid and name}
    _cache[db_path] = (time.monotonic(), names)
    return names


def name_for(tg_user_id: Optional[int], db_path: Optional[str] = None) -> str:
    """Xodimning saqlangan Telegram ismi yoki boʻsh satr."""
    if not tg_user_id:
        return ""
    if db_path is None:
        from src.services.core.crm.team_roster import DEFAULT_DB_PATH

        db_path = DEFAULT_DB_PATH
    try:
        return read_names(db_path).get(int(tg_user_id), "")
    except (TypeError, ValueError):
        return ""


def sender_display_name(sender: Any) -> str:
    """Telethon/aiogram yuboruvchisidan Telegram ismi (first_name, boʻlmasa title)."""
    if sender is None:
        return ""
    return str(getattr(sender, "first_name", None) or getattr(sender, "title", None) or "")


def remember_staff_names(pairs: Iterable[Tuple[Optional[int], Optional[str]]], db_path: Optional[str] = None) -> int:
    """Guruhda koʻrilgan yuboruvchilardan faqat jamoa aʼzolarining ismini saqlaydi."""
    from src.services.core.crm.team_roster import DEFAULT_DB_PATH, get_active_staff

    db_path = db_path or DEFAULT_DB_PATH
    staff_ids = {int(m.tg_user_id) for m in get_active_staff(include_owner=True, db_path=db_path) if m.tg_user_id}
    return record_names(((uid, raw) for uid, raw in pairs if uid and int(uid) in staff_ids), db_path)


async def refresh_from_client(client: Any, db_path: Optional[str] = None) -> int:
    """Jamoa roʻyxatidagi har bir xodimning Telegram ismini soʻrab saqlaydi."""
    from src.services.core.crm.team_roster import DEFAULT_DB_PATH, get_active_staff

    db_path = db_path or DEFAULT_DB_PATH
    get_entity = getattr(client, "get_entity", None)
    if not callable(get_entity):
        return 0
    pairs = []
    for member in get_active_staff(include_owner=True, db_path=db_path):
        if not member.tg_user_id:
            continue
        try:
            entity = await get_entity(int(member.tg_user_id))
        except Exception as exc:
            logger.debug("[STAFF_TG_NAMES] %s olinmadi: %s", member.slug, exc)
            continue
        pairs.append((member.tg_user_id, sender_display_name(entity)))
    saved = record_names(pairs, db_path)
    logger.info("[STAFF_TG_NAMES] %s ta xodim ismi yangilandi", saved)
    return saved


_SENDER_ID_RE = re.compile(r"\s*\[id=\d+\]\s*$")


def name_from_mcp_sender(raw: Any) -> str:
    """MCP yozuvidagi "Ism Familiya [id=123]" dan ism qismini ajratadi."""
    if not isinstance(raw, str):
        return ""
    return _SENDER_ID_RE.sub("", raw).strip()


# --- Xodim oʻzi soʻragan murojaat ismi ------------------------------------------------
# Egasi (2026-12-16): "kimdir manga bunday ism bilan murojaat qil desa xotirasiga yozib
# qoʻysin va shunday gaplashsin". Bu ism Telegram ismidan ustun turadi.

_PREF_TABLE = (
    "CREATE TABLE IF NOT EXISTS staff_preferred_names ("
    "tg_user_id INTEGER PRIMARY KEY, name TEXT NOT NULL, said_text TEXT, set_at TEXT NOT NULL)"
)
_pref_cache: Dict[str, Tuple[float, Dict[int, str]]] = {}


def clean_preferred_name(raw: Optional[str]) -> str:
    """Xodim aytgan ism: qoʻshtirnoq, emoji va belgilarsiz, koʻpi bilan 3 soʻz."""
    words = []
    for word in unicodedata.normalize("NFC", str(raw or "")).split():
        kept = "".join(ch for ch in word if unicodedata.category(ch).startswith("L") or ch in _APOSTROPHES + "-")
        kept = kept.strip(_APOSTROPHES + "-")
        if kept:
            words.append(kept)
    name = " ".join(words[:3])
    if sum(ch.isalpha() for ch in name) < 2 or len(name) > 40:
        return ""
    return name


def record_preferred(tg_user_id: Optional[int], name: str, db_path: str, said_text: str = "") -> bool:
    if not tg_user_id or not name or not db_path:
        return False
    try:
        folder = os.path.dirname(db_path)
        if folder:
            os.makedirs(folder, exist_ok=True)
        conn = sqlite3.connect(db_path, timeout=3.0)
        try:
            conn.execute(_PREF_TABLE)
            conn.execute(
                "INSERT INTO staff_preferred_names (tg_user_id, name, said_text, set_at) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(tg_user_id) DO UPDATE SET name=excluded.name, said_text=excluded.said_text, "
                "set_at=excluded.set_at",
                (int(tg_user_id), name, said_text[:300], datetime.now(timezone.utc).isoformat()),
            )
            conn.commit()
        finally:
            conn.close()
    except Exception as exc:
        logger.warning("[STAFF_TG_NAMES] soʻralgan ism saqlanmadi: %s", exc)
        return False
    _pref_cache.pop(db_path, None)
    return True


def read_preferred(db_path: str) -> Dict[int, str]:
    if not db_path or not os.path.exists(db_path):
        return {}
    hit = _pref_cache.get(db_path)
    if hit and time.monotonic() - hit[0] < _CACHE_TTL_SEC:
        return hit[1]
    try:
        conn = sqlite3.connect(db_path, timeout=3.0)
        try:
            rows = conn.execute("SELECT tg_user_id, name FROM staff_preferred_names").fetchall()
        finally:
            conn.close()
    except Exception as exc:
        logger.debug("[STAFF_TG_NAMES] soʻralgan ismlar oʻqilmadi: %s", exc)
        rows = []
    names = {int(uid): str(name) for uid, name in rows if uid and name}
    _pref_cache[db_path] = (time.monotonic(), names)
    return names


_CALL_ME_PATTERNS = (
    re.compile(r"(?i)\b(?:menga|meni|manga|mani)\s+(?P<n>.{2,40}?)\s+deb\s+"
               r"(?:murojaat|chaqir|ata|yoz|gapir|ayt)"),
    re.compile(r"(?i)(?:называй|зови)\s+меня\s+(?P<n>[^\s,.!?]{2,30})"),
    re.compile(r"(?i)обращайся\s+ко\s+мне\s+(?:как\s+)?(?P<n>[^\s,.!?]{2,30})"),
    re.compile(r"(?i)\bcall\s+me\s+(?P<n>[^\s,.!?]{2,30})"),
)


def parse_call_me(text: Optional[str]) -> str:
    """"Menga Aziza opa deb murojaat qiling" -> "Aziza opa". Topilmasa boʻsh satr."""
    for pattern in _CALL_ME_PATTERNS:
        match = pattern.search(str(text or ""))
        if match:
            name = clean_preferred_name(match.group("n"))
            if name:
                return name
    return ""
