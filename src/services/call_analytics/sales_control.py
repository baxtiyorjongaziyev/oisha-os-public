"""Soatlik "Sotuv nazorati" hisoboti uchun qoʻshimcha hisoblar.

1. Qayta qoʻngʻiroqlar (Moizvonki): bir raqamga bir necha marta qoʻngʻiroq qilinsa, raqam
   bitta mijoz sifatida sanaladi. Kechroq javob bergan mijoz "javobsiz" roʻyxatidan chiqadi.
2. amoCRM natijalari (Sotuv voronkasi 11162698, "Sotuvchi" maydoni boʻyicha):
   bugun "Uchrashuvga kelishuv" ga oʻtgan va yutilgan (142) sdelkalar, bugungi yangi lidlarga
   birinchi aloqa tezligi va hali aloqa qilinmagan lidlar.

amoCRM oʻqish faqat mavjud access token bilan, refresh qilinmaydi (asosiy servis bilan
refresh token poygasi boʻlmasligi uchun). Xato boʻlsa natija ``None``: hisobot
"tekshirilmagan" deb yozadi, soxta raqam chiqmaydi.
"""
from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Tuple

from src.services.core.crm.anonymous_call_artifact import is_anonymous_call_artifact
from src.private_identity import private_int, real_text

logger = logging.getLogger(__name__)

PIPELINE_ID = 11162698
ST_NEW = 89067962
ST_MEETING_AGREED = 87609526
STATUS_WON = 142
SELLER_FIELD_ID = 1559389
BOT_USER_ID = private_int("staff.tetamura.amocrm_id")
FIRST_CONTACT_MIN = 15
# Birinchi aloqa = haqiqiy qoʻngʻiroq yoki xabar. Bosqich oʻzgarishi aloqa emas.
TOUCH_TYPES = ("outgoing_call", "outgoing_chat_message")
EVENT_TYPES = (*TOUCH_TYPES, "lead_status_changed")
TOKEN_FILE = "data/amocrm_token.json"
UNASSIGNED = "_"


def _int(v: Any) -> int:
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


def norm_phone(raw: Any) -> str:
    return "".join(ch for ch in str(raw or "") if ch.isdigit())[-9:]


def _answered(call: Dict[str, Any]) -> bool:
    return str(call.get("answered")) in {"1", "True", "true"}


# --- 1. Qayta qoʻngʻiroqlar -----------------------------------------------------------------

@dataclass
class PhoneSummary:
    clients: int = 0          # turli raqamlar soni
    reached: int = 0          # bugun kamida bir marta gaplashilgan raqamlar
    recovered: int = 0        # avval javob bermagan, keyin gaplashilgan raqamlar
    pending: List[Dict[str, Any]] = field(default_factory=list)  # hali gaplashilmagan raqamlar


def phone_summary(seller_calls: Iterable[Dict[str, Any]], all_calls: Iterable[Dict[str, Any]] = ()) -> PhoneSummary:
    """Sotuvchining bugungi qoʻngʻiroqlarini raqam boʻyicha jamlaydi.

    ``all_calls`` - butun jamoa qoʻngʻiroqlari: mijoz bilan boshqa sotuvchi gaplashgan boʻlsa,
    raqam "kutilmoqda" roʻyxatiga tushmaydi.
    """
    mine = sorted(seller_calls, key=lambda c: _int(c.get("start_time")))
    team_reached = {norm_phone(c.get("client_number")) for c in all_calls if _answered(c)}
    by_phone: Dict[str, List[Dict[str, Any]]] = {}
    for c in mine:
        phone = norm_phone(c.get("client_number"))
        if phone:
            by_phone.setdefault(phone, []).append(c)
    out = PhoneSummary(clients=len(by_phone))
    for phone, calls in by_phone.items():
        answered_idx = [i for i, c in enumerate(calls) if _answered(c)]
        if answered_idx:
            out.reached += 1
            out.recovered += int(answered_idx[0] > 0)
        elif phone in team_reached:
            out.reached += 1  # jamoadoshi gaplashgan
        else:
            last = calls[-1]
            out.pending.append({
                "phone": phone,
                "name": last.get("client_name") or last.get("client_number") or phone,
                "attempts": len(calls),
                "incoming": any(_int(c.get("direction")) == 0 for c in calls),
                "last_ts": _int(last.get("start_time")),
            })
    out.pending.sort(key=lambda p: (not p["incoming"], -p["last_ts"]))
    return out


# --- 2. amoCRM natijalari -------------------------------------------------------------------

@dataclass
class SellerCrm:
    meetings: int = 0
    sales: int = 0
    new_leads: int = 0
    fast: int = 0  # 15 daqiqada aloqa qilinganlar
    fresh: int = 0  # 15 daqiqalik muddati hali tugamagan, aloqasiz lidlar
    touch_minutes: List[float] = field(default_factory=list)
    waiting: List[Tuple[int, str, int]] = field(default_factory=list)  # (lead_id, nomi, kutgan daqiqa)
    won: List[Tuple[int, str]] = field(default_factory=list)  # bugun yutilgan (lead_id, nomi)

    @property
    def due(self) -> int:
        """15 daqiqa muddati oʻtgan lidlar (ulush maxraji)."""
        return self.new_leads - self.fresh

    @property
    def avg_touch(self) -> Optional[float]:
        return sum(self.touch_minutes) / len(self.touch_minutes) if self.touch_minutes else None


def seller_slug(lead: Dict[str, Any]) -> str:
    """"Sotuvchi" maydoni -> email boshidagi slug (sigmona, tetamura, omeganzerin)."""
    for f in lead.get("custom_fields_values") or []:
        if _int(f.get("field_id")) == SELLER_FIELD_ID:
            vals = f.get("values") or []
            raw = str(vals[0].get("value") if vals else "").strip().lower()
            if raw == real_text("sigmon"):
                return real_text("sigmona")
            return raw or UNASSIGNED
    return UNASSIGNED


def _status_after(ev: Dict[str, Any]) -> Tuple[int, int]:
    for item in ev.get("value_after") or []:
        st = (item or {}).get("lead_status") or {}
        if st:
            return _int(st.get("id")), _int(st.get("pipeline_id"))
    return 0, 0


def is_real_lead(lead: Dict[str, Any]) -> bool:
    return (bool(_int(lead.get("id"))) and "synthetic test" not in str(lead.get("name") or "").lower()
            and not is_anonymous_call_artifact(lead))


def _is_touch(ev: Dict[str, Any]) -> bool:
    """Qoʻngʻiroq har doim odamniki (Moizvonki). Xabar: tizim (0) va bot yozgani hisob emas.

    Eslatma: sotuvchilar ham umumiy (BOT_USER_ID) userda ishlaydi, shuning uchun bu user qoʻngʻiroqlari hisoblanadi.
    """
    if ev.get("type") == "outgoing_call":
        return True
    return ev.get("type") == "outgoing_chat_message" and _int(ev.get("created_by")) not in (0, BOT_USER_ID)


def work_minutes(start_ts: int, end_ts: int) -> float:
    from src.services.core.marketing.seller_metrics import TZ, business_minutes

    return business_minutes(datetime.fromtimestamp(start_ts, TZ), datetime.fromtimestamp(end_ts, TZ))


def crm_outcomes(
    events: Iterable[Dict[str, Any]],
    leads_by_id: Dict[int, Dict[str, Any]],
    new_leads: Iterable[Dict[str, Any]],
    now_ts: int,
) -> Dict[str, SellerCrm]:
    """Bugungi eventlar va lidlardan sotuvchi kesimidagi natija."""
    events = list(events)
    out: Dict[str, SellerCrm] = {}
    meetings: Dict[str, set] = {}
    sales: Dict[str, set] = {}
    touches: Dict[int, List[int]] = {}
    for ev in events:
        lid = _int(ev.get("entity_id"))
        if not lid:
            continue
        if _is_touch(ev):
            touches.setdefault(lid, []).append(_int(ev.get("created_at")))
        if ev.get("type") != "lead_status_changed":
            continue
        status, pipeline = _status_after(ev)
        lead = leads_by_id.get(lid)
        if lead is None or not is_real_lead(lead):
            continue
        slug = seller_slug(lead)
        if status == ST_MEETING_AGREED:
            meetings.setdefault(slug, set()).add(lid)
        elif status == STATUS_WON and (pipeline or _int(lead.get("pipeline_id"))) == PIPELINE_ID:
            sales.setdefault(slug, set()).add(lid)
    for slug, ids in meetings.items():
        out.setdefault(slug, SellerCrm()).meetings = len(ids)
    for slug, ids in sales.items():
        row = out.setdefault(slug, SellerCrm())
        row.sales = len(ids)
        row.won = sorted((lid, str(leads_by_id[lid].get("name") or f"#{lid}")) for lid in ids)
    for lead in new_leads:
        lid, created = _int(lead.get("id")), _int(lead.get("created_at"))
        if not lid or not created or not is_real_lead(lead):
            continue
        row = out.setdefault(seller_slug(lead), SellerCrm())
        row.new_leads += 1
        after = [t for t in touches.get(lid, []) if t >= created]
        if after:
            mins = work_minutes(created, min(after))
            row.touch_minutes.append(mins)
            row.fast += int(mins <= FIRST_CONTACT_MIN)
        else:
            waited = work_minutes(created, now_ts)
            if waited <= FIRST_CONTACT_MIN:
                row.fresh += 1
            elif _int(lead.get("status_id")) == ST_NEW:
                row.waiting.append((lid, str(lead.get("name") or f"#{lid}"), int(waited)))
    for row in out.values():
        row.waiting.sort(key=lambda w: -w[2])
    return out


# --- amoCRM oʻqish (sinxron, refreshsiz) ----------------------------------------------------

def amo_session() -> Any:
    """amoCRM soʻrov chegarasida (429, butun hisob uchun umumiy) kutib qayta uradigan ulanish.

    429 da soʻrov bajarilmagan, shuning uchun yozishni ham qaytarish xavfsiz. 5xx qaytarilmaydi.
    """
    import requests
    from requests.adapters import HTTPAdapter
    from urllib3.util.retry import Retry

    session = requests.Session()
    session.mount("https://", HTTPAdapter(max_retries=Retry(
        total=4, connect=0, read=0, backoff_factor=1, status_forcelist=[429], allowed_methods=None,
        raise_on_status=False, respect_retry_after_header=False)))  # aks holda 503 + Retry-After ham qaytariladi
    return session


def _get_paged(
    session: Any, base: str, path: str, params: List[Tuple[str, Any]], key: str,
    max_pages: int = 20, *, strict: bool = False,
) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    for page in range(1, max_pages + 1):
        resp = session.get(f"{base}{path}", params=[*params, ("page", page)], timeout=30)
        if resp.status_code == 204:
            if strict and page > 1:
                raise RuntimeError(f"amoCRM {path} missing advertised page {page}")
            return items
        resp.raise_for_status()
        payload = resp.json()
        if strict and (resp.status_code != 200 or not isinstance(payload.get("_embedded", {}).get(key), list)):
            raise RuntimeError(f"amoCRM {path} incomplete")
        items.extend(payload.get("_embedded", {}).get(key, []) or [])
        if not payload.get("_links", {}).get("next"):
            return items
    raise RuntimeError(f"amoCRM {path} truncated")


def read_access_token(token_file: str = TOKEN_FILE) -> Optional[str]:
    """Faqat oʻqish: env uzoq muddatli token, boʻlmasa DB/fayldagi eng yangi, muddati oʻtmagan token.

    AmoCRMSync ishlatilmaydi: u eski fayl tokenini umumiy DB ga yozib, asosiy servisning
    yangilangan tokenini bosib ketishi mumkin.
    """
    env = (os.environ.get("AMOCRM_ACCESS_TOKEN") or "").strip()
    if env:
        return env
    candidates = []
    try:
        from src.services.core.crm.amocrm.token_store import load_token_from_db, pick_freshest

        candidates.append(load_token_from_db())
    except Exception:  # noqa: BLE001
        pick_freshest = None
    try:
        with open(token_file, encoding="utf-8") as fh:
            candidates.append(json.load(fh))
    except (OSError, ValueError):
        pass
    candidates = [c for c in candidates if isinstance(c, dict) and c.get("access_token")]
    if not candidates:
        return None
    best = pick_freshest(*candidates) if pick_freshest else candidates[0]
    expires = _int(best.get("expires_at"))
    if expires and expires < time.time() + 60:
        return None
    return str(best["access_token"])


def _base_url() -> str:
    sub = (os.environ.get("AMOCRM_SUBDOMAIN") or "jonbranding").strip()
    return f"https://{sub}.amocrm.ru"


def fetch_crm_outcomes(start_ts: int, end_ts: int, token: Optional[str] = None, session: Any = None, base: Optional[str] = None) -> Optional[Dict[str, SellerCrm]]:
    """amoCRMdan bugungi natijalar. Har qanday xatoda ``None``."""
    try:
        token = token or read_access_token()
        if not token:
            logger.warning("[SALES-CONTROL] amoCRM access token yoʻq yoki muddati oʻtgan")
            return None
        session = session or amo_session()
        session.headers.update({"Authorization": f"Bearer {token}"})
        base = base or _base_url()
        events = _get_paged(session, base, "/api/v4/events", [
            ("limit", 100), ("filter[entity]", "lead"),
            ("filter[created_at][from]", start_ts), ("filter[created_at][to]", end_ts),
            *[(f"filter[type][{i}]", t) for i, t in enumerate(EVENT_TYPES)],
        ], "events", max_pages=40)
        new_leads = _get_paged(session, base, "/api/v4/leads", [
            ("limit", 250), ("filter[pipeline_id]", PIPELINE_ID),
            ("filter[created_at][from]", start_ts), ("filter[created_at][to]", end_ts),
        ], "leads", max_pages=10)
        leads_by_id = {_int(ld.get("id")): ld for ld in new_leads}
        wanted = sorted({
            _int(ev.get("entity_id")) for ev in events
            if ev.get("type") == "lead_status_changed" and _status_after(ev)[0] in (ST_MEETING_AGREED, STATUS_WON)
        } - set(leads_by_id))
        for i in range(0, len(wanted), 50):
            chunk = wanted[i:i + 50]
            for ld in _get_paged(session, base, "/api/v4/leads", [("limit", 250), *[("filter[id][]", x) for x in chunk]], "leads", max_pages=2):
                leads_by_id[_int(ld.get("id"))] = ld
        return crm_outcomes(events, leads_by_id, new_leads, end_ts)
    except Exception as exc:  # noqa: BLE001 - hisobot yiqilmasligi kerak
        logger.warning("[SALES-CONTROL] amoCRM oʻqilmadi: %s", type(exc).__name__)
        return None
