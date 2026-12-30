"""Executive 15-metric business scorecard and monthly financial check-up.

Reads live Airtable Finance V2 tables (fail-closed) and computes the 15 core
unit-economics metrics plus conservative liquidity check-up without guessing
missing sources.
"""
from __future__ import annotations

import asyncio
import html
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
MAX_HTML_CHARS = 3950

TABLE_PNL = "tblAgVaGlVory2yAW"
TABLE_PROJECTS = "tblJbUobSlygSwYAI"
TABLE_CLIENTS = "tblYeFpWhQIMmrWPZ"
TABLE_ACCOUNTS = "tbl4AYh7E1tirgyqA"
TABLE_LIABILITIES = "tblePeUtael9WfLIn"
TABLE_DASHBOARD = "tbl2OmmYnmFZc8z7Y"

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
    receivables_active_uzs: float
    receivables_stopped_uzs: float
    liabilities_current_uzs: float
    liabilities_stale_uzs: float
    net_liquid_conservative_uzs: float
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


def _extract_dashboard_value(dashboard_records: Iterable[dict[str, Any]], key: str) -> Optional[float]:
    for rec in dashboard_records:
        fields = rec.get("fields") or {}
        if fields.get("Kalit") == key:
            return _num(fields.get("Qiymat"))
    return None


def _parse_duration_days(raw: Any) -> Optional[int]:
    text = str(raw or "").strip().lower()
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


def _analyze_cash_and_liabilities(
    account_records: Iterable[dict[str, Any]],
    liability_records: Iterable[dict[str, Any]],
    month: str,
) -> tuple[float, Optional[float], float, int, float, float]:
    cash_air = cash_base = 0.0
    cash_fakt: Optional[float] = None
    fakt_missing = 0
    for rec in account_records:
        fields = rec.get("fields") or {}
        ledger = _num(fields.get("Joriy balans (UZS)")) or 0.0
        fakt_val = _num(fields.get("Fakt qoldiq (UZS ekvivalenti)"))
        cash_air += ledger
        cash_base += ledger if fakt_val is None else fakt_val
        if fakt_val is not None:
            cash_fakt = (cash_fakt or 0.0) + fakt_val
        elif ledger:
            fakt_missing += 1

    # Liabilities older than 2 months before reporting month are flagged as stale/unlinked.
    ref_dt = datetime.strptime(month + "-01", "%Y-%m-%d")
    stale_cutoff = (ref_dt - timedelta(days=45)).strftime("%Y-%m-%d")
    liab_current = liab_stale = 0.0
    for rec in liability_records:
        fields = rec.get("fields") or {}
        status = str(fields.get("Qarz — hisobiy holat") or fields.get("Holat") or "").strip().lower()
        if status in _CLOSED_LIABILITY_STATUSES:
            continue
        qoldiq = _num(fields.get("Qoldiq (UZS)")) or 0.0
        if qoldiq <= 0:
            continue
        due = str(fields.get("Muddat") or "").strip()
        if due and due < stale_cutoff:
            liab_stale += qoldiq
        else:
            liab_current += qoldiq
    return cash_air, cash_fakt, cash_base, fakt_missing, liab_current, liab_stale


def compute_business_scorecard(
    *,
    pnl_records: Iterable[dict[str, Any]],
    project_records: Iterable[dict[str, Any]],
    client_records: Iterable[dict[str, Any]],
    account_records: Iterable[dict[str, Any]],
    liability_records: Iterable[dict[str, Any]],
    dashboard_records: Optional[Iterable[dict[str, Any]]] = None,
    month: Optional[str] = None,
) -> BusinessScorecard:
    """Compute all 15 business metrics and financial check-up from Airtable rows."""
    target_month = month or datetime.now(TASHKENT).strftime("%Y-%m")
    pnl = _extract_pnl_month(pnl_records, target_month)
    dash = list(dashboard_records or [])
    proj = _analyze_projects(project_records, target_month)
    ltv, repeat_pct = _analyze_clients(client_records)
    cash_air, cash_fakt, cash_base, fakt_missing, liab_cur, liab_stale = _analyze_cash_and_liabilities(
        account_records, liability_records, target_month
    )

    revenue = _num(pnl.get("P&L — Daromad (UZS) [sof]"))
    expense = _num(pnl.get("P&L — Xarajat (UZS) [sof]"))
    net_profit = _num(pnl.get("Hisobiy sof foyda (UZS)"))
    acq_cost = _num(pnl.get("CAC — Jami acquisition (UZS)"))
    paid_ads = _num(pnl.get("CAC — Paid Ads (UZS)"))
    new_clients = _num(pnl.get("CAC — yangi mijozlar (proksi soni)"))

    leads = _extract_dashboard_value(dash, f"{target_month}|Sotuv|lidlar")
    romi_dash = _extract_dashboard_value(dash, f"{target_month}|Marketing|romi")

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
        romi_pct=(romi_dash * 100.0) if romi_dash is not None else None,
        ltv_uzs=ltv,
        repeat_purchase_rate_pct=repeat_pct,
        retention_rate_pct=None,
        churn_rate_pct=None,
        gross_margin_pct=gross_margin,
        net_profit_margin_pct=net_margin,
        roi_pct=roi,
        cycle_days_avg=proj["cycle_avg"],
        cycle_days_median=proj["cycle_med"],
        cash_airtable_uzs=cash_air,
        cash_fakt_uzs=cash_fakt,
        cash_fakt_missing=fakt_missing,
        receivables_active_uzs=proj["rec_active"],
        receivables_stopped_uzs=proj["rec_stopped"],
        liabilities_current_uzs=liab_cur,
        liabilities_stale_uzs=liab_stale,
        net_liquid_conservative_uzs=cash_base + proj["rec_active"] - liab_cur,
        usd_rate=proj["usd_rate"],
    )


def _fmt_uzs(val: Optional[float]) -> str:
    return "nomaʼlum" if val is None else f"{val:,.0f} soʻm".replace(",", " ")


def _fmt_pct(val: Optional[float]) -> str:
    return "nomaʼlum" if val is None else f"{val:.1f}%"


def _join_html_bounded(lines: list[str], limit: int = MAX_HTML_CHARS) -> str:
    out: list[str] = []
    size = 0
    for line in lines:
        extra = len(line) + (1 if out else 0)
        if size + extra > limit - 40:
            out.append("<i>… hisobot uzunlik chegarasiga moslandi</i>")
            break
        out.append(line)
        size += extra
    return "\n".join(out)


def format_scorecard_html(card: BusinessScorecard) -> str:
    """Render Telegram HTML summary for owner-only executive delivery."""
    m = html.escape(card.month)
    usd_str = f" (${card.avg_deal_size_usd:,.0f})" if card.avg_deal_size_usd is not None else ""
    cycle_str = (
        f"{card.cycle_days_avg:.0f} kun (mediana {card.cycle_days_median:.0f})"
        if card.cycle_days_avg is not None and card.cycle_days_median is not None
        else "nomaʼlum"
    )
    lines = [
        f"📊 <b>JonBranding — Biznes metrikalar va Moliyaviy Chek-up ({m})</b>",
        "",
        "<b>1. P × Q va Moliya</b>",
        f"• Loyihalar soni (Q): <b>{card.deals_count} ta</b>",
        f"• Oʻrtacha chek (P / Deal Size): <b>{_fmt_uzs(card.avg_check_uzs)}{usd_str}</b>",
        f"• Daromad (P&amp;L sof): {_fmt_uzs(card.revenue_uzs)}",
        f"• Xarajat (P&amp;L sof): {_fmt_uzs(card.expense_uzs)}",
        f"• Sof foyda: <b>{_fmt_uzs(card.net_profit_uzs)}</b>",
        f"• Gross Margin / Net Margin / ROI: {_fmt_pct(card.gross_margin_pct)} / {_fmt_pct(card.net_profit_margin_pct)} / {_fmt_pct(card.roi_pct)}",
        "",
        "<b>2. Marketing, Sotuv va Mijozlar</b>",
        f"• Konversiya (lid → loyiha): {_fmt_pct(card.conversion_pct)}",
        f"• CAC / CPL / Sotuv qiymati: {_fmt_uzs(card.cac_uzs)} / {_fmt_uzs(card.cpl_uzs)} / {_fmt_uzs(card.cost_per_deal_uzs)}",
        f"• ROMI: {_fmt_pct(card.romi_pct)}",
        f"• LTV (oʻrtacha): <b>{_fmt_uzs(card.ltv_uzs)}</b>",
        f"• Repeat / Retention / Churn: {_fmt_pct(card.repeat_purchase_rate_pct)} / {_fmt_pct(card.retention_rate_pct)} / {_fmt_pct(card.churn_rate_pct)}",
        f"• Loyiha sikli uzunligi: {cycle_str}",
        "",
        "<b>3. Moliyaviy Chek-up</b>",
        f"• Kassa (Fakt / Airtable): {_fmt_uzs(card.cash_fakt_uzs)} / {_fmt_uzs(card.cash_airtable_uzs)}"
        + (f" (fakt kiritilmagan hisoblar: {card.cash_fakt_missing} ta)" if card.cash_fakt_missing else ""),
        f"• Debitor (faol / toʻxtatilgan): <b>{_fmt_uzs(card.receivables_active_uzs)}</b> / {_fmt_uzs(card.receivables_stopped_uzs)}",
        f"• Kreditor (joriy / eski bogʻlanmagan): {_fmt_uzs(card.liabilities_current_uzs)} / {_fmt_uzs(card.liabilities_stale_uzs)}",
        f"• Sof likvid balans (konservativ): <b>{_fmt_uzs(card.net_liquid_conservative_uzs)}</b>",
    ]
    return _join_html_bounded(lines)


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


async def fetch_and_build_scorecard(month: Optional[str] = None) -> BusinessScorecard:
    """Fetch live Airtable ERP tables and build the 15-metric business scorecard."""
    from src.settings import settings

    base_id = (getattr(settings, "AIRTABLE_BASE_ID", "") or DEFAULT_BASE_ID).strip()
    headers = airtable_request_headers()
    async with httpx.AsyncClient(headers=headers, timeout=30) as client:
        pnl, projects, clients, accounts, liabilities, dashboard = await asyncio.gather(
            _fetch_table(client, base_id, TABLE_PNL),
            _fetch_table(client, base_id, TABLE_PROJECTS),
            _fetch_table(client, base_id, TABLE_CLIENTS),
            _fetch_table(client, base_id, TABLE_ACCOUNTS),
            _fetch_table(client, base_id, TABLE_LIABILITIES),
            _fetch_table(client, base_id, TABLE_DASHBOARD),
        )
    return compute_business_scorecard(
        pnl_records=pnl,
        project_records=projects,
        client_records=clients,
        account_records=accounts,
        liability_records=liabilities,
        dashboard_records=dashboard,
        month=month,
    )
