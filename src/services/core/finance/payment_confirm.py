"""Toʻlov soʻrovi: bot moliyachiga tugma yuboradi, tasdiqlansa kirim Airtableʼga yoziladi.

Tugma: ``pay:<hisob|no>:<chat_id>:<message_id>``. Holat DBʼda, restartdan keyin ham ishlaydi.
Tugmani faqat ishonchli moliyaviy tasdiqlovchilar bosadi (callback_auth).
"""
from __future__ import annotations

import asyncio
import html
import json
import logging
from typing import Any, Dict, Optional

from src.private_identity import real_text
from src.services.core.crm.team_roster import CANONICAL_STAFF
from src.services.core.finance.payment_card import ACCOUNTS, missing_fields
from src.services.core.finance.payment_congrats import congratulate
from src.services.core.finance.payment_record import record_payment
from src.services.core.telegram.callback_auth import is_trusted_finance_callback
from src.time_utils import get_local_now

logger = logging.getLogger("PaymentConfirm")
_LOCK = asyncio.Lock()  # bitta jarayon: ikki marta bosish ikki kirim yozmasin


def state_key(chat_id: int, message_id: int) -> str:
    return f"payment_request:{chat_id}:{message_id}"


def message_link(chat_id: int, message_id: int) -> str:
    return f"https://t.me/c/{str(chat_id).removeprefix('-100')}/{message_id}"


def _money(value: int, currency: str = "UZS") -> str:
    return f"{value:,}".replace(",", " ") + (" $" if currency == "USD" else " soʻm")


def _accountant() -> str:
    person = next(m for m in CANONICAL_STAFF if m.slug == real_text("epsigul"))
    return f'<a href="tg://user?id={person.tg_user_id}">{html.escape(person.name)}</a>'


def summary(request: Dict[str, Any]) -> str:
    def esc(value: Any) -> str:
        return html.escape(str(value or "koʻrsatilmagan"))

    amount = request["amount"]
    lines = [
        f"👤 Mijoz: <b>{esc(request['client'])}</b>",
        f"💵 Summa: <b>{_money(amount, request['currency']) if amount else 'oʻqilmadi'}</b>",
        f"📅 Sana: {esc(request['date'])}",
        f"🧾 Xizmat: {esc(request['service'])} ({esc(request['category'][0])})",
    ]
    if request["category"][0] == "Patentlash xizmati":
        lines.append(f"🏛 Davlat boji: {_money(request['duty']) if request['duty'] else 'koʻrsatilmagan'}")
    lines.append(f"🙋 Sotuvchi: {esc(request['seller'])}")
    return "\n".join(lines)


def request_message(request: Dict[str, Any], chat_id: int, message_id: int) -> tuple[str, Optional[Dict[str, Any]]]:
    """Xabar matni va tugmalar (karta toʻliq boʻlmasa tugmasiz)."""
    missing = missing_fields(request)
    if missing:
        return (f"⚠️ Kartada {', '.join(missing)} aniq emas, shuning uchun tasdiqqa yuborilmadi. "
                "Shu xabarning oʻzini tahrirlab toʻldiring, keyin tasdiqqa oʻzim yuboraman.\n\n"
                + summary(request)), None
    tail = f"{chat_id}:{message_id}"
    options = request["accounts"]
    question = "Pul tushdimi?" if len(options) == 1 else "Pul tushdimi? Tushgan hisobni tanlang."
    rows = [[{"text": f"✅ Tasdiqlash: {ACCOUNTS[key][0]}", "callback_data": f"pay:{key}:{tail}"}]
            for key in options]
    rows.append([{"text": "❌ Tushmagan", "callback_data": f"pay:no:{tail}"}])
    text = f"💰 {_accountant()}, toʻlovni tasdiqlaysizmi?\n\n{summary(request)}\n\n{question}"
    return text, {"inline_keyboard": rows}


def _approver_name(callback: Any) -> str:
    user = callback.from_user
    username = getattr(user, "username", None)
    return f"@{username}" if username else str(getattr(user, "full_name", None) or user.id)


async def load_request(db: Any, key: str) -> Optional[Dict[str, Any]]:
    raw = await db.get_state(key)
    data = json.loads(raw) if isinstance(raw, str) else raw
    return data if isinstance(data, dict) else None


async def _edit(callback: Any, text: str, keep_buttons: bool = False) -> None:
    markup = getattr(callback.message, "reply_markup", None) if keep_buttons else None
    try:
        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=markup)
    except Exception:
        logger.warning("[PAYMENT] message edit failed", exc_info=True)


def _done_text(request: Dict[str, Any], result: Dict[str, Any], account: str, who: str, stamp: str) -> str:
    who = html.escape(who)
    if not result["created"]:
        return f"{summary(request)}\n\n✅ Bu kirim Airtableʼda allaqachon bor, qayta yozilmadi.\n👤 {who}, {stamp}"
    text = (f"{summary(request)}\n🏦 Hisob: {ACCOUNTS[account][0]}\n\n"
            f"✅ Tasdiqlandi va Airtableʼga kiritildi.\n👤 {who}, {stamp}")
    if not result["project"]:
        text += "\nAniq loyiha topilmadi. Kartani tekshiraman. Maʼlumot yetsa, loyihani ochib kirimni bogʻlayman."
    if not result["seller"]:
        text += "\n⚠️ Sotuvchi topilmadi, qoʻlda bogʻlang."
    return text


async def _sync_pnl() -> None:
    try:
        from src.services.core.finance.pnl_sync import sync_monthly_pnl

        await sync_monthly_pnl()
    except Exception:
        logger.error("[PAYMENT] P&L sync failed", exc_info=True)


async def handle_payment_callback(callback: Any, *, db: Any) -> None:
    if not is_trusted_finance_callback(callback):
        await callback.answer("⚠️ Faqat moliyachi tasdiqlaydi.", show_alert=True)
        return
    try:
        _, action, chat, message = str(callback.data).split(":")
        key, link = state_key(int(chat), int(message)), message_link(int(chat), int(message))
    except ValueError:
        await callback.answer("⚠️ Tugma notoʻgʻri.", show_alert=True)
        return
    if _LOCK.locked():
        await callback.answer("⏳ Boshqa toʻlov yozilmoqda, bir ozdan keyin bosing.", show_alert=True)
        return
    async with _LOCK:
        state = await load_request(db, key)
        if not state or state.get("status") != "pending":
            await callback.answer("Bu soʻrov allaqachon yopilgan.", show_alert=True)
            return
        request = state["request"]
        if action != "no" and action not in request["accounts"]:
            await callback.answer("⚠️ Tugma notoʻgʻri.", show_alert=True)
            return
        who, stamp = _approver_name(callback), get_local_now().strftime("%d.%m.%Y %H:%M")
        await callback.answer("Qabul qilindi")
        if action == "no":
            state.update(status="rejected", by=who, at=stamp)
            await db.set_state(key, state)
            await _edit(callback, f"{summary(request)}\n\n❌ Pul tushmagan, Airtableʼga yozilmadi.\n"
                                  f"👤 {html.escape(who)}, {stamp}")
            return
        try:
            result = await record_payment(request, action, who, link, stamp)
        except Exception:
            logger.error("[PAYMENT] Airtable write failed", exc_info=True)
            await _edit(callback, f"{summary(request)}\n\n⚠️ Airtableʼga yozib boʻlmadi. "
                                  "Birozdan keyin tugmani qayta bosing.", keep_buttons=True)
            return
        state.update(status="done", by=who, at=stamp, record_id=result["id"])
        await db.set_state(key, state)
    await _edit(callback, _done_text(request, result, action, who, stamp))
    await congratulate(request, int(chat), int(message), db=db,
                       thread_id=getattr(callback.message, "message_thread_id", None))
    if result["created"]:
        await _sync_pnl()


def register_payment_callbacks(dispatcher: Any) -> None:
    from aiogram import F

    from src.context import app_ctx

    @dispatcher.callback_query(F.data.startswith("pay:"))
    async def _payment_callback(callback: Any) -> None:
        await handle_payment_callback(callback, db=app_ctx.msg_controller.db)
