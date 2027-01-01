"""Isolated synthetic databases only. Never connect the test runner to a live store."""
import asyncio
from contextlib import closing
import sqlite3
from unittest.mock import Mock

import pytest

from src import local_storage as local
from src import database_pool as pools


@pytest.fixture
def primary(tmp_path, monkeypatch):
    path = tmp_path / "shared.db"
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE scheduled_jobs (id INTEGER PRIMARY KEY, name TEXT UNIQUE)")
        conn.execute("CREATE TABLE kv_settings (key TEXT PRIMARY KEY)")
        conn.execute("CREATE TABLE agent_actions (id INTEGER PRIMARY KEY)")
    monkeypatch.setattr(local, "_SELECTOR", tmp_path / "primary.path")
    monkeypatch.setattr(local, "_HOST_PRIMARY", path)
    local._SELECTOR.write_text(str(path), encoding="utf-8")
    monkeypatch.delenv("OISHA_SHARED_SQLITE_PATH", raising=False)
    local.configured_path.cache_clear()
    monkeypatch.setattr(pools.DatabasePool, "_instance", None)
    monkeypatch.setattr(pools.libsql, "connect", Mock(side_effect=AssertionError("unexpected remote access")))
    pool = pools.DatabasePool()
    monkeypatch.setattr(pools, "db_pool", pool)
    try:
        yield path, pool
    finally:
        pool.close()
        local.configured_path.cache_clear()


@pytest.mark.asyncio
async def test_repository_pool_legacy_and_readiness_use_the_same_file(primary, monkeypatch):
    from src.db import Database
    from src.api.routes import health
    from src.services.core.agent_runtime import get_storage_health

    path, pool = primary
    db = Database()
    monkeypatch.setattr(health.api_state, "db_instance", db)
    try:
        assert db.db_path == str(path)
        assert pool.get_backend_name() == "sqlite"
        assert await health._probe_database() == ("sqlite_primary", None)
        conn = await db.get_connection()
        await conn.execute("INSERT INTO scheduled_jobs (name) VALUES ('synthetic')")
        await conn.commit()
        rows = await pool.execute("SELECT * FROM scheduled_jobs")
        assert rows[0]["id"] == rows[0][0] == 1
        async with await db.get_connection() as borrowed:
            async with borrowed.execute("SELECT id FROM scheduled_jobs") as cur:
                row = await cur.fetchone()
                assert row[0] == row["id"] == 1
        assert (await db.get_connection()) is conn
        assert await health._probe_database() == ("sqlite_primary", None)
        with closing(local.legacy_connect("data/bot.db")) as legacy:
            assert legacy.execute("SELECT count(*) FROM scheduled_jobs").fetchone()[0] == 1
        assert get_storage_health(str(path))["scheduler_rows"] == 1
        assert (await pool.execute("SELECT 1"))[0][0] == 1
        pools.libsql.connect.assert_not_called()
    finally:
        await db.close()


def test_host_selector_cannot_redirect_storage(primary):
    path, _ = primary
    other = path.with_name("other.sqlite")
    other.write_bytes(path.read_bytes())
    local._SELECTOR.write_text(str(other), encoding="utf-8")
    local.configured_path.cache_clear()
    with pytest.raises(ValueError, match="Unexpected host database"):
        local.shared_path()
    pools.libsql.connect.assert_not_called()


@pytest.mark.asyncio
async def test_no_empty_db_or_remote_fallback(primary, monkeypatch):
    from src.db import Database

    path, pool = primary
    db = Database()
    path.unlink()
    with pytest.raises((FileNotFoundError, sqlite3.Error)):
        await pool.execute("SELECT 1")
    with pytest.raises((FileNotFoundError, sqlite3.Error)):
        await db.get_connection()
    assert not path.exists()
    pools.libsql.connect.assert_not_called()
    for setting in ("", "relative.db"):
        local.configured_path.cache_clear()
        monkeypatch.setenv("OISHA_SHARED_SQLITE_PATH", setting)
        with pytest.raises(ValueError):
            local.shared_path()


@pytest.mark.asyncio
async def test_concurrent_writes_and_confirmation_rollback(primary):
    path, pool = primary
    async def create(n):
        rows = await pool.execute(
            "INSERT INTO scheduled_jobs(name) VALUES(?) RETURNING id", [str(n)],
        )
        return rows[0]["id"]

    ids = await asyncio.gather(*(create(i) for i in range(12)))
    assert len(set(ids)) == 12
    with pytest.raises(sqlite3.IntegrityError):
        async with local.atomic_if_local(pool):
            await create(20)
            await create(2)
    assert not await pool.execute("SELECT * FROM scheduled_jobs WHERE name='20'")
    async with local.atomic_if_local(pool):
        await create(21)
        await pool.commit()
    assert len(await pool.execute("SELECT * FROM scheduled_jobs")) == 13
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]


def test_dashboard_uses_current_db_and_real_zero(primary, monkeypatch, tmp_path):
    from src.services.core.ai_agent_orchestrator import _inspect_oisha_db_signals, _builtin_oisha_agents

    path, _ = primary
    monkeypatch.chdir(tmp_path)
    with closing(sqlite3.connect(path)) as db:
        db.execute("CREATE TABLE rop_targets (active INTEGER)")
    signals = _inspect_oisha_db_signals()
    assert signals["rop_active_sellers"] == 0
    assert "sellers=0" in _builtin_oisha_agents(signals)[0]["kpi_evidence"]
    assert not (tmp_path / "data/bot.db").exists()


@pytest.mark.asyncio
async def test_runtime_and_diagnosis_succeed_without_libsql_or_turso_env(primary, monkeypatch, tmp_path):
    from src.api.routes import health
    from src.db import Database
    from src.services.core.diagnosis.health_quality import HealthQualityMixin

    path, pool = primary
    monkeypatch.setattr(pools, "libsql", None)
    monkeypatch.delenv("TURSO_DATABASE_URL", raising=False)
    monkeypatch.delenv("TURSO_AUTH_TOKEN", raising=False)
    for var in ("BOT_TOKEN", "GEMINI_API_KEY", "AMOCRM_CLIENT_ID", "AMOCRM_CLIENT_SECRET"):
        monkeypatch.setenv(var, "synthetic-set")

    db = Database()
    monkeypatch.setattr(health.api_state, "db_instance", db)
    try:
        assert (await pool.execute("SELECT 1"))[0][0] == 1
        assert await health._probe_database() == ("sqlite_primary", None)

        class _Diag(HealthQualityMixin):
            def __init__(self, root, database):
                self.project_root = root
                self.db = database
                self._n = 0

            def _next_id(self):
                self._n += 1
                return f"p-{self._n}"

            async def _get_connection(self):
                return await self.db.get_connection()

            def _redact(self, exc, limit=240):
                return str(exc)[:limit]

        (tmp_path / "data").mkdir()
        (tmp_path / "data" / "service_account.json").write_text("{}", encoding="utf-8")
        proposals = await _Diag(tmp_path, db).diagnose_health()
        assert not any("TURSO_DATABASE_URL" in p.title for p in proposals)
    finally:
        await db.close()

    remote_pool = object.__new__(pools.DatabasePool)
    remote_pool.local_path = None
    remote_pool._connection = None
    remote_pool.url = ""
    remote_pool.auth_token = ""
    with pytest.raises(RuntimeError, match="libsql driver is not installed"):
        remote_pool.get_connection()
