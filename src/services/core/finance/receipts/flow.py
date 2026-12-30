"""Chek oqimi: oʻqish -> karta -> Tasdiqlash yoki Tuzatish -> Airtable.

Tugma: ``chek:<amal>:<chek xabari>[:<hisob>]``. Holat DBʼda, restartdan keyin ham ishlaydi.
Tasdiqsiz Airtableʼga hech narsa yozilmaydi; yozishdan oldin dublikat har safar qayta tekshiriladi.
"""
from __future__ import annotations

import asyncio
import io
import logging
import re
from typing import Any, Dict, Optional

from src.services.core.finance import cbu_exchange_rate
from src.services.core.finance.payment_confirm import _approver_name, _sync_pnl, message_link
from src.services.core.finance.receipts import card, draft as drafts, ledger, reader
from src.services.core.telegram.callback_auth import is_trusted_finance_callback
from src.time_utils import get_local_now

logger = logging.getLogger("ReceiptFlow")
_LOCK = asyncio.Lock()  # ikki marta bosish yoki bir xil ikki chek bitta toʻlovni ikki marta yozmasin
MAX_FILE = 12 * 1024 * 1024


def state_key(chat_id: int, message_id: int) -> str:
    return f"receipt:{chat_id}:{message_id}"


def reply_key(chat_id: int, message_id: int) -> str:
    return f"receipt_reply:{chat_id}:{message_id}"


def file_key(unique_id: str) -> str:
    return f"receipt_file:{unique_id}"


def _markup(rows: card.Rows) -> Any:
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(**b) for b in row] for row in rows])


def _no_preview() -> Any:
    from aiogram.types import LinkPreviewOptions

    return LinkPreviewOptions(is_disabled=True)


def _force_reply() -> Any:
    from aiogram.types import ForceReply

    return ForceReply(selective=True, input_field_placeholder="Toʻgʻri qiymat")


async def _download(bot: Any, file: Dict[str, Any]) -> bytes:
    buffer = io.BytesIO()
    await bot.download(file["id"], destination=buffer)
    return buffer.getvalue()


async def _duplicate(draft: Dict[str, Any], link: str) -> Optional[Dict[str, Any]]:
    """Karta uchun oldindan tekshiruv. Airtable javob bermasa ham karta chiqadi: tasdiqda qayta tekshiriladi."""
    if drafts.missing(draft):
        return None
    try:
        return await ledger.find_duplicate(draft, link)
    except Exception:
        logger.warning("[RECEIPT] duplicate precheck failed", exc_info=True)
        return None


async def _repeated_file(message: Any, file: Dict[str, Any], *, db: Any) -> bool:
    """Aynan shu fayl oldin tashlangan boʻlsa, ikkinchi karta ochilmaydi."""
    earlier_key = await db.get_state(file_key(file["unique_id"]))
    earlier = await db.get_state(earlier_key) if earlier_key else None
    if not isinstance(earlier, dict) or earlier.get("status") not in ("pending", "done"):
        return False
    if earlier["status"] == "done":
        text = card.already(earlier["draft"], earlier["record_id"])
    else:
        link = message_link(int(message.chat.id), int(earlier["card"]))
        text = f'🧾 Bu chek <a href="{link}">yuqoridagi kartada</a> tasdiq kutyapti.'
    await message.reply(text, parse_mode="HTML", link_preview_options=_no_preview())
    return True


async def ingest(message: Any, *, db: Any, kind: str, caption: str, file: Dict[str, Any], tagged: bool) -> str:
    """Yangi chek. Natija kodi testlar va jurnal uchun."""
    chat_id, message_id = int(message.chat.id), int(message.message_id)
    key = state_key(chat_id, message_id)
    if await db.get_state(key):
        return "seen"
    if await _repeated_file(message, file, db=db):
        return "repeated"
    await db.set_state(key, {"status": "reading"})
    receipt = None
    if file["size"] <= MAX_FILE:
        try:
            receipt = await reader.read_receipt(await _download(message.bot, file), file["mime"], expected=tagged)
        except Exception as exc:
            logger.warning("[RECEIPT] download failed: %s", type(exc).__name__)
    if receipt and not receipt["is_receipt"]:
        if not tagged:
            await db.set_state(key, {"status": "ignored"})
            return "not_receipt"
        receipt = None
    draft = drafts.build(kind, caption, receipt, get_local_now().date())
    state = {"status": "pending", "draft": draft, "file": file, "owner": int(message.from_user.id)}
    await _publish(message, state, await _duplicate(draft, message_link(chat_id, message_id)), db=db, source=message_id)
    await db.set_state(file_key(file["unique_id"]), key)
    return "card"


async def _publish(target: Any, state: Dict[str, Any], duplicate: Optional[Dict[str, Any]], *, db: Any,
                   source: int) -> None:
    """Yangi kartani javob qilib yuboradi va uni yagona amaldagi karta qiladi."""
    chat_id = int(target.chat.id)
    text, rows = card.pending(state["draft"], source, duplicate)
    sent = await target.reply(text, parse_mode="HTML", reply_markup=_markup(rows), link_preview_options=_no_preview())
    state["card"] = int(sent.message_id)
    await db.set_state(state_key(chat_id, source), state)
    await db.set_state(reply_key(chat_id, state["card"]), source)


async def _edit(message: Any, text: str, rows: Optional[card.Rows] = None) -> None:
    try:
        await message.edit_text(text, parse_mode="HTML", reply_markup=_markup(rows) if rows else None,
                                link_preview_options=_no_preview())
    except Exception:
        logger.warning("[RECEIPT] card edit failed", exc_info=True)


async def handle_callback(callback: Any, *, db: Any, chat_id: int) -> None:
    if not is_trusted_finance_callback(callback):
        await callback.answer("⚠️ Faqat moliyachi tasdiqlaydi.", show_alert=True)
        return
    parts = str(callback.data).removeprefix(card.PREFIX).split(":")
    message = callback.message
    if len(parts) < 2 or not parts[1].isdigit() or message is None or int(message.chat.id) != chat_id:
        await callback.answer("⚠️ Tugma notoʻgʻri.", show_alert=True)
        return
    action, source, account = parts[0], int(parts[1]), parts[2] if len(parts) > 2 else ""
    saved = None
    async with _LOCK:
        state = await db.get_state(state_key(chat_id, source))
        if not isinstance(state, dict) or state.get("status") != "pending":
            await callback.answer("Bu chek allaqachon yopilgan.", show_alert=True)
            return
        if int(message.message_id) != state.get("card"):
            await callback.answer("Bu karta eskirgan, pastdagi yangisini bosing.", show_alert=True)
            return
        if action == "fix":
            await callback.answer()
            await _ask_correction(callback, source, db=db)
        elif action == "no":
            await callback.answer()
            state["status"] = "rejected"
            await db.set_state(state_key(chat_id, source), state)
            await _edit(message, card.rejected(state["draft"], _approver_name(callback)))
        elif action in ("ok", "new") and account in state["draft"]["accounts"] and not drafts.missing(state["draft"]):
            # A late approval makes even an old draft relevant to a concurrent close.
            await db.set_state(state_key(chat_id, source), state)
            await callback.answer("Yozyapman")
            saved = await _confirm(callback, state, source, account, db=db, allow_similar=action == "new")
        else:
            await callback.answer("⚠️ Tugma notoʻgʻri.", show_alert=True)
    if saved is not None:  # fayl va P&L sekin, keyingi tasdiqni kuttirmasin
        attached = await _attach(message.bot, state["file"], state["record_id"])
        await _edit(message, card.written(state["draft"], account, state["record_id"], saved, attached, state["by"]))
        await _sync_pnl()


async def _confirm(callback: Any, state: Dict[str, Any], source: int, account: str, *, db: Any,
                   allow_similar: bool) -> Optional[float]:
    """Yozilsa Airtable saqlagan summani, aks holda None qaytaradi (karta oʻzi yangilanadi)."""
    message, draft = callback.message, state["draft"]
    chat_id, who = int(message.chat.id), _approver_name(callback)
    link = message_link(chat_id, source)
    try:
        duplicate = await ledger.find_duplicate(draft, link)
        if duplicate and duplicate["kind"] == "similar" and not allow_similar:
            await _edit(message, *card.pending(draft, source, duplicate))
            return None
        exact = bool(duplicate and duplicate["kind"] == "exact")
        if not exact:
            draft["usd_rate"] = await asyncio.to_thread(cbu_exchange_rate.usd_rate_on, draft["date"])
        record_id, saved = (duplicate["id"], duplicate["amount"]) if exact else await ledger.write(
            draft, account, who, link, get_local_now().strftime("%d.%m.%Y %H:%M"))
    except Exception:
        logger.error("[RECEIPT] Airtable write failed", exc_info=True)
        text, rows = card.pending(draft, source)
        if allow_similar:  # dublikat ogohlantirishi koʻrilgan: qayta bosish yana shu tanlovni bersin
            for (button,) in rows[:len(draft["accounts"])]:
                button["callback_data"] = button["callback_data"].replace(":ok:", ":new:")
        await _edit(message, f"{text}\n\n⚠️ Airtableʼga yozib boʻlmadi. Birozdan keyin tugmani qayta bosing.", rows)
        return None
    state.update(status="done", record_id=record_id, by=who)
    await db.set_state(state_key(chat_id, source), state)
    if exact:
        await _edit(message, card.already(draft, record_id))
        return None
    return saved


async def _attach(bot: Any, file: Dict[str, Any], record_id: str) -> bool:
    try:
        return await ledger.attach(record_id, await _download(bot, file), file["mime"], file["name"])
    except Exception as exc:
        logger.warning("[RECEIPT] attachment skipped: %s", type(exc).__name__)
        return False


async def _ask_correction(callback: Any, source: int, *, db: Any) -> None:
    message = callback.message
    who = f'<a href="tg://user?id={int(callback.from_user.id)}">\u2060</a>'  # selective javob oynasi shu odamga ochiladi
    sent = await message.reply(who + card.FIX_HELP, parse_mode="HTML", reply_markup=_force_reply())
    await db.set_state(reply_key(int(message.chat.id), int(sent.message_id)), source)


async def source_of(message: Any, *, db: Any) -> Optional[int]:
    """Xabar chek kartasiga yoki tuzatish savoliga javobmi: boʻlsa, chek xabarining IDsi."""
    reply = getattr(message, "reply_to_message", None)
    if reply is None:
        return None
    source = await db.get_state(reply_key(int(message.chat.id), int(reply.message_id)))
    if not source:
        return None
    state = await db.get_state(state_key(int(message.chat.id), int(source)))
    return int(source) if isinstance(state, dict) and state.get("status") == "pending" else None


def _to_person(message: Any) -> bool:
    """Kartaga javob qilib hamkasbiga yozilgan gap: unda botdan boshqa odam belgilangan."""
    if any(entity.type == "text_mention" for entity in getattr(message, "entities", None) or []):
        return True
    author = getattr(getattr(message, "reply_to_message", None), "from_user", None)
    me = str(getattr(author, "username", None) or "").lower()
    return any(name.lower() != me for name in re.findall(r"(?<!\w)@(\w{4,})", message.text or ""))


async def handle_correction(message: Any, *, db: Any) -> str:
    chat_id = int(message.chat.id)
    source = await source_of(message, db=db)
    if source is None:
        return "ignored"
    async with _LOCK:
        state = await db.get_state(state_key(chat_id, source))
        if not isinstance(state, dict) or state.get("status") != "pending":
            return "closed"
        updated, errors = drafts.correct(state["draft"], message.text or "", get_local_now().date())
        if errors and _to_person(message):
            return "to_person"
        if errors:
            sent = await message.reply("\n".join(errors) + "\n\nShu xabarga javob qilib qayta yozing.", parse_mode=None)
            await db.set_state(reply_key(chat_id, int(sent.message_id)), source)
            return "unclear"
        old_card = state["card"]
        changed = "\n".join(drafts.changes(state["draft"], updated))
        state["draft"] = updated
        await _publish(message, state, await _duplicate(updated, message_link(chat_id, source)), db=db, source=source)
    try:
        await message.bot.edit_message_text(
            f"🧾 Tuzatildi, yangi karta pastda.\n{changed}", chat_id=chat_id, message_id=old_card, reply_markup=None, parse_mode=None)
    except Exception:
        logger.warning("[RECEIPT] old card not closed", exc_info=True)
    return "corrected"
