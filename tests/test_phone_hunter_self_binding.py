"""Synthetic phone assignments. The CRM double and SQLite are isolated per test."""
import asyncio
from unittest.mock import AsyncMock

import pytest

from src.services.core.crm.phone_hunter import amo_binder as binder
from src.services.core.leads.hunter import HunterWriter
from tests.test_phone_hunter import FakeAmoCRM, FakePool

pytestmark = pytest.mark.asyncio
PHONE = "+998901234567"
KEY = f"phone:{PHONE}"
SENDER = "ext:tg:713"
USERNAME = "user:synthetic"


def lead(lid, status=12, contacts=(70,)):
    return {"id": lid, "status_id": status, "name": "Synthetic",
            "_embedded": {"contacts": [{"id": cid} for cid in contacts]}}


def contact(cid, phone=None):
    fields = [{"field_code": "PHONE", "values": [{"value": phone}]}] if phone else []
    return {"id": cid, "custom_fields_values": fields}


@pytest.fixture
def system():
    crm, pool = FakeAmoCRM(), FakePool()
    crm.leads[11] = lead(11)
    crm.contacts[70] = contact(70)
    bridge = AsyncMock()
    bridge.get_chat_link.return_value = None
    try:
        yield crm, pool, bridge, AsyncMock()
    finally:
        pool.conn.close()


async def seed(pool, key, lid):
    await pool.execute("INSERT INTO hunter_keys(key,lead_id,updated_at) VALUES(?,?,1)", [key, lid])
    await pool.commit()


async def submit(system):
    crm, pool, bridge, db = system
    return await binder.bind_phone_to_lead(
        crm, lead_id=11, phone=PHONE, person_name="Synthetic", sender_id=713,
        username="@Synthetic", db=db, db_pool=pool, bridge_store=bridge,
    )


def mappings(pool):
    return dict(pool.conn.execute("SELECT key,lead_id FROM hunter_keys WHERE lead_id IS NOT NULL"))


async def blocked(system):
    from copy import deepcopy

    crm, pool, bridge, db = system
    before = deepcopy((crm.contacts, crm.leads, mappings(pool)))
    result = await submit(system)
    assert not result.ok and result.reason and result.contact_id is None
    assert result.lead_id is None and not result.phone
    assert "222222" not in result.reason and PHONE not in result.reason
    assert not crm.notes and before == (crm.contacts, crm.leads, mappings(pool))
    bridge.upsert_chat_link.assert_not_awaited()
    db.upsert_user.assert_not_awaited()


@pytest.mark.parametrize("key", [KEY, SENDER, USERNAME, "bridge"])
@pytest.mark.parametrize("mode", ["add", "create", "present"])
async def test_different_active_binding_blocks_every_path(system, key, mode):
    crm, pool, bridge, _ = system
    crm.leads[222222] = lead(222222, contacts=())
    if key == "bridge":
        bridge.get_chat_link.return_value = {"linked_lead_id": 222222}
    else:
        await seed(pool, key, 222222)
    if mode == "create":
        crm.leads[11] = lead(11, contacts=())
    elif mode == "present":
        crm.contacts[70] = contact(70, PHONE)
    await blocked(system)


@pytest.mark.parametrize("invalid", [None, lead(91, 142), lead(222222, 0), lead(222222, "143"),
                                      dict(lead(222222, 142), is_deleted=True)])
async def test_unreadable_competing_history_is_not_a_closed_deal(system, invalid):
    crm, pool, _, _ = system
    await seed(pool, KEY, 222222)
    crm.leads[222222] = invalid
    await blocked(system)


@pytest.mark.parametrize("bad", [lead(11, 143), lead(999), lead(11, 0), dict(lead(11), is_deleted=True),
                                  lead(11, contacts=(70, 71)), {"id": 11, "status_id": 12}])
async def test_unverified_target_is_not_mutated(system, bad):
    system[0].leads[11] = bad
    await blocked(system)


@pytest.mark.parametrize("status", [142, 143])
async def test_verified_closed_history_allows_only_phone_mapping_to_move(system, status):
    crm, pool, bridge, db = system
    crm.leads[31] = lead(31, status, ())
    for key in [KEY, USERNAME]:
        await seed(pool, key, 31)
    await seed(pool, SENDER, 11)
    result = await submit(system)
    assert result.ok and result.action == "added_to_contact"
    assert mappings(pool) == {KEY: 11, USERNAME: 31, SENDER: 11}
    assert not pool.conn.execute("SELECT 1 FROM hunter_keys WHERE reserved_at IS NOT NULL").fetchone()
    assert len(crm.notes[11]) == 1
    bridge.upsert_chat_link.assert_awaited_once()
    db.upsert_user.assert_awaited_once()


async def test_already_present_uses_exact_contact_and_persists_without_note(system):
    crm, pool, bridge, _ = system
    crm.contacts[70] = contact(70, PHONE)
    result = await submit(system)
    assert result.ok and result.action == "already_present" and not crm.notes
    assert mappings(pool) == {KEY: 11}
    bridge.upsert_chat_link.assert_awaited_once()


@pytest.mark.parametrize("mode", ["multiple", "other", "suffix", "unreadable", "missing", "wrong_id"])
async def test_ambiguous_or_partial_contact_evidence_stops_the_bind(system, mode):
    crm, _, _, _ = system
    if mode in ("multiple", "other"):
        crm.contacts[71] = contact(71, PHONE)
        if mode == "multiple":
            crm.contacts[72] = contact(72, PHONE)
            crm.leads[11] = lead(11, contacts=())
    elif mode == "suffix":
        crm.contacts[70] = contact(70, "+44901234567")
    elif mode == "unreadable":
        crm.find_contacts_by_phone_async = AsyncMock(side_effect=TimeoutError("synthetic"))
    elif mode == "wrong_id":
        crm.contacts[70] = contact(71)
    else:
        crm.contacts.clear()
    await blocked(system)


@pytest.mark.parametrize("key", [KEY, USERNAME, SENDER])
async def test_hunter_owns_key_no_contact_or_bridge_mutation(system, key):
    crm, pool, _, _ = system
    from src.services.core.leads import hunter_claims

    writer = HunterWriter(crm, pool)
    await hunter_claims.ensure_schema(writer._sql)
    held = await writer._reserve([key])
    await held.arm()
    try:
        await blocked(system)
        assert pool.conn.execute("SELECT claim_owner FROM hunter_keys WHERE key=?", [key]).fetchone()[0] == held.post
    finally:
        await held.release()


async def test_pause_during_contact_patch_fences_hunter_and_second_binder(system):
    crm, pool, _, _ = system
    entered, resume = asyncio.Event(), asyncio.Event()
    original = crm.add_phone_to_contact_async

    async def pause(*args):
        entered.set()
        await resume.wait()
        return await original(*args)

    crm.add_phone_to_contact_async = pause
    first = asyncio.create_task(submit(system))
    try:
        await asyncio.wait_for(entered.wait(), 6)
        assert not await HunterWriter(crm, pool)._reserve([KEY])
        assert not (await asyncio.wait_for(submit(system), 3)).ok
    finally:
        resume.set()
        result = await first
    assert result.ok and len(crm.notes[11]) == 1


async def test_interrupted_post_does_not_allow_blind_retry(system):
    crm, pool, bridge, db = system
    crm.add_phone_to_contact_async = AsyncMock(side_effect=TimeoutError("synthetic"))
    result = await submit(system)
    assert not result.ok and result.reason == "phone_write_unconfirmed"
    assert not (await submit(system)).ok
    crm.add_phone_to_contact_async.assert_awaited_once()
    assert not mappings(pool) and not crm.notes
    db.upsert_user.assert_not_awaited()
    bridge.upsert_chat_link.assert_not_awaited()


@pytest.mark.parametrize("stage", ["link", "phone", "wrong_link", "reassigned", "unconfirmed_contact"])
async def test_missing_readback_never_persists_or_repeats(system, stage):
    crm, pool, bridge, db = system
    if stage == "link":
        crm.leads[11] = lead(11, contacts=())
        crm.link_contact_to_lead_async = AsyncMock(return_value=True)
    elif stage == "phone":
        crm.add_phone_to_contact_async = AsyncMock(return_value=True)
    else:
        original = crm.add_phone_to_contact_async

        async def changed(*args):
            result = await original(*args)
            if stage == "wrong_link":
                crm.contacts[70]["_embedded"] = {"leads": [{"id": 78}]}
            if stage == "reassigned":
                crm.leads[11] = lead(11, contacts=(72,))
            if stage == "unconfirmed_contact":
                crm.contacts[70]["_embedded"] = {"leads": [{"id": 11}, {"id": 77}]}
            return result
        crm.add_phone_to_contact_async = changed
    result = await submit(system)
    assert not result.ok and result.reason == "phone_write_unconfirmed"
    assert not (await submit(system)).ok
    assert not crm.notes and not mappings(pool)
    db.upsert_user.assert_not_awaited()
    bridge.upsert_chat_link.assert_not_awaited()


@pytest.mark.parametrize("field", ["add_lead_note", "patch_lead"])
async def test_ancillary_timeout_does_not_lock_confirmed_phone(system, field):
    crm, pool, _, _ = system
    crm.leads[11]["name"] = "DM Lead: Synthetic"
    failure = AsyncMock(side_effect=TimeoutError("synthetic"))
    setattr(crm, field, failure)
    assert (await submit(system)).ok
    assert mappings(pool) == {KEY: 11}
    assert not pool.conn.execute("SELECT 1 FROM hunter_keys WHERE claim_owner IS NOT NULL").fetchone()
    assert (await submit(system)).action == "already_present"
    failure.assert_awaited_once()


async def test_inconsistent_contact_membership_blocks_before_patch(system):
    crm, _, _, _ = system
    crm.contacts[70]["_embedded"] = {"leads": []}
    await blocked(system)
