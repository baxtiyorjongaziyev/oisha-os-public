"""Resolve sales staff when a read-only mount prevents SQLite WAL startup."""
from __future__ import annotations

import os
import shutil
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from src.services.core.crm import team_roster
from src.services.core.crm.staff_changes import StaffChangesUnavailable


def _read_only_mount(path: Path) -> bool:
    return hasattr(os, "statvfs") and bool(os.statvfs(path).f_flag & os.ST_RDONLY)


def _stamp(path: Path) -> tuple[int, ...]:
    # A main-file copy cannot include any pending journal or WAL transactions.
    state = path.stat()
    for suffix in ("-wal", "-journal", "-shm"):
        try:
            Path(str(path) + suffix).lstat()
        except FileNotFoundError:
            continue
        raise StaffChangesUnavailable("Active or unverified roster journal")
    return state.st_dev, state.st_ino, state.st_size, state.st_mtime_ns, state.st_ctime_ns


def _snapshot(source: Path, target: Path) -> None:
    before = _stamp(source)
    with source.open("rb") as reader, target.open("xb") as writer:
        header = reader.read(20)
        if header[:16] != b"SQLite format 3\x00" or header[18:] != b"\x02\x02":
            raise StaffChangesUnavailable("Expected a WAL-mode roster")
        writer.write(header)
        shutil.copyfileobj(reader, writer)
    if before != _stamp(source) or target.stat().st_size != before[2]:
        raise StaffChangesUnavailable("Roster changed during snapshot")
    with closing(sqlite3.connect(target, timeout=3.0)) as conn:
        if conn.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise StaffChangesUnavailable("Invalid roster snapshot")


def find_staff(identifier: str) -> team_roster.StaffMember | None:
    """Keep the normal lookup and all roster guards, even on a private copy."""
    try:
        return team_roster.find_staff(identifier)
    except StaffChangesUnavailable as exc:
        if getattr(exc.__cause__, "sqlite_errorcode", None) != sqlite3.SQLITE_CANTOPEN:
            raise
        try:
            path = Path(team_roster.DEFAULT_DB_PATH).resolve(strict=True)
            if not _read_only_mount(path):
                raise
            with tempfile.TemporaryDirectory(prefix="hourly-roster-") as folder:
                snapshot = Path(folder) / "roster.sqlite"
                _snapshot(path, snapshot)
                return team_roster.find_staff(identifier, db_path=str(snapshot))
        except (OSError, sqlite3.Error) as error:
            raise StaffChangesUnavailable("Cannot verify roster snapshot") from error
