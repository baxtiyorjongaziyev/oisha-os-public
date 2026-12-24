"""Read historical Direct messages without replaying webhooks or storing transcripts."""
from __future__ import annotations

import re
import sqlite3
from collections import Counter
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote

from src.local_storage import shared_path
from src.settings import settings

from ..chat_manager import store
from . import direct_sources

_IG_ID = re.compile(r"[1-9][0-9]{0,24}")
_THIRD_PARTY = re.compile(
    r"\b(?:boshqa\s+(?:odam|inson|kishi)|birov|\w{1,40}ning\s+(?:raqam|nomer|telefon)i\b|"
    r"бошқа\s+(?:одам|инсон|киши)|\w{1,40}нинг\s+(?:рақам|номер|телефон)и\b|"
    r"(?:akam|ukam|singlim|opam|onam|otam|dadam|erim|ayolim|do.stim|menejerim|direktorim)"
    r"(?:ni(?:ng)?|ga)?\b|друго(?:й|го)\s+человек|"
    r"(?:his|her|their|someone else.s|another person.s)\s+(?:phone|number|contact)|"
    r"my\s+(?:friend|brother|sister|mother|father|boss|manager|wife|husband|colleague)\b|"
    r"(?:номер|телефон|контакт)\s+(?:моего|моей|друг[ао]|менеджера|брата|сестры|мужа|"
    r"жены|коллеги|мамы|папы|директора)|(?:его|е[её]|их|чужой)\s+(?:номер|телефон))",
    re.IGNORECASE,
)
_FIELDS = "id,updated_time,messages.limit(20){id,created_time,from,to,message}"
_ARCHIVE = """SELECT d.external_id,m.text FROM dialogs d
              JOIN dialog_messages m ON m.dialog_id=d.id
              WHERE d.channel='instagram' AND m.direction='in' AND m.author='client'"""
_LINKS = """SELECT d.external_id,r.amocrm_lead_id FROM dialogs d
            JOIN chat_requests r ON d.id=r.dialog_id
            WHERE d.channel='instagram' AND r.category='lead' AND r.amocrm_lead_id IS NOT NULL"""
_LOG = """SELECT substr(user_id,4),message_text FROM message_logs
          WHERE user_id GLOB 'ig_[1-9]*' AND is_ai_reply=0"""
_TURSO = """SELECT id, substr(user_id,4) AS sender, message_text FROM message_logs
            WHERE id>? AND user_id GLOB 'ig_[1-9]*' AND is_ai_reply=0 ORDER BY id LIMIT 250"""


@dataclass
class Inbox:
    """Distinct clues for one sender. Message counts can overlap across sources."""

    names: set[str] = field(default_factory=set)
    numbers: set[str] = field(default_factory=set)
    blocked: bool = False
    leads: set[int] = field(default_factory=set)
    messages: int = 0
    held_numbers: set[str] = field(default_factory=set)

    def add(self, text):
        if not isinstance(text, str) or not text.strip():
            return
        self.messages += 1
        if direct_sources.stopped(text) or _THIRD_PARTY.search(text):
            self.blocked = True
        candidates = self.held_numbers if self.blocked else self.numbers
        candidates.update(direct_sources.numbers(text))


def _sender(value, own):
    candidate = str(value)
    return candidate if candidate != own and _IG_ID.fullmatch(candidate) else ""


def _observe(raw, text, own, results):
    sender = _sender(raw, own)
    if not sender or not isinstance(text, str) or not text.strip():
        return False
    results.setdefault(sender, Inbox()).add(text)
    return True


def _read_local(path, source, own, results, counts):
    # Store initialization and ConnectionManager can both create or migrate files.
    if path.is_symlink() or not path.is_file():
        raise FileNotFoundError
    uri = path.absolute().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=5)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("BEGIN")
        for raw, text in db.execute(_ARCHIVE if source == "archive" else _LOG):
            if _observe(raw, text, own, results):
                counts[f"{source}_incoming"] += 1
        if source == "archive":
            for raw, lead in db.execute(_LINKS):
                sender = _sender(raw, own)
                if sender and type(lead) is int and lead > 0:
                    results.setdefault(sender, Inbox()).leads.add(lead)


def _thread(row, own, results, counts):
    counts["meta_threads"] += 1
    messages = row.get("messages")
    items = messages.get("data") if isinstance(messages, dict) else None
    if not isinstance(items, list) or not items:
        counts["meta_missing"] += 1
        return
    # Graph exposes bodies for at most the latest 20 messages in both directions.
    if len(items) >= 20 or (isinstance(messages.get("paging"), dict) and messages["paging"].get("next")):
        counts["meta_limited"] += 1
    seen = set()
    for item in items[:20]:
        if not isinstance(item, dict) or not isinstance(item.get("from"), dict):
            counts["meta_unverified"] += 1
            continue
        sender_info = item["from"]
        if str(sender_info.get("id")) == own:
            continue
        sender = _sender(sender_info.get("id"), own)
        recipients = item["to"].get("data") if isinstance(item.get("to"), dict) else None
        if (not sender or not isinstance(recipients, list) or len(recipients) != 1
                or not isinstance(recipients[0], dict) or str(recipients[0].get("id")) != own):
            counts["meta_unverified"] += 1
            continue
        mid, text = item.get("id"), item.get("message")
        if not isinstance(mid, str) or not mid or mid in seen or not isinstance(text, str) or not text.strip():
            continue
        seen.add(mid)
        target = results.setdefault(sender, Inbox())
        name = direct_sources.handle(sender_info.get("username"), explicit=True)
        if name:
            target.names.add(name)
        target.add(text)
        counts["meta_incoming"] += 1


def _fetch(graph, path, params, counts):
    # Keep only numeric diagnostics. The shared client masks generic transport errors.
    try:
        response = graph._get_json(path, params=params)
    except TimeoutError:
        counts["meta_timeout"] += 1
        return {}
    except (AttributeError, TypeError, ValueError):
        counts["meta_invalid"] += 1
        return {}
    if not isinstance(response, dict):
        counts["meta_invalid"] += 1
        return {}
    if response.get("ok") is True:
        return response
    code, status = response.get("error_code"), response.get("status_code")
    if type(code) is int and 0 < code < 2**31:
        counts["meta_error_code"] = code
    if type(status) is int and 100 <= status <= 599:
        counts["meta_status"] = status
    if code in (10, 102, 190, 200, 294) or status in (401, 403):
        counts["meta_permission"] += 1
        raise PermissionError
    if code in (4, 17, 32, 613) or status == 429:
        raise ValueError
    if status in (408, 504) or response.get("error") == "timeout":
        counts["meta_timeout"] += 1
    elif response.get("error") == "meta_graph_unreachable":
        counts["meta_unreachable"] += 1
    elif code not in (1, 2) and status not in (500, 502, 503):
        counts["meta_invalid"] += 1
    return response


def _verify_page(graph, page, own, counts):
    info = _fetch(graph, "me", {"fields": "id,instagram_business_account{id}"}, counts)
    actual = str(info.get("id"))
    linked = info.get("instagram_business_account")
    if (info.get("ok") is not True or not _IG_ID.fullmatch(actual) or page not in ("me", actual)
            or not isinstance(linked, dict) or str(linked.get("id")) != own):
        counts["meta_mismatch"] += 1
        raise ValueError
    counts["meta_verified"] = 1


def _page(graph, page, own, params, counts):
    while True:
        response = _fetch(graph, f"{page}/conversations", params, counts)
        if response.get("ok") is True and isinstance(response.get("data"), list):
            counts["meta_error_code"] = 0
            return response, page, params
        if response.get("ok") is True:
            counts["meta_invalid"] += 1
        if params["limit"] == 5 and response.get("error_code") != 100:
            params = {**params, "limit": 1}
        elif params["fields"] != "id":
            params = {**params, "fields": "id"}
        elif page != "me" and "after" not in params:
            _verify_page(graph, page, own, counts)
            page = "me"
        else:
            raise ValueError
        counts["meta_fallback"] += 1


def _detail(graph, row, counts):
    messages = row.get("messages")
    items = messages.get("data") if isinstance(messages, dict) else None
    if isinstance(items, list) and (not items or any(
            isinstance(m, dict) and isinstance(m.get("from"), dict) and isinstance(m.get("to"), dict)
            for m in items)):
        return row
    counts["meta_details"] += 1
    tid = row["id"]
    detail = _fetch(graph, quote(tid, safe=""), {"fields": "id,messages.limit(20){id,from,to,message}"}, counts)
    if detail.get("ok") is True and detail.get("id") == tid:
        return detail
    counts["meta_invalid"] += 1
    return {}


def _read_meta(graph, own, results, counts):
    page = str(graph.page_id or "me")
    if not graph.configured or not _IG_ID.fullmatch(own) or (page != "me" and not _IG_ID.fullmatch(page)):
        counts["meta_invalid"] += 1
        raise ValueError
    counts["meta_configured"] = 1
    if page == "me":
        _verify_page(graph, page, own, counts)
    seen, cursors = set(), set()
    params = {"platform": "instagram", "fields": _FIELDS, "limit": 5}
    while True:
        response, page, params = _page(graph, page, own, params, counts)
        for row in response["data"]:
            tid = row.get("id") if isinstance(row, dict) else None
            if not isinstance(tid, str) or not re.fullmatch(r"[a-zA-Z0-9_:+/=-]{1,1024}", tid):
                counts["meta_invalid"] += 1
                counts["meta_missing"] += 1
                continue
            if tid not in seen:
                seen.add(tid)
                _thread(_detail(graph, row, counts), own, results, counts)
        paging = response.get("paging") or {}
        if not isinstance(paging, dict):
            counts["meta_invalid"] += 1
            raise TypeError
        if not paging.get("next"):
            return
        # Never follow the returned URL, which can contain an access token.
        marker = paging.get("cursors")
        cursor = marker.get("after") if isinstance(marker, dict) else None
        if not isinstance(cursor, str) or not cursor or cursor in cursors:
            counts["meta_invalid"] += 1
            raise ValueError
        cursors.add(cursor)
        params = {**params, "after": cursor}


def collect(graph, counts: Counter) -> dict[str, Inbox]:
    """Scan each source independently. An error counter marks incomplete coverage."""
    results: dict[str, Inbox] = {}
    own = str(getattr(graph, "instagram_account_id", "") or "")
    counts.update({key: 0 for key in ("meta_threads", "meta_limited", "meta_incoming", "meta_error",
                                     "meta_error_code", "meta_configured", "meta_unverified", "meta_missing",
                                     "meta_status", "meta_permission", "meta_invalid", "meta_timeout", "meta_unreachable",
                                     "meta_fallback", "meta_mismatch", "meta_details", "meta_verified",
                                     "archive_incoming", "archive_error", "log_incoming", "log_error")})
    for source in ("archive", "log"):
        try:
            path = store._db_path() if source == "archive" else shared_path() or Path("data/bot.db")
            # If Turso is primary, a local outage fallback may never have been created.
            if source == "log" and settings.TURSO_DATABASE_URL and not path.exists():
                continue
            _read_local(path, source, own, results, counts)
        except (sqlite3.Error, OSError, ValueError):
            counts[f"{source}_error"] += 1
    try:
        _read_meta(graph, own, results, counts)
    except Exception:  # noqa: BLE001 - isolate transport failures, never log Graph responses
        counts["meta_error"] += 1
    return results


async def gather_logs(inboxes, counts: Counter, pool, own=""):
    """Supplement local logs from Turso where it is the configured primary."""
    counts.update(turso_incoming=0, turso_error=0)
    try:
        if not settings.TURSO_DATABASE_URL or shared_path() is not None:
            return
        if pool.local_path or not str(pool.url).startswith(("https://", "libsql://")):
            raise ValueError
        last = 0
        while True:
            rows = await pool.execute(_TURSO, [last])
            for row in rows:
                key = row["id"]
                if type(key) is not int or key <= last:
                    raise ValueError
                last = key
                if _observe(row["sender"], row["message_text"], str(own), inboxes):
                    counts["turso_incoming"] += 1
                    counts["log_incoming"] += 1
            if len(rows) < 250:
                break
    except Exception:  # noqa: BLE001 - leave local observations available if remote read fails
        counts["turso_error"] += 1
        counts["log_error"] += 1
