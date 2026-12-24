"""Database connection management."""
from __future__ import annotations

import aiosqlite
import sqlite3
import asyncio
import structlog
import os
import threading
from contextlib import asynccontextmanager
from typing import Any, Optional

try:
    import libsql  # noqa: F401 - optional driver detection
    HAS_LIBSQL = True
except ImportError:
    HAS_LIBSQL = False

from src.settings import settings
from src.local_storage import shared_path
from src.database_pool import db_pool
from src.db.turso import TursoAdapter  # noqa: F811 — override stub
from src.db_helpers import (
    normalize_turso_url as _normalize_turso_url,
    setting_text as _setting_text,
)

logger = structlog.get_logger()


class PrimaryConnection(aiosqlite.Connection):
    """Callers borrow a started connection. Only its manager owns the lifetime."""

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_value, traceback):
        return False


def _open_primary(path):
    conn = sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=15, isolation_level=None)
    conn.row_factory = sqlite3.Row
    return conn


class ConnectionManager:
    """Manages database connections (Turso or SQLite)."""

    def __init__(self, db_path: Optional[str] = None):
        self.primary = shared_path() if db_path is None else None
        if self.primary is not None:
            db_path = str(self.primary)
        if db_path is None:
            db_path = os.path.join(os.getcwd(), "data", "bot.db")
            os.makedirs(os.path.dirname(db_path), exist_ok=True)
        self.db_path = db_path
        self._conn: Optional[Any] = None
        self._reads_blocked = False
        self._connect_lock = threading.Lock()
        self._state_backend = "sqlite"
        logger.info("[DB] ConnectionManager initialized: %s", self.db_path)

    async def get_connection(self) -> Any:
        """Get database connection (Turso or SQLite)."""
        if self._conn is not None and self._reads_blocked:
            return self._conn
        # Session storage uses worker threads with independent event loops.
        # Never block a loop or leave a pending acquisition after cancellation.
        while not self._connect_lock.acquire(blocking=False):
            await asyncio.sleep(0.01)
        try:
            return await self._connect()
        finally:
            self._connect_lock.release()

    async def _connect(self) -> Any:
        turso_url = _normalize_turso_url(_setting_text(settings.TURSO_DATABASE_URL))
        turso_token = _setting_text(settings.TURSO_AUTH_TOKEN)

        if self.primary is None and turso_url and turso_token and HAS_LIBSQL and not self._reads_blocked:
            if self._conn and isinstance(self._conn, TursoAdapter):
                self._state_backend = "turso"
                return self._conn

            try:
                # Point the shared pool at this endpoint (no direct attribute
                # mutation) and validate via the real pooled connection, which
                # carries the pool's own retry/backoff. No throwaway probe.
                db_pool.configure(turso_url, turso_token)
                await asyncio.wait_for(db_pool.execute("SELECT 1"), timeout=15.0)

                self._conn = TursoAdapter()
                self._state_backend = "turso"
                return self._conn
            except Exception as exc:
                logger.warning("[DB] Turso connect failed, using SQLite: %s", type(exc).__name__)
                if any(msg in str(exc).lower() for msg in (
                    "reads are blocked", "sql read operations are forbidden"
                )):
                    # Stay on one store for ongoing transactions and ownership
                    # heartbeats until a controlled restart after recovery.
                    self._reads_blocked = True
                try:
                    db_pool.close()
                except Exception as close_exc:
                    logger.debug("[DB] Pool close failed: %s", close_exc)

        if (
            self._conn
            and not isinstance(self._conn, TursoAdapter)
        ):
            try:
                await self._conn.execute("SELECT 1")
                self._state_backend = "sqlite"
                return self._conn
            except (aiosqlite.Error, asyncio.TimeoutError, Exception):
                self._conn = None

        if self.primary is not None:
            connection = await PrimaryConnection(lambda: _open_primary(self.primary), iter_chunk_size=64)
        else:
            connection = await aiosqlite.connect(self.db_path, timeout=30)
        try:
            await connection.execute("PRAGMA journal_mode=WAL")
            await connection.execute("PRAGMA synchronous=NORMAL")
        except BaseException:
            await connection.close()
            raise
        self._conn = connection
        self._state_backend = "sqlite"
        return self._conn

    @asynccontextmanager
    async def get_conn(self):
        """Async context manager for database connection."""
        conn = await self.get_connection()
        yield conn

    async def close(self):
        """Close database connection."""
        if self._conn:
            await self._conn.close()
            self._conn = None

    def get_backend_name(self) -> str:
        return self._state_backend
