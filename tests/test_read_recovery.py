"""Synthetic checks only. No live clients or storage."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest


def test_malformed_database_candidate_falls_back_without_leaking(monkeypatch, caplog):
    from src.services.core import session_keeper as keeper
    from src.services.core.telegram import session_store

    monkeypatch.setattr(session_store, "load_session_string_from_db", lambda: "synthetic-invalid")
    monkeypatch.setattr(keeper, "_read_session_string_from_file", lambda: "synthetic-file")
    assert keeper._get_best_session_string() == "synthetic-file"
    assert "synthetic-invalid" not in caplog.text


@pytest.mark.asyncio
async def test_blocked_connection_stays_local_for_manager_lifetime(monkeypatch, tmp_path):
    from src.db import connection as mod

    monkeypatch.setattr(mod, "settings", SimpleNamespace(
        TURSO_DATABASE_URL="libsql://synthetic.invalid", TURSO_AUTH_TOKEN="synthetic"))
    monkeypatch.setattr(mod, "HAS_LIBSQL", True)
    probe = AsyncMock(side_effect=ValueError("SQL read operations are forbidden"))
    monkeypatch.setattr(mod, "db_pool", SimpleNamespace(configure=Mock(), execute=probe, close=Mock()))
    manager = mod.ConnectionManager(str(tmp_path / "synthetic.db"))
    first, second = await asyncio.gather(manager.get_connection(), manager.get_connection())
    try:
        assert first is second
        assert probe.await_count == 1
    finally:
        await manager.close()
        if first is not second:
            await first.close()


@pytest.mark.asyncio
async def test_sqlite_mirror_survives_reopen_and_missing_path_fails_closed(tmp_path, monkeypatch):
    import sqlite3

    from src.services.core.crm.parallel.storage import open_store

    db = tmp_path / "mirror.sqlite"
    monkeypatch.setenv("OISHA_CRM_SQLITE_PATH", str(db))
    with pytest.raises(FileNotFoundError):
        open_store()
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE parallel_crm_meta(key TEXT PRIMARY KEY,value TEXT NOT NULL)")
    store = open_store()
    await store.init()
    await store.sql("INSERT INTO parallel_crm_meta VALUES(?,?)", ["synthetic", "123"])
    assert await open_store().meta("synthetic") == 123
    assert await store.lease("one") is True
    assert await open_store().lease("two") is False


@pytest.mark.asyncio
async def test_ownership_uses_bounded_time_and_peer_lookups():
    import sqlite3
    from contextlib import closing

    from src.services.core.crm.tg_amo_bridge.store import MessageStore
    from src.services.core.leads.owner_claim import TG

    with closing(sqlite3.connect(":memory:")) as db:
        pool = SimpleNamespace(execute=AsyncMock(side_effect=db.execute))
        await MessageStore(pool).ensure()
        await MessageStore(pool).ensure()
        plan = [r[3] for r in db.execute("EXPLAIN QUERY PLAN " + TG)]
        assert any("SEARCH m " in line and "created_at>?" in line for line in plan)
        assert any("SEARCH i " in line and "tg_user_id=?" in line and "created_at>?" in line
                   for line in plan)


@pytest.mark.asyncio
@pytest.mark.parametrize("existing", [True, False])
async def test_owner_admin_boot_releases_writer_for_telegram(tmp_path, existing):
    import aiosqlite
    from src.db.repositories.users import UserRepository

    path = tmp_path / "synthetic.db"
    async with aiosqlite.connect(path) as core, aiosqlite.connect(path, timeout=0.1) as lease:
        await core.execute("CREATE TABLE users(user_id PRIMARY KEY,first_name,role,created_at,last_seen)")
        await core.execute("CREATE TABLE lease(holder TEXT)")
        if existing:
            await core.execute("INSERT INTO users(user_id) VALUES(7)")
        await core.commit()
        users = UserRepository(SimpleNamespace(get_connection=AsyncMock(return_value=core)))
        await users.ensure_owner_admin(7)
        await lease.execute("INSERT INTO lease VALUES('synthetic')")
        assert await lease.execute_fetchall("SELECT role FROM users") == [("admin",)]


@pytest.mark.asyncio
async def test_lease_retry_stays_closed_on_uncertainty(monkeypatch):
    from src.services.core.telegram import session_store as service

    monkeypatch.setattr(service, "_db_enabled", lambda: True)
    monkeypatch.delenv("USERBOT_OWNER_LOCK_DISABLED", raising=False)
    monkeypatch.setattr(service, "OWNER_RETRY_DELAY_SECS", 0)
    attempt = AsyncMock(side_effect=[TimeoutError(), True, TimeoutError(), TimeoutError()])
    monkeypatch.setattr(service, "_try_acquire_owner_async", attempt)
    assert await service.acquire_session_ownership()
    assert not await service.acquire_session_ownership()
    assert attempt.await_count == 4


@pytest.mark.asyncio
async def test_unverified_ownership_schedules_guarded_recovery(monkeypatch):
    from src.services.core.telegram import session_store as service
    from src.bootstrap.orchestration import telegram_session

    recover = Mock()
    monkeypatch.setattr(service, "acquire_session_ownership", AsyncMock(return_value=False))
    monkeypatch.setattr(service, "start_owner_reacquire_watch", recover)
    assert not await telegram_session._acquire_userbot_ownership()
    recover.assert_called_once_with()


def test_shared_sqlite_manager_handles_contention_across_loops(monkeypatch, tmp_path):
    from src.db import connection as mod

    monkeypatch.setattr(mod, "settings", SimpleNamespace(TURSO_DATABASE_URL="", TURSO_AUTH_TOKEN=""))
    manager = mod.ConnectionManager(str(tmp_path / "synthetic.db"))

    async def contenders():
        return await asyncio.gather(*(manager.get_connection() for _ in range(3)))

    try:
        connections = asyncio.run(contenders()) + asyncio.run(contenders())
        assert all(conn is connections[0] for conn in connections)
    finally:
        asyncio.run(manager.close())


@pytest.mark.asyncio
async def test_hunter_unavailable_does_not_poison_split_mirror(tmp_path, monkeypatch):
    from src import database_pool
    from src.services.core.instagram import leadgen_delivery
    from src.services.core.crm.parallel.intake import meta_delivery_review, meta_receipts
    from src.services.core.crm.parallel.read_guard import ReadsBlocked
    from src.services.core.crm.parallel.storage import SQLiteMirror, Store

    monkeypatch.setattr(leadgen_delivery, "_DB_PATH", tmp_path / "absent.db")
    path = tmp_path / "synthetic.sqlite"
    path.touch()
    mirror = Store(SQLiteMirror(path))
    await mirror.init()
    await mirror.reads.check(mirror.sql)
    probe = AsyncMock(side_effect=ValueError("SQL read operations are forbidden"))
    monkeypatch.setattr(database_pool, "db_pool", SimpleNamespace(execute=probe))
    assert await meta_delivery_review(mirror) is None
    with pytest.raises(ReadsBlocked):
        await meta_receipts(mirror)
    assert probe.await_count == 1
    assert mirror.reads.state == "last_probe_ok"
