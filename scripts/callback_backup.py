"""Private on-host snapshots of website receipts. Never replay or restore automatically."""
from __future__ import annotations

import os
import re
import sqlite3
import stat
import sys
import tempfile
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1] / "data" / "callback_receipts.db"
FOLDER = Path("/home/deploy/oisha-backups/callbacks")
KEEP = 14
NAME = re.compile(r"callbacks-\d{4}-\d{2}-\d{2}\.sqlite")
COLUMNS = ("id", "received", "phone_hash", "fingerprint", "name", "phone", "source", "state", "lead_id")


def _private(path: Path, directory=False) -> None:
    info = path.lstat()
    correct_type = stat.S_ISDIR if directory else stat.S_ISREG
    if not correct_type(info.st_mode):
        raise ValueError("Unexpected path type")
    if os.name == "posix" and (info.st_mode & 0o077 or info.st_uid != os.getuid()):
        raise PermissionError("Expected private owner access")


def _reader(path: Path) -> sqlite3.Connection:
    _private(path)
    return sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=4)


def _sequence(db: sqlite3.Connection) -> int:
    row = db.execute("SELECT seq FROM sqlite_sequence WHERE name='callbacks'").fetchone()
    return row[0] if row else 0


def _assignment_history(db: sqlite3.Connection):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='callback_assignments'").fetchone():
        return {}
    columns = ("receipt_id", "version", "seller_key", "actor", "changed_at")
    if tuple(r[1] for r in db.execute("PRAGMA table_info(callback_assignments)")) != columns:
        raise ValueError("Unexpected assignment schema")
    rows = db.execute(
        """SELECT a.receipt_id,a.version,a.seller_key,a.actor,a.changed_at,c.state
           FROM callback_assignments a LEFT JOIN callbacks c ON c.id=a.receipt_id
           ORDER BY a.receipt_id,a.version"""
    )
    history = {}
    for receipt, version, seller, actor, changed, state in rows:
        if state != "received" or not all(type(i) is int and i > 0 for i in (receipt, version, changed)):
            raise ValueError("Invalid assignment reference")
        if (receipt, version) in history or (version > 1 and (receipt, version - 1) not in history):
            raise ValueError("Assignment version gap")
        keys = [actor, seller] if version % 2 else [actor]
        if (not version % 2 and seller is not None) or not all(
            isinstance(k, str) and re.fullmatch(r"[a-f0-9]{64}", k) for k in keys
        ):
            raise ValueError("Invalid assignment identity")
        history[receipt, version] = (seller, actor, changed)
    return history


def _outcome_history(db: sqlite3.Connection, assignments):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='callback_outcomes'").fetchone():
        return {}
    columns = ("receipt_id", "assignment_version", "revision", "seller_key", "outcome", "recorded_at", "seller_name")
    if tuple(r[1] for r in db.execute("PRAGMA table_info(callback_outcomes)")) != columns:
        raise ValueError("Unexpected outcome schema")
    rows = db.execute(
        """SELECT receipt_id,assignment_version,revision,seller_key,outcome,recorded_at,seller_name
           FROM callback_outcomes ORDER BY receipt_id,assignment_version,revision"""
    )
    history = {}
    for receipt, version, revision, seller, outcome, recorded, name in rows:
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 200 or name != name.strip():
            raise ValueError("Invalid outcome author")
        if not all(type(i) is int and i > 0 for i in (receipt, version, revision, recorded)):
            raise ValueError("Invalid outcome reference")
        owner = assignments.get((receipt, version))
        if not owner or seller is None or owner[0] != seller:
            raise ValueError("Outcome does not belong to this assignment")
        if outcome not in ("reached", "no_answer", "retry", "wrong_number"):
            raise ValueError("Unknown outcome")
        key = (receipt, version, revision)
        previous = history.get((receipt, version, revision - 1))
        if key in history or (revision > 1 and previous is None):
            raise ValueError("Invalid outcome sequence")
        if recorded < (previous[2] if previous else owner[2]):
            raise ValueError("Outcome clock regressed")
        history[key] = (seller, outcome, recorded, name)
    return history


def _history(db):
    assignments = _assignment_history(db)
    return assignments, _outcome_history(db, assignments)


def _validate(path: Path) -> int:
    """Reopen the standalone copy, checking physical integrity and the receipt contract."""
    with closing(_reader(path)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        if db.execute("PRAGMA quick_check(1)").fetchone() != ("ok",):
            raise ValueError("Receipt integrity check failed")
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if tables - {"callback_assignments", "callback_outcomes"} != {"callbacks", "sqlite_sequence"}:
            raise ValueError("Unexpected receipt database")
        if tuple(r[1] for r in db.execute("PRAGMA table_info(callbacks)")) != COLUMNS:
            raise ValueError("Unexpected receipt schema")
        bad = db.execute(
            """SELECT 1 FROM callbacks WHERE
               state NOT IN ('received','overlap','pending','ambiguous','unknown','task_unknown','confirmed')
               OR (state!='confirmed' AND (phone IS NULL OR phone=''))
               OR (state='confirmed' AND (phone IS NOT NULL OR name IS NOT NULL OR lead_id IS NULL))
               LIMIT 1"""
        ).fetchone()
        _history(db)
        serial = _sequence(db)
        if bad or serial < db.execute("SELECT coalesce(max(id),0) FROM callbacks").fetchone()[0]:
            raise ValueError("Invalid receipt state")
        return serial


def _save(source: Path, destination: Path, previous: Path | None) -> None:
    fd, name = tempfile.mkstemp(prefix=".callback-", suffix=".tmp", dir=destination.parent)
    os.close(fd)
    candidate = Path(name)
    try:
        with closing(_reader(source)) as src, closing(sqlite3.connect(candidate)) as dst:
            src.backup(dst, pages=128, sleep=0.1)
            dst.execute("PRAGMA journal_mode=DELETE")
        serial = _validate(candidate)
        if previous is not None:
            with closing(_reader(previous)) as last, closing(_reader(candidate)) as current:
                if serial < _sequence(last):
                    raise ValueError("Receipt history regressed")
                old_assignments, old_outcomes = _history(last)
                assignments, outcomes = _history(current)
                if not old_assignments.items() <= assignments.items():
                    raise ValueError("Assignment history regressed")
                if not old_outcomes.items() <= outcomes.items():
                    raise ValueError("Outcome history regressed")
                # Revocation must remain possible after a clock rollback. Version order, not
                # wall time, proves a prior snapshot already contained the withdrawal.
                for receipt, version, _revision in outcomes.keys() - old_outcomes.keys():
                    if (receipt, version + 1) in old_assignments:
                        raise ValueError("New outcome on a previously revoked assignment")
        with candidate.open("rb") as handle:
            os.fsync(handle.fileno())
        os.replace(candidate, destination)
    finally:
        candidate.unlink(missing_ok=True)


def snapshot(source: Path, folder: Path, now: datetime) -> str:
    """Keep one verified file per UTC day. Only prune after successful replacement."""
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    _private(folder, directory=True)
    history = sorted(p for p in folder.iterdir() if NAME.fullmatch(p.name))
    try:
        _private(source)
    except FileNotFoundError:
        if history:
            raise
        return "uninitialized"
    for path in history:
        _private(path)
    destination = folder / now.astimezone(UTC).strftime("callbacks-%Y-%m-%d.sqlite")
    if history and destination < history[-1]:
        raise ValueError("Backup clock regressed")
    _save(source, destination, history[-1] if history else None)
    if os.name == "posix":
        directory = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    for path in sorted(set(history + [destination]))[:-KEEP]:
        path.unlink()
    return "verified"


def main() -> int:
    try:
        print("callback backup:", snapshot(SOURCE, FOLDER, datetime.now(UTC)))
    except (OSError, sqlite3.Error, ValueError) as exc:
        print("callback backup failed:", type(exc).__name__, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
