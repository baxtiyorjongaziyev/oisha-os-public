"""Boshqaruv paneli — boʻlimlar (Moliya, Sotuv, Marketing, Mijoz) va asoschi uchun oylik raqamlar.

Kuniga bir marta (PANEL_HOUR dan keyin):
  * Airtable "Boshqaruv paneli" jadvaliga har koʻrsatkich qatori (upsert): joriy oy, oldingi oy,
    oʻzgarish, manba, holat. Interface sahifalari shu jadvalni boʻlim boʻyicha filtrlaydi.
  * Asoschiga Telegramʼda qisqa xulosa.

Qoida: raqam toʻqilmaydi. Maʼlumot yetishmasa qiymat boʻsh, holat "Maʼlumot yoʻq" va sabab
yoziladi; bunday qatorlar "Tuzatish kerak" roʻyxatiga ham chiqadi.

Moliya yozuvlari faqat oʻqiladi. Yozish faqat panel jadvaliga.
Rejim: OWNER_PANEL_MODE = off | live (default live — xabar faqat asoschiga ketadi).
"""
from __future__ import annotations

import asyncio
import logging
import os
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

from src.services.core.crm import sales_rnp
from src.services.core.crm.stage_sla import (
    PIPELINE_ID,
    SELLER_NAMES,
    ST_MEETING_AGREED,
    ST_MEETING_DONE,
    ST_PROPOSAL,
    ST_TALK,
    _field_value,
    _int,
)
from src.services.core.crm.staff_address import address_name
from src.services.core.owner_panel_metrics import (
    ACC,
    ACC_ACTIVE,
    ACC_BAL,
    ACC_CHECK,
    ACC_NAME,
    LEAD_SOURCE_FIELD,
    MEETING_PLUS,
    MISSING,
    OK,
    PRJ,
    PRJ_CLIENT,
    PRJ_LEFT,
    PRJ_PAID,
    PRJ_STAGE,
    PRJ_START,
    QUALIFIED,
    SRC_AMO,
    SRC_AT,
    ST_WON,
    STOPPED,
    TX,
    TX_CAC,
    TX_CLIENT_CHANNEL,
    TX_MONTH,
    TX_PAID_ADS,
    TX_PNL_EXP,
    TX_PNL_REV,
    TX_PROJECT,
    TX_SELLER,
    TX_SERVICE,
    TX_TURI,
    _avg,
    _days_in_month,
    _div,
    _ids,
    _name,
    _num,
    _pct,
    cash,
    change,
    clients_by_month,
    crm_by_month,
    finance_by_month,
    fix_list,
    metric,
    prev_month,
    receivables,
)
from src.services.core.owner_panel_views import (
    _fmt,
    airtable_rows,
    build_metrics,
    format_founder,
)

logger = logging.getLogger("OwnerPanel")

PANEL_HOUR = 20
PANEL_TABLE = os.getenv("OWNER_PANEL_TABLE") or "Boshqaruv paneli"


def get_mode() -> str:
    m = (os.getenv("OWNER_PANEL_MODE") or "live").strip().lower()
    return m if m in {"off", "live"} else "live"


# --- maʼlumot olish -----------------------------------------------------------------------

async def _at_list(table: str, fields: List[str], formula: Optional[str] = None, pages: int = 30) -> List[Dict[str, Any]]:
    import requests

    from src import config

    key, base = config.AIRTABLE_API_KEY, config.AIRTABLE_BASE_ID
    if not key or not base:
        raise RuntimeError("Airtable sozlanmagan")
    out: List[Dict[str, Any]] = []
    offset: Optional[str] = None
    for _ in range(pages):
        params: List[Tuple[str, Any]] = [("returnFieldsByFieldId", "true"), ("pageSize", 100)] + [("fields[]", f) for f in fields]
        if formula:
            params.append(("filterByFormula", formula))
        if offset:
            params.append(("offset", offset))
        resp = await asyncio.to_thread(requests.get, f"https://api.airtable.com/v0/{base}/{table}",
                                       headers={"Authorization": f"Bearer {key}"}, params=params, timeout=30)
        if getattr(resp, "status_code", 0) != 200:
            raise RuntimeError(f"{table} {getattr(resp, 'status_code', '?')}: {getattr(resp, 'text', '')[:150]}")
        data = resp.json()
        out.extend(data.get("records") or [])
        offset = data.get("offset")
        if not offset:
            break
    return out


async def fetch_crm(amocrm: Any, bounds: Dict[str, Tuple[int, int]]) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    from src.services.command_center.daily_closing import _amo_get_paged

    start = min(a for a, _ in bounds.values())
    leads, ok = await _amo_get_paged(amocrm, "/api/v4/leads", [("limit", 250), ("filter[pipeline_id]", PIPELINE_ID),
                                                              ("filter[created_at][from]", start)], "leads", max_pages=40)
    if not ok:
        raise RuntimeError("leads fetch failed")
    won, ok = await _amo_get_paged(amocrm, "/api/v4/leads", [
        ("limit", 250), ("filter[statuses][0][pipeline_id]", PIPELINE_ID),
        ("filter[statuses][0][status_id]", ST_WON), ("filter[closed_at][from]", start)], "leads", max_pages=40)
    if not ok:
        raise RuntimeError("won fetch failed")
    return leads, [ld for ld in won if _int(ld.get("status_id")) == ST_WON]


def month_bounds(now: datetime) -> Dict[str, Tuple[int, int]]:
    cur_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    prev_start = (cur_start.replace(year=cur_start.year - 1, month=12) if cur_start.month == 1
                  else cur_start.replace(month=cur_start.month - 1))
    return {prev_start.strftime("%Y-%m"): (int(prev_start.timestamp()), int(cur_start.timestamp())),
            cur_start.strftime("%Y-%m"): (int(cur_start.timestamp()), 2**40)}


async def collect(amocrm: Any, now: datetime) -> Dict[str, Any]:
    month = now.strftime("%Y-%m")
    months = (month, prev_month(month))
    errors: Dict[str, str] = {}
    formula = "OR({P&L — Tegishli oy}='%s',{P&L — Tegishli oy}='%s')" % months
    tx_fields = [TX_TURI, TX_MONTH, TX_SERVICE, TX_PNL_REV, TX_PNL_EXP, TX_CAC, TX_PAID_ADS, TX_SELLER, TX_PROJECT, TX_CLIENT_CHANNEL]

    async def safe(name: str, coro: Any) -> Any:
        try:
            return await coro
        except Exception as e:  # noqa: BLE001 — har manba alohida; xato boʻlsa "maʼlumot yoʻq"
            logger.warning("[Panel] %s failed: %s", name, e)
            errors[name] = str(e)[:120]
            return None

    bounds = month_bounds(now)
    txs, prjs, accs, crm_raw = await asyncio.gather(
        safe("airtable", _at_list(TX, tx_fields, formula)),
        safe("projects", _at_list(PRJ, [PRJ_START, PRJ_CLIENT, PRJ_LEFT, PRJ_PAID, PRJ_STAGE])),
        safe("accounts", _at_list(ACC, [ACC_NAME, ACC_BAL, ACC_ACTIVE, ACC_CHECK])),
        safe("amocrm", fetch_crm(amocrm, bounds)),
    )
    fin = finance_by_month(txs or [], months)
    cli = clients_by_month(prjs or [], months)
    crm = crm_by_month(crm_raw[0], crm_raw[1], bounds) if crm_raw else None
    ms = build_metrics(month, fin, cli, crm, receivables(prjs) if prjs is not None else None,
                       cash(accs) if accs is not None else None, sales_rnp.load_targets(month), now, errors)
    return {"month": month, "metrics": ms, "fixes": fix_list(ms, fin, crm, month), "errors": errors}


async def sync_airtable(rows: List[Dict[str, Any]]) -> bool:
    import requests

    from src import config

    key, base = config.AIRTABLE_API_KEY, config.AIRTABLE_BASE_ID
    if not key or not base:
        return False
    ok = True
    for i in range(0, len(rows), 10):
        body = {"performUpsert": {"fieldsToMergeOn": ["Kalit"]}, "typecast": True, "records": rows[i:i + 10]}
        resp = await asyncio.to_thread(requests.patch, f"https://api.airtable.com/v0/{base}/{quote(PANEL_TABLE)}",
                                       headers={"Authorization": f"Bearer {key}"}, json=body, timeout=30)
        if getattr(resp, "status_code", 0) != 200:
            logger.error("[Panel] Airtable upsert %s: %s", getattr(resp, "status_code", "?"), getattr(resp, "text", "")[:300])
            ok = False
    return ok


async def resolve_stale_fixes(rows: List[Dict[str, Any]], month: str, now: datetime) -> int:
    """Bugungi roʻyxatda yoʻq eski "Tuzatish kerak" qatorlarini hal boʻldi deb belgilaydi (oʻchirmaydi)."""
    prefix = f"{month}|Tuzatish|"
    current = {row["fields"]["Kalit"] for row in rows}
    saved = await _at_list(quote(PANEL_TABLE), ["Kalit"], f"AND(FIND('{prefix}',{{Kalit}})=1,{{Holat}}='{MISSING}')")
    keys = [next(iter((rec.get("fields") or {}).values()), "") for rec in saved]
    stale = [{"fields": {"Kalit": key, "Koʻrsatkich": "Hal boʻldi", "Izoh": "", "Holat": OK, "Yangilandi": now.isoformat()}}
             for key in keys if str(key).startswith(prefix) and key not in current]
    return len(stale) if stale and await sync_airtable(stale) else 0


async def run_panel(amocrm: Any, db: Any, bot: Any, now: datetime, mode: Optional[str] = None, force: bool = False) -> Dict[str, Any]:
    mode = mode or get_mode()
    result: Dict[str, Any] = {"mode": mode, "sent": False, "airtable": False}
    if mode == "off" or (now.hour < PANEL_HOUR and not force):
        return result
    if db is None or not hasattr(db, "claim_job_run"):
        from src.database import Database

        db = Database()
    day, job = now.strftime("%Y-%m-%d"), "owner_panel"
    if not force and not await db.claim_job_run(job, day):
        return result
    try:
        data = await collect(amocrm, now)
    except Exception:
        if not force:
            await db.release_job_run(job, day)
        raise
    result.update(data)
    rows = airtable_rows(data["metrics"], data["fixes"], data["month"], now)
    result["airtable"] = await sync_airtable(rows)
    if result["airtable"] and not data["errors"]:  # manba uzilgan boʻlsa roʻyxat toʻliq emas
        try:
            await resolve_stale_fixes(rows, data["month"], now)
        except Exception as e:  # noqa: BLE001 — asoschi xabari baribir ketsin
            logger.warning("[Panel] stale rows not resolved: %s", type(e).__name__)
    text = format_founder(data["metrics"], data["fixes"], data["month"], now)
    result["text"] = text
    from src.services.core.crm.stage_sla import _leader_chat, _send

    chat = _leader_chat()
    if chat and bot is not None:
        await _send(bot, chat, text[:4000])
        result["sent"] = True
    return result


__all__ = [
    "ACC", "ACC_ACTIVE", "ACC_BAL", "ACC_CHECK", "ACC_NAME",
    "LEAD_SOURCE_FIELD", "MEETING_PLUS", "MISSING", "OK",
    "PANEL_HOUR", "PANEL_TABLE", "PIPELINE_ID",
    "PRJ", "PRJ_CLIENT", "PRJ_LEFT", "PRJ_PAID", "PRJ_STAGE", "PRJ_START",
    "QUALIFIED", "SELLER_NAMES", "SRC_AMO", "SRC_AT",
    "ST_MEETING_AGREED", "ST_MEETING_DONE", "ST_PROPOSAL", "ST_TALK", "ST_WON", "STOPPED",
    "TX", "TX_CAC", "TX_CLIENT_CHANNEL", "TX_MONTH", "TX_PAID_ADS",
    "TX_PNL_EXP", "TX_PNL_REV", "TX_PROJECT", "TX_SELLER", "TX_SERVICE", "TX_TURI",
    "_at_list", "_avg", "_days_in_month", "_div", "_field_value", "_fmt",
    "_ids", "_int", "_name", "_num", "_pct",
    "address_name", "airtable_rows", "build_metrics", "cash", "change",
    "clients_by_month", "collect", "crm_by_month", "fetch_crm", "finance_by_month",
    "fix_list", "format_founder", "get_mode", "metric", "month_bounds",
    "prev_month", "receivables", "resolve_stale_fixes", "run_panel", "sales_rnp", "sync_airtable",
]
