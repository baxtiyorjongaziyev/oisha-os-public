"""«Men olaman» tugmasi va Instagram xabariga raqam bilan javob."""
from __future__ import annotations

import logging
import re
from typing import Any, Callable, Optional

from src.handlers.group_lead_assign import allowed_sales_group_ids
from src.handlers.missing_phone_reply import _msg_text
from src.services.core.crm.team_roster import find_staff
from src.services.core.instagram.lead_dialog import extract_phone
from src.services.core.leads import ready_leads
from src.settings import settings

logger = logging.getLogger("ReadyLeadClaim")

_SOURCE_CARD = re.compile(
    r"INSTAGRAM[^\n]*(?:\n[^\n]*){0,4}?"
    r"Foydalanuvchi:[ \t]*(?P<name>[^\n]+)"
    r"(?:\n[^\n]*){0,4}?ID:[ \t]*(?P<id>\d+)[^\n]*"
    r"(?:\n[^\n]*){0,5}?Xabar:[ \t]*(?P<text>[^\n]*)",
)


def parse_source_card(message: Any) -> Optional[re.Match]:
    """Javob bot yuborgan Instagram xabariga yozilganmi."""
    reply = getattr(message, "reply_to_message", None)
    if reply is None or not getattr(getattr(reply, "from_user", None), "is_bot", False):
        return None
    return _SOURCE_CARD.search(_msg_text(reply))


async def submit_phone(message: Any) -> None:
    from src.database_pool import db_pool
    from src.services.core.instagram.lead_qualifier import sync_lead_to_amocrm

    card, text = parse_source_card(message), _msg_text(message)
    phone, name = extract_phone(text), card["name"].strip()
    details = f"Izoh: {card['text'].strip()}\nJamoa: {text}"
    amo_id = await sync_lead_to_amocrm(name, phone, f"Instagram: {name}", details, ig_user_id=card["id"])
    try:
        added = await ready_leads.add_ready_lead(
            db_pool, client_id=card["id"], name=name, phone=phone, details=details, amo_id=amo_id)
    except Exception:
        logger.error("[READY-LEAD] Lid saqlanmadi", exc_info=True)
        await message.reply("⚠️ Lid saqlanmadi. Raqamni shu xabarga qayta yozing.", parse_mode=None)
        return
    await message.reply(
        "✅ Lid tayyor. «Kim oladi?» xabari guruhga chiqadi." if added else "Bu lid oldin qoʻshilgan.",
        parse_mode=None,
    )


def register_ready_lead_handlers(dispatcher: Any, *, is_admin: Callable[[int], bool]) -> None:
    from aiogram import F

    from src.services.core.leads import owner_claim

    @dispatcher.callback_query(F.data.startswith(owner_claim.PREFIX) | F.data.startswith(owner_claim.FB_PREFIX))
    async def _owner_take(callback: Any) -> None:
        from src.database_pool import db_pool
        try:
            keyboard = None
            if callback.data.startswith(owner_claim.FB_PREFIX):
                keyboard = callback.message.reply_markup.model_dump(exclude_none=True)
            text = await owner_claim.take(
                db_pool, owner_claim.ReadOnlyAmoClient(), int(callback.data.rsplit(":", 1)[1]),
                callback.from_user.id, callback.message.chat.id, callback.message.message_id, facebook=keyboard)
        except Exception as exc:  # noqa: BLE001 - the reserved claim is reconciled by the scheduler
            logger.error("Owner claim: %s", type(exc).__name__)
            text = "Biriktirish tasdiqlanmadi. Karta yangilanishini kuting."
        await callback.answer(text, show_alert=True)

    @dispatcher.callback_query(F.data.startswith(ready_leads.TAKE_PREFIX))
    async def _take(callback: Any) -> None:
        from src.database_pool import db_pool
        try:
            text = await ready_leads.take(
                db_pool, int(callback.data.removeprefix(ready_leads.TAKE_PREFIX)), int(callback.from_user.id))
        except Exception:
            logger.error("[READY-LEAD] Lidni olishda xato", exc_info=True)
            text = "Xatolik yuz berdi, qayta bosing."
        await callback.answer(text, show_alert=True)

    def _matches(message: Any) -> bool:
        return (
            int(getattr(message.chat, "id", 0) or 0) in allowed_sales_group_ids() | {settings.NEW_LEAD_GROUP_ID}
            and parse_source_card(message) is not None
            and bool(extract_phone(_msg_text(message)))
            and message.from_user is not None
            and (is_admin(message.from_user.id) or find_staff(message.from_user.id) is not None)
        )

    dispatcher.message.register(submit_phone, _matches)
