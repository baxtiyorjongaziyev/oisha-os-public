"""
Hisobchi and SalesCoach aiogram callback query registration handlers.
"""
from __future__ import annotations

import logging
from typing import Any
import src.handlers.callbacks as cb
from src.services.core.telegram.callback_auth import is_trusted_finance_callback

logger = logging.getLogger("AdminAiogramCallbacks")

def register_hisobchi_aiogram_callbacks(
    dispatcher: Any,
    *,
    engine: Any,
) -> None:
    """Route every Hisobchi inline approval callback through Aiogram."""
    from aiogram import F
    from src.services.core.hisobchi_callbacks import register_callbacks

    prefixes = ("happrove:", "hedit:", "hskip:", "hcat:", "howner:", "hback:")

    register_callbacks(dispatcher, engine=engine)

    from src.services.core.airtable_approval_callbacks import register_airtable_approval_callbacks
    register_airtable_approval_callbacks(dispatcher)

    from src.services.core.finance.payment_confirm import register_payment_callbacks
    register_payment_callbacks(dispatcher)

    # Register additional custom callbacks defined in src.handlers.callbacks
    @dispatcher.callback_query(F.data.startswith("task_conf:"))
    async def _task_conf_cb(callback: Any) -> None:
        if not is_trusted_finance_callback(callback):
            await callback.answer("⚠️ Ruxsat yo'q.", show_alert=True)
            return
        try:
            await cb.task_conf_callback(callback.update, None, db=engine.db)
        except Exception:
            logger.error("task_conf_callback failed", exc_info=True)
            await callback.answer("Xatolik yuz berdi, qayta urinib ko'ring")

    @dispatcher.callback_query(F.data.startswith("strat_conf:"))
    async def _strat_conf_cb(callback: Any) -> None:
        if not is_trusted_finance_callback(callback):
            await callback.answer("⚠️ Ruxsat yo'q.", show_alert=True)
            return
        try:
            await cb.strat_conf_callback(callback.update, None)
        except Exception:
            logger.error("strat_conf_callback failed", exc_info=True)
            await callback.answer("Xatolik yuz berdi, qayta urinib ko'ring")


def register_existing_contact_signal_callbacks(
    dispatcher: Any, *, msg_controller: Any, owner_id: int
) -> None:
    """CRM signal tasdiqlash/rad etish tugmalarini ro'yxatdan o'tkazadi.

    Bu tugmalar haqiqiy AmoCRM mutatsiyasini ishga tushiradi — faqat owner
    bosishi mumkin, boshqa guruh a'zolari rad etiladi.
    """
    from aiogram import F

    def _is_owner(callback: Any) -> bool:
        return int(getattr(callback.from_user, "id", 0) or 0) == int(owner_id)

    @dispatcher.callback_query(F.data.startswith("exsig_confirm:"))
    async def _exsig_confirm(callback: Any) -> None:
        if not _is_owner(callback):
            await callback.answer("Faqat owner tasdiqlashi mumkin", show_alert=True)
            return

        try:
            from src.handlers.msg_pipeline.existing_contact_signal import (
                confirm_existing_contact_signal,
            )

            sender_id_str = callback.data.split(":", 1)[-1]
            success = await confirm_existing_contact_signal(
                sender_id=int(sender_id_str),
                msg_controller=msg_controller,
            )
            if success:
                await callback.message.edit_text(
                    callback.message.text + "\n\n✅ Tasdiqlandi, CRM'ga yozildi."
                )
                await callback.answer()
            else:
                await callback.answer(
                    "CRM yozishda xatolik — log'ni tekshiring, qayta urinib ko'ring",
                    show_alert=True,
                )
        except Exception:
            logger.error("existing_contact_signal confirm failed", exc_info=True)
            await callback.answer("Xatolik yuz berdi, qayta urinib ko'ring")

    @dispatcher.callback_query(F.data == "exsig_reject")
    async def _exsig_reject(callback: Any) -> None:
        if not _is_owner(callback):
            await callback.answer("Faqat owner rad etishi mumkin", show_alert=True)
            return
        try:
            await callback.message.edit_text(callback.message.text + "\n\n❌ Rad etildi.")
        except Exception:
            logger.error("existing_contact_signal reject failed", exc_info=True)
        await callback.answer()


def register_salescoach_aiogram_callbacks(dispatcher: Any, *, context: Any) -> None:
    """Route SalesCoach approval decisions through the bot-account head."""
    from aiogram import F
    from src.services.core.telegram_salescoach_runtime import (
        handle_salescoach_callback,
    )

    @dispatcher.callback_query(F.data.startswith(("dotok:", "dotno:")))
    async def _dot_bridge_callback(callback: Any) -> None:
        from src.services.core.dot_bridge import handle_aiogram_callback

        try:
            await handle_aiogram_callback(callback)
        except Exception:
            logger.error("Dot bridge callback failed", exc_info=True)

    @dispatcher.callback_query(F.data.startswith(("scapprove:", "screject:")))
    async def _salescoach_callback(callback: Any) -> None:
        try:
            await handle_salescoach_callback(
                str(getattr(callback, "data", "") or ""),
                callback,
                context,
            )
        except Exception:
            logger.error("SalesCoach callback failed", exc_info=True)
            await callback.answer("Xatolik yuz berdi, qayta urinib ko'ring")
