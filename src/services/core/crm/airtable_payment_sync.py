"""Airtable kirimlari -> amoCRM bitimlari (kunlik sinxron).

Muammo (2026-12-11 tahlili): amoCRM 2026-10-20 da Airtable dan bir marta toʻldirilgan, keyin
ikki tizim ulanmagan — toʻlov Airtable ga yoziladi, amoCRM da bitim summasiz yoki
"Yopildi" holatida qoladi. Bu modul har kuni yangi kirimlarni amoCRM ga yetkazadi.

Pul boʻyicha haqiqat manbai — Airtable "Tranzaksiyalar" (egasi qarori, 2026-12-10).
Kuniga bir marta (SYNC_HOUR dan keyin):
  1. START sanasidan keyingi "Kirim" yozuvlari olinadi (sof xizmat tushumi, boj tranzitisiz).
  2. Har kirim amoCRM "Sotuv Boʻlimi" voronkasidagi lidga bogʻlanadi: avval Izoh dagi
     "amoCRM lid 12345678", topilmasa telefon (Izoh yoki Loyiha -> Mijoz) boʻyicha kontakt
     orqali — telefon boʻyicha faqat "Yopildi" (143) boʻlmagan lidlar olinadi.
     Boshqa voronkadagi yoki topilmagan kirim — egaga roʻyxatda boradi, hech narsa yozilmaydi.
  3. Lidga toʻlov izohi qoʻshiladi; summa 0 boʻlsa kirim summasi yoziladi; lid
     "Sotuv boʻldi" (142) da boʻlmasa — oʻsha voronkada 142 ga oʻtkaziladi.
  4. Bogʻlanmagan kirimlar egaga Telegram da. Har kirim bir marta (job_runs "airtable_amo_tx").

Rejim: AIRTABLE_AMO_SYNC_MODE = off | shadow (default) | live.
  shadow — amoCRM ga hech narsa yozilmaydi, egaga faqat "nima qilinardi" hisoboti boradi.
  live   — yozadi va egaga natija hisobotini yuboradi.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Tuple

from src.services.core.crm.airtable_payment_report import deliver_report, format_report
from src.services.core.crm.sales_rnp import FIN_NET, FIN_SELLER, FIN_TURI, FIN_TX_TABLE
from src.services.core.crm.stage_sla import PIPELINE_ID, _int

logger = logging.getLogger("AirtableAmoSync")

ST_WON = 142
ST_LOST = 143
SYNC_HOUR = 20
QUIET_HOUR = 23  # 23:00–07:00 tinch soatlar — amoCRM ga yozilmaydi
MAX_PAGES = 50
DEFAULT_START = "2026-12-11"
JOB_DAY = "airtable_amo_sync"
JOB_TX = "airtable_amo_tx"
MAX_TX_PER_RUN = 60
STATE_PAID = "at_amo_paid:"

TX_NAME = "fldSlthn3DOnXzvAR"
TX_DATE = "fld863axodugI2UBi"
TX_NOTE = "fldng213phC7IqPQp"
TX_PROJECT = "fldaeKPD8tJsfELh0"
PROJ_TABLE = "tblJbUobSlygSwYAI"
PROJ_CLIENT = "fldKNqaNm0fvB7jp2"
CLIENT_TABLE = "tblYeFpWhQIMmrWPZ"
CLIENT_PHONE = "fldnA5SsIgWSxaatD"

_REC_RE = re.compile(r"^rec[A-Za-z0-9]{14}$")
_LEAD_RE = re.compile(r"(?:amo\s*crm|lid|lead|sdelka|сделка)[^0-9\n]{0,15}(\d{7,9})", re.IGNORECASE)
_PHONE_RE = re.compile(r"\+?998[\s\-()]*(\d{2})[\s\-()]*(\d{3})[\s\-]*(\d{2})[\s\-]*(\d{2})(?!\d)")
_LOCAL_RE = re.compile(r"(?<![\d+])(\d{2})[\s\-()]*(\d{3})[\s\-]*(\d{2})[\s\-]*(\d{2})(?![\d])")


def get_mode() -> str:
    mode = (os.getenv("AIRTABLE_AMO_SYNC_MODE") or "shadow").strip().lower()
    return mode if mode in {"off", "shadow", "live"} else "shadow"


def start_date() -> str:
    raw = (os.getenv("AIRTABLE_AMO_SYNC_START") or DEFAULT_START).strip()
    return raw if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw) else DEFAULT_START


# --- sof funksiyalar (testlanadi) ---------------------------------------------------------

def lead_ids_in_text(text: str) -> List[int]:
    return list(dict.fromkeys(int(m) for m in _LEAD_RE.findall(text or "")))


def phone_tails(text: str, allow_local: bool = False) -> List[str]:
    """Matndagi Oʻzbekiston raqamlarining oxirgi 9 raqami (amoCRM qidiruvi shunday ishlaydi).

    allow_local — faqat telefon maydoni uchun: 998 siz 9 xonali raqam ham olinadi. Erkin
    matnda (Izoh) 998 majburiy, aks holda summalar telefon deb oʻqilishi mumkin.
    """
    tails = ["".join(m) for m in _PHONE_RE.findall(text or "")]
    if allow_local:
        tails += ["".join(m) for m in _LOCAL_RE.findall(text or "")]
    return list(dict.fromkeys(t for t in tails if len(t) == 9))


def _name(v: Any) -> str:
    return str(v.get("name") if isinstance(v, dict) else v or "")


def _ids(v: Any) -> List[str]:
    return [str(x.get("id") if isinstance(x, dict) else x) for x in (v or [])]


def tx_from_record(rec: Dict[str, Any], start: str) -> Optional[Dict[str, Any]]:
    """Airtable yozuvi (returnFieldsByFieldId) -> kirim; Kirim emas / sof 0 / eski boʻlsa None."""
    f = rec.get("fields") or {}
    date = str(f.get(TX_DATE) or "")
    net = _int(f.get(FIN_NET))
    if _name(f.get(FIN_TURI)) != "Kirim" or net <= 0 or not date or date < start:
        return None
    return {
        "id": str(rec.get("id") or ""),
        "name": str(f.get(TX_NAME) or "Kirim"),
        "date": date,
        "net": net,
        "note": str(f.get(TX_NOTE) or ""),
        "projects": [p for p in _ids(f.get(TX_PROJECT)) if _REC_RE.match(p)],
        "seller": _ids(f.get(FIN_SELLER))[:1],
    }


def choose_lead(leads: Iterable[Dict[str, Any]], allow_lost: bool = False) -> Optional[Dict[str, Any]]:
    """Faqat "Sotuv Boʻlimi" voronkasidagi lid; bir nechta boʻlsa — oxirgi yangilangani.

    allow_lost=False (telefon boʻyicha topilganda): "Yopildi" lidlar olinmaydi — eski,
    boshqa kelishuv boʻlishi mumkin. Izohda lid raqami aniq yozilgan boʻlsa — ruxsat.
    """
    cands = [ld for ld in leads if isinstance(ld, dict) and _int(ld.get("id"))
             and _int(ld.get("pipeline_id")) == PIPELINE_ID
             and (allow_lost or _int(ld.get("status_id")) != ST_LOST)]
    if not cands:
        return None
    return max(cands, key=lambda ld: _int(ld.get("updated_at")))


def plan_actions(tx: Dict[str, Any], lead: Dict[str, Any], prev_paid: int = 0) -> Dict[str, Any]:
    """prev_paid — shu lidga oldin Oisha yozgan kirimlar yigʻindisi.

    Summa faqat 0 boʻlsa yoki uni Oisha yozgan boʻlsa (= prev_paid) yangilanadi: avans +
    qoldiq qoʻshilib boradi. Sotuvchi qoʻlda yozgan summaga tegilmaydi — faqat izoh.
    """
    price = _int(lead.get("price"))
    total = prev_paid + tx["net"]
    note = (
        f"💳 Airtable kirim: {tx['name']} — {tx['net']:,} soʻm ({tx['date']}).".replace(",", " ")
        + f"\nOisha avtomatik sinxroni. Airtable yozuvi: {tx['id']}"
    )
    return {
        "lead_id": _int(lead.get("id")),
        "pipeline_id": _int(lead.get("pipeline_id")),
        "note": note,
        "price": total if price in (0, prev_paid) and total != price else None,
        "expected_price": price,
        "paid_total": total,
        "status_id": ST_WON if _int(lead.get("status_id")) != ST_WON else None,
    }


async def _airtable_list(
    table: str, params: List[Tuple[str, Any]], max_pages: int = MAX_PAGES, *, by_name: bool = False,
) -> List[Dict[str, Any]]:
    import requests
    from src import config

    key, base = config.AIRTABLE_API_KEY, config.AIRTABLE_BASE_ID
    if not key or not base:
        raise RuntimeError("Airtable sozlanmagan")
    out: List[Dict[str, Any]] = []
    offset: Optional[str] = None
    for _ in range(max_pages):
        page = [("returnFieldsByFieldId", "false" if by_name else "true"), ("pageSize", 100), *params]
        if offset:
            page.append(("offset", offset))
        resp = await asyncio.to_thread(
            requests.get, f"https://api.airtable.com/v0/{base}/{table}",
            headers={"Authorization": f"Bearer {key}"}, params=page, timeout=30,
        )
        if getattr(resp, "status_code", 0) != 200:
            raise RuntimeError(f"Airtable {table} {getattr(resp, 'status_code', '?')}: {getattr(resp, 'text', '')[:200]}")
        data = resp.json()
        if not isinstance(data.get("records"), list):
            raise RuntimeError("Incomplete Airtable page")
        out.extend(data["records"])
        offset = data.get("offset")
        if not offset:
            return out
    raise RuntimeError(f"Airtable {table}: {max_pages} sahifadan koʻp — toʻliq olinmadi")


def _by_ids_formula(ids: Iterable[str]) -> str:
    safe = [i for i in ids if _REC_RE.match(i)]
    return "OR(" + ",".join(f"RECORD_ID()='{i}'" for i in safe) + ")"


async def fetch_transactions(start: str) -> List[Dict[str, Any]]:
    fields = (TX_NAME, TX_DATE, FIN_TURI, FIN_NET, TX_NOTE, TX_PROJECT, FIN_SELLER)
    params = [("filterByFormula", f"IS_ON_OR_AFTER({{Sana}}, '{start}')")] + [("fields[]", f) for f in fields]
    recs = await _airtable_list(FIN_TX_TABLE, params)
    txs = [tx for tx in (tx_from_record(r, start) for r in recs) if tx]
    return sorted(txs, key=lambda t: (t["date"], t["id"]))


async def fetch_project_phones(project_ids: Iterable[str]) -> Dict[str, List[str]]:
    """Loyiha -> Mijoz -> telefon. Natija: loyiha id -> telefon oxirgi 9 raqami."""
    pids = sorted({p for p in project_ids if _REC_RE.match(p)})
    if not pids:
        return {}
    projects = await _airtable_list(PROJ_TABLE, [("filterByFormula", _by_ids_formula(pids)), ("fields[]", PROJ_CLIENT)])
    proj_clients = {str(p.get("id")): _ids((p.get("fields") or {}).get(PROJ_CLIENT)) for p in projects}
    cids = sorted({c for cs in proj_clients.values() for c in cs if _REC_RE.match(c)})
    if not cids:
        return {}
    clients = await _airtable_list(CLIENT_TABLE, [("filterByFormula", _by_ids_formula(cids)), ("fields[]", CLIENT_PHONE)])
    phones = {str(c.get("id")): phone_tails(str((c.get("fields") or {}).get(CLIENT_PHONE) or ""), allow_local=True) for c in clients}
    return {pid: [t for c in cs for t in phones.get(c, [])] for pid, cs in proj_clients.items()}


# --- amoCRM -------------------------------------------------------------------------------

async def _amo_get(amocrm: Any, path: str, params: List[Tuple[str, Any]]) -> Dict[str, Any]:
    from src.services.command_center.daily_closing import _amo_request_page

    resp = await _amo_request_page(amocrm, f"{amocrm.base_url}{path}", params)
    code = getattr(resp, "status_code", 0)
    if code == 204:
        return {}
    if code != 200:
        raise RuntimeError(f"amoCRM {path} -> HTTP {code}")
    data = resp.json()
    return data if isinstance(data, dict) else {}


async def _leads_by_ids(amocrm: Any, ids: Iterable[int]) -> List[Dict[str, Any]]:
    ids = [i for i in dict.fromkeys(_int(x) for x in ids) if i][:20]
    if not ids:
        return []
    data = await _amo_get(amocrm, "/api/v4/leads", [("limit", 50)] + [("filter[id][]", i) for i in ids])
    return [ld for ld in data.get("_embedded", {}).get("leads", []) if isinstance(ld, dict)]


def _contact_phones(contact: Dict[str, Any]) -> List[str]:
    out = []
    for f in contact.get("custom_fields_values") or []:
        if f.get("field_code") == "PHONE":
            out += ["".join(ch for ch in str(v.get("value") or "") if ch.isdigit()) for v in f.get("values") or []]
    return out


async def _lead_ids_by_phone(amocrm: Any, tail: str) -> List[int]:
    data = await _amo_get(amocrm, "/api/v4/contacts", [("query", tail), ("with", "leads"), ("limit", 10)])
    ids: List[int] = []
    for c in data.get("_embedded", {}).get("contacts", []):
        if not any(p.endswith(tail) for p in _contact_phones(c)):
            continue  # amoCRM query toʻliq matnli — faqat raqami rostdan mos kontakt
        ids += [_int(ld.get("id")) for ld in c.get("_embedded", {}).get("leads", []) or []]
    return ids


async def find_lead(amocrm: Any, tx: Dict[str, Any], project_phones: Dict[str, List[str]]) -> Optional[Dict[str, Any]]:
    explicit = lead_ids_in_text(tx["note"])
    if explicit:
        lead = choose_lead(await _leads_by_ids(amocrm, explicit), allow_lost=True)
        if lead:
            return lead
    tails = phone_tails(tx["note"]) + [t for p in tx["projects"] for t in project_phones.get(p, [])]
    for tail in dict.fromkeys(tails):
        lead = choose_lead(await _leads_by_ids(amocrm, await _lead_ids_by_phone(amocrm, tail)))
        if lead:
            return lead
    return None


async def _price_still(amocrm: Any, lead_id: int, expected: int) -> bool:
    """PATCH oldidan summani qayta oʻqish: sotuvchi shu orada oʻzgartirgan boʻlsa — tegilmaydi."""
    fresh = await _leads_by_ids(amocrm, [lead_id])
    return bool(fresh) and _int(fresh[0].get("price")) == expected


async def apply_actions(amocrm: Any, act: Dict[str, Any]) -> bool:
    """True — lid yangilandi (yoki faqat izoh qoʻshildi). False — hech narsa yozilmadi."""
    import requests

    headers = amocrm._get_headers()
    patch: Dict[str, Any] = {"id": act["lead_id"]}
    if act["price"] is not None:
        if await _price_still(amocrm, act["lead_id"], _int(act.get("expected_price"))):
            patch["price"] = int(act["price"])
        else:
            logger.warning("[AT→AMO] lead %s summasi oʻzgargan — summa yozilmadi", act["lead_id"])
            act["price"] = None
    if act["status_id"]:
        patch["status_id"] = act["status_id"]
        patch["pipeline_id"] = act["pipeline_id"] or PIPELINE_ID
    patched = False
    if len(patch) > 1:
        resp = await asyncio.to_thread(
            requests.patch, f"{amocrm.base_url}/api/v4/leads", headers=headers, json=[patch], timeout=30)
        if getattr(resp, "status_code", 0) != 200:
            logger.error("[AT→AMO] lead %s patch %s: %s", act["lead_id"], getattr(resp, "status_code", "?"),
                         getattr(resp, "text", "")[:200])
            return False
        patched = True
    body = [{"note_type": "common", "params": {"text": act["note"]}}]
    resp = await asyncio.to_thread(
        requests.post, f"{amocrm.base_url}/api/v4/leads/{act['lead_id']}/notes", headers=headers, json=body, timeout=30)
    if getattr(resp, "status_code", 0) == 200:
        return True
    # Summa/holat yozildi, izoh yozilmadi: qayta urinish summani ikki marta qoʻshib yuborardi
    logger.error("[AT→AMO] lead %s izoh yozilmadi (HTTP %s)", act["lead_id"], getattr(resp, "status_code", "?"))
    return patched


# --- ishga tushirish ----------------------------------------------------------------------

async def _paid_before(db: Any, lead_id: int) -> int:
    """Oʻqib boʻlmasa xato koʻtariladi — 0 deb jamini buzib yozmaslik uchun."""
    if not hasattr(db, "get_state"):
        return 0
    return _int(await db.get_state(f"{STATE_PAID}{lead_id}", 0))


async def _handle_tx(amocrm: Any, db: Any, tx: Dict[str, Any], phones: Dict[str, List[str]],
                     run_paid: Dict[int, Tuple[int, int]], mode: str) -> Optional[Dict[str, Any]]:
    """Bitta kirim. None — lid topilmadi. Xato — chaqiruvchi claim ni boʻshatadi."""
    lead = await find_lead(amocrm, tx, phones)
    if not lead:
        return None
    lid = _int(lead.get("id"))
    if lid in run_paid:  # shu ishga tushirishda bu lid allaqachon yangilangan
        lead = {**lead, "price": run_paid[lid][1], "status_id": ST_WON}
    prev = run_paid[lid][0] if lid in run_paid else await _paid_before(db, lid)
    act = plan_actions(tx, lead, prev)
    if mode == "live" and not await apply_actions(amocrm, act):
        raise RuntimeError(f"lead {lid}: amoCRM ga yozilmadi")
    if act["price"] is None:  # summa sotuvchiniki — Oisha jamini kuzatmaydi
        act["paid_total"] = prev
        run_paid[lid] = (prev, _int(lead.get("price")))
        return act
    if mode == "live" and hasattr(db, "set_state"):
        try:
            await db.set_state(f"{STATE_PAID}{lid}", act["paid_total"])
        except Exception as e:  # noqa: BLE001 — amoCRM ga yozilgan, claim saqlanadi
            logger.error("[AT→AMO] lead %s jami saqlanmadi: %s", lid, e)
    run_paid[lid] = (act["paid_total"], act["price"])
    return act


async def _process(amocrm: Any, db: Any, txs: List[Dict[str, Any]], mode: str) -> Tuple[list, list]:
    phones = await fetch_project_phones(p for tx in txs for p in tx["projects"])
    done: List[Tuple[Dict[str, Any], Dict[str, Any]]] = []
    unmatched: List[Dict[str, Any]] = []
    run_paid: Dict[int, Tuple[int, int]] = {}  # lid -> (Oisha yozgan jami, joriy summa)
    handled = 0
    for tx in txs:
        if handled >= MAX_TX_PER_RUN:
            break  # qolganlari ertaga
        job_key = tx["id"] if mode == "live" else f"shadow:{tx['id']}"
        if not await db.claim_job_run(JOB_TX, job_key):
            continue  # bu kirim avval ishlangan (yoki shadow da koʻrsatilgan)
        handled += 1
        try:
            act = await _handle_tx(amocrm, db, tx, phones, run_paid, mode)
        except Exception as e:  # noqa: BLE001 — keyingi kun qayta urinadi
            logger.warning("[AT→AMO] %s ishlanmadi: %s", tx["id"], e)
            await db.release_job_run(JOB_TX, job_key)
            continue
        if act is None:
            unmatched.append(tx)
            await db.release_job_run(JOB_TX, job_key)  # Izoh toʻldirilsa ertaga qayta tekshiriladi
            continue
        done.append((tx, act))
    return done, unmatched


async def run_payment_sync(amocrm: Any, db: Any, bot: Any, now: datetime,
                           mode: Optional[str] = None, force: bool = False) -> Dict[str, Any]:
    mode = mode or get_mode()
    result: Dict[str, Any] = {"mode": mode, "done": 0, "unmatched": 0, "sent": 0}
    if mode == "off" or (not force and not SYNC_HOUR <= now.hour < QUIET_HOUR):
        return result
    if db is None or not hasattr(db, "claim_job_run"):
        from src.database import Database

        db = Database()
    day = now.strftime("%Y-%m-%d")
    if not force and not await db.claim_job_run(JOB_DAY, day):
        return result
    try:
        txs = await fetch_transactions(start_date())
        done, unmatched = await _process(amocrm, db, txs, mode)
    except Exception:
        if not force:
            await db.release_job_run(JOB_DAY, day)
        raise
    result.update(done=len(done), unmatched=len(unmatched))
    text = format_report(done, unmatched, mode, getattr(amocrm, "subdomain", None) or "jonbranding")
    result["text"] = text
    if not (done or unmatched):
        return result
    if await deliver_report(bot, text):
        result["sent"] = 1
    elif mode != "live":  # shadow da hisobot — yagona natija: ertaga qayta koʻrsatilsin
        for tx, _ in done:
            await db.release_job_run(JOB_TX, f"shadow:{tx['id']}")
    return result
