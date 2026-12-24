"""Synthetic Hunter concurrency. Two SQLite connections, no external services."""
import asyncio
import sqlite3
from dataclasses import replace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio

from src.services.core.crm.parallel import runtime
from src.services.core.leads import hunter, meta_replay
from tests.test_hunter_writer import FakeAmo, MemPool

pytestmark = pytest.mark.asyncio
META = hunter.Candidate("meta_lead_ads", "Synthetic", phone="901234567", external_id="leadgen:991")
OTHER = replace(META, source="site", external_id="form:22")
KEYS = hunter.identity_keys(META)


class FilePool(MemPool):
    def __init__(self, path):
        self.conn = sqlite3.connect(path, isolation_level=None)
        self.conn.row_factory = sqlite3.Row


@pytest_asyncio.fixture
async def pair(tmp_path, monkeypatch):
    monkeypatch.setattr(runtime, "enabled", lambda: False)
    monkeypatch.setattr(hunter, "is_quiet_hours", lambda: False)
    path = tmp_path / "isolated.sqlite"
    one, two = FilePool(path), FilePool(path)
    api = FakeAmo()
    try:
        left, right = (hunter.HunterWriter(api, pool) for pool in (one, two))
        for writer in [left, right]:
            writer._assign = AsyncMock()
            await writer.init()
        yield left, right, api
    finally:
        one.conn.close()
        two.conn.close()


def pause(monkeypatch, obj, name, *, after=False):
    entered, proceed = asyncio.Event(), asyncio.Event()
    original = getattr(obj, name)

    async def blocked(*args, **kwargs):
        if after:
            result = await original(*args, **kwargs)
        entered.set()
        await proceed.wait()
        return result if after else await original(*args, **kwargs)

    monkeypatch.setattr(obj, name, blocked)
    return entered, proceed


async def keys(writer):
    return await writer._sql("SELECT * FROM hunter_keys ORDER BY key")


@pytest.mark.parametrize("method", ["_known_lead", "_create", "_bind", "_log"])
async def test_overlapping_worker_cannot_act_until_binding_and_log(pair, monkeypatch, method):
    left, right, api = pair
    entered, resume = pause(monkeypatch, left, method, after=method == "_known_lead")
    task = asyncio.create_task(left.submit(META))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        second = await right.submit(META)
        assert (second.ok, second.state, second.lead_id) == (False, "busy", None)
        assert not api.notes
        assert {r["key"] for r in await keys(left)} == set(KEYS)
    finally:
        resume.set()
        first = await task
    assert first.ok and len(api.ensured) == 1
    assert all(r["reserved_at"] is None and r["lead_id"] == first.lead_id for r in await keys(left))
    replay = await right.submit(META)
    assert replay.replayed and replay.lead_id == first.lead_id
    assert not api.notes
    left._assign.assert_awaited_once()
    right._assign.assert_not_awaited()


async def test_stale_negative_before_reservation_cannot_publish_again(pair, monkeypatch):
    left, right, api = pair
    entered, resume = pause(monkeypatch, left, "_reserve")
    task = asyncio.create_task(left.submit(META))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        first = await right.submit(META)
        assert first.ok
    finally:
        resume.set()
        replay = await task
    assert len(api.ensured) == 1 and not api.notes
    assert replay.replayed and replay.lead_id == first.lead_id
    left._assign.assert_not_awaited()


async def test_append_claims_all_keys_and_late_busy_cannot_mask_meta_receipt(pair, monkeypatch):
    left, right, api = pair
    api.active_by_phone["+998901234567"] = {"id": 98}
    entered, resume = pause(monkeypatch, left, "_bind")
    task = asyncio.create_task(left.submit(META))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        second = await right.submit(replace(META, external_id="leadgen:992"))
        assert second.state == hunter.BUSY
    finally:
        resume.set()
        first = await task
    await right._log(META, KEYS[0], META.name, "+998901234567", "busy", None, "in_flight", "2026-12-20")
    assert first.lead_id == 98 and first.state == hunter.DUPLICATE
    assert (await right.submit(META)).replayed
    assert len(api.notes) == 1
    assert (await right.submit(replace(META, note="Synthetic correction"))).ok
    assert len(api.notes) == 2


async def test_atomic_reservation_does_not_leave_new_keys_on_partial_overlap(pair):
    left, right, _ = pair
    held = await left._reserve(KEYS[1:])
    assert held
    assert not await right._reserve(KEYS)
    assert [r["key"] for r in await keys(left)] == KEYS[1:]
    assert await right._reserve(["user:unrelated"])


async def test_stale_owner_cannot_write_or_clear_replacement_claim(pair, monkeypatch):
    left, right, api = pair
    entered, resume = pause(monkeypatch, left, "_known_lead", after=True)
    task = asyncio.create_task(left.submit(OTHER))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        assert (await keys(left))
        await right._sql("UPDATE hunter_keys SET reserved_at=1")
        assert await right._reserve(hunter.identity_keys(OTHER))
        held = await keys(right)
    finally:
        resume.set()
        result = await task
    assert result.state == hunter.BUSY
    assert await keys(right) == held and not api.ensured
    left._assign.assert_not_awaited()


async def test_slow_remote_call_cannot_be_taken_over_by_ttl(pair, monkeypatch):
    left, right, api = pair
    entered, resume = pause(monkeypatch, left, "_create")
    task = asyncio.create_task(left.submit(OTHER))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        await right._sql("UPDATE hunter_keys SET reserved_at=1")
        assert (await right.submit(OTHER)).state == "review"
    finally:
        resume.set()
        result = await task
    assert result.ok and len(api.ensured) == 1


async def test_retried_row_busy_is_still_eligible(pair):
    left, right, api = pair
    api.fail = True
    assert (await left.submit(OTHER)).state == hunter.PENDING
    api.fail = False
    await left._sql("UPDATE hunter_candidates SET changed_at=0")
    held = await right._reserve(hunter.identity_keys(OTHER))
    assert held
    assert not (await left.retry_pending())["sent"]
    pending = await meta_replay.pending_rows(left, 1, 8)
    assert len(pending) == 1 and pending[0]["attempts"] == 1
    await held.release()
    assert (await left.retry_pending())["sent"] == 1


async def test_legacy_table_preserves_active_and_expired_bindings(pair):
    left, right, _ = pair
    await left._sql("DROP TABLE hunter_keys")
    await left._sql("CREATE TABLE hunter_keys(key TEXT PRIMARY KEY,lead_id INTEGER,reserved_at INTEGER,updated_at INTEGER)")
    await left._sql("INSERT INTO hunter_keys VALUES(?,90,strftime('%s','now'),11)", [KEYS[0]])
    left._ready = right._ready = False
    await asyncio.gather(left.init(), right.init())
    assert not await left._reserve(KEYS)
    await right._sql("UPDATE hunter_keys SET reserved_at=1")
    held = await left._reserve(KEYS)
    assert held and await right._known_lead(KEYS) == 90
    await held.release()
    assert await right._known_lead(KEYS) == 90


@pytest.mark.parametrize("method", ["_create", "_log"])
async def test_interrupted_mutation_stays_held_for_review(pair, monkeypatch, method):
    left, right, api = pair
    entered, _ = pause(monkeypatch, left, method, after=method == "_create")
    task = asyncio.create_task(left.submit(OTHER))
    await asyncio.wait_for(entered.wait(), 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await right._sql("UPDATE hunter_keys SET reserved_at=1")
    result = await right.submit(OTHER)
    assert (result.state, result.error) == ("review", "write_unconfirmed")
    assert len(api.ensured) == 1 and not api.notes
    assert all(r["claim_owner"].startswith("post:") for r in await keys(right))


@pytest.mark.parametrize("mode", ["timeout", "swallowed", "note", "contact_created"])
async def test_unknown_result_never_retries(pair, mode):
    from src.services.core.crm.parallel import intake

    left, right, api = pair
    if mode == "note":
        api.active_by_phone["+998901234567"] = {"id": 98}
        api.add_lead_note = lambda *args: False
    else:
        async def uncertain(**kwargs):
            if mode == "timeout":
                raise TimeoutError("synthetic")
            if mode == "contact_created":
                intake.separate_contact_created(99)
                intake.rejected(400)
            return None
        api.ensure_lead = uncertain
    result = await left.submit(OTHER)
    assert (result.state, result.error) == ("review", "write_unconfirmed")
    assert (await right.submit(OTHER)).state == hunter.BUSY
    assert not (await right.retry_pending())["retried"]
    assert all(r["claim_owner"].startswith("post:") for r in await keys(right))


async def test_rejection_from_nested_intake_remains_retryable(pair, monkeypatch):
    from src.services.core.crm.parallel import intake
    from unittest.mock import Mock

    left, _, api = pair
    store = Mock(sql=AsyncMock())
    monkeypatch.setattr(runtime, "writable", lambda: True)
    monkeypatch.setattr(runtime, "get_store", AsyncMock(return_value=store))
    monkeypatch.setattr(runtime, "wake", lambda: None)
    monkeypatch.setattr(intake, "reserve", AsyncMock(return_value=("synthetic", None)))

    async def rejected():
        intake.rejected(422)

    async def create(**kwargs):
        return await intake.accept(api, {}, rejected)
    api.ensure_lead = create
    result = await left.submit(OTHER)
    assert result.state == hunter.PENDING
    assert all(r["claim_owner"] is None for r in await keys(left))


async def test_sender_only_rejection_cannot_enter_less_restricted_retry(pair):
    left, _, api = pair
    event = replace(OTHER, source=hunter.INSTAGRAM, require_sender_match=True, external_id="ig:42")
    await left._bind(["ext:ig:42"], 99)
    api.active_by_phone["+998901234567"] = {"id": 99}
    api.note_ok = False
    result = await left.submit(event)
    assert (result.state, result.error) == ("review", "note_failed")
    assert not await meta_replay.pending_rows(left, 9999999999, 5)


async def test_claim_order_and_other_binder_respect_held_mapping(pair):
    from src.services.core.crm.phone_hunter.amo_binder import _persist_self_links

    left, right, _ = pair
    held = await left._reserve(KEYS)
    assert held.keys == KEYS
    await _persist_self_links(lead_id=888, contact_id=999, formatted="+998901234567",
                              sender_id=None, username=None, db=None, db_pool=right.pool, bridge_store=None)
    assert await left._known_lead(KEYS) is None
    await held.release()


async def test_phone_preflight_cannot_publish_a_late_hold_over_success(pair, monkeypatch):
    left, right, api = pair
    entered, resume = pause(monkeypatch, meta_replay, "_phone_check", after=True)
    task = asyncio.create_task(left.submit(META))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        second = await asyncio.wait_for(right.submit(META), 3)
        assert second.state == hunter.BUSY
    finally:
        resume.set()
        result = await task
    assert result.ok and len(api.ensured) == 1
    assert (await right.submit(META)).replayed


async def test_expired_preflight_cannot_hide_newer_success(pair, monkeypatch):
    left, right, api = pair
    entered, resume = asyncio.Event(), asyncio.Event()
    first = True

    async def preflight(*args):
        nonlocal first
        if first:
            first = False
            entered.set()
            await resume.wait()
            return "ambiguous_phone"
        return None

    monkeypatch.setattr(meta_replay, "_phone_check", preflight)
    task = asyncio.create_task(left.submit(META))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        await right._sql("UPDATE hunter_keys SET reserved_at=1")
        assert (await right.submit(META)).ok
    finally:
        resume.set()
        result = await task
    assert result.state == hunter.BUSY
    assert (await right.submit(META)).replayed
    assert len(api.ensured) == 1 and not api.notes


async def test_committed_meta_receipt_survives_crash_before_unlock(pair, monkeypatch):
    left, right, api = pair
    entered, _ = pause(monkeypatch, left, "_log", after=True)
    task = asyncio.create_task(left.submit(META))
    await asyncio.wait_for(entered.wait(), 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await right._sql("UPDATE hunter_keys SET reserved_at=1")
    result = await right.submit(META)
    assert result.replayed and result.state == hunter.SENT
    assert len(api.ensured) == 1 and not api.notes
    assert all(r["claim_owner"].startswith("post:") for r in await keys(right))
    right._assign.assert_not_awaited()


@pytest.mark.parametrize("writable", [True, False])
async def test_actual_contact_creation_before_deal_refusal_blocks_repeat(pair, monkeypatch, writable):
    from unittest.mock import Mock
    from src.services.core.crm.amocrm.leads_create import AmoCRMLeadsCreateMixin
    from src.services.core.crm.parallel import intake

    left, right, _ = pair
    store = Mock(sql=AsyncMock())
    monkeypatch.setattr(runtime, "writable", lambda: writable)
    monkeypatch.setattr(runtime, "get_store", AsyncMock(return_value=store))
    monkeypatch.setattr(runtime, "wake", lambda: None)
    monkeypatch.setattr(intake, "reserve", AsyncMock(return_value=("synthetic", None)))

    class Client(AmoCRMLeadsCreateMixin):
        find_active_lead_by_phone = Mock(return_value=None)
        get_contact_by_phone = Mock(return_value=None)
        create_contact = Mock(return_value=312)

        def create_lead_for_contact(self, **fields):
            assert fields["contact_id"] == 312
            intake.rejected(422)

    left.amocrm = right.amocrm = Client()
    result = await left.submit(OTHER)
    assert (result.state, result.error) == ("review", "write_unconfirmed")
    assert (await right.submit(OTHER)).state == hunter.BUSY
    left.amocrm.create_contact.assert_called_once()
    if writable:
        assert store.sql.await_args.args[1][0] == "uncertain"
