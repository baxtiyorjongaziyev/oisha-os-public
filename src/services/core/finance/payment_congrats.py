"""Moliyachi toʻlovni tasdiqlagach uchala bot sotuvchini tabriklaydi.

Tabrik kartaning oʻzidan chiqmaydi: karta toʻlov isboti emas. Har bir kartaga bir marta yuboriladi.
Tunda tasdiqlangan toʻlov tabrigi ertalab chiqadi (send_waiting).
"""
from __future__ import annotations

import asyncio
import html
import logging
import os
import random
import re
from datetime import datetime
from typing import Any, Dict, Optional

from src.services.core.crm.staff_address import address_name_of
from src.services.core.crm.team_roster import find_staff
from src.services.core.oisha_mood import GLAD, send_with_mood
from src.services.core.telegram.ai_features.bot_api_client import TelegramBotAPI10Client
from src.settings import settings
from src.time_utils import is_quiet_hours

logger = logging.getLogger("PaymentCongrats")
_LOCK = asyncio.Lock()  # tugma va "✅" javobi bir vaqtda kelsa, tabrik ikki marta chiqmasin
GAP_SECONDS = 3.0
WAITING_KEY = "payment_congrats_waiting"
MORNING_HOUR = 9

_APPROVAL_RE = re.compile(r"(tasdiqlandi|tasdiqladim|tasdiqlayman|tushdi|tushgan)", re.IGNORECASE)

TEMPLATES: Dict[str, tuple[str, ...]] = {
    "oisha": (
        "{seller}, tabriklaymiz! 👏 {what}. Moliya tasdiqladi. Shu tempda davom etamiz.",
        "Aniq natija, {seller}! 🎯 {what}, toʻlov tasdiqlandi. Tabriklaymiz, keyingi bosqichga oʻtamiz.",
        "{seller}, barakalla! 👏 {what}, pul tushgani tasdiqlandi. Shu ruhda davom etamiz!",
    ),
    "amina": (
        "{seller}, muborak boʻlsin! 🌸 {what}. Sabr va mehnatingiz samarasi. Barakasini bersin 🌷",
        "{seller}, chin qalbimdan quvondim! 🌷 {what}. Omad doim yoringiz boʻlsin!",
        "Peshona teringizga baraka, {seller}! ✨ {what}. Yuzingiz doim shunday yorugʻ boʻlsin 🌸",
    ),
    "mrjon": (
        "{seller}, zoʻr savdo boʻldi! 🔥 {what}. Keyingi katta chekni ham shunday dadil yopamiz!",
        "Ana endi gap boshqa, {seller}! 🚀 {what}. Qoyil! Tempni tushirmaymiz!",
        "{seller}, mana buni natija desa boʻladi! 💪 {what}. Katta marralar sari olgʻa!",
    ),
}


def is_approval(text: str) -> bool:
    """Butun xabar tasdiqdan iborat boʻlsa True ("✅✅", "tasdiqlandi ✅"); savol va inkor emas."""
    if not text or "?" in text:
        return False
    words = re.sub(r"[\W_]+", " ", text).strip()
    return bool(_APPROVAL_RE.fullmatch(words)) if words else "✅" in text


def _bot_token(name: str) -> str:
    if name == "oisha":
        return settings.BOT_TOKEN.get_secret_value()
    return (os.getenv(f"{name.upper()}_BOT_TOKEN") or "").strip()


def _message(name: str, request: Dict[str, Any]) -> str:
    seller_name = str(request.get("seller") or "Sotuvchi")
    staff = find_staff(seller_name)
    seller = html.escape(address_name_of(staff, seller_name))
    if staff and staff.tg_user_id:
        seller = f'<a href="tg://user?id={staff.tg_user_id}">{seller}</a>'
    amount = f"{request['amount']:,}".replace(",", " ")
    amount += " $" if request["currency"] == "USD" else " soʻm"
    client = request.get("client")
    what = f"{html.escape(str(client))}: {amount}" if client else amount
    return random.choice(TEMPLATES[name]).format(seller=seller, what=what)  # nosec B311


async def _send(name: str, request: Dict[str, Any], chat_id: int, message_id: int,
                thread_id: Optional[int]) -> None:
    token = _bot_token(name)
    if not token:
        logger.warning("[PAYMENT_CONGRATS] %s: bot kaliti yoʻq, oʻtkazib yuborildi", name)
        return
    text = _message(name, request)
    if name == "oisha" and await send_with_mood(
            GLAD, chat_id, text, reply_to=message_id, thread_id=thread_id, sale=True):
        logger.info("[PAYMENT_CONGRATS] oisha sent with GIF msg=%s", message_id)
        return
    await TelegramBotAPI10Client(token).call("sendMessage", {
        "chat_id": chat_id, "text": text, "parse_mode": "HTML",
        "message_thread_id": thread_id, "link_preview_options": {"is_disabled": True},
        "reply_parameters": {"message_id": message_id, "allow_sending_without_reply": True},
    })
    logger.info("[PAYMENT_CONGRATS] %s sent msg=%s", name, message_id)


async def _postpone(item: Dict[str, Any], db: Any) -> None:
    try:
        async with _LOCK:
            waiting = await db.get_state(WAITING_KEY) or []
            await db.set_state(WAITING_KEY, [*waiting, item])
        logger.info("[PAYMENT_CONGRATS] postponed msg=%s (tungi vaqt)", item["message_id"])
    except Exception:
        logger.error("[PAYMENT_CONGRATS] postpone failed msg=%s", item["message_id"], exc_info=True)


async def send_waiting(db: Any, now: datetime) -> None:
    """Moliya sikli har daqiqada chaqiradi. Bir karta ikki marta yozilgan boʻlsa ham tabrik bitta chiqadi."""
    if now.hour < MORNING_HOUR or is_quiet_hours(now):
        return
    waiting = await db.get_state(WAITING_KEY)
    if not waiting:
        return
    left = [item for item in waiting if not await congratulate(**item, db=db)]
    await db.set_state(WAITING_KEY, left)


async def congratulate(request: Dict[str, Any], chat_id: int, message_id: int, *, db: Any,
                       thread_id: Optional[int] = None) -> bool:
    """Har bir bot mustaqil: bittasining xatosi qolganlarini toʻxtatmaydi. Xato tashqariga chiqmaydi.

    False: tabrik hali chiqmadi (tungi vaqt yoki baza xatosi), navbatdagi karta navbatda qoladi.
    """
    if not request.get("amount"):
        logger.info("[PAYMENT_CONGRATS] skipped msg=%s (summa yoʻq)", message_id)
        return True
    if is_quiet_hours():
        await _postpone({"request": request, "chat_id": chat_id, "message_id": message_id,
                         "thread_id": thread_id}, db)
        return False
    key = f"payment_congrats:{chat_id}:{message_id}"
    try:
        async with _LOCK:
            if await db.get_state(key):
                return True
            await db.set_state(key, "sent")
    except Exception:
        logger.error("[PAYMENT_CONGRATS] state failed msg=%s", message_id, exc_info=True)
        return False
    for index, name in enumerate(TEMPLATES):
        if index:
            await asyncio.sleep(GAP_SECONDS)
        try:
            await _send(name, request, chat_id, message_id, thread_id)
        except Exception as exc:
            # httpx xatosi matnida token boʻlishi mumkin: faqat turi yoziladi.
            logger.error("[PAYMENT_CONGRATS] %s failed: %s", name, type(exc).__name__)
    return True
