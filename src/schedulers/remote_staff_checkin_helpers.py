"""State deduplication, formatting, and telephony/amoCRM fetch helpers for remote staff check-ins."""
from __future__ import annotations

import hashlib
import json
import logging
import os
from datetime import datetime
from typing import Any, Dict, List, Optional

from src.local_storage import legacy_connect

logger = logging.getLogger("RemoteStaffCheckin")

MIN_CHECKIN_INTERVAL_SECONDS = 45 * 60  # 45 daqiqa minimal oraliq
STATE_FILE = "data/checkin_state.json"
CONTEXT_FILE = "data/checkin_context.json"
SUMMARY_MAX_CHARS = 220


def get_checkin_state(
    db_path: str = "data/bot.db", state_file: str = STATE_FILE, kv_prefix: str = "CHECKIN"
) -> dict:
    """Retrieve persistent check-in deduplication state from JSON file and kv_settings."""
    state = {"last_hour_key": "", "last_sent_ts": 0, "last_text_hash": ""}

    # 1. Read from fast persistent JSON file
    if os.path.exists(state_file):
        try:
            with open(state_file, "r", encoding="utf-8") as f:
                data = json.load(f)
                state["last_hour_key"] = data.get("last_hour_key", "")
                state["last_sent_ts"] = int(data.get("last_sent_ts", 0))
                state["last_text_hash"] = data.get("last_text_hash", "")
                if state["last_hour_key"]:
                    return state
        except Exception as exc:
            logger.debug("[CHECKIN] Error reading state_file: %s", exc)

    # 2. Check kv_settings if state file empty
    try:
        conn = legacy_connect(db_path, timeout=3.0)
        c = conn.cursor()
        c.execute(
            "SELECT key, value FROM kv_settings WHERE key IN (?, ?, ?)",
            (f"{kv_prefix}_LAST_HOUR_KEY", f"{kv_prefix}_LAST_SENT_TS", f"{kv_prefix}_LAST_TEXT_HASH"),
        )
        for k, v in c.fetchall():
            if k == f"{kv_prefix}_LAST_HOUR_KEY":
                state["last_hour_key"] = str(v or "")
            elif k == f"{kv_prefix}_LAST_SENT_TS":
                try:
                    state["last_sent_ts"] = int(float(v or 0))
                except (ValueError, TypeError):
                    pass
            elif k == f"{kv_prefix}_LAST_TEXT_HASH":
                state["last_text_hash"] = str(v or "")
        conn.close()
    except Exception as exc:
        logger.debug("[CHECKIN] Error reading kv_settings checkin state: %s", exc)

    return state


def save_checkin_dispatch(
    hour_key: str,
    sent_ts: int,
    text_hash: str,
    db_path: str = "data/bot.db",
    state_file: str = STATE_FILE,
    kv_prefix: str = "CHECKIN",
) -> None:
    """Save persistent check-in dispatch state to both JSON file and DB."""
    # 1. Write to state file first (always succeeds atomically)
    try:
        os.makedirs(os.path.dirname(state_file) or ".", exist_ok=True)
        tmp_file = f"{state_file}.tmp"
        payload = {
            "last_hour_key": hour_key,
            "last_sent_ts": sent_ts,
            "last_text_hash": text_hash,
            "updated_at": datetime.now().isoformat(),
        }
        with open(tmp_file, "w", encoding="utf-8") as f:
            json.dump(payload, f)
        os.replace(tmp_file, state_file)
    except Exception as exc:
        logger.warning("[CHECKIN] Error writing state file: %s", exc)

    # 2. Write to DB as backup
    try:
        now_iso = datetime.now().isoformat()
        conn = legacy_connect(db_path, timeout=5.0)
        c = conn.cursor()
        c.execute(
            """
            INSERT OR REPLACE INTO kv_settings (key, value, updated_at)
            VALUES (?, ?, ?), (?, ?, ?), (?, ?, ?)
            """,
            (
                f"{kv_prefix}_LAST_HOUR_KEY", hour_key, now_iso,
                f"{kv_prefix}_LAST_SENT_TS", str(sent_ts), now_iso,
                f"{kv_prefix}_LAST_TEXT_HASH", text_hash, now_iso,
            ),
        )
        conn.commit()
        conn.close()
    except Exception as exc:
        logger.debug("[CHECKIN] DB save backup notice: %s", exc)


def can_dispatch_checkin(
    now: datetime,
    text: str,
    force: bool = False,
    db_path: str = "data/bot.db",
    state_file: str = STATE_FILE,
    kv_prefix: str = "CHECKIN",
) -> tuple[bool, str]:
    """Check deduplication rules to guarantee: bitta narsani ketma-ket ikki marta yubormasin."""
    if force:
        return True, "forced"

    hour_key = now.strftime("%Y-%m-%d-%H")
    text_hash = hashlib.sha256(text.strip().encode("utf-8")).hexdigest()
    state = get_checkin_state(db_path=db_path, state_file=state_file, kv_prefix=kv_prefix)

    # 1. Bir soat ichida qayta yubormaslik
    if state["last_hour_key"] == hour_key:
        return False, f"already_sent_this_hour_{hour_key}"

    # 2. Kamida 45 daqiqa cooldown
    elapsed = int(now.timestamp()) - state["last_sent_ts"]
    if 0 <= elapsed < MIN_CHECKIN_INTERVAL_SECONDS:
        return False, f"cooldown_active_{elapsed}s_of_{MIN_CHECKIN_INTERVAL_SECONDS}s"

    # 3. Aynan bir xil matnni takrorlamaslik
    if state["last_text_hash"] and state["last_text_hash"] == text_hash:
        return False, "duplicate_identical_content"

    return True, "ok"


def is_work_hour(now: datetime) -> bool:
    """Check if current time is within business hours (10:00 - 19:00, Mon-Sat)."""
    if now.weekday() == 6:  # Sunday
        return False
    return 10 <= now.hour <= 19


def format_phone(phone: str) -> str:
    cleaned = "".join(ch for ch in str(phone or "") if ch.isdigit() or ch == "+")
    if not cleaned:
        return str(phone or "")
    digits = cleaned.lstrip("+")
    if len(digits) == 9:
        digits = "998" + digits
    if len(digits) == 12 and digits.startswith("998"):
        return f"+998 ({digits[3:5]}) {digits[5:8]}-{digits[8:10]}-{digits[10:12]}"
    return phone


def format_duration(seconds: int) -> str:
    seconds = int(seconds or 0)
    m, s = divmod(seconds, 60)
    h, m = divmod(m, 60)
    if h:
        return f"{h} soat {m} daqiqa"
    if m:
        return f"{m} daqiqa" if s == 0 else f"{m} daqiqa {s} soniya"
    return f"{s} soniya"


def format_handle(tg_handle: str) -> str:
    if not (tg_handle or "").strip("@ "):
        return ""
    try:
        from src.services.core.sales_staff_copilot import get_known_staff_user_id

        known_id = get_known_staff_user_id(tg_handle)
        if known_id:
            return f'<a href="tg://user?id={known_id}">@{tg_handle.lstrip("@")}</a>'
    except Exception:
        logger.debug("[CHECKIN] Known staff ID lookup skipped for %s", tg_handle)
    return tg_handle if tg_handle.startswith("@") else f"@{tg_handle}"


def addressee(seller_name: str, handle: str) -> str:
    from src.services.core.staff_address import normalize_staff_address

    seller_name = normalize_staff_address(seller_name)
    return f"{seller_name} ({handle})" if handle else seller_name


def fetch_recent_calls_for_rep(
    rep_emails: List[str],
    start_ts: int,
    end_ts: int,
) -> Optional[Dict[str, Any]]:
    email = os.environ.get("MOIZVONKI_EMAIL", "")
    api_key = os.environ.get("MOIZVONKI_API_KEY", "")
    domain = os.environ.get("MOIZVONKI_DOMAIN", "")
    if not email or not api_key:
        return None

    try:
        from scripts.daily_sales_calls_report import fetch_calls

        calls = fetch_calls(email, api_key, start_ts, end_ts, domain)
        rep_emails_lower = {e.lower() for e in rep_emails}
        rep_calls = [
            c for c in calls
            if (c.get("user_account") or "").lower() in rep_emails_lower
        ]
        total = len(rep_calls)
        answered_calls = [c for c in rep_calls if int(c.get("answered") or 0) == 1]
        answered = len(answered_calls)
        missed = total - answered
        solid = sum(1 for c in answered_calls if int(c.get("duration") or 0) >= 180)
        talk_sec = sum(int(c.get("duration") or 0) for c in answered_calls)

        answered_clients = [
            {
                "number": c.get("client_number") or "",
                "name": c.get("client_name") or "",
                "duration": int(c.get("duration") or 0),
            }
            for c in answered_calls
        ]

        return {
            "total": total,
            "answered": answered,
            "missed": missed,
            "solid": solid,
            "total_talk_sec": talk_sec,
            "answered_clients": answered_clients,
        }
    except Exception as exc:
        logger.debug("[CHECKIN] Telephony fetch non-blocking fallback: %s", exc)
        return None


def _analysis_summary(note_text: str) -> str:
    """``[AI_CALL_ANALYSIS] ...`` qaydidan sarlavhadan keyingi birinchi mazmunli qator."""
    lines = [ln.strip() for ln in str(note_text or "").splitlines()]
    for ln in lines[1:]:
        if ln:
            return ln[:SUMMARY_MAX_CHARS]
    return ""


async def fetch_call_summaries(
    answered_clients: List[Dict[str, Any]], amocrm: Any = None, max_items: int = 3
) -> List[str]:
    """Javob berilgan qoʻngʻiroqlar boʻyicha amoCRMʼdagi Oisha AI tahlil xulosalari (raqamsiz)."""
    if amocrm is None:
        try:
            from src.context import app_ctx

            amocrm = getattr(app_ctx, "amocrm", None)
        except Exception:
            amocrm = None
    if amocrm is None or not answered_clients:
        return []

    from src.services.call_analytics.helpers import ANALYSIS_MARKER

    summaries: List[str] = []
    seen: set[str] = set()
    for client in sorted(answered_clients, key=lambda c: -int(c.get("duration") or 0)):
        number = "".join(ch for ch in str(client.get("number") or "") if ch.isdigit())
        if not number or number in seen:
            continue
        seen.add(number)
        try:
            leads = await amocrm.search_leads(number, limit=1)
            if not leads:
                continue
            notes = await amocrm.get_lead_notes(int(leads[0]["id"]))
        except Exception as exc:
            logger.debug("[CHECKIN] amoCRM tahlil oʻqilmadi: %s", exc)
            continue
        texts = [
            str((n.get("params") or {}).get("text") or "")
            for n in notes
            if ANALYSIS_MARKER in str((n.get("params") or {}).get("text") or "")
        ]
        summary = _analysis_summary(texts[0]) if texts else ""
        if summary:
            summaries.append(summary)
        if len(summaries) >= max_items:
            break
    return summaries
