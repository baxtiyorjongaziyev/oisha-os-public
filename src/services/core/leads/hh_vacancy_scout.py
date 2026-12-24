"""hh.uz dan dizayner/marketolog qidirayotgan kompaniyalarni topish.

Gʻoya: hozir dizayner, SMM yoki marketolog qidirayotgan kompaniya oʻsmoqda va
marketingga pul ajratmoqda — Jon Branding uchun issiq mijoz. Bu modul oxirgi
kungi vakansiyalarni hh API dan oʻqiydi va egasiga kompaniyalar roʻyxatini
tayyorlaydi. Hech kimga xabar yubormaydi; aloqa qilishni egasi oʻzi hal qiladi.

hh 2026-aprelidan anonim `/vacancies` ni yopgan (403), shuning uchun
tasdiqlangan ilova tokeni kerak: `HH_APP_TOKEN` (dev.hh.ru dagi ilova,
ish beruvchi akkaunti orqali). Token boʻlmasa modul hech narsa qilmaydi.
"""
from __future__ import annotations

import html
import logging
import os
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional

import httpx

logger = logging.getLogger("HHVacancyScout")

HH_API_URL = "https://api.hh.ru/vacancies"
UZBEKISTAN_AREA_ID = "97"
DEFAULT_QUERY = (
    "NAME:(дизайнер OR designer OR dizayner OR SMM OR маркетолог OR marketolog"
    " OR \"бренд-менеджер\" OR \"brand manager\")"
)
# Raqobatchi agentliklar va kadr agentliklari — mijoz emas.
EXCLUDE_WORDS = ("jon branding", "кадровое агентство", "recruiting", "рекрутинг")


@dataclass
class EmployerLead:
    name: str
    hh_url: str
    vacancies: List[Dict[str, str]] = field(default_factory=list)


def hh_token() -> str:
    return os.getenv("HH_APP_TOKEN", "").strip()


def is_enabled() -> bool:
    flag = os.getenv("ENABLE_HH_SCOUT", "").strip().lower()
    return flag in {"1", "true", "yes", "on"} and bool(hh_token())


def _headers(token: str) -> Dict[str, str]:
    agent = os.getenv("HH_USER_AGENT", "").strip() or "OishaOS/1.0"
    return {"Authorization": f"Bearer {token}", "HH-User-Agent": agent}


async def fetch_vacancies(
    *,
    token: Optional[str] = None,
    query: str = DEFAULT_QUERY,
    period_days: int = 1,
    client: Optional[httpx.AsyncClient] = None,
) -> Optional[List[Dict[str, Any]]]:
    """Oxirgi `period_days` kundagi vakansiyalar (eng koʻpi 200 ta); xatoda None."""
    token = token or hh_token()
    if not token:
        return None
    own = client is None
    client = client or httpx.AsyncClient(timeout=20)
    items: List[Dict[str, Any]] = []
    try:
        for page in range(2):
            params = {
                "text": query,
                "area": UZBEKISTAN_AREA_ID,
                "period": period_days,
                "per_page": 100,
                "page": page,
            }
            resp = await client.get(HH_API_URL, params=params, headers=_headers(token))
            if resp.status_code != 200:
                logger.warning("[HH-SCOUT] hh API %s: %s", resp.status_code, resp.text[:200])
                return None
            data = resp.json()
            items.extend(data.get("items") or [])
            if page + 1 >= int(data.get("pages") or 0):
                break
    except httpx.HTTPError as exc:
        logger.warning("[HH-SCOUT] hh API soʻrovi xato: %s", exc)
        return None
    finally:
        if own:
            await client.aclose()
    return items


def group_by_employer(items: Iterable[Dict[str, Any]]) -> List[EmployerLead]:
    """Vakansiyalarni kompaniya boʻyicha birlashtiradi, keraksizlarini tashlaydi."""
    leads: Dict[str, EmployerLead] = {}
    for item in items:
        employer = item.get("employer") or {}
        name = (employer.get("name") or "").strip()
        if not name or any(word in name.lower() for word in EXCLUDE_WORDS):
            continue
        key = str(employer.get("id") or name.lower())
        lead = leads.setdefault(
            key, EmployerLead(name=name, hh_url=employer.get("alternate_url") or "")
        )
        lead.vacancies.append(
            {"title": item.get("name") or "", "url": item.get("alternate_url") or ""}
        )
    return sorted(leads.values(), key=lambda lead: (-len(lead.vacancies), lead.name))


def format_report(leads: List[EmployerLead], limit: int = 30) -> str:
    """Egasiga Telegram (HTML) xabari."""
    if not leads:
        return "🔎 <b>hh.uz</b>: bugun dizayner yoki marketolog qidirayotgan yangi kompaniya topilmadi."
    lines = [
        f"🔎 <b>hh.uz: dizayner/marketolog qidirayotgan {len(leads)} ta kompaniya</b>",
        "Bular oʻsayotgan kompaniyalar — brend taklif qilish uchun issiq mijoz.",
        "",
    ]
    for idx, lead in enumerate(leads[:limit], start=1):
        name = html.escape(lead.name)
        title = html.escape(lead.vacancies[0]["title"])
        link = lead.vacancies[0]["url"] or lead.hh_url
        extra = f" (+{len(lead.vacancies) - 1})" if len(lead.vacancies) > 1 else ""
        lines.append(f"{idx}. <b>{name}</b> — <a href=\"{html.escape(link)}\">{title}</a>{extra}")
    if len(leads) > limit:
        lines.append(f"…va yana {len(leads) - limit} ta.")
    lines += [
        "",
        "Kompaniyaning oʻz Telegram/telefoniga yozing (hh ichidan reklama yubormang).",
        "Tayyor matn: loyiha papkasidagi hh-uz-matnlar.md",
    ]
    return "\n".join(lines)


async def build_daily_report(client: Optional[httpx.AsyncClient] = None) -> Optional[str]:
    if not hh_token():
        return None
    items = await fetch_vacancies(client=client)
    if items is None:
        return None
    return format_report(group_by_employer(items))
