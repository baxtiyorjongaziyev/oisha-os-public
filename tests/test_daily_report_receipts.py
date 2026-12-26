"""Synthetic daily close, using real SQLite state and no external services."""
import asyncio
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import aiosqlite
import pytest
import pytest_asyncio

from src.db.repositories.kv import KVRepository
from src.handlers import airtable_gap_handler as handler
from src.services.core.finance import daily_report_ingest as ingest
from src.services.core.finance.receipts import flow


DAY = date(2026, 6, 3)
REPORT = (
    "Kunlik moliya — 03.06.2026\nKirim: 0\nChiqim NBU: 15000\nSof cashflow: -15000\n"
    "Kun oxiri pul:\nP2P NBU — 5000\nP2P TBC — 0\nNaqd UZS — 0\nNaqd USD — 0\nBank — 0"
)


@pytest_asyncio.fixture
async def store():
    async with aiosqlite.connect(":memory:") as conn:
        db = KVRepository(None)
        db.set_connection_factory(AsyncMock(return_value=conn))
        await db.init_table()
        yield SimpleNamespace(get_connection=db._get_conn, get_state=db.get_state, set_state=db.set_state)


def state(status="pending", day=DAY, record=None):
    return {"status": status, "draft": {"date": day.isoformat()}, "record_id": record}


@pytest.mark.asyncio
async def test_report_waits_for_prior_pending_receipt_before_any_airtable_read(monkeypatch, store):
    from src.services.core.finance.receipts import report_gate

    key = flow.state_key(-9, 5)
    await store.set_state(key, state())
    first_check = asyncio.Event()
    saved = asyncio.Event()

    async def wait(_delay):
        first_check.set()
        await saved.wait()

    monkeypatch.setattr(report_gate, "_pause", wait)
    monkeypatch.setattr(report_gate, "START_DELAY", 0)
    monkeypatch.setattr(ingest, "is_authorized_sender", lambda _: True)
    process = AsyncMock(return_value=("✅ OK", False))
    monkeypatch.setattr(ingest, "_process", process)
    msg = SimpleNamespace(chat=SimpleNamespace(id=-9), message_id=6, text=REPORT,
                          date=datetime(2026, 6, 3, 12), from_user=SimpleNamespace(id=1),
                          reply=AsyncMock(), bot=SimpleNamespace(send_message=AsyncMock()))
    task = asyncio.create_task(handler.handle_group_daily_report(msg, db=store))
    await asyncio.wait_for(first_check.wait(), 2)
    process.assert_not_awaited()
    await store.set_state(key, state("done", record="recNew"))
    saved.set()
    await asyncio.wait_for(task, 2)
    process.assert_awaited_once()
    assert process.await_args.kwargs["expected_ids"] == {"recNew"}
    msg.reply.assert_awaited_once()
    msg.bot.send_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_waits_for_all_receipts_but_not_other_days_chats_or_rejections(monkeypatch, store):
    from src.services.core.finance.receipts import report_gate

    monkeypatch.setattr(report_gate, "START_DELAY", 0)
    key = flow.state_key(-9, 1)
    other = flow.state_key(-9, 2)
    await store.set_state(key, {"status": "reading"})
    await store.set_state(other, state())
    await store.set_state(flow.state_key(-90, 1), state())
    await store.set_state(flow.state_key(-9, 3), state(day=DAY - timedelta(days=1)))
    await store.set_state(flow.state_key(-9, 4), state("rejected"))
    await store.set_state(flow.state_key(-9, 5), state("done", record="recFirst"))
    await store.set_state(flow.reply_key(-9, 6), 77)
    stale = flow.state_key(-9, 7)
    await store.set_state(stale, state())
    conn = await store.get_connection()
    await conn.execute("UPDATE kv_settings SET updated_at = ? WHERE key = ?",
                       ((datetime.now() - timedelta(hours=2)).isoformat(), stale))
    calls = []

    async def advance(_delay):
        calls.append(1)
        assert len(calls) <= 2
        if len(calls) == 1:
            await store.set_state(key, state())
            await store.set_state(other, state("done", record="recSecond"))
            await store.set_state(flow.state_key(-9, 8), state("done", record="recLater"))
        else:
            await store.set_state(key, state("done", record="recThird"))

    monkeypatch.setattr(report_gate, "_pause", advance)
    ids = await report_gate.wait_for_receipts(store, -9, DAY)
    assert ids == {"recFirst", "recSecond", "recThird", "recLater"}
    assert len(calls) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["rejected", "ignored", "date_changed", "timeout", "error"])
async def test_receipt_resolution(monkeypatch, store, outcome):
    from src.services.core.finance.receipts import report_gate

    monkeypatch.setattr(report_gate, "START_DELAY", 0)
    key = flow.state_key(-9, 5)
    await store.set_state(key, state())
    if outcome == "timeout":
        monkeypatch.setattr(report_gate, "WAIT_SECONDS", 0)
    else:
        async def finish(_delay):
            if outcome == "date_changed":
                await store.set_state(key, state(day=DAY - timedelta(days=1)))
            else:
                await store.set_state(key, None if outcome == "error" else state(outcome))

        monkeypatch.setattr(report_gate, "_pause", finish)
    ids = await report_gate.wait_for_receipts(store, -9, DAY)
    assert ids == (None if outcome in ("timeout", "error") else set())
