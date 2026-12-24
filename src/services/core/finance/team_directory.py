"""Airtable "Jamoa" jadvali — sotuvchi ismi va Telegrami uchun yagona manba.

Kodda ism roʻyxati saqlanmaydi: egasi Airtable da xodimni qoʻshsa, nomini oʻzgartirsa
yoki olib tashlasa, Oisha keyingi tekshiruvda (kesh CACHE_TTL soniya) yangisini koʻradi.
Jadval yoki ustun oʻchirilsa / nomi oʻzgarsa — TeamDirectoryError koʻtariladi,
chaqiruvchi egaga ogohlantirish yuboradi.
"""
from __future__ import annotations

import html
import time
from typing import Any, Dict, Iterable, Optional

JAMOA_TABLE = "tbloj9riNIrGT1cZI"
F_NAME = "fldpFHnQG26nrlCBu"   # Ism
F_TG = "fldRnEcOqUedLT1X6"     # Telegram
F_ROLE = "fld0MRh74WPPH1pNV"   # Mutaxassislik
SELLER_ROLES = {"Sales", "Ceo", "Business Assistent"}
CACHE_TTL = 600
MIN_KEY = 4

_cache: Dict[str, Any] = {"at": 0.0, "team": None}


class TeamDirectoryError(RuntimeError):
    """Jamoa jadvalini oʻqib boʻlmadi."""


def _handle(raw: Any) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    return text if text.startswith("@") else f"@{text}"


def _role(raw: Any) -> str:
    return str(raw.get("name") if isinstance(raw, dict) else raw or "").strip()


def parse_team(records: Iterable[Dict[str, Any]]) -> Dict[str, Dict[str, str]]:
    team: Dict[str, Dict[str, str]] = {}
    for rec in records:
        f = rec.get("fields") or {}
        name = str(f.get(F_NAME) or "").strip()
        if rec.get("id") and name:
            team[str(rec["id"])] = {"name": name, "handle": _handle(f.get(F_TG)), "role": _role(f.get(F_ROLE))}
    if not team:
        raise TeamDirectoryError("Jamoa jadvali boʻsh yoki ustunlar topilmadi")
    return team


async def load_team(force: bool = False) -> Dict[str, Dict[str, str]]:
    if not force and _cache["team"] is not None and time.monotonic() - _cache["at"] < CACHE_TTL:
        return _cache["team"]
    from src.services.core.crm.airtable_payment_sync import _airtable_list

    try:
        recs = await _airtable_list(JAMOA_TABLE, [("fields[]", F_NAME), ("fields[]", F_TG), ("fields[]", F_ROLE)])
    except Exception as exc:  # noqa: BLE001
        raise TeamDirectoryError(str(exc)) from exc
    team = parse_team(recs)
    _cache.update(at=time.monotonic(), team=team)
    return team


def seller_label(team: Dict[str, Dict[str, str]], rec_id: str) -> str:
    info = team.get(rec_id)
    if not info:
        return "Sotuvchi (Jamoa jadvalida topilmadi)"
    return html.escape(f"{info['name']} {info['handle']}".strip())


def _key(name: str) -> str:
    return (name or "").strip().lower().split()[0] if (name or "").strip() else ""


def _same(a: str, b: str) -> bool:
    a, b = a.replace("h", "x"), b.replace("h", "x")
    if a == b:
        return True
    return min(len(a), len(b)) >= MIN_KEY and (a.startswith(b) or b.startswith(a))


def eligible(team: Dict[str, Dict[str, str]]) -> Dict[str, str]:
    """Sotuv bilan shugʻullanadigan xodimlar: rec_id -> ism kaliti (teg boʻyicha qidirish uchun)."""
    return {rid: _key(i["name"]) for rid, i in team.items() if i["role"] in SELLER_ROLES}


def sellers(team: Dict[str, Dict[str, str]]) -> Dict[str, str]:
    """Izoh matnidagi ism uchun: sotuv roli va Telegrami bor (tasodifiy yozuvlar chiqib ketadi)."""
    return {rid: key for rid, key in eligible(team).items() if team[rid]["handle"]}


def find_seller(team: Dict[str, Dict[str, str]], name: str) -> Optional[str]:
    """"Sigmona" -> Sigmon Sigmayeva yozuvi. Bir nechta mos kelsa — None (taxmin qilinmaydi)."""
    q = _key(name)
    hits = [rid for rid, key in eligible(team).items() if q and key and _same(q, key)]
    return hits[0] if len(hits) == 1 else None


def name_index(team: Dict[str, Dict[str, str]]) -> Dict[str, str]:
    """Izoh uchun ism -> rec_id; ikki xodimda bir xil ism boʻlsa — u ism tashlab yuboriladi."""
    seen: Dict[str, set] = {}
    for rid, key in sellers(team).items():
        if key:
            seen.setdefault(key, set()).add(rid)
    return {k: next(iter(ids)) for k, ids in seen.items() if len(ids) == 1}
