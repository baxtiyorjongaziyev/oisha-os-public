"""Daily sales closing snapshot model, time-bounds helper, and HTML formatter."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from src.time_utils import get_local_now, get_local_timezone

__all__ = [
    "DailyClosingSnapshot",
    "day_bounds_tashkent",
    "format_evening_closing_card",
]


@dataclass(frozen=True)
class DailyClosingSnapshot:
    """Verified single-day closing metrics; None marks an unverified metric."""

    date_label: str
    time_label: str
    won_count: int | None = None
    won_amount_uzs: float | None = None
    processed_leads_count: int | None = None
    today_new_leads_count: int | None = None
    sla_within_30m_count: int | None = None
    sla_rate_pct: float | None = None
    active_deals_count: int | None = None
    overdue_tasks_count: int | None = None
    source: str = "empty"


def day_bounds_tashkent(now: datetime | None = None) -> tuple[datetime, datetime]:
    """Return (day_start, local_now) anchored to Asia/Tashkent."""
    tz = get_local_timezone()
    raw = now or get_local_now()
    local_now = raw.astimezone(tz) if raw.tzinfo else raw.replace(tzinfo=tz)
    return local_now.replace(hour=0, minute=0, second=0, microsecond=0), local_now


def _format_uzs(amount: float) -> str:
    if amount <= 0:
        return "0 soʻm"
    if amount >= 1_000_000:
        return f"{amount / 1_000_000:.1f} mln soʻm"
    return f"{round(amount):,} soʻm"


def _format_sla_field(snap: DailyClosingSnapshot) -> str:
    if snap.today_new_leads_count is None:
        return "nomaʼlum"
    if snap.today_new_leads_count == 0:
        return "— (bugun yangi lid tushmadi)"
    if snap.sla_rate_pct is None or snap.sla_within_30m_count is None:
        return f"nomaʼlum ({snap.today_new_leads_count} ta yangi lid, javob hodisalari oʻqilmadi)"
    return f"{snap.sla_rate_pct}% ({snap.sla_within_30m_count}/{snap.today_new_leads_count} ta ≤30 daq)"


def format_evening_closing_card(snap: DailyClosingSnapshot) -> str:
    """Render honest 19:30 daily sales wrapup HTML message with per-metric states."""
    won_str = (
        f"{snap.won_count} ta ({_format_uzs(snap.won_amount_uzs)})"
        if snap.won_count is not None and snap.won_amount_uzs is not None
        else "nomaʼlum"
    )
    proc_str = f"{snap.processed_leads_count} ta" if snap.processed_leads_count is not None else "nomaʼlum"
    sla_str = _format_sla_field(snap)
    active_str = f"{snap.active_deals_count} ta" if snap.active_deals_count is not None else "nomaʼlum"
    overdue_str = f"{snap.overdue_tasks_count} ta" if snap.overdue_tasks_count is not None else "tekshirilmagan"

    if snap.source == "empty":
        footer = (
            "⚠️ Maʼlumot manbasi (amoCRM / DB) ulanmaganligi sabab "
            "kunlik koʻrsatkichlar tasdiqlanmadi."
        )
    elif snap.overdue_tasks_count is not None and snap.overdue_tasks_count > 0:
        footer = (
            f"⚠️ CRM da muddati oʻtgan {snap.overdue_tasks_count} ta ochiq vazifa bor — "
            "ularni yoping yoki yangi muddat belgilang."
        )
    elif snap.overdue_tasks_count == 0:
        footer = "✅ Muddati oʻtgan ochiq vazifalar yoʻq. Rahmat, jamoa!"
    else:
        footer = "ℹ️ Vazifalar manbasi ulanmaganligi sabab muddati oʻtgan vazifalar tekshirilmadi."

    return (
        "🌆 <b>Oisha-OS — Kunlik Savdo Sarhisobi (19:30)</b>\n"
        f"📅 <b>Davr:</b> {snap.date_label} (00:00–{snap.time_label})\n\n"
        f"🏆 <b>Kunlik Tushum / Yopilgan Bitimlar:</b> {won_str}\n"
        f"📞 <b>Qayta ishlangan lidlar (bugun):</b> {proc_str}\n"
        f"⚡ <b>Kunlik SLA foizi:</b> {sla_str}\n"
        f"🎯 <b>Faol bitimlar soni:</b> {active_str}\n"
        f"⏰ <b>Muddati oʻtgan ochiq vazifalar:</b> {overdue_str}\n\n"
        f"{footer}"
    )
