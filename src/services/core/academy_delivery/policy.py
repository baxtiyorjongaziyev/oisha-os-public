"""Calendar, Telegram idempotency keys and crash-safe receipts for one series."""
from __future__ import annotations

import hashlib
import sqlite3
from contextlib import AbstractContextManager
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

START = date(2026, 12, 27)
ZONE = ZoneInfo("Asia/Tashkent")
HANDOFF_MINUTE = 10 * 60 + 25
AUDIT_MINUTE = 10 * 60 + 30


def today(now: datetime) -> int:
    return 1 + (now.astimezone(ZONE).date() - START).days


def minute(now: datetime, day: int) -> int:
    local = now.astimezone(ZONE)
    return (today(local) - day) * 1440 + local.hour * 60 + local.minute


def allowed(now: datetime, day: int, part: str, *, takeover: bool = False) -> bool:
    """Avoid dispatch in a primary slot or after the next lesson has started."""
    elapsed = minute(now, day)
    if not (1 <= day <= 64 and 0 <= elapsed < 1440 + 540):
        return False
    if part == "video":
        return elapsed >= 550
    if part == "pdf" and day <= 7 and not takeover:
        return elapsed >= 555
    if part not in ("pdf", "quiz"):
        return False
    # Only opt in once Google stops at 10:15. Legacy runs can start until 23:55:59.
    return elapsed >= (HANDOFF_MINUTE if takeover else 1443)


def nonce(room: int, day: int, part: str) -> int:
    value = f"academy/{room}/{START}/{day}/{part}".encode()
    return int.from_bytes(hashlib.sha256(value).digest()[:8], "big") >> 1 or 1


class Journal(AbstractContextManager):
    """Separate send attempts from confirmation by an actual history read."""

    def __init__(self, path: Path):
        self.db = sqlite3.connect(path, timeout=2, isolation_level=None)
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS receipts("
            "day INTEGER, part TEXT, tried INTEGER, message INTEGER, PRIMARY KEY(day,part))"
        )

    def __exit__(self, *exc):
        self.db.close()

    def claim(self, day: int, part: str, now: datetime, *, retry: int = 900) -> bool:
        # Only retry with the same random_id, after new history and queue reads.
        check = self.db.execute(
            "INSERT INTO receipts(day,part,tried) VALUES(?,?,?) "
            "ON CONFLICT(day,part) DO UPDATE SET tried=excluded.tried "
            "WHERE receipts.message IS NULL AND receipts.tried <= excluded.tried - ?",
            (day, part, int(now.timestamp()), retry),
        )
        return check.rowcount == 1

    def confirm(self, day: int, part: str, msg_id: int) -> None:
        if msg_id <= 0:
            raise ValueError("Invalid delivery receipt")
        self.db.execute(
            "INSERT INTO receipts(day,part,message) VALUES(?,?,?) "
            "ON CONFLICT(day,part) DO UPDATE SET message=excluded.message "
            "WHERE receipts.message IS NULL",
            (day, part, msg_id),
        )

    def reconcile(self, day: int, part: str, mid: int) -> None:
        if part not in ("video", "pdf", "quiz") or type(mid) is not int or mid <= 0:
            raise ValueError("Invalid surviving message")
        self.db.execute("UPDATE receipts SET message=? WHERE day=? AND part=? AND message<>?",
                        (mid, day, part, mid))

    def receipt(self, day: int, part: str) -> int | None:
        row = self.db.execute(
            "SELECT message FROM receipts WHERE day=? AND part=?", (day, part)
        ).fetchone()
        return row[0] if row else None

    def archived(self) -> dict[int, int]:
        return dict(self.db.execute(
            "SELECT day,message FROM receipts WHERE part='backup' AND message IS NOT NULL"
        ))
