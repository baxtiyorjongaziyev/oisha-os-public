"""Synthetic scans with blocked first items. No CRM calls, posts or bot sessions."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from src.bootstrap.orchestration.drain import _drain_tasks


class Item:
    def __init__(self):
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.finished = 0

    async def process(self, *args, **kwargs):
        self.entered.set()
        await self.release.wait()
        self.finished += 1
        return 1

    async def check(self, scan, name, expected=1):
        task = asyncio.create_task(scan, name=name)
        try:
            await asyncio.wait_for(self.entered.wait(), 2)
            asyncio.get_running_loop().call_soon(self.release.set)
            pending = await _drain_tasks({task}, 1)
            assert not pending
            assert self.finished == expected
            if not task.cancelled():
                task.result()
        finally:
            self.release.set()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("name,count", [("tg_amo_automerge_loop", 1), ("interactive_request", 2)])
async def test_finish_current_link_only_for_scheduled_merge(name, count):
    from src.services.core.crm.tg_amo_bridge import reconciler

    item = Item()

    async def ensure(**kwargs):
        await item.process()
        return SimpleNamespace(status="conflict")

    links = [{"tg_user_id": 1}, {"tg_user_id": 2}]
    merger = SimpleNamespace(
        store=SimpleNamespace(list_chat_links_with_phone=AsyncMock(return_value=links)),
        ensure_chat_linked_before_send=ensure,
    )
    report = reconciler.ScanReport(dry_run=True)
    await item.check(reconciler._scan_cached_links(merger, report, 2), name, count)
    assert report.checked_links == report.conflicts == count


@pytest.mark.asyncio
async def test_interrupted_call_page_is_not_advanced():
    from src.services.core.call_analyzer import CallAnalyzer

    worker = CallAnalyzer(amocrm=Mock(), voice_processor=Mock(), db=Mock(), gemini_client=None)
    worker._read_state = AsyncMock(return_value="3")
    worker._write_state = AsyncMock()
    worker._load_persisted_cooldown = AsyncMock()
    worker._defer_calls_without_fallback = lambda: False
    worker._fetch_leads_page = AsyncMock(return_value=[{"id": 1}, {"id": 2}])
    item = Item()
    worker.process_call_recordings_for_lead = item.process
    await item.check(worker.backfill_call_recordings(max_pages_per_run=1), "call_analysis_loop")
    worker._write_state.assert_not_awaited()


@pytest.mark.asyncio
async def test_finish_current_instagram_dialog_without_advancing_to_next(monkeypatch):
    from src.services.core.instagram import lead_dialog

    item = Item()
    dialogs = {"a": {"seen": 2}, "b": {"seen": 1}}
    monkeypatch.setattr(lead_dialog, "_load", AsyncMock(return_value=dialogs))
    monkeypatch.setattr(lead_dialog, "lead_dialog_enabled", lambda: True)
    monkeypatch.setattr(lead_dialog, "_next_poll", {})
    monkeypatch.setattr(lead_dialog, "_poll_one", item.process)
    await item.check(lead_dialog.poll_dialogs(object(), "synthetic"), "instagram_comment_backfill_loop")
    assert list(lead_dialog._next_poll) == ["a"]
