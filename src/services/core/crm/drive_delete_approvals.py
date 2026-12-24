"""Owner-only Telegram review for verified amoCRM -> Google Drive copies.

No unattended deletion. Request must be created by owner in a private chat,
then claimed once via a Telegram inline-button callback from that same owner.
"""
from __future__ import annotations

import logging
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any

from src.database_pool import db_pool
from src.settings import settings
from src.services.core.crm.amocrm_sync import AmoCRMSync
from src.services.core.gdrive import GoogleDriveSync
from src.services.core.crm.safe_drive_automation import (
    COPY_MARKER, FILE_NOTE_TYPES, CopyRecord, SafeCRMDriveAutomation,
)

LOG = logging.getLogger(__name__)
RECEIPT = re.compile(
    r"\[OISHA_DRIVE_COPY\] lead=(\d+) note=(\d+) "
    r"drive=([A-Za-z0-9_-]+) sha256=([a-f0-9]{64}) size=(\d+)"
)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


async def _schema() -> None:
    await db_pool.execute(
        """CREATE TABLE IF NOT EXISTS crm_drive_delete_approvals (
           id TEXT PRIMARY KEY,
           lead_id INTEGER NOT NULL,
           note_id INTEGER NOT NULL,
           drive_id TEXT NOT NULL,
           size INTEGER NOT NULL,
           sha256 TEXT NOT NULL,
           status TEXT NOT NULL,
           requested_at TEXT NOT NULL,
           expires_at TEXT NOT NULL,
           resolved_at TEXT,
           resolved_by INTEGER
        )"""
    )
    await db_pool.commit()


def parse_verified_receipt(
    lead_id: int, text: str, originals: dict[int, dict[str, Any]]
) -> CopyRecord | None:
    match = RECEIPT.search(text)
    if not match or int(match[1]) != lead_id:
        return None
    note_id, drive_id, sha256, size = (
        int(match[2]), match[3], match[4], int(match[5])
    )
    original = originals.get(note_id)
    if not original or original.get("note_type") not in FILE_NOTE_TYPES:
        return None
    uuid = (original.get("params") or {}).get("file_uuid")
    if not uuid or size <= 0:
        return None
    return CopyRecord(
        lead_id=lead_id, note_id=note_id, file_id=str(uuid),
        drive_id=drive_id,
        drive_url=f"https://drive.google.com/file/d/{drive_id}/view",
        sha256=sha256, size=size,
    )


async def verified_records(amo: AmoCRMSync, lead_id: int) -> list[CopyRecord]:
    notes = await amo.get_lead_notes(lead_id)
    if amo.last_error:
        raise RuntimeError(f"Could not read CRM notes: {amo.last_error}")
    originals = {int(n["id"]): n for n in notes if n.get("note_type") in FILE_NOTE_TYPES}
    records: dict[int, CopyRecord] = {}
    for n in notes:
        text = str((n.get("params") or {}).get("text") or "")
        if COPY_MARKER not in text:
            continue
        record = parse_verified_receipt(lead_id, text, originals)
        if record:
            records[record.note_id] = record
    return list(records.values())


async def request_approval(record: CopyRecord) -> str:
    await _schema()
    request_id = secrets.token_urlsafe(12)
    now = _utcnow()
    await db_pool.execute(
        """INSERT INTO crm_drive_delete_approvals
           (id,lead_id,note_id,drive_id,size,sha256,status,requested_at,expires_at)
           VALUES (?,?,?,?,?,?,'pending',?,?)""",
        [request_id, record.lead_id, record.note_id, record.drive_id,
         record.size, record.sha256, now.isoformat(),
         (now + timedelta(hours=12)).isoformat()],
    )
    await db_pool.commit()
    return request_id


async def claim(request_id: str, *, actor: int, approve: bool) -> dict | None:
    """Atomic, one-time transition. Expired/replayed requests never proceed."""
    if not settings.OWNER_ID or actor != int(settings.OWNER_ID):
        raise PermissionError("Not the configured owner")
    now = _utcnow().isoformat()
    await _schema()
    rows = await db_pool.execute(
        """UPDATE crm_drive_delete_approvals
           SET status = ?, resolved_by = ?, resolved_at = ?
           WHERE id = ? AND status = 'pending' AND expires_at > ?
           RETURNING lead_id,note_id,drive_id,size,sha256""",
        ["processing" if approve else "rejected", actor, now, request_id, now],
    )
    await db_pool.commit()
    return dict(rows[0]) if len(rows) == 1 else None


async def finish(request_id: str, *, status: str) -> None:
    if status not in {"deleted", "failed"}:
        raise ValueError("Invalid completion status")
    await db_pool.execute(
        "UPDATE crm_drive_delete_approvals SET status = ?, resolved_at = ? "
        "WHERE id = ? AND status = 'processing'",
        [status, _utcnow().isoformat(), request_id],
    )
    await db_pool.commit()


BATCH_TTL_HOURS = 12
_LEAD_FOLDER = re.compile(r"^amoCRM_Lead_(\d+)$")


async def _batch_schema() -> None:
    await db_pool.execute(
        """CREATE TABLE IF NOT EXISTS crm_drive_delete_batches (
           id TEXT PRIMARY KEY,
           request_ids TEXT NOT NULL,
           status TEXT NOT NULL,
           requested_at TEXT NOT NULL,
           expires_at TEXT NOT NULL,
           resolved_at TEXT,
           resolved_by INTEGER
        )"""
    )
    await db_pool.commit()


def lead_ids_from_folders(folders: list[dict[str, Any]]) -> list[int]:
    """Lead ids from the offload root's ``amoCRM_Lead_<id>`` folder names."""
    ids = {int(m[1]) for f in folders if (m := _LEAD_FOLDER.match(str(f.get("name") or "")))}
    return sorted(ids)


def list_offload_lead_ids(drive: GoogleDriveSync, root: str) -> list[int]:
    folders: list[dict[str, Any]] = []
    token = None
    while True:
        resp = drive.service.files().list(
            q=(f"'{root}' in parents and trashed = false and "
               "mimeType = 'application/vnd.google-apps.folder'"),
            fields="nextPageToken,files(id,name)", pageSize=1000, pageToken=token,
            supportsAllDrives=True, includeItemsFromAllDrives=True,
        ).execute()
        folders += resp.get("files") or []
        token = resp.get("nextPageToken")
        if not token:
            return lead_ids_from_folders(folders)


async def request_batch(records: list[CopyRecord]) -> str:
    """One owner press for many verified copies; each file keeps its own row."""
    if not records:
        raise ValueError("No records to approve")
    import json
    request_ids = [await request_approval(r) for r in records]
    await _batch_schema()
    batch_id = secrets.token_urlsafe(12)
    now = _utcnow()
    await db_pool.execute(
        """INSERT INTO crm_drive_delete_batches
           (id,request_ids,status,requested_at,expires_at) VALUES (?,?,'pending',?,?)""",
        [batch_id, json.dumps(request_ids), now.isoformat(),
         (now + timedelta(hours=BATCH_TTL_HOURS)).isoformat()],
    )
    await db_pool.commit()
    return batch_id


async def claim_batch(batch_id: str, *, actor: int, approve: bool) -> list[str] | None:
    """Atomic, one-time batch transition; returns the file request ids."""
    if not settings.OWNER_ID or actor != int(settings.OWNER_ID):
        raise PermissionError("Not the configured owner")
    import json
    now = _utcnow().isoformat()
    await _batch_schema()
    rows = await db_pool.execute(
        """UPDATE crm_drive_delete_batches
           SET status = ?, resolved_by = ?, resolved_at = ?
           WHERE id = ? AND status = 'pending' AND expires_at > ?
           RETURNING request_ids""",
        ["approved" if approve else "rejected", actor, now, batch_id, now],
    )
    await db_pool.commit()
    return json.loads(rows[0]["request_ids"]) if len(rows) == 1 else None


async def _delete_claimed(row: dict, request_id: str, owner_id: int) -> tuple[bool, int]:
    """Delete the CRM original of an already-claimed request after re-verification."""
    record = CopyRecord(
        lead_id=int(row["lead_id"]), note_id=int(row["note_id"]),
        file_id="", drive_id=str(row["drive_id"]),
        drive_url=f"https://drive.google.com/file/d/{row['drive_id']}/view",
        sha256=str(row["sha256"]), size=int(row["size"]),
    )
    try:
        service = SafeCRMDriveAutomation(
            AmoCRMSync(), GoogleDriveSync(settings.GSHEET_CREDS_FILE),
            settings.GDRIVE_OFFLOAD_FOLDER_ID or "",
        )
        success = await service.delete_approved_original(
            record, approval_id=request_id, acting_owner_id=int(owner_id),
        )
    except Exception:
        LOG.exception("Approved CRM note deletion failed")
        success = False
    await finish(request_id, status="deleted" if success else "failed")
    return success, record.size if success else 0


async def delete_one(request_id: str, owner_id: int) -> tuple[bool, int]:
    """Claim one file request and delete its CRM original after re-verification."""
    row = await claim(request_id, actor=int(owner_id), approve=True)
    if not row:
        return False, 0
    return await _delete_claimed(row, request_id, owner_id)


def register_crm_drive_approval_handlers(dp: Any, *, owner_id: int) -> None:
    from aiogram import F
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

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
            amo = AmoCRMSync()
            records = await verified_records(amo, lead_id)
            if not records:
                await message.answer("Tasdiqlangan nusxa topilmadi. Avval fayllarni Driveʼga nusxalang.")
                return
            for record in records[:5]:
                rid = await request_approval(record)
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
            LOG.exception("CRM Drive review listing failed")
            await message.answer("Tekshiruv xatosi. Fayllar oʼchirilmadi.")


    @dp.message(F.text.regexp(r"(?i)^/crm_drive_review_all$"))
    async def review_all(message: Any) -> None:
        if not is_owner_private_chat(message):
            await message.answer("Faqat rahbarning shaxsiy chatida ishlaydi.")
            return
        try:
            root = settings.GDRIVE_OFFLOAD_FOLDER_ID or ""
            if not root:
                await message.answer("Drive papkasi sozlanmagan. Fayllar oʼchirilmadi.")
                return
            import asyncio as _asyncio
            drive = GoogleDriveSync(settings.GSHEET_CREDS_FILE)
            lead_ids = await _asyncio.to_thread(list_offload_lead_ids, drive, root)
            amo = AmoCRMSync()
            records: list[CopyRecord] = []
            for lead_id in lead_ids:
                records += await verified_records(amo, lead_id)
            if not records:
                await message.answer("Tasdiqlangan nusxa topilmadi. Fayllar oʼchirilmadi.")
                return
            batch_id = await request_batch(records)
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
                f"Tasdiq {BATCH_TTL_HOURS} soatda eskiradi.",
                reply_markup=buttons,
            )
        except Exception:
            LOG.exception("CRM Drive bulk review failed")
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
            request_ids = await claim_batch(batch_id, actor=int(owner_id), approve=(action == "yes"))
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
                ok, size = await delete_one(rid, int(owner_id))
                deleted, failed, freed = deleted + ok, failed + (not ok), freed + size
            await callback.message.edit_text(
                f"✅ amoCRMʼdan {deleted} ta fayl oʼchirildi ({freed / 1_000_000:.1f} MB). "
                f"Drive nusxalari saqlandi."
                + (f"\n⚠️ {failed} ta fayl oʼchmadi, CRMʼda qoldi." if failed else "")
            )
        except Exception:
            LOG.exception("CRM Drive bulk approval failed")
            await callback.answer("Xatolik. CRM va Drive holatini tekshiring.", show_alert=True)

    @dp.callback_query(F.data.startswith("crmoff:"))
    async def decide(callback: Any) -> None:
        parsed = await parse_decision(callback)
        if parsed is None:
            return
        action, request_id = parsed
        try:
            row = await claim(request_id, actor=int(owner_id), approve=(action == "yes"))
            if not row:
                await callback.answer("Soʼrov muddati oʼtgan yoki qayta ishlangan.", show_alert=True)
                return
            if action == "no":
                await callback.message.edit_text("❌ Rad etildi. CRM fayli saqlanib qoldi.")
                await callback.answer()
                return
            success, _ = await _delete_claimed(row, request_id, int(owner_id))
            await callback.message.edit_text(
                ("✅ Owner tasdigʼi bilan CRM original note oʼchirildi. "
                 "Drive nusxasi saqlandi.") if success else
                "⚠️ Oʼchirish tugamadi. Fayl holatini CRMʼda tekshiring."
            )
            await callback.answer()
        except Exception:
            LOG.exception("CRM Drive approval callback failed")
            await callback.answer("Xatolik. CRM va Drive holatini tekshiring.", show_alert=True)
