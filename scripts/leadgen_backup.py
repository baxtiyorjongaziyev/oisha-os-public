"""Private, verified Meta intake snapshots. Never restore, replay or open a writer."""
from __future__ import annotations

import os
import re
import sqlite3
import stat
import sys
import tempfile
import time
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1] / "data" / "leadgen_delivery.db"
FOLDER = Path("/home/deploy/oisha-backups/leadgen")
KEEP = 14
NAME = re.compile(r"leadgen-\d{4}-\d{2}-\d{2}\.sqlite")
DELIVERY = {"leadgen_id", "lead_id", "amocrm_ok", "sheets_ok", "telegram_ok",
            "destination", "retries", "last_error", "updated_at"}
REQUIRED = {
    "deliveries": DELIVERY,
    "leadgen_claims": {"leadgen_id", "claimed_at", "pid"},
    "leadgen_routing_state": {"key", "last_destination", "count", "updated_at"},
}
OPTIONAL = {
    "meta_phone_holds": {"leadgen_id", "reason", "first_seen", "last_seen"},
    "meta_phone_gaps": {"leadgen_id", "first_seen", "last_seen"},
    "deliveries_archive": DELIVERY | {"archived_at"},
    "meta_crm_receipts": {"leadgen_id", "phase", "contact_id", "lead_id", "updated_at"},
    "capi_lead_queue": {"leadgen_id", "lead_id", "attempts", "next_attempt"},
}


def _check(path: Path, *, directory=False, source=False):
    info = path.lstat()
    if directory:
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError("Not a real directory")
    elif not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("Not a standalone regular file")
    if os.name == "posix":
        # The existing writer uses 0664 with its own group. Never relax backup modes.
        if info.st_uid != os.getuid() or info.st_mode & (0o002 if source else 0o077):
            raise PermissionError("Unexpected ownership or mode")
        if source and info.st_mode & 0o020 and info.st_gid != os.getgid():
            raise PermissionError("Unexpected writer group")
    return info.st_dev, info.st_ino


@contextmanager
def _exclusive(folder):
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    _check(folder, directory=True)
    if os.name != "posix":
        yield None
        return
    import fcntl

    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield fd
    finally:
        os.close(fd)


@contextmanager
def _reader(path: Path):
    with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=4)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA query_only=ON")
        yield db


def _schema(db):
    available = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not REQUIRED.keys() <= available:
        raise ValueError("Missing delivery tables")
    for table, fields in (REQUIRED | OPTIONAL).items():
        if table not in available:
            continue
        rows = db.execute("SELECT name,type,pk FROM pragma_table_info(?)", (table,)).fetchall()
        expected = "key" if table == "leadgen_routing_state" else "leadgen_id"
        key = [(name, kind.upper()) for name, kind, pk in rows if pk]
        if key != [(expected, "TEXT")] or not fields <= {r[0] for r in rows}:
            raise ValueError("Invalid ledger schema")
    return available & OPTIONAL.keys()


def _event(key):
    if not isinstance(key, str) or not key.strip():
        raise ValueError("Missing event identity")
    return key


def _standalone(path):
    for suffix in ("-wal", "-shm", "-journal"):
        if os.path.lexists(str(path) + suffix):
            raise ValueError("Unexpected snapshot sidecar")


def _history(path):
    """A completed delivery can move to the archive. Claims and CAPI work can expire."""
    _check(path)
    _standalone(path)
    with _reader(path) as db:
        if db.execute("PRAGMA quick_check(1)").fetchall() != [("ok",)]:
            raise ValueError("Invalid database")
        optional = _schema(db)
        delivered = {_event(r[0]) for r in db.execute("SELECT leadgen_id FROM deliveries")}
        if "deliveries_archive" in optional:
            delivered.update(_event(r[0]) for r in db.execute("SELECT leadgen_id FROM deliveries_archive"))
        progress = set()
        if "meta_crm_receipts" in optional:
            for key, phase, contact, lead in db.execute(
                "SELECT leadgen_id,phase,contact_id,lead_id FROM meta_crm_receipts"
            ):
                if not isinstance(phase, str) or not phase.strip():
                    raise ValueError("Missing reservation phase")
                # Rejections can rewind phases. The writer preserves learned IDs via COALESCE.
                if any(v is not None and (type(v) is not int or v < 1) for v in (contact, lead)):
                    raise ValueError("Invalid reservation reference")
                progress.add((_event(key), "reserved"))
                if contact is not None:
                    progress.add((key, "contact"))
                if lead is not None:
                    progress.add((key, "lead"))
        gap_times = {}
        if "meta_phone_gaps" in optional:
            for key, first, last in db.execute("SELECT leadgen_id,first_seen,last_seen FROM meta_phone_gaps"):
                if type(first) is not int or type(last) is not int or not 0 < first <= last:
                    raise ValueError("Invalid phone observation")
                progress.add((_event(key), "missing_phone", first))
                gap_times[key] = last
        if "meta_phone_holds" in optional:
            for key, reason, first, last in db.execute(
                "SELECT leadgen_id,reason,first_seen,last_seen FROM meta_phone_holds"
            ):
                if (reason not in ("invalid_phone", "phone_conflict") or type(first) is not int
                        or type(last) is not int or not 0 < first <= last):
                    raise ValueError("Invalid form observation")
                progress.add((_event(key), "phone_hold", first))
                gap_times[("phone_hold", key)] = last
        return (optional, delivered, progress), gap_times


def _copy(source, candidate):
    _check(source.parent, directory=True, source=True)
    identity = _check(source, source=True)
    deadline = time.monotonic() + 75

    def progress(_status, _remaining, _total):
        if time.monotonic() > deadline:
            raise TimeoutError("Backup timed out")

    with _reader(source) as src, closing(sqlite3.connect(candidate)) as dst:
        src.backup(dst, pages=128, progress=progress, sleep=0.1)
        if dst.execute("PRAGMA journal_mode=DELETE").fetchone() != ("delete",):
            raise ValueError("Not a standalone copy")
    if identity != _check(source, source=True):
        raise ValueError("Source replaced during backup")


def _publish(source, previous, destination):
    fd, name = tempfile.mkstemp(prefix=".leadgen-", suffix=".tmp", dir=destination.parent)
    os.close(fd)
    candidate = Path(name)
    try:
        _copy(source, candidate)
        latest, last_seen = _history(candidate)
        if previous:
            earlier, prior_times = _history(previous)
            if any(last_seen.get(key, 0) < stamp for key, stamp in prior_times.items()):
                raise ValueError("Phone observation time regressed")
            if any(not old <= new for old, new in zip(earlier, latest, strict=True)):
                raise ValueError("Delivery or reservation history regressed")
        with candidate.open("rb") as ready:
            os.fsync(ready.fileno())
        _standalone(destination)
        os.replace(candidate, destination)
    finally:
        candidate.unlink(missing_ok=True)


def snapshot(source: Path, folder: Path, now: datetime) -> str:
    """Keep the last verified copy of each UTC day, up to 14 separate dates."""
    with _exclusive(folder) as directory:
        files = sorted(p for p in folder.iterdir() if NAME.fullmatch(p.name))
        for path in files:
            _check(path)
            datetime.strptime(path.name, "leadgen-%Y-%m-%d.sqlite")
        destination = folder / now.astimezone(UTC).strftime("leadgen-%Y-%m-%d.sqlite")
        if files and destination < files[-1]:
            raise ValueError("Backup clock regressed")
        _publish(source, files[-1] if files else None, destination)
        if directory is not None:
            os.fsync(directory)
        for old in sorted(set(files + [destination]))[:-KEEP]:
            old.unlink()
    return "verified"


def main():
    try:
        print("Meta intake backup:", snapshot(SOURCE, FOLDER, datetime.now(UTC)))
    except (OSError, sqlite3.Error, ValueError) as exc:
        print("Meta intake backup failed:", type(exc).__name__, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
