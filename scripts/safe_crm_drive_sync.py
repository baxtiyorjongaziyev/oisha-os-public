#!/usr/bin/env python3
"""Safe existing-deal backfill and ongoing amoCRM -> Google Drive sync.

Only --auto-delete-verified can delete originals. --dry-run does no writes.
Full backfill uses pagination, while periodic --recent keeps new deals linked.
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

# systemd runs this file directly, so the repository root is not on sys.path.
_REPO_ROOT = str(Path(__file__).resolve().parents[1])
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from src.private_identity import real_id
from src.services.core.crm.amocrm_sync import AmoCRMSync  # noqa: E402
from src.services.core.gdrive import GoogleDriveSync  # noqa: E402
from src.services.core.crm.safe_drive_automation import (  # noqa: E402
    FILE_NOTE_TYPES,
    SafeCRMDriveAutomation,
)
from src.settings import settings  # noqa: E402

LOG = logging.getLogger(__name__)
CLOSED_STATUSES = {142, 143}
BUSINESS_ASSISTANT_GROUP_ID = real_id(-1009000001002)  # Technical reports never go to the sales group.


def report_telegram(message: str) -> bool:
    token = settings.BOT_TOKEN.get_secret_value()
    if not token:
        LOG.warning("Telegram report not configured (BOT_TOKEN)")
        return False
    chat_id = int(os.getenv("BUSINESS_ASSISTANT_GROUP_ID") or BUSINESS_ASSISTANT_GROUP_ID)
    response = requests.post(
        f"https://api.telegram.org/bot{token}/sendMessage",
        json={"chat_id": chat_id, "text": message},
        timeout=20,
    )
    response.raise_for_status()
    return True


async def read_page(amo: AmoCRMSync, url: str, params: dict):
    """Bounded retry for unwrapped CLI reads. Scheduled jobs handle 429 in the transport."""
    from scripts.archive_pace import retry_after_seconds

    refreshed = False
    for attempt in range(7):
        response = await amo._request_with_auth(requests.get, url, params=params, timeout=35)
        if attempt == 6:
            return response
        if response.status_code == 401 and not refreshed:
            if not await asyncio.to_thread(amo.refresh_token):
                raise RuntimeError("amoCRM authentication failed on backfill")
            refreshed = True
            continue
        if response.status_code != 429:
            return response
        delay = max(min(60, 5 * 2 ** attempt),
                    retry_after_seconds(getattr(response, "headers", {}).get("Retry-After", "")))
        if delay > 300:
            raise RuntimeError("CRM requested extended HTTP 429 cooldown")
        await asyncio.sleep(delay)


async def fetch_all_leads(
    amo: AmoCRMSync, *, page_size: int = 250, max_pages: int = 100
):
    """Yield all paginated leads. API failures raise, never imply empty CRM."""
    amo._load_token()
    seen: set[int] = set()
    for page in range(1, max_pages + 1):
        params = {"page": page, "limit": page_size, "order[created_at]": "asc"}
        response = await read_page(amo, f"{amo.base_url}/api/v4/leads", params)
        if response.status_code == 204:
            return
        if response.status_code != 200:
            raise RuntimeError(f"amoCRM leads page={page}: HTTP {response.status_code}")
        data = response.json()
        items = data.get("_embedded", {}).get("leads")
        if not isinstance(items, list):
            raise RuntimeError(f"amoCRM leads page={page} has invalid payload")
        for lead in items:
            if not isinstance(lead, dict) or "id" not in lead:
                raise RuntimeError(f"amoCRM leads page={page} malformed lead")
            identifier = int(lead["id"])
            if identifier not in seen:
                seen.add(identifier)
                yield lead
        if len(items) < page_size:
            return
    raise RuntimeError(f"Backfill exceeded max_pages={max_pages}; incomplete scan")


async def attachment_leads(amo: AmoCRMSync, scope: list[int], max_pages: int) -> set[int]:
    """Discover candidates only. Never use this index as proof for a write."""
    amo._load_token()
    candidates: set[int] = set()
    seen: set[int] = set()
    url = f"{amo.base_url}/api/v4/leads/notes"
    filters = {f"filter[note_type][{i}]": t for i, t in enumerate(sorted(FILE_NOTE_TYPES))}
    filters.update({f"filter[entity_id][{i}]": identifier for i, identifier in enumerate(scope)})
    for page in range(1, max_pages + 1):
        params = {**filters, "order[id]": "asc", "limit": 250, "page": page}
        response = await read_page(amo, url, params)
        if response.status_code == 204:
            return candidates
        if response.status_code != 200:
            raise RuntimeError(f"CRM attachment index page={page}: HTTP {response.status_code}")
        data = response.json()
        notes = data.get("_embedded", {}).get("notes")
        if not isinstance(notes, list) or not notes:
            raise RuntimeError("Invalid CRM attachment index")
        for note in notes:
            if note.get("note_type") not in FILE_NOTE_TYPES:
                raise RuntimeError("CRM ignored attachment filter")
            identifier = int(note["id"])
            if identifier in seen or identifier < 1 or int(note["entity_id"]) < 1:
                raise RuntimeError("Invalid or repeated CRM attachment")
            seen.add(identifier)
            candidates.add(int(note["entity_id"]))
        if not data.get("_links", {}).get("next") and len(notes) < 250:
            return candidates
    # A very busy batch must not prevent other batches from being archived.
    LOG.warning("CRM attachment index page cap reached, checking batch individually")
    return set(scope)


async def live_file_ids(amo: AmoCRMSync) -> set[str]:
    """Negative filter only. Presence never authorizes a delete."""
    from src.services.core.crm.amocrm.files_reports import _trusted_amocrm_url

    amo._load_token()
    account = await read_page(amo, f"{amo.base_url}/api/v4/account", {"with": "drive_url"})
    if account.status_code != 200:
        raise RuntimeError(f"CRM file host lookup failed: HTTP {account.status_code}")
    host = _trusted_amocrm_url(account.json()["drive_url"]).rstrip("/")
    live: set[str] = set()
    seen: set[str] = set()
    for page in range(1, 1001):
        response = await read_page(amo, f"{host}/v1.0/files", {"page": page, "limit": 250})
        if response.status_code == 204:
            return live
        if response.status_code != 200:
            raise RuntimeError(f"CRM file inventory failed: HTTP {response.status_code}")
        data = response.json()
        rows = data["_embedded"]["files"]
        if not isinstance(rows, list) or (not rows and data.get("_links", {}).get("next")):
            raise RuntimeError("Malformed CRM file inventory")
        for row in rows:
            uid = row["uuid"]
            if not isinstance(uid, str) or not uid or uid in seen or not isinstance(row["is_trashed"], bool):
                raise RuntimeError("Invalid or duplicate CRM file")
            seen.add(uid)
            if not row["is_trashed"] and not row.get("deleted_at"):
                live.add(uid)
        if not data.get("_links", {}).get("next") and len(rows) < 250:
            return live
    raise RuntimeError("Incomplete CRM file inventory")


async def check_drive_access(drive: GoogleDriveSync, root: str) -> dict:
    """Read-only preflight for the configured **service account**, not user OAuth."""
    def read():
        about = drive.service.about().get(fields="user(emailAddress),storageQuota").execute()
        folder = drive.service.files().get(
            fileId=root,
            supportsAllDrives=True,
            fields="id,name,mimeType,driveId,capabilities(canAddChildren),trashed",
        ).execute()
        return about, folder
    about, folder = await asyncio.to_thread(read)
    if folder.get("trashed") or folder.get("mimeType") != "application/vnd.google-apps.folder":
        raise RuntimeError("Configured Drive target is not an accessible folder")
    if not folder.get("capabilities", {}).get("canAddChildren", False):
        raise PermissionError("Google Drive account cannot add files to target folder")
    from os import environ
    expected = environ.get("GDRIVE_EXPECTED_EMAIL", "").strip().lower()
    actual = (about.get("user") or {}).get("emailAddress", "").lower()
    if expected and actual != expected:
        raise PermissionError("Drive account differs from configured personal owner")
    minimum = 4_500_000_000_000 if expected else 0
    quota_limit = int((about.get("storageQuota") or {}).get("limit") or 0)
    if minimum and quota_limit < minimum:
        raise PermissionError("5 TB Drive storage is not verified; refusing CRM upload")
    return {
        "google_account": about.get("user", {}).get("emailAddress", "unknown"),
        "folder": folder.get("name"),
        "shared_drive": bool(folder.get("driveId")),
        "can_add_children": True,
        "quota_usage": (about.get("storageQuota") or {}).get("usage"),
        "quota_limit": (about.get("storageQuota") or {}).get("limit"),
    }


async def main() -> None:
    parser = argparse.ArgumentParser()
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--lead-id", type=int)
    source.add_argument("--recent", type=int, help="Recent leads, max 250 (for polling)")
    source.add_argument("--all-existing", action="store_true", help="Paginated complete CRM scan")
    source.add_argument("--preflight", action="store_true", help="Read-only Drive permissions check")
    parser.add_argument("--stage-existing", action="store_true", help="Copy/verify files, never delete originals")
    parser.add_argument("--auto-delete-verified", action="store_true",
                        help="Delete CRM originals whose Drive copy re-verifies byte-for-byte")
    parser.add_argument("--active-only", action="store_true", help="Skip won/lost leads")
    parser.add_argument("--dry-run", action="store_true", help="No CRM/Drive writes")
    parser.add_argument("--telegram-report", action="store_true")
    parser.add_argument("--probe-write", action="store_true", help="In preflight, create/remove a tiny Drive test file")
    parser.add_argument("--max-pages", type=int, default=100)
    args = parser.parse_args()
    if args.max_pages < 1 or args.max_pages > 500:
        parser.error("--max-pages must be between 1 and 500")
    if args.probe_write and not args.preflight:
        parser.error("--probe-write requires --preflight")
    root = settings.GDRIVE_OFFLOAD_FOLDER_ID
    if not root:
        parser.error("GDRIVE_OFFLOAD_FOLDER_ID must point to an accessible Drive folder")

    # CRM migrations MUST NOT silently fall back to a service account.
    # Personal owner OAuth is mandatory even for a manual CLI run.
    import os
    from src.services.core.crm.drive_oauth_onboarding import token_path, expected_email
    authorized_path = token_path()
    if not authorized_path.is_file():
        parser.error("Personal Google Drive OAuth consent missing; refusing migration")
    os.environ["GDRIVE_AUTH_MODE"] = "oauth"
    os.environ["GDRIVE_OAUTH_TOKEN_FILE"] = str(authorized_path)
    if not expected_email():
        raise PermissionError("GDRIVE_EXPECTED_EMAIL is not set")
    os.environ["GDRIVE_EXPECTED_EMAIL"] = expected_email()
    drive = GoogleDriveSync(settings.GSHEET_CREDS_FILE)
    preflight = await check_drive_access(drive, root)
    LOG.info("Drive service-account preflight: %s", preflight)
    if args.preflight:
        if args.probe_write:
            from googleapiclient.http import MediaIoBaseUpload
            import io
            import secrets

            def probe():
                marker = f"oisha-drive-probe-{secrets.token_hex(6)}.txt"
                created = drive.service.files().create(
                    body={"name": marker, "parents": [root]},
                    media_body=MediaIoBaseUpload(
                        io.BytesIO(b"Oisha write probe"), mimetype="text/plain"
                    ),
                    fields="id,size", supportsAllDrives=True,
                ).execute()
                try:
                    if int(created.get("size", -1)) != len(b"Oisha write probe"):
                        raise RuntimeError("Drive probe uploaded an unexpected size")
                finally:
                    drive.service.files().delete(
                        fileId=created["id"], supportsAllDrives=True
                    ).execute()
                return True
            await asyncio.to_thread(probe)
            LOG.info("Drive create/readback/delete probe passed")
        return

    amo = AmoCRMSync()
    automation = SafeCRMDriveAutomation(amo, drive, root)
    stats = {"scanned": 0, "folders": 0, "files_found": 0,
             "copied": 0, "skipped": 0, "missing": 0, "errors": 0,
             "deleted": 0, "freed": 0, "absent": 0}
    live: set[str] = set()

    async def offload(identifier: int) -> None:
        from src.services.core.crm.drive_delete_approvals import verified_records
        for record in await verified_records(amo, identifier):
            if record.file_id not in live:
                stats["absent"] += 1
                continue
            try:
                if await automation.delete_verified_original(record):
                    stats["deleted"] += 1
                    stats["freed"] += record.size
                else:
                    stats["errors"] += 1
            except Exception:
                LOG.exception("Auto-offload failed: lead=%s note=%s", identifier, record.note_id)
                stats["errors"] += 1

    candidates = None

    async def process(lead: dict) -> None:
        identifier = int(lead["id"])
        if args.active_only and int(lead.get("status_id") or 0) in CLOSED_STATUSES:
            return
        stats["scanned"] += 1
        if candidates is not None and identifier not in candidates:
            return
        try:
            if args.dry_run:
                if args.stage_existing:
                    notes = await amo.get_lead_notes(identifier)
                    if amo.last_error:
                        raise RuntimeError(f"CRM notes unavailable: {amo.last_error}")
                    stats["files_found"] += sum(n.get("note_type") in FILE_NOTE_TYPES for n in notes)
                return
            if not args.stage_existing:
                await automation.ensure_lead_folder(identifier)
                stats["folders"] += 1
                return
            result = await automation.stage_lead(identifier)
            for key in ("copied", "skipped", "missing", "errors"):
                stats[key] += result[key]
            stats["files_found"] += sum(result.values())
            stats["folders"] += bool(result["copied"] or result["skipped"])
            if args.auto_delete_verified and (result["copied"] or result["skipped"]):
                await offload(identifier)
        except Exception:
            LOG.exception("Lead sync failed: %s", identifier)
            stats["errors"] += 1

    try:
        if args.lead_id:
            lead = await amo.get_lead(args.lead_id)
            if not lead:
                raise RuntimeError(f"Lead {args.lead_id} not found or inaccessible")
            leads = [lead]
        elif args.recent:
            if not 1 <= args.recent <= 250:
                parser.error("--recent must be between 1 and 250")
            leads = await amo.get_leads(
                limit=args.recent, **{"order[created_at]": "desc"}
            )
            if amo.last_error:
                raise RuntimeError(f"amoCRM recent list unavailable: {amo.last_error}")
        else:
            leads = [lead async for lead in fetch_all_leads(amo, max_pages=args.max_pages)]
        if args.stage_existing and not args.lead_id:
            candidates = set()
            for start in range(0, len(leads), 100):
                scope = [int(item["id"]) for item in leads[start:start + 100]]
                matches = await attachment_leads(amo, scope, args.max_pages)
                candidates.update(matches.intersection(scope))
            LOG.info("CRM attachment index: %d candidate leads", len(candidates))
        if args.stage_existing and args.auto_delete_verified and not args.dry_run and (args.lead_id or candidates):
            live = await live_file_ids(amo)
            LOG.info("CRM live files: %d", len(live))
        for lead in leads:
            await process(lead)
    except Exception:
        stats["errors"] += 1
        LOG.exception("CRM scan stopped before completion")

    LOG.info("Archived receipts without live originals: %d", stats["absent"])
    today = datetime.now(ZoneInfo("Asia/Tashkent")).strftime("%Y-%m-%d")
    mode = "DRY RUN" if args.dry_run else ("COPY" if args.stage_existing else "FOLDER SYNC")
    message = (
        f"Oisha CRM / Drive | {today} | {mode}\n"
        f"Tekshirilgan bitimlar: {stats['scanned']}\n"
        f"Papka bogʼlangan: {stats['folders']}\n"
        f"Fayllar koʼrilgan: {stats['files_found']}\n"
        f"Nusxalangan: {stats['copied']}\n"
        f"Oldin ishlangan: {stats['skipped']}\n"
        f"amoCRM da fayl yoʻq: {stats['missing']}\n"
        f"amoCRM dan oʼchirildi: {stats['deleted']} ({stats['freed'] / 1_048_576:.1f} MB)\n"
        f"Xatolar: {stats['errors']}"
    )
    LOG.info(message)
    if args.telegram_report:
        await asyncio.to_thread(report_telegram, message)
    if stats["errors"]:
        raise SystemExit(2)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(main())
