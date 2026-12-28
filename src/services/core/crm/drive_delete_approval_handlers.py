"""Telegram aiogram handlers for owner-only CRM -> Drive delete approvals."""
from __future__ import annotations

import asyncio as _asyncio
from typing import Any

from src.services.core.crm.safe_drive_automation import CopyRecord


def register_crm_drive_approval_handlers(dp: Any, *, owner_id: int) -> None:
    from aiogram import F
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

    from src.services.core.crm import drive_delete_approvals as _approvals

    def is_owner_private_chat(obj: Any) -> bool:
        user = getattr(obj, "from_user", None)
        message = getattr(obj, "message", None) or obj
        chat = getattr(message, "chat", None)
        return bool(
            owner_id and user and int(getattr(user, "id", 0)) == int(owner_id)
            and chat and int(getattr(chat, "id", 0)) == int(owner_id)
            and getattr(chat, "type", "") == "private"
        )

    @dp.message(F.text.regexp(r"(?i)^/crm_drive_review(?:\s+\d+)?$"))
    async def review(message: Any) -> None:
        if not is_owner_private_chat(message):
            await message.answer("Faqat rahbarning shaxsiy chatida ishlaydi.")
            return
        parts = (message.text or "").split()
        if len(parts) != 2:
            await message.answer("Namuna: /crm_drive_review 12345 (amoCRM bitim ID)")
            return
        lead_id = int(parts[1])
        try:
            amo = _approvals.AmoCRMSync()
            records = await _approvals.verified_records(amo, lead_id)
            if not records:
                await message.answer("Tasdiqlangan nusxa topilmadi. Avval fayllarni Driveʼga nusxalang.")
                return
            for record in records[:5]:
                rid = await _approvals.request_approval(record)
                buttons = InlineKeyboardMarkup(inline_keyboard=[[
                    InlineKeyboardButton(text="✅ CRM originalini oʼchirish",
                                         callback_data=f"crmoff:yes:{rid}"),
                    InlineKeyboardButton(text="❌ Saqlab qolish",
                                         callback_data=f"crmoff:no:{rid}"),
                ]])
                await message.answer(
                    f"CRM bitim #{record.lead_id}, fayl note #{record.note_id}\n"
                    f"Drive nusxasi: {record.drive_url}\n"
                    f"Hajm: {record.size} bayt\n"
                    "Tasdiq 12 soatda eskiradi. Original faqat ✅ bosilgandan "
                    "va Drive checksum qayta tekshirilgandan keyin oʼchiriladi.",
                    reply_markup=buttons,
                )
            if len(records) > 5:
                await message.answer(
                    f"Bu safar 5/{len(records)} fayl koʼrsatildi. "
                    "Qolganlarini keyin koʼrib chiqing."
                )
        except Exception:
            _approvals.LOG.exception("CRM Drive review listing failed")
            await message.answer("Tekshiruv xatosi. Fayllar oʼchirilmadi.")

    @dp.message(F.text.regexp(r"(?i)^/crm_drive_review_all$"))
    async def review_all(message: Any) -> None:
        if not is_owner_private_chat(message):
            await message.answer("Faqat rahbarning shaxsiy chatida ishlaydi.")
            return
        try:
            root = _approvals.settings.GDRIVE_OFFLOAD_FOLDER_ID or ""
            if not root:
                await message.answer("Drive papkasi sozlanmagan. Fayllar oʼchirilmadi.")
                return
            drive = _approvals.GoogleDriveSync(_approvals.settings.GSHEET_CREDS_FILE)
            lead_ids = await _asyncio.to_thread(_approvals.list_offload_lead_ids, drive, root)
            amo = _approvals.AmoCRMSync()
            records: list[CopyRecord] = []
            for lead_id in lead_ids:
                records += await _approvals.verified_records(amo, lead_id)
            if not records:
                await message.answer("Tasdiqlangan nusxa topilmadi. Fayllar oʼchirilmadi.")
                return
            batch_id = await _approvals.request_batch(records)
            total_mb = sum(r.size for r in records) / 1_000_000
            buttons = InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text=f"✅ {len(records)} ta CRM faylini oʼchirish",
                                     callback_data=f"crmoffall:yes:{batch_id}"),
                InlineKeyboardButton(text="❌ Saqlab qolish",
                                     callback_data=f"crmoffall:no:{batch_id}"),
            ]])
            await message.answer(
                f"Driveʼda tekshirilgan nusxasi bor {len(records)} ta fayl "
                f"({len(lead_ids)} ta bitim, {total_mb:.1f} MB).\n"
                "✅ bosilsa, har biri uchun Drive nusxasi qayta yuklab tekshiriladi, "
                "keyin amoCRMʼdagi original oʼchiriladi. Drive nusxalari qoladi.\n"
                f"Tasdiq {_approvals.BATCH_TTL_HOURS} soatda eskiradi.",
                reply_markup=buttons,
            )
        except Exception:
            _approvals.LOG.exception("CRM Drive bulk review failed")
            await message.answer("Tekshiruv xatosi. Fayllar oʼchirilmadi.")

    async def parse_decision(callback: Any) -> tuple[str, str] | None:
        if not is_owner_private_chat(callback):
            await callback.answer("Faqat rahbar tasdiqlaydi.", show_alert=True)
            return None
        pieces = str(callback.data or "").split(":")
        if len(pieces) != 3 or pieces[1] not in {"yes", "no"}:
            await callback.answer("Notoʼgʼri soʼrov", show_alert=True)
            return None
        return pieces[1], pieces[2]

    @dp.callback_query(F.data.startswith("crmoffall:"))
    async def decide_all(callback: Any) -> None:
        parsed = await parse_decision(callback)
        if parsed is None:
            return
        action, batch_id = parsed
        try:
            request_ids = await _approvals.claim_batch(batch_id, actor=int(owner_id), approve=(action == "yes"))
            if request_ids is None:
                await callback.answer("Soʼrov muddati oʼtgan yoki qayta ishlangan.", show_alert=True)
                return
            if action == "no":
                await callback.message.edit_text("❌ Rad etildi. CRM fayllari saqlanib qoldi.")
                await callback.answer()
                return
            await callback.answer("Oʼchirilmoqda…")
            deleted = failed = 0
            freed = 0
            for rid in request_ids:
                ok, size = await _approvals.delete_one(rid, int(owner_id))
                deleted, failed, freed = deleted + ok, failed + (not ok), freed + size
            await callback.message.edit_text(
                f"✅ amoCRMʼdan {deleted} ta fayl oʼchirildi ({freed / 1_000_000:.1f} MB). "
                f"Drive nusxalari saqlandi."
                + (f"\n⚠️ {failed} ta fayl oʼchmadi, CRMʼda qoldi." if failed else "")
            )
        except Exception:
            _approvals.LOG.exception("CRM Drive bulk approval failed")
            await callback.answer("Xatolik. CRM va Drive holatini tekshiring.", show_alert=True)

    @dp.callback_query(F.data.startswith("crmoff:"))
    async def decide(callback: Any) -> None:
        parsed = await parse_decision(callback)
        if parsed is None:
            return
        action, request_id = parsed
        try:
            row = await _approvals.claim(request_id, actor=int(owner_id), approve=(action == "yes"))
            if not row:
                await callback.answer("Soʼrov muddati oʼtgan yoki qayta ishlangan.", show_alert=True)
                return
            if action == "no":
                await callback.message.edit_text("❌ Rad etildi. CRM fayli saqlanib qoldi.")
                await callback.answer()
                return
            success, _ = await _approvals._delete_claimed(row, request_id, int(owner_id))
            await callback.message.edit_text(
                ("✅ Owner tasdigʼi bilan CRM original note oʼchirildi. "
                 "Drive nusxasi saqlandi.") if success else
                "⚠️ Oʼchirish tugamadi. Fayl holatini CRMʼda tekshiring."
            )
            await callback.answer()
        except Exception:
            _approvals.LOG.exception("CRM Drive approval callback failed")
            await callback.answer("Xatolik. CRM va Drive holatini tekshiring.", show_alert=True)
