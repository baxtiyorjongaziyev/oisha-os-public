"""Synthetic fixtures for known high-read paths. No remote database or userbot."""
import sqlite3
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from src import database_pool
from src.services.command_center.live_db_bridge import LiveDataBridge
from src.services.core import call_events


@pytest.mark.asyncio
async def test_real_inbound_query_uses_bounded_time_range(monkeypatch):
    db = sqlite3.connect(":memory:")
    monkeypatch.setattr(call_events, "_ensured", set())
    try:
        assert await call_events.ensure_call_events_schema(SimpleNamespace(get_connection=lambda: db))
        db.executemany(
            "INSERT INTO call_events (call_id,direction,occurred_at,created_at) VALUES (?,?,?,?)",
            [("1", "call_in", None, "2026-12-19"), ("2", "call_out", None, "2026-12-20"),
             ("3", "call_in", "2026-12-20", "2026-12-10"),
             ("4", "call_in", "2026-12-01", "2026-12-20")],
        )
        bridge = LiveDataBridge(use_local_files=False)
        seen = []

        async def inspect(sql, params=()):
            if "FROM call_events " in sql:
                seen.append(sql)
            return []

        monkeypatch.setattr(bridge, "_execute_on_conn", inspect)
        await bridge.fetch_recent_lead_interactions()
        sql, = seen
        args = ("2026-12-18",)
        plan = " ".join(r[3] for r in db.execute("EXPLAIN QUERY PLAN " + sql, args))
        assert "SEARCH call_events" in plan and "TEMP B-TREE" not in plan, plan
        assert [row[0] for row in db.execute(sql, args)] == ["3", "1"]
    finally:
        db.close()


def isolated_pool():
    pool = object.__new__(database_pool.DatabasePool)
    pool._connection = MagicMock()
    pool._connection.execute.return_value.fetchall.return_value = []
    pool._circuit_open_until = 0
    pool.url = "libsql://fixture.invalid"
    return pool


@pytest.mark.asyncio
@pytest.mark.parametrize("marker", ["Reads are blocked", "SQL read operations are forbidden"])
async def test_blocked_selects_back_off_without_masking_writes_or_recovery(monkeypatch, marker):
    pool = isolated_pool()
    execute = pool._connection.execute
    now = [500.]
    monkeypatch.setattr(database_pool, "time", SimpleNamespace(monotonic=lambda: now[0]), raising=False)
    execute.side_effect = ValueError(marker)
    with pytest.raises(ValueError):
        await pool.execute("SELECT 1")
    execute.side_effect = None
    with pytest.raises(ValueError, match="reads are blocked"):
        await pool.execute("  select id from sample")
    assert execute.call_count == 1
    await pool.execute("UPDATE sample SET seen=1")
    await pool.commit()
    assert execute.call_count == 2
    pool._connection.commit.assert_called_once()
    now[0] += 301
    assert await pool.execute("SELECT 1") == []
    assert execute.call_count == 3


@pytest.mark.asyncio
async def test_other_errors_do_not_pause_reads():
    pool = isolated_pool()
    pool._connection.execute.side_effect = ValueError("no such table")
    with pytest.raises(ValueError, match="no such table"):
        await pool.execute("SELECT 1")
    pool._connection.execute.side_effect = None
    assert await pool.execute("SELECT 1") == []


@pytest.mark.asyncio
@pytest.mark.parametrize("rows", [[], [{"id": 1}]])
async def test_dashboard_consumes_pool_result_without_second_read(rows):
    db = SimpleNamespace(execute=AsyncMock(return_value=rows))
    assert await LiveDataBridge(db)._execute_on_conn("SELECT id FROM sample") == (rows or None)
    db.execute.assert_awaited_once()


@pytest.mark.asyncio
async def test_dashboard_does_not_repeat_a_denied_read_or_empty_cursor():
    for result in [ValueError("reads are blocked"), SimpleNamespace(fetchall=lambda: [])]:
        db = SimpleNamespace(execute=AsyncMock(side_effect=[result]))
        assert await LiveDataBridge(db)._execute_on_conn("SELECT id FROM sample") is None
        db.execute.assert_awaited_once()


@pytest.mark.asyncio
async def test_quota_is_not_a_retryable_http_reset_and_does_not_follow_new_endpoint():
    pool = isolated_pool()
    previous = pool._connection
    previous.execute.side_effect = ValueError("HTTP error: reads are blocked")
    with pytest.raises(ValueError):
        await pool.execute("SELECT 1")
    previous.execute.assert_called_once()
    pool.auth_token = ""
    pool.configure("libsql://other.invalid", "")
    pool._connection = isolated_pool()._connection
    assert await pool.execute("SELECT 1") == []
