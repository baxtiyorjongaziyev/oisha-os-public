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


from src.services.core.crm.drive_delete_approval_handlers import (  # noqa: E402, F401
    register_crm_drive_approval_handlers,
)
