"""Serialized Drive upload; encrypted snapshots are immutable and never pruned."""
from __future__ import annotations

from pathlib import Path

from scripts.backup_lock import locked


def upload(service, path: Path, root: str, keep: int | None = None) -> str:
    with locked(".drive-upload.lock"):
        return _upload(service, path, root, keep)


def _upload(service, path: Path, root: str, keep: int | None) -> str:
    from googleapiclient.http import MediaFileUpload

    from scripts import db_backup as db

    prefix, suffix = next(kind for kind in db.COPY_KINDS if path.name.startswith(kind[0]))
    encrypted = suffix == ".p7m"
    folder = db.drive_folder(service, root)
    local_sum, local_size = db._sha256(path), path.stat().st_size
    same = db._list(service, f"'{folder}' in parents and name = '{db._q(path.name)}' and trashed = false")
    match = next((f for f in same if _same(f, local_sum, local_size, encrypted)), None)
    if encrypted and same:
        if match and all(_same(f, local_sum, local_size, True) for f in same):
            return match["id"]
        raise RuntimeError("dated encrypted backup already exists; existing copies were preserved")
    if match:
        file_id = match["id"]
    else:
        made = service.files().create(
            body={"name": path.name, "parents": [folder]},
            media_body=MediaFileUpload(str(path), mimetype="application/octet-stream", resumable=True),
            fields="id, size, sha256Checksum", supportsAllDrives=True,
        ).execute()
        if not made.get("sha256Checksum"):
            made = service.files().get(fileId=made["id"], fields="id, size, sha256Checksum",
                                       supportsAllDrives=True).execute()
        if not _same(made, local_sum, local_size, encrypted):
            raise RuntimeError("Driveʼga yuklangan nusxa serverdagisiga mos kelmadi")
        file_id = made["id"]
        for old in same:
            service.files().update(fileId=old["id"], body={"trashed": True},
                                   supportsAllDrives=True).execute()
    if not encrypted:
        _prune(service, folder, prefix, suffix, keep or db.drive_keep())
    return file_id


def _same(meta: dict, digest: str, size: int, encrypted: bool) -> bool:
    from scripts import db_backup as db

    return meta.get("sha256Checksum") == digest if encrypted else db._same(meta, digest, size)


def _prune(service, folder: str, prefix: str, suffix: str, keep: int) -> None:
    from scripts import db_backup as db

    copies = sorted(
        (f for f in db._list(service, f"'{folder}' in parents and trashed = false")
         if f["name"].startswith(prefix) and f["name"].endswith(suffix)),
        key=lambda f: f["name"], reverse=True,
    )
    for old in copies[keep:]:
        service.files().update(fileId=old["id"], body={"trashed": True},
                               supportsAllDrives=True).execute()
