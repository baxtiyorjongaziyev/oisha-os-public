"""Executive 15-metric business scorecard and monthly financial check-up.

Reads live Airtable Finance V2 tables (fail-closed) and amoCRM lead counts, and
leaves a metric unknown when its source is missing instead of guessing it.
"""
from __future__ import annotations

import asyncio
import logging
import math
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from statistics import median
from typing import Any, Iterable, Optional

import httpx

from src.services.core.airtable_config import (
    airtable_records_page,
    airtable_request_headers,
)

TASHKENT = timezone(timedelta(hours=5))
DEFAULT_BASE_ID = "app8xoyx1XCumYFXV"
MAX_PAGES = 30
RETENTION_MONTHS = 6

TABLE_PNL = "tblAgVaGlVory2yAW"
TABLE_PROJECTS = "tblJbUobSlygSwYAI"
TABLE_CLIENTS = "tblYeFpWhQIMmrWPZ"
TABLE_ACCOUNTS = "tbl4AYh7E1tirgyqA"
TABLE_LIABILITIES = "tblePeUtael9WfLIn"

logger = logging.getLogger(__name__)

_STOPPED_STAGES = frozenset({"to‘xtatilgan", "toʻxtatilgan", "bekor qilingan", "pauza"})
_CLOSED_LIABILITY_STATUSES = frozenset({"yopilgan", "to‘landi", "toʻlandi"})


class ScorecardUnavailable(RuntimeError):
    """Raised when required Airtable tables cannot be fetched reliably."""


@dataclass(frozen=True)
class BusinessScorecard:
    month: str
    deals_count: int
    revenue_uzs: Optional[float]
    expense_uzs: Optional[float]
    net_profit_uzs: Optional[float]
    conversion_pct: Optional[float]
    avg_check_uzs: Optional[float]
    avg_deal_size_usd: Optional[float]
    cac_uzs: Optional[float]
    cpl_uzs: Optional[float]
    cost_per_deal_uzs: Optional[float]
    romi_pct: Optional[float]
    ltv_uzs: Optional[float]
    repeat_purchase_rate_pct: Optional[float]
    retention_rate_pct: Optional[float]
    churn_rate_pct: Optional[float]
    gross_margin_pct: Optional[float]
    net_profit_margin_pct: Optional[float]
    roi_pct: Optional[float]
    cycle_days_avg: Optional[float]
    cycle_days_median: Optional[float]
    cash_airtable_uzs: float
    cash_fakt_uzs: Optional[float]
    cash_fakt_missing: int
    cash_unconverted: tuple[tuple[str, float], ...]
    liabilities_without_rate: int
    receivables_active_uzs: float
    receivables_stopped_uzs: float
    liabilities_open_uzs: float
    liabilities_overdue_uzs: float
    net_liquid_uzs: float
    usd_rate: Optional[float]


def _num(val: Any) -> Optional[float]:
    if type(val) in (int, float) and math.isfinite(val):
        return float(val)
    return None


def _safe_div(num: Optional[float], den: Optional[float]) -> Optional[float]:
    if num is None or den is None or den == 0:
        return None
    return num / den


def _extract_pnl_month(pnl_records: Iterable[dict[str, Any]], month: str) -> dict[str, Any]:
    for rec in pnl_records:
        fields = rec.get("fields") or {}
        if str(fields.get("P&L — Oy kaliti") or fields.get("Sana") or "")[:7] == month:
            return fields
    return {}


def _parse_duration_days(raw: Any) -> Optional[int]:
    text = " ".join(str(raw or "").lower().split())
    if not text.endswith(" kun"):
        return None
    try:
        days = int(text.split()[0])
    except ValueError:
        return None
    return days if 0 < days < 365 else None


def _analyze_projects(project_records: Iterable[dict[str, Any]], month: str) -> dict[str, Any]:
    deals_count, agreed_sum, gp_sum, rec_active, rec_stopped = 0, 0.0, 0.0, 0.0, 0.0
    gp_complete = True
    durations: list[int] = []
    rates: list[float] = []
    for rec in project_records:
        fields = rec.get("fields") or {}
        kurs = _num(fields.get("Kurs"))
        if kurs and 10_000 < kurs < 20_000:
            rates.append(kurs)
        days = _parse_duration_days(fields.get("Loyiha Davomiyligi"))
        if days is not None:
            durations.append(days)
        qoldiq = _num(fields.get("Qoldiq to‘lov (UZS)")) or 0.0
        if qoldiq > 0:
            stage = str(fields.get("Jarayon bosqichi (V2)") or fields.get("Loyiha bosqichi") or "").strip().lower()
            if stage in _STOPPED_STAGES:
                rec_stopped += qoldiq
            else:
                rec_active += qoldiq
        start = str(fields.get("Start sana") or fields.get("Sart Oy") or "")[:7]
        agreed = _num(fields.get("Jami loyiha narxi (UZS)")) or _num(fields.get("Kelishilgan narx")) or 0.0
        if start == month and agreed > 0:
            deals_count += 1
            agreed_sum += agreed
            gp_val = _num(fields.get("Loyiha Yalpi Foydasi (UZS)"))
            if gp_val is None:
                gp_complete = False
            else:
                gp_sum += gp_val
    return {
        "deals_count": deals_count,
        "agreed_sum": agreed_sum,
        "gp_sum": gp_sum if gp_complete else None,
        "rec_active": rec_active,
        "rec_stopped": rec_stopped,
        "cycle_avg": (sum(durations) / len(durations)) if durations else None,
        "cycle_med": float(median(durations)) if durations else None,
        "usd_rate": (sum(rates[-20:]) / len(rates[-20:])) if rates else None,
    }


def _analyze_clients(client_records: Iterable[dict[str, Any]]) -> tuple[Optional[float], Optional[float]]:
    ltv_values: list[float] = []
    repeat_count = 0
    for rec in client_records:
        fields = rec.get("fields") or {}
        ltv = _num(fields.get("LTV (real tushum)")) or 0.0
        proj_cnt = _num(fields.get("Loyiha soni"))
        if proj_cnt is None:
            proj_cnt = float(len(fields.get("Loyihalari") or []))
        if ltv > 0:
            ltv_values.append(ltv)
            if proj_cnt >= 2:
                repeat_count += 1
    if not ltv_values:
        return None, None
    return sum(ltv_values) / len(ltv_values), (repeat_count / len(ltv_values)) * 100.0


def _shift_month(month: str, delta: int) -> str:
    index = int(month[:4]) * 12 + int(month[5:7]) - 1 + delta
    return f"{index // 12}-{index % 12 + 1:02d}"


def _retention_pct(project_records: Iterable[dict[str, Any]], month: str) -> Optional[float]:
    """Share of clients with a project in the prior window who started another in the latest one.

    Both windows are RETENTION_MONTHS long; the latest one ends with the reporting month.
    """
    recent_from = _shift_month(month, 1 - RETENTION_MONTHS)
    base_from = _shift_month(recent_from, -RETENTION_MONTHS)
    base: set[str] = set()
    recent: set[str] = set()
    for rec in project_records:
        fields = rec.get("fields") or {}
        start = str(fields.get("Start sana") or "")[:7]
        if not (_num(fields.get("Jami loyiha narxi (UZS)")) or 0.0) > 0:
            continue
        clients = fields.get("Mijoz nomi") or []
        if base_from <= start < recent_from:
            base.update(clients)
        elif recent_from <= start <= month:
            recent.update(clients)
    return len(base & recent) / len(base) * 100.0 if base else None


def _analyze_cash(account_records: Iterable[dict[str, Any]]) -> dict[str, Any]:
    airtable = base = 0.0
    fakt: Optional[float] = None
    missing = 0
    unconverted: dict[str, float] = {}
    for rec in account_records:
        fields = rec.get("fields") or {}
        ledger = _num(fields.get("Joriy balans (UZS)"))
        fakt_val = _num(fields.get("Fakt qoldiq (UZS ekvivalenti)"))
        if ledger is None and fakt_val is None:
            native = _num(fields.get("Fakt saldo (hisob valyutasida)"))
            if native is None:
                native = _num(fields.get("Joriy balans (hisob valyutasida)"))
            if native:
                currency = str(fields.get("Valyuta") or "?")
                unconverted[currency] = unconverted.get(currency, 0.0) + native
            continue
        airtable += ledger or 0.0
        base += (ledger or 0.0) if fakt_val is None else fakt_val
        if fakt_val is not None:
            fakt = (fakt or 0.0) + fakt_val
        elif ledger:
            missing += 1
    return {
        "airtable": airtable, "fakt": fakt, "base": base, "missing": missing,
        "unconverted": tuple(sorted(unconverted.items())),
    }


def _analyze_liabilities(liability_records: Iterable[dict[str, Any]], today: str) -> dict[str, Any]:
    """Sum what the agency owes. A debt counts until Airtable shows it as closed."""
    total = overdue = 0.0
    without_rate = 0
    for rec in liability_records:
        fields = rec.get("fields") or {}
        if str(fields.get("Yo‘nalish") or "").strip().lower().startswith("debitor"):
            continue
        if str(fields.get("Holat") or "").strip().lower() == "bekor qilindi":
            continue
        status = str(fields.get("Qarz — hisobiy holat") or fields.get("Holat") or "").strip().lower()
        if status in _CLOSED_LIABILITY_STATUSES:
            continue
        amount = _num(fields.get("Qoldiq (UZS)")) or 0.0
        if amount <= 0:
            without_rate += int((_num(fields.get("Qoldiq")) or 0.0) > 0)
            continue
        total += amount
        due = str(fields.get("Muddat") or "")[:10]
        if due and due < today:
            overdue += amount
    return {"total": total, "overdue": overdue, "without_rate": without_rate}


def compute_business_scorecard(
    *,
    pnl_records: Iterable[dict[str, Any]],
    project_records: Iterable[dict[str, Any]],
    client_records: Iterable[dict[str, Any]],
    account_records: Iterable[dict[str, Any]],
    liability_records: Iterable[dict[str, Any]],
    leads: Optional[float] = None,
    romi_pct: Optional[float] = None,
    month: Optional[str] = None,
    today: Optional[str] = None,
) -> BusinessScorecard:
    """Compute all 15 business metrics and financial check-up from Airtable rows."""
    target_month = month or datetime.now(TASHKENT).strftime("%Y-%m")
    pnl = _extract_pnl_month(pnl_records, target_month)
    projects = list(project_records)
    proj = _analyze_projects(projects, target_month)
    retention = _retention_pct(projects, target_month)
    ltv, repeat_pct = _analyze_clients(client_records)
    cash = _analyze_cash(account_records)
    debts = _analyze_liabilities(liability_records, today or datetime.now(TASHKENT).strftime("%Y-%m-%d"))

    revenue = _num(pnl.get("P&L — Daromad (UZS) [sof]"))
    expense = _num(pnl.get("P&L — Xarajat (UZS) [sof]"))
    net_profit = _num(pnl.get("Hisobiy sof foyda (UZS)"))
    acq_cost = _num(pnl.get("CAC — Jami acquisition (UZS)"))
    paid_ads = _num(pnl.get("CAC — Paid Ads (UZS)"))
    new_clients = _num(pnl.get("CAC — yangi mijozlar (proksi soni)"))

    deals = proj["deals_count"]
    avg_check = _safe_div(proj["agreed_sum"], float(deals)) if deals else None
    avg_usd = _safe_div(avg_check, proj["usd_rate"])
    conversion = (_safe_div(float(deals), leads) * 100.0) if (deals and leads) else None
    cac = _safe_div(acq_cost, new_clients) if (acq_cost and new_clients) else None
    cpl = _safe_div(paid_ads, leads) if (paid_ads and leads) else None
    cost_per_deal = _safe_div(acq_cost, float(deals)) if (acq_cost and deals) else None
    gross_margin = (
        (_safe_div(proj["gp_sum"], proj["agreed_sum"]) * 100.0)
        if (proj["gp_sum"] is not None and proj["agreed_sum"] > 0)
        else None
    )

    net_margin_raw = _num(pnl.get("Sof foyda marjasi (%)"))
    net_margin = (net_margin_raw * 100.0) if (net_margin_raw is not None and revenue) else None
    roi = (_safe_div(net_profit, expense) * 100.0) if (net_profit is not None and expense) else None

    return BusinessScorecard(
        month=target_month,
        deals_count=deals,
        revenue_uzs=revenue,
        expense_uzs=expense,
        net_profit_uzs=net_profit,
        conversion_pct=conversion,
        avg_check_uzs=avg_check,
        avg_deal_size_usd=avg_usd,
        cac_uzs=cac,
        cpl_uzs=cpl,
        cost_per_deal_uzs=cost_per_deal,
        romi_pct=romi_pct,
        ltv_uzs=ltv,
        repeat_purchase_rate_pct=repeat_pct,
        retention_rate_pct=retention,
        churn_rate_pct=None if retention is None else 100.0 - retention,
        gross_margin_pct=gross_margin,
        net_profit_margin_pct=net_margin,
        roi_pct=roi,
        cycle_days_avg=proj["cycle_avg"],
        cycle_days_median=proj["cycle_med"],
        cash_airtable_uzs=cash["airtable"],
        cash_fakt_uzs=cash["fakt"],
        cash_fakt_missing=cash["missing"],
        cash_unconverted=cash["unconverted"],
        liabilities_without_rate=debts["without_rate"],
        receivables_active_uzs=proj["rec_active"],
        receivables_stopped_uzs=proj["rec_stopped"],
        liabilities_open_uzs=debts["total"],
        liabilities_overdue_uzs=debts["overdue"],
        net_liquid_uzs=cash["base"] + proj["rec_active"] - debts["total"],
        usd_rate=proj["usd_rate"],
    )


async def _fetch_table(client: httpx.AsyncClient, base_id: str, table_id: str) -> list[dict[str, Any]]:
    url = f"https://api.airtable.com/v0/{base_id}/{table_id}"
    rows: list[dict[str, Any]] = []
    offset: Optional[str] = None
    seen: set[str] = set()
    for _ in range(MAX_PAGES):
        params: list[tuple[str, str]] = [("pageSize", "100")]
        if offset:
            params.append(("offset", offset))
        resp = await client.get(url, params=params)
        batch, offset = airtable_records_page(resp, resource=table_id)
        rows.extend(batch)
        if not offset:
            return rows
        if offset in seen or not batch:
            raise ScorecardUnavailable(f"Airtable pagination loop on {table_id}")
        seen.add(offset)
        await asyncio.sleep(0.2)
    raise ScorecardUnavailable(f"Airtable page limit exceeded on {table_id}")


async def _fetch_panel_metrics(amocrm: Any, month: str) -> tuple[Optional[float], Optional[float]]:
    """Live (leads, ROMI %) for the current or previous month; unknown for older ones."""
    from src.services.core.owner_panel import collect, prev_month

    now = datetime.now(TASHKENT)
    current = now.strftime("%Y-%m")
    side = {current: "cur", prev_month(current): "prev"}.get(month)
    if side is None:
        return None, None
    try:
        metrics = (await collect(amocrm, now))["metrics"]
    except Exception as exc:  # noqa: BLE001 - finance figures stay useful without the CRM
        logger.warning("[SCORECARD] Lead metrics unavailable: %s", exc)
        return None, None
    values = {m["key"]: m[side] for m in metrics}
    return values.get("lidlar"), values.get("romi")


async def fetch_and_build_scorecard(month: Optional[str] = None, amocrm: Any = None) -> BusinessScorecard:
    """Fetch live Airtable ERP tables and build the 15-metric business scorecard."""
    from src.settings import settings

    target_month = month or datetime.now(TASHKENT).strftime("%Y-%m")
    base_id = (getattr(settings, "AIRTABLE_BASE_ID", "") or DEFAULT_BASE_ID).strip()
    headers = airtable_request_headers()
    async with httpx.AsyncClient(headers=headers, timeout=30) as client:
        pnl, projects, clients, accounts, liabilities, (leads, romi) = await asyncio.gather(
            _fetch_table(client, base_id, TABLE_PNL),
            _fetch_table(client, base_id, TABLE_PROJECTS),
            _fetch_table(client, base_id, TABLE_CLIENTS),
            _fetch_table(client, base_id, TABLE_ACCOUNTS),
            _fetch_table(client, base_id, TABLE_LIABILITIES),
            _fetch_panel_metrics(amocrm, target_month),
        )
    return compute_business_scorecard(
        pnl_records=pnl,
        project_records=projects,
        client_records=clients,
        account_records=accounts,
        liability_records=liabilities,
        leads=leads,
        romi_pct=romi,
        month=target_month,
    )
