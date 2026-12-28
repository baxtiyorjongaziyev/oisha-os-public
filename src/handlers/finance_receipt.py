"""Moliya guruhiga tashlangan chek (rasm yoki PDF) uchun aiogram handlerlari."""
from __future__ import annotations

import asyncio
import logging
import os
from collections import OrderedDict
from typing import Any, Dict, Optional

from src.services.core.finance.receipts import flow
from src.services.core.finance.receipts.card import PREFIX
from src.services.core.finance.receipts.draft import kind_of
from src.services.core.telegram.callback_auth import finance_approver_ids
from src.settings import settings

logger = logging.getLogger("FinanceReceipt")
IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp"}
ALBUM_WAIT = 1.5  # albomda izoh faqat bitta rasmda keladi, qolganlari uni kutadi
_albums: "OrderedDict[str, str]" = OrderedDict()


def enabled() -> bool:
    return os.getenv("FINANCE_RECEIPT_ENABLED", "1").strip() != "0"


def group_id() -> int:
    return int(getattr(settings, "HISOBCHI_FINANCE_GROUP_ID", None) or 0)


def topics() -> tuple[int, int]:
    """Kirim va Chiqim boʻlimlari (guruhdagi doimiy ID: 2 va 4)."""
    return (int(getattr(settings, "HISOBCHI_KIRIM_TOPIC_ID", None) or 2),
            int(getattr(settings, "HISOBCHI_CHIQIM_TOPIC_ID", None) or 4))


def file_of(message: Any) -> Optional[Dict[str, Any]]:
    photo, document = getattr(message, "photo", None), getattr(message, "document", None)
    if photo:
        item, mime, name = photo[-1], "image/jpeg", f"chek-{message.message_id}.jpg"
    elif document and document.mime_type in IMAGE_TYPES | {"application/pdf"}:
        item, mime = document, document.mime_type
        name = document.file_name or f"chek-{message.message_id}.{mime.rsplit('/', 1)[-1]}"
    else:
        return None
    return {"id": item.file_id, "unique_id": item.file_unique_id, "size": item.file_size or 0, "mime": mime, "name": name}


def _from_finance(message: Any) -> bool:
    user = getattr(message, "from_user", None)
    return bool(enabled() and group_id() and message.chat.id == group_id() and user
                and int(user.id) in finance_approver_ids())


def _remember_album(message: Any) -> None:
    album, caption = getattr(message, "media_group_id", None), getattr(message, "caption", None)
    if album and caption:
        _albums[album] = caption
        while len(_albums) > 50:
            _albums.popitem(last=False)


async def _caption(message: Any) -> str:
    if message.caption or not message.media_group_id:
        return message.caption or ""
    if message.media_group_id not in _albums:
        await asyncio.sleep(ALBUM_WAIT)
    return _albums.get(message.media_group_id, "")


def is_receipt_candidate(message: Any) -> bool:
    """Kirim/Chiqim boʻlimidagi yoki #kirim/#chiqim deb belgilangan fayl. Suhbatdagi eski chek emas."""
    if not _from_finance(message) or file_of(message) is None:
        return False
    _remember_album(message)
    in_topic = getattr(message, "message_thread_id", None) in topics()
    if getattr(message, "forward_origin", None) and not in_topic:
        return False
    return in_topic or kind_of(message.caption or "", None, *topics()) is not None


async def handle_receipt(message: Any, *, db: Any) -> str:
    caption = await _caption(message)
    kind = kind_of(caption, getattr(message, "message_thread_id", None), *topics())
    if kind is None:
        return "ignored"
    tagged = kind_of(caption, None, *topics()) is not None
    try:
        result = await flow.ingest(message, db=db, kind=kind, caption=caption, file=file_of(message), tagged=tagged)
    except Exception:
        logger.error("[RECEIPT] ingest failed", exc_info=True)
        await db.set_state(flow.state_key(int(message.chat.id), int(message.message_id)), None)
        return "error"
    logger.info("[RECEIPT] message=%s result=%s", message.message_id, result)
    return result


def register_finance_receipt_handlers(dispatcher: Any, *, db: Any) -> None:
    if not hasattr(dispatcher, "message") or not hasattr(dispatcher, "callback_query"):
        return
    from aiogram import F
    from src.services.core.finance import income_projects, project_prices

    async def _is_price_answer(message: Any) -> bool:
        return await project_prices.is_answer(message, db)

    async def _price_answer(message: Any) -> None:
        await project_prices.answer(message, db)

    async def _is_project_answer(message: Any) -> bool:
        return await income_projects.is_answer(message, db)

    async def _project_answer(message: Any) -> None:
        await income_projects.answer(message, db)

    async def _is_correction(message: Any) -> bool:
        return _from_finance(message) and bool(message.text) and not message.text.startswith("/") \
            and await flow.source_of(message, db=db) is not None

    async def _receipt(message: Any) -> None:
        await handle_receipt(message, db=db)

    async def _correction(message: Any) -> None:
        await flow.handle_correction(message, db=db)

    async def _callback(callback: Any) -> None:
        await flow.handle_callback(callback, db=db, chat_id=group_id())

    dispatcher.message.register(_price_answer, _is_price_answer)
    dispatcher.message.register(_receipt, is_receipt_candidate)
    dispatcher.message.register(_project_answer, _is_project_answer)
    dispatcher.message.register(_correction, _is_correction)
    dispatcher.callback_query.register(_callback, F.data.startswith(PREFIX))
    logger.info("[RECEIPT] Chek handlerlari ulandi (enabled=%s).", enabled())
