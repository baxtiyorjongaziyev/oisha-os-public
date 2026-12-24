"""Xodimga koʻrinadigan matnda qanday murojaat qilinadi.

Tartib (egasi, 2026-12-16):
1. Xodim Oishaga "menga X deb murojaat qil" degan boʻlsa — X (bazada saqlanadi).
2. Oldindan saqlangan ism: Tetamuraga "Tetamurabonu" (x harfli shakl hech qayerda yozilmaydi),
   Omeganzeringa toʻliq "Omeganzerin" (qisqartma ism emas), Sigmonaga "Sigmon".
3. Xodimning Telegramʼdagi ismi (oʻzi oʻzgartirsa, Oisha ham avtomatik oʻzgaradi).
4. Jamoa roʻyxatidagi ismning birinchi soʻzi.

Bu faqat odam oʻqiydigan matn uchun. amoCRM teg/maydon qiymati, slug, email va
kirib kelgan matnni tanish uchun aliaslar "Tetamura" boʻlib qoladi (moslash buzilmasin).
"""
from __future__ import annotations

import logging
from typing import Any, Dict, Optional
from src.private_identity import real_text

logger = logging.getLogger(__name__)

# Xodim oʻzi boshqa ism soʻramaguncha shu ism ishlatiladi (Telegram ismidan ustun).
# Egasi (2026-12-16): Omeganzeringa hech qaysi bot qisqartma ism bilan murojaat qilmasin.
ADDRESS_NAMES: Dict[str, str] = {real_text("tetamura"): real_text("Tetamurabonu"), real_text("omeganzerin"): real_text("Omeganzerin"),
                                real_text("sigmona"): real_text("Sigmon")}

# Slug yoʻq joylarda ism boʻyicha ham topiladi (kichik harfda).
_NAME_TO_SLUG: Dict[str, str] = {
    real_text("tetamura"): real_text("tetamura"),
    real_text("tetanura"): real_text("tetamura"),
    real_text("tetamura tetaborova"): real_text("tetamura"),
    real_text("omeganzerin"): real_text("omeganzerin"),
    real_text("omegan"): real_text("omeganzerin"),
    real_text("sigmon"): real_text("sigmona"),
    real_text("sigmona sigmayeva"): real_text("sigmona"),
    real_text("sigmon sigmayeva"): real_text("sigmona"),
}


def _slug_key(value: Any) -> str:
    key = str(value or "").strip().lower()
    return _NAME_TO_SLUG.get(key, key)


def _db_path() -> str:
    from src.services.core.crm.team_roster import DEFAULT_DB_PATH

    return DEFAULT_DB_PATH


def _learned_name(tg_user_id: Any, db_path: Optional[str] = None) -> tuple[str, str]:
    """(xodim soʻragan ism, Telegram ismi) — topilmasa boʻsh satrlar."""
    try:
        uid = int(tg_user_id or 0)
    except (TypeError, ValueError):
        return "", ""
    if not uid:
        return "", ""
    try:
        from src.services.core.crm.staff_tg_names import read_names, read_preferred

        path = db_path or _db_path()
        return read_preferred(path).get(uid, ""), read_names(path).get(uid, "")
    except Exception:
        logger.debug("[STAFF_ADDRESS] ism oʻqilmadi", exc_info=True)
        return "", ""


def _resolve(slug: str, tg_user_id: Any, fallback: str, db_path: Optional[str] = None) -> str:
    preferred, tg_name = _learned_name(tg_user_id, db_path)
    if preferred:
        return preferred
    key = _slug_key(slug)
    if key in ADDRESS_NAMES:
        return ADDRESS_NAMES[key]
    return tg_name or fallback


def _tg_id_for_slug(slug: Optional[str]) -> Optional[int]:
    if not slug:
        return None
    try:
        from src.services.core.crm.team_roster import find_staff

        member = find_staff(slug)
        return member.tg_user_id if member else None
    except Exception:
        logger.debug("[STAFF_ADDRESS] xodim topilmadi", exc_info=True)
        return None


def address_name(slug: Optional[str], fallback: str = "") -> str:
    """`slug` (yoki ism) uchun murojaat ismi; hech narsa topilmasa `fallback`."""
    key = _slug_key(slug)
    tg_id = _tg_id_for_slug(key) if key else None
    return _resolve(key, tg_id, fallback or (slug or ""))


def address_name_of(member: Any, fallback: str = "") -> str:
    """StaffMember, Manager yoki dict (`slug`/`key`/`name`/`tg_user_id`/`user_id`) uchun murojaat ismi."""
    if member is None:
        return fallback
    get = member.get if isinstance(member, dict) else (lambda k, d=None: getattr(member, k, d))
    slug = get("slug") or get("key")
    full = str(get("name") or "").strip()
    first = full.split()[0] if full else ""
    tg_id = get("tg_user_id") or get("user_id")
    key = _slug_key(slug) if slug else ""
    if not key:
        for candidate in (full, first):
            if _slug_key(candidate) in ADDRESS_NAMES:
                key = _slug_key(candidate)
                break
    if not tg_id and key:
        tg_id = _tg_id_for_slug(key)
    return _resolve(key, tg_id, first or fallback or str(slug or ""))
