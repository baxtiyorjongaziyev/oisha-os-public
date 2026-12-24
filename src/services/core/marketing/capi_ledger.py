"""One durable CAPI ledger on the intake host. Never alternate between two writers."""
from __future__ import annotations

import asyncio
import os
import sqlite3

from ..instagram import leadgen_delivery, leadgen_history


def protected():
    return leadgen_delivery._DB_PATH.absolute() == leadgen_history.PRODUCTION


def _verify(db, path):
    # Production is seeded once with the verified pre-cutover history. Starting an
    # empty ledger after a restore would replay old CRM conversions as new ones.
    info = path.lstat()
    if info.st_mode & 0o077 or info.st_uid != os.getuid():
        raise PermissionError("CAPI ledger must be private")
    crm, web = db.execute(
        "SELECT EXISTS(SELECT 1 FROM capi_events WHERE status='sent'), "
        "EXISTS(SELECT 1 FROM capi_platform_events WHERE status='sent')"
    ).fetchone()
    if not (crm and web):
        raise leadgen_history.LedgerUnavailable("CAPI history missing")


def _execute(sql, args):
    path = leadgen_delivery._DB_PATH
    with leadgen_history.open_ledger(path) as conn:
        conn.execute("PRAGMA trusted_schema=OFF")
        if protected():
            _verify(conn, path)
        conn.row_factory = sqlite3.Row
        return [dict(row) for row in conn.execute(sql, args)]


class LocalPool:
    """Every mutation is one atomic statement. RETURNING is drained before commit."""

    async def execute(self, query, params=None):
        return await asyncio.to_thread(_execute, query, params or ())

    async def commit(self):
        # Compatibility with existing CAPI store callers. _execute already committed.
        pass


pool = LocalPool()
