"""One explicit host-wide database selection for workers, timers and the API."""
from __future__ import annotations

import asyncio
import os
import sqlite3
from contextlib import asynccontextmanager, closing
from contextvars import ContextVar
from functools import lru_cache
from pathlib import Path

_SELECTOR = Path("/etc/oisha/primary-sqlite.path")
_HOST_PRIMARY = Path("/home/deploy/oisha-os/data/shared/main.sqlite")
_transaction = ContextVar("oisha_sqlite_transaction", default=None)


@lru_cache(maxsize=1)
def configured_path() -> Path | None:
    """Pin the backend at process start. An invalid setting must never redirect writes."""
    value = os.getenv("OISHA_SHARED_SQLITE_PATH")
    if value is not None:
        path = Path(value)
        if not path.is_absolute():
            raise ValueError("Expected an absolute SQLite path")
        return path
    try:
        selected = _SELECTOR.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return None
    if selected != str(_HOST_PRIMARY):
        raise ValueError("Unexpected host database selection")
    return _HOST_PRIMARY


def shared_path() -> Path | None:
    path = configured_path()
    if path is not None and (path.is_symlink() or not path.is_file() or path.stat().st_size < 512):
        raise FileNotFoundError("Provision the shared SQLite database before enabling it")
    return path


def connect(path: Path, *, cross_thread=False):
    return sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=15,
                           check_same_thread=not cross_thread, isolation_level=None)


def _query(conn, sql, params, row_type):
    with closing(conn.execute(sql, params)) as cursor:
        columns = [item[0] for item in cursor.description or ()]
        return [row_type(row, columns) for row in cursor.fetchall()]


def _statement(path, sql, params, row_type):
    with closing(connect(path)) as conn:
        return _query(conn, sql, params, row_type)


async def execute(path, sql, params, row_type):
    active = _transaction.get()
    if active and active[0] is asyncio.current_task():
        return await asyncio.to_thread(_query, active[1], sql, params, row_type)
    return await asyncio.to_thread(_statement, path, sql, params, row_type)


@asynccontextmanager
async def atomic_if_local(pool):
    """Keep multi-statement attendance confirmation on one task-owned connection."""
    from src.database_pool import db_pool

    path = shared_path() if pool is db_pool else None
    if path is None:
        yield
        return
    with closing(connect(path, cross_thread=True)) as conn:
        await asyncio.to_thread(conn.execute, "BEGIN IMMEDIATE")
        token = _transaction.set((asyncio.current_task(), conn))
        try:
            yield
            await asyncio.to_thread(conn.commit)
        finally:
            _transaction.reset(token)
            # Closing a connection rolls back an uncommitted transaction.


def legacy_connect(db_path, **kwargs):
    path = shared_path()
    if path is not None and str(db_path) in ("data/bot.db", str(path)):
        return sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, **kwargs)
    return sqlite3.connect(db_path, **kwargs)
