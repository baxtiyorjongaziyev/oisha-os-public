"""Sotuv guruhidagi toʻlov kartasi: tekshiruv soʻrovi, toʻlov isboti emas.

Bot (@jonairobot) moliyachiga tasdiqlash tugmalarini yuboradi; Airtableʼga faqat u
tasdiqlagach yoziladi (payment_confirm). Tabrik ham faqat tasdiqdan keyin (payment_congrats). Egasining shaxsiy akkauntidan hech narsa yozilmaydi.
Keep the existing handler name and state key for registration and deduplication.
"""
from __future__ import annotations

import asyncio
import re
from typing import Any, Dict, Optional

import httpx
import structlog

from src.context import app_ctx
from src.services.core.finance.payment_card import parse_request
from src.services.core.finance.payment_confirm import (
    load_request, request_message, state_key as request_state_key,
)
from src.services.core.finance.payment_congrats import congratulate, is_approval
from src.services.core.telegram import callback_auth
from src.settings import settings
from src.time_utils import get_local_now, is_quiet_hours

logger = structlog.get_logger()

_FIELD_RE = re.compile(r"^[^\w]*(?P<label>[^:\n]+?)\s*:\s*(?P<value>.*?)\s*$")
_CARD_MARKER_RE = re.compile(r"to.?lov tasdiqlash")
_LOCK = asyncio.Lock()  # ketma-ket kelgan ikki tahrir ikkita soʻrov yubormasin
INCOMPLETE = "incomplete"  # karta toʻliq emas deb qaytarilgan, tuzatilishi kutilmoqda


def parse_payment_card(text: str) -> Optional[Dict[str, Optional[str]]]:
    """Kartani oʻqiydi; karta boʻlmasa yoki summasi boʻsh boʻlsa None qaytaradi."""
    normalized = text or ""
    lowered = normalized.lower()
    if not _CARD_MARKER_RE.search(lowered):
        return None

    card: Dict[str, Optional[str]] = {"amount": None, "project": None, "seller": None}
    for line in normalized.splitlines():
        match = _FIELD_RE.match(line)
        if not match or not match.group("value"):
            continue
        label = match.group("label").lower()
        value = match.group("value")
        if "summa" in label:
            has_currency = re.search(r"so.?m|sum|uzs|usd|\$", value, re.IGNORECASE)
            unit = "USD" if re.search(r"usd|\$|dollar", label) else "soʻm"
            card["amount"] = value if has_currency else f"{value} {unit}"
        elif "mijoz" in label or "loyiha" in label:
            card["project"] = value
        elif "sotuvchi" in label:
            card["seller"] = value

    if not card["amount"] or not re.search(r"\d", card["amount"]):
        return None
    return card


def topic_id(message: Any) -> Optional[int]:
    """Karta forum topigida boʻlsa, topik IDsi (Bot API javobi ham oʻsha topikka tushsin)."""
    reply_to = getattr(message, "reply_to", None)
    if not getattr(reply_to, "forum_topic", False):
        return None
    return getattr(reply_to, "reply_to_top_id", None) or getattr(reply_to, "reply_to_msg_id", None)


async def _send_as_oisha(
    chat_id: int, reply_to: int, text: str, *, thread_id: Optional[int] = None,
    reply_markup: Optional[Dict[str, Any]] = None, parse_mode: Optional[str] = None,
) -> Optional[int]:
    """Faqat bot nomidan (Bot API). Userbot fallback ataylab yoʻq: u egasining shaxsiy akkaunti."""
    payload: Dict[str, Any] = {
        "chat_id": chat_id, "text": text, "link_preview_options": {"is_disabled": True},
        "reply_parameters": {"message_id": reply_to, "allow_sending_without_reply": True},
    }
    if thread_id:
        payload["message_thread_id"] = thread_id
    if reply_markup:
        payload["reply_markup"] = reply_markup
    if parse_mode:
        payload["parse_mode"] = parse_mode
    token = settings.BOT_TOKEN.get_secret_value()
    async with httpx.AsyncClient(timeout=20.0) as client:
        resp = await client.post(f"https://api.telegram.org/bot{token}/sendMessage", json=payload)
    data = resp.json()
    if not data.get("ok"):
        raise RuntimeError(f"Bot API: {data.get('description')}")
    return data["result"]["message_id"]


async def _congratulate_on_reply(event: Any) -> None:
    """Moliyachi kartaga yoki botning soʻroviga "✅" deb javob bersa, tabriklaydi (Airtableʼga yozmaydi)."""
    if getattr(event, "sender_id", None) not in callback_auth.finance_approver_ids():
        return
    db = app_ctx.msg_controller.db if app_ctx.msg_controller else None
    card = await event.get_reply_message()
    if card and not parse_payment_card(getattr(card, "message", None) or ""):
        card = await card.get_reply_message()  # botning soʻrovi kartaga javob qilib yozilgan
    text = (getattr(card, "message", None) or "") if card else ""
    if not db or not parse_payment_card(text):
        return
    chat_id, card_id = int(event.chat_id), int(card.id)
    state = await load_request(db, request_state_key(chat_id, card_id))
    if state and state.get("status") == "rejected":
        return
    request = parse_request(text, get_local_now().date())
    await congratulate(request, chat_id, card_id, db=db, thread_id=topic_id(event.message))


async def sales_payment_congrats_handler(event: Any) -> None:
    """Yangi xabar: karta boʻlsa moliyachiga tugma bilan yuboradi, "✅" javobi boʻlsa tabriklaydi."""
    text = getattr(event.message, "message", None) or ""
    if parse_payment_card(text):
        await _request_confirmation(event, text, expected=None)
    elif is_approval(text):
        await _congratulate_on_reply(event)


async def sales_payment_card_edited_handler(event: Any) -> None:
    """Toʻliq emas deb qaytarilgan karta oʻsha xabarning oʻzida tuzatilsa, uni ham tasdiqqa yuboradi.

    Boshqa tahrirlar eʼtiborsiz qoladi: Telegram reaksiyani ham tahrir deb yuboradi.
    """
    text = getattr(event.message, "message", None) or ""
    if parse_payment_card(text):
        await _request_confirmation(event, text, expected=INCOMPLETE)


async def _request_confirmation(event: Any, text: str, *, expected: Optional[str]) -> None:
    """``expected``: kartaning hozirgi holati, None (hali koʻrilmagan) yoki INCOMPLETE."""
    sender = await event.get_sender()
    if not sender or getattr(sender, "bot", False) or is_quiet_hours():
        return

    db = app_ctx.msg_controller.db if app_ctx.msg_controller else None
    if not db:
        logger.warning("[PAYMENT_REQUEST] DB unavailable; skipping acknowledgement.")
        return

    chat_id, message_id = int(event.chat_id), int(event.id)
    state_key = f"sales_payment_congrats:{chat_id}:{message_id}"
    request = parse_request(text, get_local_now().date())
    body, buttons = request_message(request, chat_id, message_id)
    async with _LOCK:
        if (await db.get_state(state_key) or None) != expected or (expected and not buttons):
            return
        await db.set_state(state_key, "pending_verification" if buttons else INCOMPLETE)
    try:
        if buttons:
            await db.set_state(request_state_key(chat_id, message_id), {"status": "pending", "request": request})
        await _send_as_oisha(chat_id, message_id, body, thread_id=topic_id(event.message),
                             reply_markup=buttons, parse_mode="HTML")
    except Exception as exc:
        # httpx xatosi matnida token boʻlishi mumkin: faqat turi yoziladi.
        logger.error("[PAYMENT_REQUEST] Request not sent", error_type=type(exc).__name__)
