"""Read-only delivery and CAPI evidence for the marketing report."""
import datetime
import logging
import sqlite3

from src.services.core.instagram.leadgen_history import open_ledger

logger = logging.getLogger("LeadgenStatusReporter")


def _queue(db):
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='capi_local_leads'").fetchone():
        return db.execute(
            """SELECT count(*),
                      count(CASE WHEN q.attempts>0 AND COALESCE(r.state,'') NOT IN ('sending','uncertain') THEN 1 END),
                      count(CASE WHEN r.state IN ('sending','uncertain') THEN 1 END)
               FROM capi_lead_queue q LEFT JOIN capi_local_leads r USING(leadgen_id)"""
        ).fetchone()
    return db.execute(
        "SELECT count(*), count(CASE WHEN attempts > 0 THEN 1 END) FROM capi_lead_queue"
    ).fetchone()


def audit_leadgen_health():
    from src.services.core.instagram import leadgen_delivery, leadgen_watchdog

    since = (datetime.datetime.now() - datetime.timedelta(hours=24)).isoformat()
    with open_ledger(leadgen_delivery._DB_PATH, read_only=True) as db:
        db.execute("BEGIN")
        row = db.execute(
            """SELECT count(*), count(CASE WHEN amocrm_ok=1 THEN 1 END),
                      count(CASE WHEN sheets_ok=1 THEN 1 END), count(CASE WHEN telegram_ok=1 THEN 1 END),
                      count(CASE WHEN amocrm_ok IS NOT 1 OR sheets_ok IS NOT 1 OR telegram_ok IS NOT 1 THEN 1 END)
               FROM deliveries WHERE updated_at >= ?""", (since,),
        ).fetchone()
        try:
            queue = _queue(db)
        except sqlite3.Error as exc:
            logger.warning("CAPI Lead queue unavailable: %s", type(exc).__name__)
            queue = None
    return {
        "last_24h_total": row[0], "last_24h_amocrm": row[1], "last_24h_sheets": row[2],
        "last_24h_telegram": row[3], "pending_retries": row[4], "capi_queue": queue,
        "meta_total_forms_leads": leadgen_watchdog._meta_lifetime_leads_count(),
    }


def queue_line(queue):
    if queue is None:
        return "• ⚠️ <b>CAPI Lead navbati:</b> tekshirilmadi"
    count, retries = queue[:2]
    note = f", {queue[2]} ta yuborish natijasini tekshirish kerak" if len(queue) == 3 and queue[2] else ""
    return f"• <b>CAPI Lead navbati:</b> {count} ta (qayta urinish: {retries} ta{note})"


def review_lines(meta):
    if not meta:
        return []
    lines = []
    if len(meta) > 2:
        held, waiting = meta[2:]
        if held:
            lines.append(f"• ⚠️ Telefon raqamini tekshirish kerak: <b>{held} ta</b>. CRM qaydi yoʻq.")
        if waiting:
            lines.append(f"• ⏳ CRM qaydi kutilmoqda: <b>{waiting} ta</b> (kutish muddati tugamagan)")
    return lines


def unavailable_report(now):
    return "\n".join([
        "🛡 <b>OISHA-OS: 24/7 AVTOMATLASHTIRISH HOLAT HISOBOTI</b>",
        f"📅 <b>Vaqt:</b> {now}",
        "🔴 Yetkazish jurnali ochilmadi. Meta va CRM mosligi tekshirilmadi.",
        queue_line(None),
    ])
