"""Kalit soʻz qoidalari: Meta hodisasini navbatga oladi, javobni yuboradi, natijani Meta javobidan yozadi.

Meta cheklovlari: izohdan keyin bitta shaxsiy javob (7 kun), Directʼda 24 soat ichida. Ilova App Reviewʼdan
oʻtmaguncha Direct xabarlari faqat ilovada roli bor odamlardan keladi.
"""
from __future__ import annotations

import asyncio
import html
import logging
import os
import sqlite3
import time
from dataclasses import dataclass
from typing import Any

import requests

from src.services.core.crm.privacy_exclusions import is_private_contact
from src.services.core.instagram import keyword_store as store
from src.services.core.instagram.graph_version import graph_base
from src.services.core.instagram.webhook_events import _dicts

log = logging.getLogger(__name__)
PER_HOUR = 200  # Metaʼning oʻz chegarasidan ancha past
_BACKOFF = (90, 120, 600, 1800, 7200)
_LIMIT_CODES = {4, 17, 32, 613, 80001, 80002, 80006}
_TOKEN_CODES = {102, 190, 463, 467}
_TRANSIENT_CODES = {-2, 1, 2}
_ALREADY_REPLIED = 10900
_LIMIT_PAUSE, _TOKEN_PAUSE = 900, 1800
_ALERT_EVERY = 600
_IDLE = 3
_alert_at = 0.0


@dataclass(frozen=True)
class Result:
    kind: str  # sent, retry, limit, token, rejected, unknown, old
    message_id: str = ""
    error: str = ""


def _own_ids() -> set[str]:
    from src.services.core.instagram.webhook_processor import _get_meta_credentials
    return {str(value) for value in (_get_meta_credentials()[1], os.environ.get("META_PAGE_ID", "").strip()) if value}


def _seconds(value: Any) -> float:
    """Meta vaqtni baʼzan soniyada, baʼzan millisoniyada beradi. Boʻsh boʻlsa, hodisa hozir kelgan."""
    number = float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0.0
    number = number / 1000 if number > 1e11 else number
    return number or time.time()


def absorb(payload: Any) -> None:
    """Webhook 200 javobidan OLDIN chaqiriladi: yozilmasa istisno chiqadi va Meta hodisani qayta yuboradi."""
    own = _own_ids()
    for entry in _dicts(payload.get("entry") if isinstance(payload, dict) else None):
        for event in [*_dicts(entry.get("messaging")), *_dicts(entry.get("standby"))]:
            _safely(_message, event, own)
        for change in _dicts(entry.get("changes")):
            value = change.get("value")
            if not isinstance(value, dict):
                continue
            if change.get("field") in ("messages", "message"):
                _safely(_message, value, own)
            elif change.get("field") == "comments":
                _safely(_comment_change, value, own | {str(entry.get("id") or "")})


def _safely(handle: Any, *args: Any) -> None:
    """Bitta tushunarsiz hodisa qolganlarini toʻxtatmaydi. Baza xatosi esa yuqoriga chiqadi: Meta qayta yuboradi."""
    try:
        handle(*args)
    except (sqlite3.Error, OSError):
        raise
    except Exception as exc:  # noqa: BLE001
        log.error("[IG-RULE] event skipped: %s", type(exc).__name__)


def _comment_change(value: dict, own: set[str]) -> None:
    author = value.get("from") if isinstance(value.get("from"), dict) else {}
    if str(author.get("id") or "") not in own:
        # Webhookʼda izoh yozilgan vaqt yoʻq, faqat xabarnoma vaqti bor: haqiqiysi yuborishdan oldin soʻraladi.
        comment(str(value.get("id") or ""), str(value.get("text") or ""), str(author.get("id") or ""),
                str(author.get("username") or ""), time.time(), checked=False)


def _message(event: dict, own: set[str]) -> None:
    def party(key: str) -> str:
        return str((event.get(key) if isinstance(event.get(key), dict) else {}).get("id") or "")

    message = event.get("message") if isinstance(event.get("message"), dict) else {}
    seen = event.get("read") if isinstance(event.get("read"), dict) else {}
    mid, text = str(message.get("mid") or ""), str(message.get("text") or "")
    if seen.get("mid"):
        store.read(str(seen["mid"]), time.time())
    if not mid or message.get("is_deleted"):
        return
    if message.get("is_echo"):
        app = os.environ.get("META_APP_ID", "").strip()
        store.echo(mid, party("recipient"), text, bool(app) and str(message.get("app_id") or "") == app, time.time())
    elif text and party("sender") not in own:
        store.capture(store.DIRECT, mid, party("sender"), party("sender"), "", text, _seconds(event.get("timestamp")))


def comment(comment_id: str, text: str, person: str, name: str, at: float, checked: bool = True) -> bool:
    """True: izohga qoida javob beradi (yoki bergan), boshqa avtojavob yozilmaydi."""
    if name and is_private_contact(username=name):
        return False
    return store.capture(store.COMMENT, comment_id, comment_id, person, name, text, at, checked)


def _too_old(row: dict[str, Any], token: str) -> Result | None:
    """Webhookʼdan kelgan izohning haqiqiy vaqti. None: yuborish mumkin."""
    from src.services.core.instagram.comment_ai import parse_time

    try:
        response = requests.get(f"{graph_base()}/{row['target']}", params={"fields": "timestamp"},
                                headers={"Authorization": f"Bearer {token}"}, timeout=(5, 20))
    except requests.RequestException as exc:
        return Result("retry", error=f"Izoh vaqti olinmadi ({type(exc).__name__})")
    try:
        body = response.json()
    except ValueError:
        body = {}
    written = parse_time(body.get("timestamp")) if isinstance(body, dict) else None
    if written is None:
        result = _read(response, row)
        return Result("retry", error="Izoh vaqti olinmadi") if result.kind in ("sent", "unknown") else result
    store.set_time(row["id"], written.timestamp())
    if row["since"] is None or written.timestamp() < row["since"]:
        return Result("old", error="Izoh qoida yoqilishidan oldin yozilgan")
    return None


def _send(row: dict[str, Any], token: str) -> Result:
    from src.services.core.instagram.api_helpers import mark_own

    stop = None if row["checked"] else _too_old(row, token)
    if stop:
        return stop

    recipient = {"comment_id": row["target"]} if row["channel"] == store.COMMENT else {"id": row["target"]}
    mark_own(row["body"])
    try:
        response = requests.post(f"{graph_base()}/me/messages", json={"recipient": recipient, "message": {"text": row["body"]}},
                                 headers={"Authorization": f"Bearer {token}"}, timeout=(5, 20))
    except requests.ConnectTimeout:
        return Result("retry", error="Metaʼga ulanib boʻlmadi")
    except requests.RequestException as exc:
        return Result("unknown", error=f"Meta javob bermadi ({type(exc).__name__})")
    return _read(response, row)


def _read(response: Any, row: dict[str, Any]) -> Result:
    try:
        body = response.json()
    except ValueError:
        body = {}
    body = body if isinstance(body, dict) else {}
    if response.status_code == 200 and body.get("message_id"):
        return Result("sent", str(body["message_id"]))
    error = body.get("error") if isinstance(body.get("error"), dict) else None
    if error is None:
        return Result("unknown", error=f"Metaʼdan tushunarsiz javob ({response.status_code})")
    code = error.get("code")
    said = f"Meta {code}/{error.get('error_subcode') or 0}: {str(error.get('message') or '')[:200]}"
    if code == _ALREADY_REPLIED and row["attempts"] > 1:
        return Result("sent")  # oldingi urinish yetib borgan, javobi bizga kelmagan edi
    if code in _LIMIT_CODES or response.status_code == 429:
        return Result("limit", error=said)
    if code in _TOKEN_CODES:
        return Result("token", error=said)
    if code in _TRANSIENT_CODES or error.get("is_transient") is True or response.status_code >= 500:
        return Result("retry", error=said)
    return Result("rejected", error=said)


async def _alert(text: str) -> bool:
    from src.services.core.crm.parallel.watch import send_owner
    try:
        return bool(await send_owner(text))
    except Exception as exc:  # noqa: BLE001 - ogohlantirish yiqilsa ham navbat ishlayveradi
        log.warning("[IG-RULE] alert failed: %s", type(exc).__name__)
        return False


async def _settle(row: dict[str, Any], result: Result, token: str) -> None:
    now, uid = time.time(), row["id"]
    log.info("[IG-RULE] event=%s channel=%s attempt=%s result=%s", uid, row["channel"], row["attempts"], result.kind)
    if result.kind == "sent":
        await asyncio.to_thread(store.mark_sent, uid, result.message_id, now)
        if row["channel"] == store.COMMENT and row["ack"]:
            from src.services.core.instagram.api_helpers import reply_to_comment
            await asyncio.to_thread(reply_to_comment, row["target"], row["ack"], token)
    elif result.kind in ("limit", "token"):
        until = now + (_LIMIT_PAUSE if result.kind == "limit" else _TOKEN_PAUSE)
        await asyncio.to_thread(store.retry, uid, result.error, until, now, free=True)
        if await asyncio.to_thread(store.pause, until, result.error):
            await _alert(f"⚠️ Instagram avtojavoblari vaqtincha toʻxtadi, navbat saqlangan.\n{html.escape(result.error)}")
    elif result.kind == "old":
        await asyncio.to_thread(store.fail, uid, store.CANCELLED, result.error, now)
    elif result.kind == "rejected":
        await asyncio.to_thread(store.fail, uid, store.REJECTED, result.error, now)
    elif result.kind == "unknown" and row["channel"] == store.DIRECT:
        await asyncio.to_thread(store.fail, uid, store.UNKNOWN, result.error, now)
    elif row["attempts"] > len(_BACKOFF):
        state = store.UNKNOWN if result.kind == "unknown" else store.REJECTED
        await asyncio.to_thread(store.fail, uid, state, result.error, now)
    else:
        await asyncio.to_thread(store.retry, uid, result.error, now + _BACKOFF[row["attempts"] - 1], now,
                                maybe=result.kind == "unknown")


async def _report() -> None:
    """Javobsiz qolgan odamlar bitta xabarda. Xabar ketmasa, keyingi safar qayta uriniladi."""
    global _alert_at
    if time.monotonic() < _alert_at:
        return
    rows = await asyncio.to_thread(store.failures)
    if not rows:
        return
    _alert_at = time.monotonic() + _ALERT_EVERY
    lines = [f"• {html.escape(row['name'] or 'Direct')}: {row['state']}. {html.escape(row['error'][:160])}" for row in rows[:15]]
    text = "\n".join([f"⚠️ Instagram avtojavobi {len(rows)} kishiga ketgani tasdiqlanmadi. Ularga qoʻlda javob bering.", *lines])
    if await _alert(text):
        await asyncio.to_thread(store.mark_alerted, [row["id"] for row in rows])


async def run_once() -> bool:
    """Navbatdan bitta javob. True: yana boʻlishi mumkin."""
    from src.services.core.instagram.webhook_processor import _get_meta_credentials

    await asyncio.to_thread(store.recover, time.time())
    token = _get_meta_credentials()[0]
    row = await asyncio.to_thread(store.claim_next, time.time(), PER_HOUR) if token else None
    if row:
        await _settle(row, await asyncio.to_thread(_send, row, token), token)
    await _report()
    return bool(row)


async def loop() -> None:
    while True:
        busy = False
        try:
            busy = await run_once()
        except Exception as exc:  # noqa: BLE001 - bitta xato navbatni toʻxtatmaydi
            log.error("[IG-RULE] loop: %s", type(exc).__name__)
        await asyncio.sleep(1 if busy else _IDLE)
