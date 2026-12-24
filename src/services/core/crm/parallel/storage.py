"""Select a single source for the mirror, including its leases and outbox."""
from __future__ import annotations

import asyncio
import os
import sqlite3
from contextlib import closing
from pathlib import Path

from .store import Store


class SQLiteMirror:
    """Store.sql is one atomic statement. Each call owns its connection."""

    def __init__(self, path: Path):
        if not path.is_absolute() or not path.is_file():
            raise FileNotFoundError("Provision the CRM mirror before enabling it")
        self.uri = path.as_uri() + "?mode=rw"
        self.hunter: Store | None = None

    def _execute(self, query, params):
        with closing(sqlite3.connect(
            self.uri, uri=True, isolation_level=None, timeout=10,
        )) as connection:
            connection.row_factory = sqlite3.Row
            return [dict(row) for row in connection.execute(query, params)]

    async def execute(self, query, params=None):
        return await asyncio.to_thread(self._execute, query, params or ())

    async def commit(self):
        # Autocommit completes after all RETURNING rows have been consumed.
        pass


def open_store():
    """Never fail over to a stale copy if the configured volume disappears."""
    path = os.getenv("OISHA_CRM_SQLITE_PATH")
    if path:
        return Store(SQLiteMirror(Path(path)))
    from src.database_pool import db_pool

    return Store(db_pool)
