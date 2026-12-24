"""Meta ↔ AmoCRM lead solishtirmasi (reconciliation alert).

Har 15 daqiqada Meta'dagi so'nggi 24 soatlik leadlar Oisha yetkazish bazasi
(``deliveries.amocrm_ok``) bilan solishtiriladi. 30 daqiqadan eski, lekin
AmoCRM'ga yetmagan lead bo'lsa — texnik chatga alert.

Nega kerak: 2026-09-30..10-02 da 68 ta lead 2 kun jim yo'qoldi — poller
"Routed" deb yozib turdi, hech qaysi alert ishlamadi. Bu tekshiruv natijaga
(Meta soni == AmoCRM soni) qaraydi, jarayon loglariga emas.
"""
from __future__ import annotations

import asyncio
import datetime
import logging
import os
import sqlite3
from contextlib import closing
from typing import Any, Dict, Iterable, List, Optional, Tuple

logger = logging.getLogger("LeadgenReconciliation")

_INTERVAL_SEC = int(os.getenv("LEADGEN_RECONCILE_INTERVAL_SEC", "900"))
_GRACE_MIN = int(os.getenv("LEADGEN_RECONCILE_GRACE_MIN", "30"))
_WINDOW_HOURS = int(os.getenv("LEADGEN_RECONCILE_WINDOW_HOURS", "24"))
_REALERT_SEC = int(os.getenv("LEADGEN_RECONCILE_REALERT_SEC", "3600"))

_state: Dict[str, Any] = {"last_alert_at": 0.0}


def find_missing(
    meta_leads: Iterable[Tuple[str, datetime.datetime]],
    delivered_ids: Iterable[str],
    now: datetime.datetime,
    grace_min: int = _GRACE_MIN,
) -> List[Tuple[str, datetime.datetime]]:
    """Grace'dan eski, lekin AmoCRM'ga yetmagan Meta leadlari (eng eskisi birinchi)."""
    delivered = set(delivered_ids)
    cutoff = now - datetime.timedelta(minutes=grace_min)
    missing = [(lid, ct) for lid, ct in meta_leads if ct <= cutoff and lid not in delivered]
    return sorted(missing, key=lambda x: x[1])


def _delivered_ids() -> List[str]:
    from src.services.core.instagram.leadgen_delivery import _DB_PATH

    from src.services.core.instagram.leadgen_history import open_ledger

    with open_ledger(_DB_PATH, read_only=True) as conn:
        conn.execute("BEGIN")
        ids = [r[0] for r in conn.execute("SELECT leadgen_id FROM deliveries WHERE amocrm_ok = 1")]
        if conn.execute("SELECT 1 FROM sqlite_master WHERE name='deliveries_archive'").fetchone():
            ids.extend(r[0] for r in conn.execute("SELECT leadgen_id FROM deliveries_archive WHERE amocrm_ok=1"))
        return ids


def _hunter_confirmed_ids() -> List[str]:
    """Hunter amoCRMʼda tasdiqlagan Meta lidlari (yangi bitim yoki mavjud bitimga izoh).

    Hunter qayta urinish navbati lidni yetkazganda yetkazish jurnaliga
    (``deliveries``) har doim yozilmaydi. Hisobot bunday lidni "yetmagan"
    deb sanamasligi uchun Hunter yozuvi ham dalil hisoblanadi.
    """
    from src import local_storage

    try:
        path = local_storage.configured_path()
        if path is None or not path.is_file():
            return []
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=5)) as db:
            rows = db.execute(
                """SELECT DISTINCT substr(external_id, 9) FROM hunter_candidates
                   WHERE source='meta_lead_ads' AND external_id GLOB 'leadgen:?*'
                     AND state IN ('sent','duplicate')
                     AND typeof(lead_id)='integer' AND lead_id>0"""
            ).fetchall()
    except (OSError, ValueError, sqlite3.Error) as exc:
        logger.warning("[RECONCILE] Hunter evidence unavailable: %s", type(exc).__name__)
        return []
    return [row[0] for row in rows if row[0]]


def _confirmed_ids() -> List[str]:
    return _delivered_ids() + _hunter_confirmed_ids()


def _phone_issues() -> dict[str, str]:
    from src.services.core.instagram.leadgen_delivery import _DB_PATH
    from src.services.core.instagram.leadgen_history import open_ledger

    with open_ledger(_DB_PATH, read_only=True) as db:
        db.execute("BEGIN")
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        issues = {}
        if "meta_phone_gaps" in tables:
            issues.update((row[0], "missing_phone") for row in db.execute("SELECT leadgen_id FROM meta_phone_gaps"))
        if "meta_phone_holds" in tables:
            issues.update(db.execute(
                "SELECT leadgen_id,reason FROM meta_phone_holds WHERE reason IN ('invalid_phone','phone_conflict')"
            ))
        return issues


def classify(meta, delivered, now):
    overdue = find_missing(meta, delivered, now)
    waiting = len({mid for mid, _ in meta} - set(delivered)) - len(overdue)
    if not overdue:
        return [], {}, waiting
    try:
        issues = _phone_issues()
    except (OSError, sqlite3.Error) as exc:
        # A missing diagnosis must not suppress the delivery alarm.
        logger.warning("[RECONCILE] Phone diagnostics unavailable: %s", type(exc).__name__)
        issues = {}
    held = {mid: issues[mid] for mid, _ in overdue if mid in issues}
    return [(mid, ct) for mid, ct in overdue if mid not in held], held, waiting


def _meta_leads(since: datetime.datetime) -> List[Tuple[str, datetime.datetime]]:
    from src.schedulers import meta_leadgen_scheduler as m

    token = m._get_page_token()
    if not token:
        raise RuntimeError("Meta unavailable")
    version = os.getenv("META_GRAPH_API_VERSION", "v19.0").strip() or "v19.0"
    rows: Dict[str, datetime.datetime] = {}
    # The intake poller can fall back to a partial, cached list. An audit cannot.
    page = os.getenv("META_PAGE_ID", "103894334533931").strip()
    forms = m._get_pages(f"https://graph.facebook.com/{version}/{page}/leadgen_forms", token, "id,status")
    for form in forms:
        if form["status"] != "ACTIVE":
            continue
        form_id = form["id"]
        url = f"https://graph.facebook.com/{version}/{form_id}/leads"
        for lead in m._get_pages(url, token, "id,created_time"):
            ct = datetime.datetime.fromisoformat(lead["created_time"])
            if ct.tzinfo:
                ct = ct.astimezone(datetime.timezone.utc).replace(tzinfo=None)
            if ct >= since and lead.get("id"):
                rows[str(lead["id"])] = ct
    return list(rows.items())


def _format_alert(missing: List[Tuple[str, datetime.datetime]], meta_total: int, now: datetime.datetime) -> str:
    oldest_h = (now - missing[0][1]).total_seconds() / 3600
    ids = "\n".join(f"• <code>{lid}</code>" for lid, _ in missing[:5])
    more = f"\n… yana {len(missing) - 5} ta" if len(missing) > 5 else ""
    return (
        "🚨 <b>[OISHA: LEADLAR AMOCRM'GA YETMAYAPTI]</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"Meta (so'nggi {_WINDOW_HOURS} soat): <b>{meta_total}</b> lead\n"
        f"AmoCRM'ga yetmagan: <b>{len(missing)}</b> ta (eng eskisi {oldest_h:.1f} soat)\n"
        f"{ids}{more}\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "🔎 oisha-leads logini tekshiring (userbot-auth workflow → step=leads)."
    )


def _review_alert(held):
    labels = {"phone_conflict": "raqamlar farqli", "invalid_phone": "raqam xato", "missing_phone": "raqam yoʻq"}
    rows = [f"• <code>{mid}</code> — {labels[reason]}" for mid, reason in list(held.items())[:5]]
    return "\n".join([f"⚠️ Telefon raqamini tekshirish kerak: <b>{len(held)} ta</b>", *rows])


async def reconcile_once(now: Optional[datetime.datetime] = None) -> int:
    """Bir marta solishtiradi; yetmagan leadlar sonini qaytaradi."""
    from src.services.core.instagram.leadgen_watchdog import send_admin_alert

    now = now or datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    meta = await asyncio.to_thread(_meta_leads, now - datetime.timedelta(hours=_WINDOW_HOURS))
    delivered = await asyncio.to_thread(_confirmed_ids)
    missing, held, _ = await asyncio.to_thread(classify, meta, delivered, now)
    failures = {mid for mid, _ in missing}
    previous = _state.get("open", set())
    # Exiting the sliding window is not evidence of delivery. Keep unresolved IDs
    # in memory so that a later, unrelated recovery cannot clear them.
    unresolved = previous.difference(delivered)
    mono = asyncio.get_running_loop().time()
    if missing or held:
        changed = failures - _state.get("failures", set()) or held.keys() - previous
        due = not _state["last_alert_at"] or mono - _state["last_alert_at"] >= _REALERT_SEC
        if changed or due:
            parts = [_format_alert(missing, len(meta), now)] if missing else []
            if held:
                parts.append(_review_alert(held))
            if await asyncio.to_thread(send_admin_alert, "\n".join(parts), True):
                _state["last_alert_at"] = mono
            else:
                _state["last_alert_at"] = 0.0
        logger.warning("[RECONCILE] missing=%d held=%d total=%d", len(missing), len(held), len(meta))
    elif previous and not unresolved:
        await asyncio.to_thread(
            send_admin_alert,
            f"✅ <b>[OISHA] Leadlar tiklandi</b> — avvalgi {len(previous)} ta lid uchun CRM qaydi topildi.",
            True,
        )
        _state["last_alert_at"] = 0.0
    _state.update(open=unresolved | failures | held.keys(), failures=failures)
    return len(missing)


async def leadgen_reconciliation_loop() -> None:
    logger.info("[RECONCILE] Loop started (interval=%ds, grace=%dmin)", _INTERVAL_SEC, _GRACE_MIN)
    await asyncio.sleep(120)
    while True:
        try:
            await reconcile_once()
        except asyncio.CancelledError:
            break
        except Exception as exc:
            logger.warning("[RECONCILE] Tekshiruv xatosi: %s", type(exc).__name__)
        await asyncio.sleep(_INTERVAL_SEC)
