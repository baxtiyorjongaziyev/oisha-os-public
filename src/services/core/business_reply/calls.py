"""AmoCRM qoʻngʻiroq zapislari va transkripsiyalarini yigʻish hamda joyida matnga oʻgirish.

Avval bazadagi `call_analyses`, `mrjon_call_transcripts` va amoCRM izohlaridagi mavjud
tahlil/transkriptlar olinadi. Hali transkripsiyalanmagan audio zapis (`call_in`/`call_out`)
uchun esa faqat ishonchli HTTPS manzillardan (`amocrm.*`/`kommo.*`/`moizvonki.*`) yuklab
olinib STT qilinadi va alohida `mrjon_call_transcripts` jadvaliga saqlanadi (`call_analyses`
tahlil navbatini buzmaslik uchun).
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
from collections import OrderedDict
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)

MAX_DB_CALLS = 5
MAX_LIVE_TRANSCRIPTS = 2
MIN_CALL_SECONDS = 5
TRANSCRIBE_TIMEOUT = 25.0
_CACHE_MAX = 128
_TRUSTED_AUDIO_DOMAINS = ("amocrm.ru", "amocrm.com", "kommo.com", "moizvonki.ru")
_TRANSCRIPT_CACHE: "OrderedDict[str, Tuple[str, bool]]" = OrderedDict()
_INFLIGHT_LOCKS: Dict[str, asyncio.Lock] = {}


def _digits(phone: str) -> str:
    return re.sub(r"\D+", "", str(phone or ""))


def _fmt_time(value: Any) -> str:
    if isinstance(value, (int, float)) and value > 0:
        value = datetime.fromtimestamp(value, timezone.utc)
    if isinstance(value, datetime):
        from src.time_utils import get_local_now

        return value.astimezone(get_local_now().tzinfo).strftime("%d.%m %H:%M")
    return str(value or "")[:16]


def _trusted_audio_domains() -> Tuple[str, ...]:
    extra = (os.getenv("MOIZVONKI_DOMAIN") or "").strip().lower()
    host = urlsplit(f"https://{extra}").hostname if extra and "://" not in extra else urlsplit(extra).hostname
    if host and host not in _TRUSTED_AUDIO_DOMAINS:
        return (*_TRUSTED_AUDIO_DOMAINS, host)
    return _TRUSTED_AUDIO_DOMAINS


def is_trusted_audio_url(url: str) -> bool:
    """Faqat ishonchli HTTPS CRM/telefoniy domenlaridan audio yuklashga ruxsat."""
    parts = urlsplit(str(url or "").strip())
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or not host:
        return False
    return any(host == dom or host.endswith(f".{dom}") for dom in _trusted_audio_domains())


def _lock_for(key: str) -> asyncio.Lock:
    lock = _INFLIGHT_LOCKS.get(key)
    if lock is None:
        if len(_INFLIGHT_LOCKS) > 256:
            for k in list(_INFLIGHT_LOCKS)[:128]:
                if not _INFLIGHT_LOCKS[k].locked():
                    _INFLIGHT_LOCKS.pop(k, None)
        lock = _INFLIGHT_LOCKS.setdefault(key, asyncio.Lock())
    return lock


def _remember_transcript(key: str, transcript: str, persisted: bool) -> None:
    if not key or not transcript:
        return
    _TRANSCRIPT_CACHE[key] = (transcript, persisted)
    _TRANSCRIPT_CACHE.move_to_end(key)
    while len(_TRANSCRIPT_CACHE) > _CACHE_MAX:
        _TRANSCRIPT_CACHE.popitem(last=False)


def _unpack_db_row(item: Any) -> Tuple[str, str, Any, Any, Any, Any, Any]:
    if isinstance(item, dict):
        return (
            str(item.get("call_id") or ""),
            str(item.get("audio_url") or ""),
            item.get("analyzed_at"),
            item.get("summary"),
            item.get("outcome"),
            item.get("next_steps"),
            item.get("transcript"),
        )
    seq = list(item)
    if len(seq) == 5:
        when, summary, outcome, next_steps, transcript = seq
        return "", "", when, summary, outcome, next_steps, transcript
    call_id, audio_url, when, summary, outcome, next_steps, transcript = (seq + [None] * 7)[:7]
    return str(call_id or ""), str(audio_url or ""), when, summary, outcome, next_steps, transcript


async def _ensure_transcript_table(conn: Any) -> None:
    from src.services.api_server.helpers import _maybe_await

    await _maybe_await(
        conn.execute(
            "CREATE TABLE IF NOT EXISTS mrjon_call_transcripts ("
            "call_id TEXT PRIMARY KEY, lead_id INTEGER DEFAULT 0, audio_url TEXT DEFAULT '', "
            "caller_phone TEXT DEFAULT '', duration_seconds INTEGER DEFAULT 0, "
            "transcript TEXT NOT NULL, created_at TEXT DEFAULT CURRENT_TIMESTAMP)"
        )
    )


def _append_analysis_item(
    item: Any, rows: List[str], seen_ids: Set[str], seen_urls: Set[str]
) -> None:
    call_id, audio_url, when, summary, outcome, next_steps, transcript = _unpack_db_row(item)
    if transcript:
        if call_id:
            seen_ids.add(call_id)
        if audio_url:
            seen_urls.add(audio_url)
    rows.append(
        f"[{str(when or '')[:16]}] xulosa: {str(summary or '')[:500]}; "
        f"natija: {outcome or '-'}; keyingi qadam: {next_steps or '-'}"
    )
    if transcript:
        rows.append(f"transkript: {str(transcript)[:1800]}")


async def _query_mrjon_transcripts(
    conn: Any,
    ids: List[int],
    safe_tail: str,
    rows: List[str],
    seen_ids: Set[str],
    seen_urls: Set[str],
) -> None:
    from src.services.api_server.helpers import _maybe_await

    t_sql = (
        "SELECT call_id, audio_url, created_at, duration_seconds, transcript "
        "FROM mrjon_call_transcripts "
        "WHERE lead_id IN (?, ?, ?, ?) OR (? != '' AND caller_phone LIKE ?) "
        "ORDER BY created_at DESC LIMIT ?"
    )
    t_cur = await _maybe_await(conn.execute(t_sql, (*ids, safe_tail, f"%{safe_tail}", MAX_DB_CALLS)))
    for item in await _maybe_await(t_cur.fetchall()) or []:
        c_id, a_url, when, dur, tr = (
            (
                item.get("call_id"),
                item.get("audio_url"),
                item.get("created_at"),
                item.get("duration_seconds"),
                item.get("transcript"),
            )
            if isinstance(item, dict)
            else (list(item) + [None] * 5)[:5]
        )
        if c_id and str(c_id) in seen_ids:
            continue
        if tr:
            if c_id:
                seen_ids.add(str(c_id))
            if a_url:
                seen_urls.add(str(a_url))
            rows.append(f"[{str(when or '')[:16]}] amoCRM zapis ({int(dur or 0)} s) transkript:\n{str(tr)[:1800]}")


async def _query_db_calls(
    db: Any, lead_ids: List[int], phone_tail: str
) -> Tuple[List[str], Set[str], Set[str]]:
    """Bazadagi `call_analyses` va `mrjon_call_transcripts` dan suhbatlarni oʻqish."""
    from src.services.api_server.helpers import _maybe_await

    valid_ids = [int(x) for x in lead_ids if int(x or 0) > 0]
    safe_tail = phone_tail if len(phone_tail) >= 7 else ""
    if db is None or not (valid_ids or safe_tail):
        return [], set(), set()

    ids = (valid_ids + [-1, -1, -1, -1])[:4]
    conn = await _maybe_await(db.get_connection())
    rows: List[str] = []
    seen_ids: Set[str] = set()
    seen_urls: Set[str] = set()

    sql = (
        "SELECT call_id, audio_url, analyzed_at, summary, outcome, next_steps, transcript "
        "FROM call_analyses "
        "WHERE lead_id IN (?, ?, ?, ?) OR (? != '' AND caller_phone LIKE ?) "
        "ORDER BY analyzed_at DESC LIMIT ?"
    )
    cursor = await _maybe_await(conn.execute(sql, (*ids, safe_tail, f"%{safe_tail}", MAX_DB_CALLS)))
    for item in await _maybe_await(cursor.fetchall()) or []:
        _append_analysis_item(item, rows, seen_ids, seen_urls)

    try:
        await _query_mrjon_transcripts(conn, ids, safe_tail, rows, seen_ids, seen_urls)
    except Exception:
        logger.debug("[BIZ-CALLS] mrjon_call_transcripts oʻqish oʻtkazildi", exc_info=True)

    return rows, seen_ids, seen_urls


def _extract_crm_analysis_notes(notes: List[Dict[str, Any]], seen_ids: Set[str]) -> List[str]:
    """AmoCRM izohlarida saqlangan AI tahlil yoki transkript matnlarini ajratib olish."""
    out: List[str] = []
    markers = ("ai call analysis", "transkript", "qoʻngʻiroq tahlili", "xulosa:")
    for note in notes:
        params = note.get("params") or {}
        text = str(params.get("text") or note.get("text") or "").strip()
        if not text:
            continue
        if any(cid and f"Call ID: {cid}" in text for cid in seen_ids):
            continue
        low = text.lower().replace("\u0027", "\u02bb")
        if any(m in low for m in markers):
            when = _fmt_time(int(note.get("created_at") or 0)) if note.get("created_at") else ""
            out.append(f"[{when}] CRM qoʻngʻiroq qaydi: {text[:1500]}")
        if len(out) >= 3:
            break
    return out


def _collect_uncached_recordings(
    analyzer: Any,
    notes: List[Dict[str, Any]],
    seen_ids: Set[str],
    seen_urls: Set[str],
) -> List[Tuple[int, str, str, int, str, str, int]]:
    """Hali transkripti yoʻq va ishonchli URL li yangi qoʻngʻiroq yozuvlarini topish."""
    sorted_notes = sorted(notes, key=lambda n: int(n.get("created_at") or 0), reverse=True)
    candidates: List[Tuple[int, str, str, int, str, str, int]] = []
    for note in sorted_notes:
        if not analyzer._looks_like_call_note(note):
            continue
        params = note.get("params") or {}
        audio_url = analyzer._find_audio_url(note) or analyzer._find_audio_url(params)
        if not audio_url or audio_url in seen_urls or not is_trusted_audio_url(audio_url):
            continue
        duration = analyzer._extract_call_duration_seconds(note)
        note_type = str(note.get("note_type") or "").lower()
        if note_type in ("call_in", "call_out", "10", "11") and duration < MIN_CALL_SECONDS:
            continue
        src_lead = int(note.get("_source_lead_id") or 0)
        entity_lead = src_lead or (int(note.get("entity_id") or 0) if str(note.get("entity_type") or "") == "leads" else 0)
        call_id = analyzer._extract_call_id(note, entity_lead, audio_url)
        if call_id in seen_ids:
            continue
        seen_ids.add(call_id)
        seen_urls.add(audio_url)
        direction = "kiruvchi" if note_type in ("call_in", "10") else "chiquvchi"
        created = int(note.get("created_at") or 0)
        phone = analyzer._extract_phone_from_note(note)
        candidates.append((created, call_id, audio_url, duration, direction, phone, src_lead))
        if len(candidates) >= MAX_LIVE_TRANSCRIPTS:
            break
    return candidates


async def _persist_transcript(
    db: Any, call_id: str, lead_id: int, audio_url: str, phone: str, duration: int, transcript: str
) -> bool:
    from src.services.api_server.helpers import _maybe_await

    if db is None or not hasattr(db, "get_connection") or not call_id or not transcript:
        return False
    try:
        conn = await _maybe_await(db.get_connection())
        await _ensure_transcript_table(conn)
        await _maybe_await(
            conn.execute(
                "INSERT OR REPLACE INTO mrjon_call_transcripts "
                "(call_id, lead_id, audio_url, caller_phone, duration_seconds, transcript) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (call_id, int(lead_id or 0), audio_url, phone, int(duration or 0), transcript),
            )
        )
        await _maybe_await(conn.commit())
        return True
    except Exception as exc:
        logger.debug("[BIZ-CALLS] transkript bazaga yozilmadi: %s", type(exc).__name__)
        return False


async def _run_stt(analyzer: Any, audio_bytes: bytes, mime_type: str, phone: str) -> Optional[str]:
    try:
        transcript = await analyzer._transcribe_inline(audio_bytes, mime_type, caller_phone=phone)
    except Exception as exc:
        logger.info("[BIZ-CALLS] Gemini STT oʻtkazildi (%s), fallback sinanadi", type(exc).__name__)
        transcript = None
    if not transcript:
        transcript = await analyzer._transcribe_openai(audio_bytes, mime_type)
    if not transcript and getattr(analyzer, "free_ai_router", None) is not None:
        stt_res = await analyzer.free_ai_router.transcribe_audio(audio_bytes, mime_type)
        transcript = (stt_res.text if stt_res else "") or None
        if transcript:
            from src.services.call_analytics.helpers import _looks_like_stt_hallucination

            if _looks_like_stt_hallucination(transcript):
                transcript = None
    return transcript.strip() if transcript and transcript.strip() else None


async def _transcribe_one(
    analyzer: Any,
    *,
    db: Any,
    created_at: int,
    call_id: str,
    audio_url: str,
    duration: int,
    direction: str,
    phone: str,
    lead_id: int,
) -> Optional[str]:
    if not is_trusted_audio_url(audio_url):
        return None
    when = _fmt_time(created_at) if created_at else ""
    header = f"[{when}] amoCRM zapis ({direction}, {duration} s)"

    async with _lock_for(call_id or audio_url):
        cached = _TRANSCRIPT_CACHE.get(call_id) or _TRANSCRIPT_CACHE.get(audio_url)
        if cached:
            text, persisted = cached
            if not persisted and db is not None:
                ok = await _persist_transcript(db, call_id, lead_id, audio_url, phone, duration, text)
                _remember_transcript(call_id, text, ok)
                _remember_transcript(audio_url, text, ok)
            return f"{header} transkript:\n{text[:1800]}"

        fetched = await analyzer._fetch_audio_bytes(audio_url)
        if not fetched:
            return None
        audio_bytes, mime_type = fetched
        if (len(audio_bytes) / (1024 * 1024)) > float(getattr(analyzer, "max_audio_mb", 19) or 19):
            return None

        clean = await _run_stt(analyzer, audio_bytes, mime_type, phone)
        if not clean:
            return None
        persisted = await _persist_transcript(db, call_id, lead_id, audio_url, phone, duration, clean)
        _remember_transcript(call_id, clean, persisted)
        _remember_transcript(audio_url, clean, persisted)
        return f"{header} transkript:\n{clean[:1800]}"


async def load_call_context(
    *,
    db: Any,
    amo: Any,
    phone: str,
    lead_ids: List[int],
    crm_notes: List[Dict[str, Any]],
) -> List[str]:
    """Bazadagi va amoCRM dagi barcha qoʻngʻiroq zapis/transkriptlarini yigʻish."""
    tail = _digits(phone)[-9:]
    rows: List[str] = []
    seen_ids: Set[str] = set()
    seen_urls: Set[str] = set()

    try:
        db_rows, seen_ids, seen_urls = await _query_db_calls(db, lead_ids, tail)
        rows.extend(db_rows)
    except Exception as exc:
        logger.info("[BIZ-CALLS] call_analyses oʻqilmadi: %s", type(exc).__name__)

    if crm_notes:
        rows.extend(_extract_crm_analysis_notes(crm_notes, seen_ids))

    if amo is None or not crm_notes:
        return rows

    try:
        from src.services.core import call_analyzer

        analyzer = call_analyzer.CallAnalyzer(amocrm=amo, db=db)
        if phone and analyzer._is_excluded_phone(phone):
            return rows
        uncached = _collect_uncached_recordings(analyzer, crm_notes, seen_ids, seen_urls)
        live_rows: List[str] = []
        for created, call_id, audio_url, duration, direction, note_phone, src_lead in uncached:
            line = await asyncio.wait_for(
                _transcribe_one(
                    analyzer, db=db, created_at=created, call_id=call_id, audio_url=audio_url,
                    duration=duration, direction=direction, phone=phone or note_phone, lead_id=src_lead,
                ),
                timeout=TRANSCRIBE_TIMEOUT,
            )
            if line:
                live_rows.append(line)
        rows = live_rows + rows
    except Exception as exc:
        logger.info("[BIZ-CALLS] amoCRM zapis transkripsiyasi oʻtkazildi: %s", type(exc).__name__)

    return rows
