"""Autonomous 24/7 status reporter and heartbeat monitor for Meta Lead Ads automation."""
from __future__ import annotations

import asyncio
import datetime
import logging
import os
import sqlite3
from typing import Any, Dict, Optional

import requests

from src.private_identity import real_id
from src.schedulers.leadgen_campaign_status import (
    fetch_campaign_status,
    format_campaign_status_lines,
    resolve_report_status_and_footer,
)
from src.schedulers.leadgen_report_data import audit_leadgen_health, queue_line, review_lines, unavailable_report
from src.services.core.instagram.leadgen_watchdog import retry_pending_leadgen_deliveries
from src.settings import settings
from src.time_utils import get_local_now

logger = logging.getLogger("LeadgenStatusReporter")


def _secret_text(value: Any) -> str:
    getter = getattr(value, "get_secret_value", None)
    return str(getter() if callable(getter) else value or "").strip()


def _send_tg_message(
    text: str,
    chat_id: int,
    topic_id: Optional[int] = None,
    reply_markup: Optional[Dict[str, Any]] = None,
) -> bool:
    bot_token = _secret_text(getattr(settings, "BOT_TOKEN", None)) or os.getenv("BOT_TOKEN", "").strip()
    if not bot_token or not chat_id:
        return False

    payload: Dict[str, Any] = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    if topic_id is not None:
        payload["message_thread_id"] = topic_id
    if reply_markup:
        payload["reply_markup"] = reply_markup

    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    try:
        res = requests.post(url, json=payload, timeout=10)
        return res.status_code == 200
    except Exception as exc:
        logger.warning("[LEADGEN REPORTER] Telegram dispatch failed: %s", exc)
        return False


_AD_NAME_OVERRIDES: Dict[str, str] = {
    "120249419742870032": "v2 (Video 2)",
    "120249477279140032": "V6 (Video 6)",
}
_AD_NAME_CACHE: Dict[str, str] = {}
_AD_URL_CACHE: Dict[str, Optional[str]] = {}


def _meta_client() -> Any:
    from src.services.core.marketing.meta_ads_client import MetaAdsClient

    return MetaAdsClient()


def _resolve_ad_name(ad_id: str) -> str:
    ad_id = str(ad_id or "").strip()
    if not ad_id:
        return "Noma'lum reklama"
    if ad_id in _AD_NAME_OVERRIDES:
        return _AD_NAME_OVERRIDES[ad_id]
    if ad_id not in _AD_NAME_CACHE:
        name = None
        try:
            name = _meta_client().get_ad_name(ad_id)
        except Exception as exc:
            logger.warning("[LEADGEN REPORTER] Ad name lookup failed: %s", exc)
        _AD_NAME_CACHE[ad_id] = name or f"Ad {ad_id}"
    return _AD_NAME_CACHE[ad_id]


def _resolve_ad_url(ad_id: str) -> Optional[str]:
    from src.services.core.marketing.meta_ads_client import get_creative_url

    ad_id = str(ad_id or "").strip()
    if not ad_id:
        return None
    known = get_creative_url(ad_id)
    if known:
        return known
    if ad_id not in _AD_URL_CACHE:
        url = None
        try:
            url = _meta_client().get_ad_creative_url(ad_id)
        except Exception as exc:
            logger.warning("[LEADGEN REPORTER] Creative URL lookup failed: %s", exc)
        _AD_URL_CACHE[ad_id] = url
    return _AD_URL_CACHE[ad_id]


def get_creative_summary(hours: int = 24) -> list[tuple[str, int, float, str]]:
    """Lead counts per ad for the last `hours` — (name, count, pct, ad_id), sorted desc."""
    try:
        from src.services.core.marketing.attribution_store import _connection
        with _connection() as conn:
            rows = conn.execute(
                "SELECT ad_id, count(1) FROM lead_attribution "
                # created_at is local ISO with offset (+05:00); datetime() normalises it to UTC.
                "WHERE datetime(created_at) >= datetime('now', ?) GROUP BY ad_id",
                (f"-{int(hours)} hours",),
            ).fetchall()
    except Exception as exc:
        logger.warning("[LEADGEN REPORTER] Creative summary failed: %s", exc)
        return []

    total = sum(r[1] for r in rows)
    res = []
    for ad_id, count in rows:
        pct = round((count / total) * 100, 1) if total else 0
        res.append((_resolve_ad_name(ad_id), count, pct, str(ad_id or "")))
    return sorted(res, key=lambda x: x[1], reverse=True)


def build_creative_buttons(
    summary: list[tuple[str, int, float, str]], limit: int = 3
) -> list[list[Dict[str, str]]]:
    buttons = []
    for name, count, pct, ad_id in summary[:limit]:
        url = _resolve_ad_url(ad_id)
        if url:
            buttons.append([{"text": f"🎬 {name} — {count} ta lid ({pct}%)", "url": url}])
    return buttons


def _meta_24h_status() -> Optional[tuple[int, ...]]:
    """Total, overdue failures and, if any, phone reviews and in-flight events."""
    try:
        from src.schedulers import leadgen_reconciliation as rec
        from src.schedulers import meta_leadgen_scheduler as m

        if not m._get_page_token():
            return None
        now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
        meta = rec._meta_leads(now - datetime.timedelta(hours=24))
        missing, held, waiting = rec.classify(meta, rec._confirmed_ids(), now)
        if held or waiting:
            return len(meta), len(missing), len(held), waiting
        return len(meta), len(missing)
    except Exception as exc:
        logger.warning("[LEADGEN REPORTER] Meta 24h check failed: %s", type(exc).__name__)
        return None


def _meta_lines(meta_24h: Optional[tuple[int, ...]], meta_total: Optional[int]) -> tuple[str, str]:
    if meta_24h is None:
        line_24h = "• ⚠️ <b>Meta (24 soat):</b> Meta API javob bermadi"
    else:
        count, missing = meta_24h[:2]
        if missing:
            line_24h = f"• 🔴 <b>Meta'ga kelgan (24 soat):</b> {count} ta — <b>{missing} ta AmoCRM'ga yetmagan</b>"
        elif len(meta_24h) > 2:
            line_24h = f"• 🟡 <b>Metaʼga kelgan (24 soat):</b> {count} ta"
        elif count == 0:
            line_24h = "• 🟡 <b>Metaʼga kelgan (24 soat):</b> 0 ta — reklama holatini tekshiring"
        else:
            line_24h = f"• 🟢 <b>Meta'ga kelgan (24 soat):</b> {count} ta"
    if meta_total is None:
        line_total = "• ⚠️ Meta formalaridagi jami lidlar: Meta API javob bermadi"
    else:
        line_total = f"• Meta formalaridagi jami lidlar (butun vaqt): <b>{meta_total} ta</b>"
    return line_24h, line_total


def _campaign_status() -> Optional[Dict[str, Any]]:
    return fetch_campaign_status(_meta_client)


def build_seller_lines(days: int = 7) -> list[str]:
    """Meta lidlari bo'yicha sotuvchilar: birinchi javob vaqti (ish soatida) va yopish foizi."""
    try:
        from src.services.core.marketing.attribution_store import seller_rows
        from src.services.core.marketing.seller_metrics import aggregate, format_lines
        today = get_local_now().date()
        rows = seller_rows((today - datetime.timedelta(days=days)).isoformat(), today.isoformat())
    except Exception as exc:
        logger.warning("[LEADGEN REPORTER] Seller metrics xato: %s", exc)
        return []
    names = {int(r["responsible_user_id"]): r["responsible_name"] for r in rows if r.get("responsible_name")}
    return format_lines(aggregate(rows), names, days)


def build_loss_lines(days: int = 7) -> list[str]:
    """Rad etilgan lidlar: reklama masalasi vs sotuv masalasi (oxirgi `days` kun)."""
    try:
        from src.services.core.marketing.attribution_store import loss_breakdown
        today = get_local_now().date()
        data = loss_breakdown((today - datetime.timedelta(days=days)).isoformat(), today.isoformat())
    except Exception as exc:
        logger.warning("[LEADGEN REPORTER] Loss breakdown xato: %s", exc)
        return []
    total = data["total"]
    if not total:
        return []
    cat = data["by_category"]
    pct = lambda n: round(n * 100 / total)  # noqa: E731
    top = sorted(data["by_reason"].items(), key=lambda kv: -kv[1])[:3]
    lines = [
        f"🚫 <b>Rad etilgan lidlar ({days} kun): {total} ta</b>",
        f"• 🎯 Reklama masalasi: <b>{cat.get('reklama', 0)}</b> ({pct(cat.get('reklama', 0))}%)",
        f"• 💼 Sotuv masalasi: <b>{cat.get('sotuv', 0)}</b> ({pct(cat.get('sotuv', 0))}%)",
    ]
    unknown = cat.get("noma'lum", 0)
    if unknown:
        lines.append(f"• ❔ Sabab ko'rsatilmagan: <b>{unknown}</b>")
    lines.append("• Top sabablar: " + "; ".join(f"{name} — {n}" for name, n in top))
    lines.append("")
    return lines


def _capi_telemetry_lines() -> list[str]:
    """CAPI automation status for marketing and targetolog reports."""
    try:
        from src.services.core.marketing.meta_capi import _config
        cfg = _config()
        if not cfg.get("dataset_id"):
            return ["• 🎯 <b>Meta Conversions API (CAPI):</b> Ulanmagan"]
        mode = "Test Events" if cfg.get("test_code") else "Live"
        status = "sozlamada yoqilgan" if cfg.get("enabled") else "sozlamada oʻchirilgan"
        return [
            f"• 🎯 <b>Meta CAPI:</b> <code>{cfg['dataset_id']}</code> ({mode}) — {status}",
            "• Meta hodisalarni qabul qilgani bu hisobotda tekshirilmaydi.",
        ]
    except Exception as exc:
        logger.warning("[LEADGEN REPORTER] CAPI telemetry failed: %s", exc)
        return ["• ⚠️ CAPI sozlamasi tekshirilmadi"]


def _format_creative_lines(summary: list[tuple[str, int, float, str]]) -> list[str]:
    creative_lines = []
    for c_name, c_count, c_pct, ad_id in summary:
        url = _resolve_ad_url(ad_id)
        if url:
            creative_lines.append(f'• <a href="{url}"><b>{c_name}</b></a>: {c_count} ta lid ({c_pct}%)')
        else:
            creative_lines.append(f"• <b>{c_name}:</b> {c_count} ta lid ({c_pct}%)")
    return creative_lines or ["• Oxirgi 24 soatda kreativ boʻyicha lid yoʻq"]


def _report_banner(meta, stats, campaign_status, no_leads):
    pending = stats.get("pending_retries", 0)
    if meta and not (meta[1] or pending or no_leads):
        if review_lines(meta):
            return "🟡 CRM qaydi kutilayotgan lidlar bor", "⚠️ CRM qaydi yoʻq lidlarni tekshiring."
        queue = stats.get("capi_queue")
        if "capi_queue" in stats and (queue is None or queue[0]):
            return "🟡 CAPI navbatini tekshiring", "⚠️ CAPI orqali yetkazish tasdiqlanmadi."
    return resolve_report_status_and_footer(
        meta_blind=meta is None, meta_missing=meta[1] if meta else 0, no_leads=no_leads,
        pending=pending, campaign_status=campaign_status,
    )


def build_status_report_text(summary: Optional[list[tuple[str, int, float, str]]] = None) -> str:
    """Compile executive 24/7 status report across Meta, AmoCRM, Sheets, and Telegram."""
    if summary is None:
        summary = get_creative_summary()
    now_str = get_local_now().strftime("%d.%m.%Y %H:%M")
    try:
        stats = audit_leadgen_health()
    except (OSError, sqlite3.Error) as exc:
        logger.warning("Lead delivery audit failed: %s", type(exc).__name__)
        return unavailable_report(now_str)

    total = stats.get("last_24h_total", 0)
    amo_ok = stats.get("last_24h_amocrm", 0)
    sheets_ok = stats.get("last_24h_sheets", 0)
    tg_ok = stats.get("last_24h_telegram", 0)
    meta_24h = _meta_24h_status()
    campaign_status = _campaign_status()
    meta_24h_line, meta_total_line = _meta_lines(meta_24h, stats.get("meta_total_forms_leads"))
    pending = stats.get("pending_retries", 0)
    no_leads = meta_24h is not None and meta_24h[0] == 0

    pct = lambda ok: f"{int(ok * 100 / total)}%" if total > 0 else "—"  # noqa: E731
    icon = lambda ok: "⚪️" if total == 0 else ("🟢" if ok >= total else "🟡")  # noqa: E731
    status_icon, footer_note = _report_banner(meta_24h, stats, campaign_status, no_leads)

    lines = [
        "🛡 <b>OISHA-OS: 24/7 AVTOMATLASHTIRISH HOLAT HISOBOTI</b>",
        "━━━━━━━━━━━━━━━━━━━━",
        f"📅 <b>Vaqt:</b> {now_str}",
        f"⚡️ <b>Tizim holati:</b> {status_icon}",
        "",
        "📊 <b>Oxirgi 24 soatdagi lidlar oqimi:</b>",
        meta_24h_line,
        *review_lines(meta_24h),
        f"• Yetkazish jurnalida yangilangan lidlar: <b>{total} ta</b>",
        f"• {icon(amo_ok)} <b>AmoCRM:</b> {amo_ok}/{total} ({pct(amo_ok)})",
        f"• {icon(sheets_ok)} <b>Google Sheets:</b> {sheets_ok}/{total} ({pct(sheets_ok)} kiritilgan)",
        f"• {icon(tg_ok)} <b>Telegram Guruhi:</b> {tg_ok}/{total} ({pct(tg_ok)} xabar yuborilgan)",
        "",
        "🎬 <b>Kreativlar samaradorligi (24 soat):</b>",
        *_format_creative_lines(summary),
        "",
        *build_loss_lines(),
        *build_seller_lines(),
        "⚙️ <b>Baza va Integratsiyalar:</b>",
        meta_total_line,
        *format_campaign_status_lines(campaign_status, no_leads=no_leads),
        "• Google Sheets jadvallari: <code>UTC Outsource & Inhouse</code>",
        "• AmoCRM voronkalari: <code>Sotuv Boʻlimi (#11162698) & UTC (#11322658)</code>",
        f"• Jurnalda yetkazilishi tugamagan lidlar: <b>{pending} ta</b>",
        *_capi_telemetry_lines(),
        queue_line(stats.get("capi_queue")),
        "━━━━━━━━━━━━━━━━━━━━",
        footer_note,
    ]
    return "\n".join(lines)


async def send_daily_status_report() -> bool:
    """Send daily integration health report to the Marketing group only.

    The "Yangi lid" (Target Leads) topic is reserved for real lead cards;
    the status report must not be posted there.
    """
    # Meta Graph / DB calls block; keep them off the worker's event loop (lead ingestion runs there).
    summary = await asyncio.to_thread(get_creative_summary)
    text = await asyncio.to_thread(build_status_report_text, summary)
    buttons = await asyncio.to_thread(build_creative_buttons, summary)
    reply_markup = {"inline_keyboard": buttons} if buttons else None

    # Marketing group (Jon Branding | Marketing -> AI Hisobot topic #42)
    mktg_chat_id = getattr(settings, "MARKETING_REPORT_CHAT_ID", None) or real_id(-1009000001013)
    mktg_topic_id = getattr(settings, "MARKETING_REPORT_TOPIC_ID", None) or 42
    ok_mktg = await asyncio.to_thread(_send_tg_message, text, mktg_chat_id, mktg_topic_id, reply_markup=reply_markup)

    if ok_mktg:
        logger.info("[LEADGEN REPORTER] Status report sent to marketing")
    return bool(ok_mktg)


async def leadgen_watchdog_and_reporter_loop() -> None:
    """24/7 background worker: auto-retries failed channels every 60s, reports daily."""
    logger.info("[LEADGEN WATCHDOG] 24/7 self-healing and reporter loop started")
    await asyncio.sleep(10)

    last_reported_date: Optional[str] = None

    while True:
        try:
            # 1. Self-healing retry for any dropped channels
            recovered = await retry_pending_leadgen_deliveries()
            if recovered > 0:
                logger.info("[LEADGEN WATCHDOG] Auto-recovered %d pending deliveries", recovered)

            # 2. Daily report at 09:00 and 21:00 Tashkent time
            now = get_local_now()
            today_slot = f"{now.strftime('%Y-%m-%d')}_{now.hour}"

            if now.hour in (9, 21) and now.minute <= 5 and last_reported_date != today_slot:
                await send_daily_status_report()
                last_reported_date = today_slot

        except asyncio.CancelledError:
            logger.info("[LEADGEN WATCHDOG] Loop cancelled")
            break
        except Exception as exc:
            logger.error("[LEADGEN WATCHDOG] Loop error: %s", exc, exc_info=True)

        await asyncio.sleep(60)
