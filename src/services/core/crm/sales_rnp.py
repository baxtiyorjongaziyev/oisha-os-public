"""Monthly seller progress. Only verified net receipts fund the RNP bonus.

RNP_DAILY_MODE defaults to shadow. Detailed figures stay in the existing private
owner preview and in access-controlled seller rows. Shared conversations receive
only team counts. Missing finance data cannot overwrite the last verified result.
"""
from __future__ import annotations

import calendar
import html
import logging
import math
import os
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .sales_rnp_finance import (
    AIRTABLE_TABLE as AIRTABLE_TABLE,
    FIN_MONTH as FIN_MONTH,
    FIN_NET as FIN_NET,
    FIN_SELLER as FIN_SELLER,
    FIN_SELLER_SLUG as FIN_SELLER_SLUG,
    FIN_TURI as FIN_TURI,
    FIN_TX_TABLE as FIN_TX_TABLE,
    ReceiptsUnavailable,
    airtable_records as airtable_records,
    fetch_fin_revenue,
    fin_revenue_from_records as fin_revenue_from_records,
    sync_airtable,
)
from .sales_rnp_source import _status_after as _status_after, fetch_data, local_time
from .seller_panel import bonus_for as panel_bonus
from .staff_address import address_name
from .stage_sla import SALES_GROUP_ID, SELLER_NAMES, SELLER_TOPICS
from src.private_identity import real_text

logger = logging.getLogger("SalesRNP")
RNP_HOUR = 19
TARGETS_DB = "data/crm_dialer.db"
# crm_sales_targets.seller_name -> slug
_TARGET_NAME_TO_SLUG = {real_text("sigmona"): real_text("sigmona"), real_text("omeganzerin"): real_text("omeganzerin"), real_text("tetamura tetaborova"): real_text("tetamura"), real_text("tetamura"): real_text("tetamura")}

# (chegara soʻm, foiz) — chegaradan oshgach butun tushumga shu foiz.
BONUS_TIERS: List[Tuple[int, float]] = [
    (0, 0.03),
    (40_000_000, 0.04),
    (50_000_000, 0.05),
    (60_000_000, 0.06),
    (80_000_000, 0.07),
    (100_000_000, 0.08),
]


def get_mode() -> str:
    mode = (os.getenv("RNP_DAILY_MODE") or "shadow").strip().lower()
    return mode if mode in {"off", "shadow", "live"} else "shadow"


# --- sof funksiyalar (testlanadi) ---------------------------------------------------------

def bonus_for(revenue: float) -> int | None:
    rate = BONUS_TIERS[0][1]
    for threshold, r in BONUS_TIERS:
        if revenue >= threshold:
            rate = r
    result = int(round(revenue * rate))
    # Never publish a numerical bonus where the two existing policies disagree.
    return result if result == panel_bonus(revenue)["bonus"] else None


def next_tier(revenue: float) -> Optional[Tuple[int, int, int]]:
    """(keyingi chegara, yana sotish kerak, oʻsha chegaradagi bonus) yoki None (eng yuqori pogʻona)."""
    for threshold, _r in BONUS_TIERS:
        if threshold > revenue:
            return threshold, int(threshold - revenue), bonus_for(threshold)
    return None


def _finance(row, amount, target, now):
    if type(amount) is not int or amount < 0:
        raise ReceiptsUnavailable
    plan = target if type(target) in (int, float) and math.isfinite(target) and target > 0 else None
    forecast = amount * calendar.monthrange(now.year, now.month)[1] // now.day
    row.update(
        source="airtable", revenue=amount, plan=plan, forecast=forecast,
        pct=round(amount / plan * 100, 1) if plan else None,
        forecast_pct=round(forecast / plan * 100, 1) if plan else None,
        left=max(0, int(plan - amount)) if plan else None,
        bonus=bonus_for(amount), next=next_tier(amount),
    )


def compute(month_leads, won_leads, talk_lead_sellers, targets, now, fin_revenue=None):
    now = local_time(now)
    start = int(now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
    stats = {
        slug: {
            "leads_today": 0, "leads_month": 0, "talks_today": 0 if talk_lead_sellers is not None else None,
            "won": 0, "zero_price": 0, "source": None, "revenue": None,
            "plan": None, "pct": None, "forecast": None, "forecast_pct": None,
            "left": None, "bonus": None, "next": None,
        } for slug in (*SELLER_TOPICS, "_none")
    }
    for lead in month_leads:
        row = stats[lead["seller"] or "_none"]
        row["leads_month"] += 1
        if lead["created"] >= start:
            row["leads_today"] += 1
    for slug in (talk_lead_sellers or {}).values():
        stats[slug or "_none"]["talks_today"] += 1
    for lead in won_leads:
        row = stats[lead["seller"] or "_none"]
        row["won"] += 1
        if lead["price"] is None or lead["price"] == 0:
            row["zero_price"] += 1
    if fin_revenue is not None:
        for slug in SELLER_TOPICS:
            _finance(stats[slug], fin_revenue.get(slug), targets.get(slug), now)
    return stats


def _som(value):
    return f"{int(value):,} soʻm".replace(",", " ")


def format_group(stats, now, *, covered_until=None, inconsistent_dates=0):
    """Never put seller-level metrics or individual bonus figures in a shared chat."""
    rows = list(stats.values())
    today = sum(r["leads_today"] for r in rows)
    wins = sum(r["won"] for r in rows)
    changes = [r["talks_today"] for r in rows]
    talks = "nomaʼlum" if None in changes else str(sum(changes))
    lines = [
        f"<b>Sotuv jamoasi · {now:%d.%m.%Y}</b>",
        f"Bugun CRMʼda yaratilgan bitimlar — {today}",
        f"Bugun suhbat bosqichiga oʻtgan bitimlar (amoCRM) — {talks}",
        f"Oy boshidan yutilgan bitimlar — {wins}",
    ]
    if inconsistent_dates:
        lines.append(f"Sanalar mos kelmagani uchun hisobga kirmagan bitimlar — {inconsistent_dates}")
    if covered_until:
        stamp = datetime.fromtimestamp(covered_until, local_time(now).tzinfo)
        lines.append(f"Oisha CRM · {stamp:%d.%m %H:%M} gacha, Toshkent vaqti")
    return "\n".join(lines)


def format_personal(slug, row):
    name = html.escape(address_name(slug, SELLER_NAMES[slug]))
    lines = [f"<b>{name}</b> · bugun {row['leads_today']} ta yangi bitim, oyda {row['won']} ta yutuq"]
    if row["source"] != "airtable":
        return "\n".join(lines + ["Tushum tasdiqlanmadi. Bonus hisoblanmadi."])
    lines.append(f"Xizmat tushumi — {_som(row['revenue'])}.")
    if row["bonus"] is None:
        lines.append("Bonus hisoblash qoidalari farq qiladi. Bonus tasdiqlanmadi.")
    else:
        lines.append(f"Hisoblangan bonus — {_som(row['bonus'])}.")
    if row["plan"] is None:
        lines.append("Oylik reja nomaʼlum.")
    else:
        lines.append(f"Reja — {_som(row['plan'])} ({row['pct']}%). Rejagacha — {_som(row['left'])}.")
    lines.append(f"Shu surʼatda oy oxirigacha taxminiy tushum — {_som(row['forecast'])}.")
    return "\n".join(lines)


def load_targets(month: str, db_path: str = TARGETS_DB) -> Dict[str, float]:
    out: Dict[str, float] = {}
    try:
        uri = Path(db_path).resolve().as_uri() + "?mode=ro"
        with sqlite3.connect(uri, uri=True) as conn:
            rows = conn.execute(
                "SELECT seller_name, target_revenue FROM crm_sales_targets WHERE month_str = ?", (month,),
            ).fetchall()
        for name, value in rows:
            slug = _TARGET_NAME_TO_SLUG.get(str(name).strip().lower())
            if slug and value is not None:
                if slug in out:
                    raise ValueError("ambiguous target")
                out[slug] = float(value)
    except (sqlite3.Error, TypeError, ValueError) as exc:
        logger.warning("RNP targets unavailable: %s", type(exc).__name__)
        return {}
    return out


async def _calculate(amocrm, now):
    """Read-only entry point. No job claim, Airtable patch or Telegram send."""
    now = local_time(now)
    deals = await fetch_data(amocrm, now)
    try:
        receipts = await fetch_fin_revenue(now)
    except Exception as exc:
        logger.warning("RNP receipts unavailable: %s", type(exc).__name__)
        raise ReceiptsUnavailable from exc
    if receipts is None:
        raise ReceiptsUnavailable
    stats = compute(deals.created, deals.won, deals.transitions,
                    load_targets(now.strftime("%Y-%m")), now, receipts)
    return deals, stats, getattr(receipts, "other_links", None)


async def owner_overview(now):
    """Owner-only Oisha table. No outbound stage API, Telegram or scheduled writes."""
    now = local_time(now)
    deals, stats, excluded = await _calculate(None, now)
    fields = ("revenue", "plan", "pct", "forecast", "bonus", "won")
    rows = [{"name": name, **{key: stats[slug][key] for key in fields}}
            for slug, name in SELLER_NAMES.items()]
    return {"month": now.strftime("%Y-%m"), "as_of": int(now.timestamp()),
            "covered_until": deals.covered_until, "other_links": excluded,
            "date_conflicts": deals.inconsistent_dates, "unassigned_wins": stats["_none"]["won"],
            "rows": rows}


async def preview(amocrm, now):
    """Render a preview without dispatching it or writing any rows."""
    now = local_time(now)
    deals, stats, excluded = await _calculate(amocrm, now)
    group = format_group(stats, now, covered_until=deals.covered_until,
                         inconsistent_dates=deals.inconsistent_dates)
    unassigned = stats["_none"]
    lines = [group, "Tushumga faqat sotuvchiga bevosita biriktirilgan Airtable xizmat kirimlari kiradi.",
             f"Sotuvchisi tasdiqlanmagan yutuqlar — {unassigned['won']}"]
    if excluded:
        lines.append(f"Sotuv roʻyxatidan tashqaridagi kirimlar — {excluded} ta.")
    lines.extend(format_personal(key, stats[key]) for key in SELLER_TOPICS)
    return {"stats": stats, "group": group, "owner": "\n\n".join(lines),
            "date_conflicts": deals.inconsistent_dates, "covered_until": deals.covered_until}


async def _deliver(bot, mode, report):
    from src import config
    from .stage_sla import _leader_chat

    if mode == "live":
        recipient, text = SALES_GROUP_ID, report["group"]
    else:
        recipient = _leader_chat()
        if not recipient or recipient <= 0 or str(recipient) != str(getattr(config, "OWNER_ID", None)):
            return False
        text = "<b>RNP · shaxsiy koʻrib chiqish</b>\n\n" + report["owner"]
    message = await bot.send_message(chat_id=recipient, text=text, parse_mode="HTML",
                                     disable_web_page_preview=True)
    message_id = getattr(message, "message_id", None)
    actual = getattr(message, "chat_id", None) or getattr(getattr(message, "chat", None), "id", None)
    return type(message_id) is int and message_id > 0 and str(actual) == str(recipient)


async def run_rnp(amocrm, db, bot, now, mode=None, force=False):
    mode = mode or get_mode()
    now = local_time(now)
    result = {"mode": mode, "sent": 0, "airtable": False}
    if mode not in ("live", "shadow") or (now.hour < RNP_HOUR and not force):
        return result
    if db is None or not hasattr(db, "claim_job_run"):
        from src.database import Database

        db = Database()
    day, job = now.strftime("%Y-%m-%d"), "sales_rnp"
    if not force and not await db.claim_job_run(job, day):
        return result
    try:
        report = await preview(amocrm, now)
    except Exception:
        if not force:
            await db.release_job_run(job, day)
        raise
    result["stats"] = report["stats"]
    # Never retry a claimed run after either external write might have happened.
    try:
        result["airtable"] = await sync_airtable(report["stats"], now)
        if not result["airtable"]:
            logger.warning("RNP update skipped or not verified")
    except Exception as exc:
        logger.error("RNP update unconfirmed: %s", type(exc).__name__)
    try:
        result["sent"] = int(await _deliver(bot, mode, report))
    except Exception as exc:
        logger.error("RNP delivery unconfirmed: %s", type(exc).__name__)
    return result
