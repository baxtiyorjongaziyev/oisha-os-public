"""Protect the established Hetzner Meta ledger from an accidental fresh start."""
from __future__ import annotations

import sqlite3
import stat
from contextlib import closing, contextmanager
from pathlib import Path

PRODUCTION = Path("/home/deploy/oisha-os/data/leadgen_delivery.db")


class LedgerUnavailable(OSError):
    """Leave submissions unclaimed while the local proof of prior writes is unavailable."""


def _identity(path):
    info = path.lstat()
    if (path.parent.is_symlink() or not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1 or not info.st_size):
        raise LedgerUnavailable("Unexpected Meta ledger file")
    return info.st_dev, info.st_ino


def _verify(db):
    # On this installation both histories already exist. Archiving moves delivery
    # keys in one transaction, while claims and the CAPI queue may legitimately empty.
    delivered, reserved = db.execute(
        """SELECT EXISTS(SELECT leadgen_id,lead_id,amocrm_ok,sheets_ok,telegram_ok,destination,
                                retries,last_error,updated_at FROM deliveries)
               OR EXISTS(SELECT leadgen_id,lead_id,amocrm_ok FROM deliveries_archive),
                  EXISTS(SELECT leadgen_id,phase,contact_id,lead_id,updated_at FROM meta_crm_receipts)"""
    ).fetchone()
    if not (delivered and reserved):
        raise LedgerUnavailable("Meta ledger history missing")
    db.execute("SELECT leadgen_id,claimed_at,pid FROM leadgen_claims LIMIT 0")
    db.execute("SELECT key,last_destination,count,updated_at FROM leadgen_routing_state LIMIT 0")
    db.execute("SELECT leadgen_id,lead_id,attempts,next_attempt FROM capi_lead_queue LIMIT 0")


def _connect(path, read_only):
    protected = path == PRODUCTION
    if not protected and not read_only:
        path.parent.mkdir(parents=True, exist_ok=True)
        return sqlite3.connect(path, timeout=10)

    try:
        before = _identity(path)
        mode = "ro" if read_only else "rw"
        db = sqlite3.connect(path.as_uri() + "?mode=" + mode, uri=True, timeout=10)
        try:
            if before != _identity(path):
                raise LedgerUnavailable("Meta ledger replaced during open")
            if read_only:
                db.execute("PRAGMA query_only=ON")
            if protected:
                _verify(db)
        except Exception:
            db.close()
            raise
        return db
    except (OSError, sqlite3.Error) as exc:
        raise LedgerUnavailable("Meta ledger unavailable. Verify local history before retrying.") from exc


@contextmanager
def open_ledger(path: Path, *, read_only=False):
    """Check the actual connection before any CREATE, ALTER or external work."""
    with closing(_connect(path.absolute(), read_only)) as db, db:
        yield db
