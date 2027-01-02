"""Telegram HTML rendering of the executive business scorecard."""
from __future__ import annotations

import html
from typing import TYPE_CHECKING, Optional

if TYPE_CHECKING:
    from src.services.core.finance.business_scorecard import BusinessScorecard

MAX_HTML_CHARS = 3950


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
        f"• Takroriy xarid: {_fmt_pct(card.repeat_purchase_rate_pct)}",
        f"• Retention / Churn (6 oy): {_fmt_pct(card.retention_rate_pct)} / {_fmt_pct(card.churn_rate_pct)}",
        f"• Loyiha sikli uzunligi: {cycle_str}",
        "",
        "<b>3. Moliyaviy Chek-up</b>",
        f"• Kassa (Fakt / Airtable): {_fmt_uzs(card.cash_fakt_uzs)} / {_fmt_uzs(card.cash_airtable_uzs)}"
        + (f" (fakt kiritilmagan hisoblar: {card.cash_fakt_missing} ta)" if card.cash_fakt_missing else ""),
        f"• Debitor (faol / toʻxtatilgan): <b>{_fmt_uzs(card.receivables_active_uzs)}</b> / {_fmt_uzs(card.receivables_stopped_uzs)}",
        f"• Toʻlanmagan qarzlarimiz: {_fmt_uzs(card.liabilities_open_uzs)}",
        f"• Shundan muddati oʻtgani: {_fmt_uzs(card.liabilities_overdue_uzs)}",
        f"• Sof likvid balans: <b>{_fmt_uzs(card.net_liquid_uzs)}</b>",
    ]
    if card.cash_unconverted:
        amounts = ", ".join(f"{f'{amount:,.0f}'.replace(',', ' ')} {html.escape(cur)}" for cur, amount in card.cash_unconverted)
        lines.append(f"⚠️ Hisobga kirmagan pul: {amounts} (kurs yoʻq)")
    if card.liabilities_without_rate:
        lines.append(f"⚠️ Hisobga kirmagan qarz: {card.liabilities_without_rate} ta (kurs yoʻq)")
    return _join_html_bounded(lines)
