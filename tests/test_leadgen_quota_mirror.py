"""Synthetic Meta events and an isolated local CRM. No live API or notification sends."""
import asyncio
import time
from unittest.mock import AsyncMock, Mock

import pytest
import pytest_asyncio

from src.services.core.crm.parallel import duplicates, runtime
from src.services.core.crm.parallel.storage import SQLiteMirror
from src.services.core.crm.parallel.store import Store
from src.services.core.instagram import leadgen_receipts as receipts
from src.services.core.leads import meta_replay
from tests.test_leadgen_quota import EVENT, MID, PHONE, delivery, outage as outage, router


@pytest_asyncio.fixture
async def mirror(tmp_path, monkeypatch):
    path = tmp_path / "synthetic-mirror.sqlite"
    path.touch()
    store = Store(SQLiteMirror(path))
    await store.init()
    now = int(time.time())
    await store.set_metadata({"sync": {"state": "ready"}, "checked_contacts": now, "cursor_contacts": now,
                              "checked_leads": now, "cursor_leads": now})
    monkeypatch.setenv("OISHA_CRM_PARALLEL_ENABLED", "1")
    monkeypatch.setenv("OISHA_CRM_SQLITE_PATH", str(path))
    monkeypatch.setattr(runtime, "_store", store)
    monkeypatch.setattr(runtime, "_initialized", True)
    return store


async def _add(store, contact, number=PHONE, lead=None):
    values = [{"field_code": "PHONE", "values": [{"value": number}]}]
    await store.upsert("contacts", {"id": contact, "custom_fields_values": values}, 1)
    if lead is not None:
        await store.upsert("leads", {"id": lead, "status_id": 11,
                                     "_embedded": {"contacts": [{"id": contact}]}}, 1)


def _untouched(outage):
    outage.amo.create_contact.assert_not_called()
    outage.amo.create_lead_for_contact.assert_not_called()
    outage.amo.add_lead_note.assert_not_called()
    outage.amo.add_lead_tag.assert_not_called()
    outage.amo.update_lead_status.assert_not_called()
    outage.tg.assert_not_called()
    outage.sheets.assert_not_called()
    router.leadgen_capi.schedule_lead_event.assert_not_called()
    assert delivery.get_crm_checkpoint(MID) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("problem", [
    "contacts", "open", "alias_only", "stale", "interrupted", "other_deal", "other_contact", "other_link",
])
async def test_quota_path_checks_local_mirror_before_any_new_write(mirror, outage, problem):
    event = EVENT
    if problem in ("contacts", "open"):
        await _add(mirror, 47, lead=71)
        await _add(mirror, 48 if problem == "contacts" else 47, lead=72)
    elif problem == "alias_only":
        event = dict(EVENT, field_data=[{"name": "phone_number", "values": ["+447000000000"]}])
        outage.phone = "+447000000000"
        await _add(mirror, 63, "00447000000000")
    elif problem == "stale":
        await mirror.set_meta("cursor_contacts", 1)
    elif problem == "interrupted":
        await mirror.lease("synthetic")
        await mirror.sql("UPDATE parallel_crm_lease SET expires=1")
    elif problem == "other_contact":
        outage.exact = {"id": 47}
        await _add(mirror, 48)
    else:
        outage.active = {"id": 61, "_embedded": {"contacts": [{"id": 47}]}}
        await _add(mirror, 48 if problem == "other_link" else 47, lead=62 if problem == "other_deal" else 61)
    result = await router.route_leadgen_event(event, "synthetic")
    assert not result["ok"] and result["reason"] == "crm_delivery_failed"
    assert receipts.receipt(MID) == ("ready", None, None)
    _untouched(outage)


@pytest.mark.asyncio
async def test_pause_after_verified_contact_and_resume_without_duplicate_contact(mirror, outage):
    create = outage.amo.create_contact.side_effect
    original = outage.amo.create_contact

    def start_sync(*args, **kwargs):
        cid = create(*args, **kwargs)
        asyncio.run(mirror.lease("synthetic"))
        asyncio.run(mirror.sql("UPDATE parallel_crm_lease SET expires=1"))
        return cid

    original.side_effect = start_sync
    assert not (await router.route_leadgen_event(EVENT, "synthetic"))["ok"]
    assert receipts.receipt(MID) == ("contact_ok", 47, None)
    original.assert_called_once()
    outage.amo.create_lead_for_contact.assert_not_called()
    outage.amo.add_lead_note.assert_not_called()
    outage.tg.assert_not_called()
    outage.sheets.assert_not_called()
    await mirror.release("synthetic")
    await _add(mirror, 47)
    outage.pool.execute.side_effect = AssertionError("local receipt owns this retry")
    assert (await router.route_leadgen_event(EVENT, "synthetic", force=True))["ok"]
    original.assert_called_once()
    outage.amo.create_lead_for_contact.assert_called_once()
    outage.amo.add_lead_note.assert_called_once()
    assert delivery.is_delivery_complete(MID)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["repeat", "created"])
async def test_ambiguous_mirror_does_not_undo_verified_delivery(mirror, outage, kind, monkeypatch):
    if kind == "repeat":
        outage.active = {"id": 81, "_embedded": {"contacts": [{"id": 47}]}}
    save = router.save_crm_checkpoint
    monkeypatch.setattr(router, "save_crm_checkpoint", Mock(side_effect=TimeoutError))
    with pytest.raises(TimeoutError):
        await router.route_leadgen_event(EVENT, "synthetic")
    before = receipts.receipt(MID)
    assert before[0] == ("repeat_post" if kind == "repeat" else "note_post")
    assert not delivery.is_delivery_complete(MID)
    monkeypatch.setattr(router, "save_crm_checkpoint", save)
    await _add(mirror, 47, lead=81)
    await _add(mirror, 48, lead=82)
    recovered = await router.route_leadgen_event(EVENT, "synthetic", force=True)
    assert recovered["ok"] and recovered["lead_id"] == 81
    assert receipts.receipt(MID) == before
    assert outage.amo.create_lead_for_contact.call_count == int(kind == "created")
    outage.amo.add_lead_note.assert_called_once()
    outage.tg.assert_called_once()
    outage.sheets.assert_called_once()


@pytest.mark.asyncio
async def test_lost_deal_response_is_reconciled_by_event_even_while_coverage_is_stale(mirror, outage):
    target = outage.amo.create_lead_for_contact
    original = target.side_effect

    def timeout(**kwargs):
        original(**kwargs)
        raise TimeoutError

    target.side_effect = timeout
    assert not (await router.route_leadgen_event(EVENT, "synthetic"))["ok"]
    assert receipts.receipt(MID) == ("deal_post", 47, None)
    await mirror.set_meta("cursor_contacts", 0)
    assert (await router.route_leadgen_event(EVENT, "synthetic", force=True))["ok"]
    target.assert_called_once()
    outage.amo.create_contact.assert_called_once()
    assert delivery.get_crm_checkpoint(MID) == 81


@pytest.mark.asyncio
async def test_legacy_quota_deployment_never_reopens_the_denied_pool(outage, monkeypatch):
    monkeypatch.setenv("OISHA_CRM_PARALLEL_ENABLED", "1")
    monkeypatch.delenv("OISHA_CRM_SQLITE_PATH", raising=False)
    monkeypatch.setattr(runtime, "_store", None)
    forbidden = AsyncMock(side_effect=AssertionError("No second quota read"))
    monkeypatch.setattr(runtime, "get_store", forbidden)
    assert (await router.route_leadgen_event(EVENT, "synthetic"))["ok"]
    forbidden.assert_not_awaited()
    outage.amo.create_contact.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("busy", ["lease", "revision"])
async def test_retry_once_for_local_contention_before_publication(mirror, outage, monkeypatch, busy):
    scan = duplicates.phone_index
    calls = []

    async def refresh(*args):
        calls.append(1)
        result = await scan(*args)
        if len(calls) == 1 and busy == "revision":
            await _add(mirror, 91, "+998900000001")
        return result

    monkeypatch.setattr(duplicates, "phone_index", refresh)
    if busy == "lease":
        assert await mirror.lease("synthetic")

    from src.services.core.leads import meta_phone

    async def release(_):
        if busy == "lease":
            await mirror.release("synthetic")

    sleep = AsyncMock(side_effect=release)
    monkeypatch.setattr(meta_phone, "_pause", sleep)
    assert (await router.route_leadgen_event(EVENT, "synthetic"))["ok"]
    sleep.assert_awaited_once_with(0.25)
    assert len(calls) == (2 if busy == "lease" else 3)
    outage.amo.create_contact.assert_called_once()
    outage.amo.create_lead_for_contact.assert_called_once()
    outage.amo.add_lead_note.assert_called_once()


@pytest.mark.asyncio
async def test_normal_route_rechecks_changed_revision_and_never_reuses_empty_scan(mirror, monkeypatch):
    original = duplicates.phone_index

    async def change(*args):
        result = await original(*args)
        await _add(mirror, 47, lead=71)
        await _add(mirror, 48, lead=72)
        return result

    scan = AsyncMock(side_effect=change)
    monkeypatch.setattr(duplicates, "phone_index", scan)
    assert await meta_replay._phone_check(PHONE) == "ambiguous_phone"
    assert scan.await_count == 2


@pytest.mark.asyncio
async def test_first_hold_pins_local_recovery_when_shared_pool_recovers(mirror, outage):
    event = dict(EVENT, field_data=[{"name": "phone_number", "values": ["+447000000000"]}])
    outage.phone = "+447000000000"
    await _add(mirror, 63, "00447000000000")
    assert not (await router.route_leadgen_event(event, "synthetic"))["ok"]
    _untouched(outage)
    outage.pool.execute.reset_mock()
    outage.pool.execute.side_effect = None
    assert not (await router.route_leadgen_event(event, "synthetic", force=True))["ok"]
    outage.pool.execute.assert_not_awaited()
    _untouched(outage)
    # A subsequent real lookup can resolve the discrepancy. Do not bind by alias.
    await mirror.upsert("contacts", {"id": 63, "is_deleted": True}, 2)
    assert (await router.route_leadgen_event(event, "synthetic", force=True))["ok"]
    outage.pool.execute.assert_not_awaited()
    outage.amo.create_contact.assert_called_once()
    outage.amo.create_lead_for_contact.assert_called_once()
    outage.tg.assert_called_once()
    outage.sheets.assert_called_once()


@pytest.mark.asyncio
async def test_guard_cannot_overwrite_progress_won_by_another_worker(mirror, outage, monkeypatch):
    from src.services.core.leads import meta_phone

    async def reserve_elsewhere(*args, **kwargs):
        receipts.advance(MID, None, "contact_post")
        return "ambiguous_phone"

    monkeypatch.setattr(meta_phone, "check", reserve_elsewhere)
    assert not (await router.route_leadgen_event(EVENT, "synthetic"))["ok"]
    assert receipts.receipt(MID) == ("contact_post", None, None)
    _untouched(outage)


@pytest.mark.asyncio
async def test_confirmed_rejection_rechecks_repeat_target_before_retry(mirror, outage):
    from src.services.core.crm.parallel.intake import rejected

    outage.active = {"id": 81, "_embedded": {"contacts": [{"id": 47}]}}
    await _add(mirror, 47, lead=81)
    post = outage.amo.add_lead_note
    original = post.side_effect
    post.side_effect = lambda *args: rejected(429, note=True)
    assert not (await router.route_leadgen_event(EVENT, "synthetic"))["ok"]
    assert receipts.receipt(MID) == ("repeat_retry", None, 81)
    post.side_effect = original
    await _add(mirror, 48, lead=82)
    assert not (await router.route_leadgen_event(EVENT, "synthetic", force=True))["ok"]
    assert receipts.receipt(MID) == ("repeat_retry", None, 81)
    post.assert_called_once()
    outage.tg.assert_not_called()
    await mirror.upsert("contacts", {"id": 48, "is_deleted": True}, 2)
    assert (await router.route_leadgen_event(EVENT, "synthetic", force=True))["ok"]
    assert post.call_count == 2
    outage.amo.create_contact.assert_not_called()
    outage.amo.create_lead_for_contact.assert_not_called()


@pytest.mark.asyncio
async def test_normal_short_lease_can_clear_without_retrying_a_write(mirror, monkeypatch):
    from src.services.core.leads import meta_phone

    await mirror.lease("synthetic")
    scan = AsyncMock(wraps=duplicates.phone_index)
    monkeypatch.setattr(duplicates, "phone_index", scan)
    pause = AsyncMock()

    async def release(delay):
        await pause(delay)
        await mirror.release("synthetic")

    monkeypatch.setattr(meta_phone, "_pause", release)
    assert await meta_replay._phone_check(PHONE) is None
    scan.assert_awaited_once()
    pause.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [PermissionError(), asyncio.CancelledError()])
async def test_unavailable_or_cancelled_guard_does_not_retry_or_publish(mirror, outage, monkeypatch, error):
    from src.services.core.leads import meta_phone

    pause = AsyncMock()
    monkeypatch.setattr(meta_phone, "_pause", pause)
    scan = AsyncMock(side_effect=error)
    monkeypatch.setattr(duplicates, "phone_index", scan)
    if isinstance(error, asyncio.CancelledError):
        with pytest.raises(asyncio.CancelledError):
            await router.route_leadgen_event(EVENT, "synthetic")
    else:
        assert not (await router.route_leadgen_event(EVENT, "synthetic"))["ok"]
    pause.assert_not_awaited()
    scan.assert_awaited_once()
    _untouched(outage)
