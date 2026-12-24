"""All phone-match tests use synthetic deals, fake chat APIs and in-memory SQLite."""
import asyncio
import time
from unittest.mock import AsyncMock

import pytest

from src.services.core.crm.seller_field import seller_field_payload
from src.services.core.crm.tg_amo_bridge.automerge import TelegramDealAutoMerger
from src.services.core.crm.tg_amo_bridge.reconciler import scan_and_merge_existing
from src.services.core.crm.tg_amo_bridge.store import MessageStore
from src.services.core.leads import hunter_claims
from tests.test_tg_amo_automerge import FakeCRM, _amojo_mock, _lead, _phone_contact
from tests.test_tg_amo_phone_guard import Pool

pytestmark = pytest.mark.asyncio
PHONE = "998901112233"
KEY = "phone:+" + PHONE
CHAT = {"contact_id": 10, "chat_id": "chat", "entity_type": "lead", "entity_id": 101}


@pytest.fixture
def bridge():
    pool = Pool()
    crm = FakeCRM()
    crm.contacts[10] = _phone_contact(10, "Synthetic", PHONE, [101])
    crm.leads[101] = _lead(101, "Synthetic", contact_id=10)
    crm.call_counts[10] = 1
    try:
        yield TelegramDealAutoMerger(crm, _amojo_mock("chat"), MessageStore(pool))
    finally:
        pool.conn.close()


async def send(bridge, force=False, username="synthetic"):
    return await bridge.ensure_chat_linked_before_send(
        peer_id=713, client_name="Synthetic", sender_phone=PHONE, username=username, force_recheck=force,
    )


async def setup_cache(bridge):
    await bridge.store.upsert_chat_link(713, amo_chat_id="chat", phone=PHONE, username="synthetic",
                                        linked_contact_id=10, linked_lead_id=101)
    bridge.crm.chat_links = [CHAT.copy()]


async def pin(bridge, key=KEY, owner="post:synthetic", age=10000, lid=None):
    pool = bridge.store._db()
    await hunter_claims.ensure_schema(pool.execute)
    reserved = int(time.time()) - age if age is not None else None
    await pool.execute(
        "INSERT INTO hunter_keys(key,lead_id,reserved_at,updated_at,claim_owner) VALUES(?,?,?,1,?)",
        [key, lid, reserved, owner],
    )
    await pool.commit()


async def refused(bridge, **kwargs):
    before = await bridge.store.get_chat_link(713)
    old_chats = list(bridge.crm.chat_links)
    result = await send(bridge, **kwargs)
    assert result.reason == "phone_binding_review" and result.status == "not_resolved"
    assert not result.target_contact_id and not result.target_lead_id and not result.amo_chat_id
    assert not result.phone and not result.phone_source
    assert await bridge.store.get_chat_link(713) == before
    assert bridge.crm.chat_links == old_chats
    assert not bridge.crm.closed_leads and not bridge.crm.added_notes and not bridge.crm.linked_contacts


@pytest.mark.parametrize("path", ["new", "cache", "force"])
@pytest.mark.parametrize("key,owner,age", [
    (KEY, "post:synthetic", 10000), ("user:synthetic", "worker", 5),
    ("ext:tg:713", None, 10), ("ext:tg:713", "unknown", None),
])
async def test_held_keys_cannot_reenter_from_cache_or_positive_search(bridge, key, owner, age, path):
    if path != "new":
        await setup_cache(bridge)
    await pin(bridge, key, owner, age)
    await refused(bridge, force=path == "force", username="synthetic" if path == "new" else None)
    bridge.amojo.create_chat.assert_not_awaited()


@pytest.mark.parametrize("cached", [False, True])
async def test_active_other_target_not_rebound(bridge, cached):
    if cached:
        await setup_cache(bridge)
    bridge.crm.leads[555] = _lead(555, "Other")
    await pin(bridge, owner=None, age=None, lid=555)
    await refused(bridge)
    bridge.amojo.create_chat.assert_not_awaited()


async def test_expired_unarmed_claim_can_be_reused_without_rebinding(bridge):
    await pin(bridge, owner="old", age=500, lid=101)
    assert (await send(bridge)).status == "proactive_linked"
    assert (await send(bridge)).status == "cached"
    row = bridge.store._db().conn.execute("SELECT lead_id,claim_owner FROM hunter_keys WHERE key=?", (KEY,)).fetchone()
    assert tuple(row) == (101, None)
    assert bridge.amojo.create_chat.await_count == 1


@pytest.mark.parametrize("kind", ["suffix", "two_contacts", "two_open", "missing", "deleted", "private",
                                  "truncated", "changed", "wrong_lead"])
async def test_no_ranking_of_unverified_phone_matches(bridge, kind, monkeypatch):
    crm = bridge.crm
    if kind == "suffix":
        crm.contacts[10] = _phone_contact(10, "Other", "+44901112233", [101])
    elif kind == "two_contacts":
        crm.contacts[20] = _phone_contact(20, "Other", PHONE, [202])
        crm.leads[202] = _lead(202, "Other", contact_id=20)
    elif kind in ("two_open", "missing"):
        crm.contacts[10]["_embedded"]["leads"].append({"id": 202})
        if kind == "two_open":
            crm.leads[202] = _lead(202, "Other")
    elif kind == "deleted":
        crm.contacts[10]["is_deleted"] = True
    elif kind == "private":
        monkeypatch.setenv("CRM_PRIVACY_EXCLUSIONS_PATH", "synthetic-invalid-policy")
        assert (await send(bridge)).reason == "privacy_exclusion"
        bridge.amojo.create_chat.assert_not_awaited()
        return
    elif kind == "truncated":
        crm.get_contact_by_phone = lambda _: (_ for _ in ()).throw(TimeoutError())
    elif kind == "changed":
        crm.get_contact_by_phone = lambda _: _phone_contact(20, "Other", PHONE, [101])
    elif kind == "wrong_lead":
        crm.leads[101] = _lead(101, "Other", contact_id=20)
    await refused(bridge)
    bridge.amojo.create_chat.assert_not_awaited()


@pytest.mark.parametrize("changed", ["chat", "contact", "lead", "multiple"])
async def test_stale_chat_does_not_validate_a_cached_phone(bridge, changed):
    await setup_cache(bridge)
    if changed == "chat":
        bridge.crm.chat_links.clear()
    elif changed == "contact":
        bridge.crm.contacts[10] = _phone_contact(10, "Other", "+44901112233", [101])
    elif changed == "lead":
        bridge.crm.chat_links[0]["entity_id"] = 202
    else:
        bridge.crm.chat_links.append(dict(CHAT, contact_id=20))
    await refused(bridge)


async def test_existing_confirmed_chat_survives_shared_phone_without_new_link(bridge):
    await setup_cache(bridge)
    bridge.crm.contacts[20] = _phone_contact(20, "Other", PHONE, [202])
    bridge.crm.leads[202] = _lead(202, "Other", contact_id=20)
    outcome = await send(bridge)
    assert outcome.status == "cached" and outcome.target_contact_id == 10 and outcome.target_lead_id == 101
    await refused(bridge, force=True)
    bridge.amojo.create_chat.assert_not_awaited()


@pytest.mark.parametrize("failure", ["create", "false", "silent", "wrong", "race"])
async def test_no_publication_without_chat_link_receipt(bridge, failure):
    if failure == "create":
        bridge.amojo.create_chat.return_value = None
    elif failure == "false":
        bridge.crm.fail_chat_link = True
    elif failure == "silent":
        bridge.crm.link_chat_to_contact = AsyncMock(return_value=True)
    elif failure == "wrong":
        bridge.crm.get_contact_chats = AsyncMock(side_effect=[[], [], [dict(CHAT, contact_id=20)]])
    else:
        async def create(**kwargs):
            await bridge.store.upsert_chat_link(713, amo_chat_id="other", linked_contact_id=99)
            return "chat"
        bridge.amojo.create_chat.side_effect = create
    result = await send(bridge)
    assert not result.phone and result.reason == "phone_binding_review"
    cache = await bridge.store.get_chat_link(713)
    assert (cache["linked_contact_id"] == 99) if failure == "race" else cache is None
    assert not bridge.crm.added_notes


async def test_positive_dry_run_never_publishes_or_claims(bridge):
    bridge.dry_run = True
    await send(bridge)
    assert await bridge.store.get_chat_link(713) is None
    assert not await bridge.store._db().execute("SELECT 1 FROM hunter_keys")
    bridge.amojo.create_chat.assert_not_awaited()


async def test_competing_writer_cannot_start_link(bridge):
    entered, resume = asyncio.Event(), asyncio.Event()

    async def create(**kwargs):
        entered.set()
        await asyncio.wait_for(resume.wait(), 4)
        return "chat"

    bridge.amojo.create_chat.side_effect = create
    first = asyncio.create_task(send(bridge))
    try:
        await asyncio.wait_for(entered.wait(), 3)
        assert (await send(bridge)).reason == "phone_binding_review"
    finally:
        resume.set()
        result = await first
    assert result.status == "proactive_linked"
    assert bridge.amojo.create_chat.await_count == 1


@pytest.mark.parametrize("case", ["suffix", "busy", "three", "sellers"])
async def test_group_reconciler_cannot_bypass_the_hold(bridge, case):
    crm = bridge.crm
    number = "+44901112233" if case == "suffix" else PHONE
    crm.contacts[20] = _phone_contact(20, "Other", number, [202])
    crm.leads[202] = _lead(202, "Telegram Synthetic", contact_id=20, created_at=2000)
    crm.chat_links.append({"contact_id": 20, "chat_id": "chat"})
    if case == "busy":
        await pin(bridge)
    if case == "three":
        crm.contacts[30] = _phone_contact(30, "Other", PHONE, [303])
        crm.leads[303] = _lead(303, "Other", contact_id=30, created_at=3000)
    if case == "sellers":
        for lid in (101, 202):
            crm.leads[lid]["custom_fields_values"] = seller_field_payload(lid)
    report = await scan_and_merge_existing(bridge)
    assert report.merged == report.linked_only == 0
    assert not crm.closed_leads and not crm.added_tags and not crm.linked_contacts

@pytest.mark.parametrize("problem", ["additional", "third", "secondary", "stale_cache", "user_busy", "old_receipt", "missing"])
async def test_group_verifies_every_member_and_receipt_before_writing(bridge, problem):
    crm = bridge.crm
    crm.contacts[20] = _phone_contact(20, "Other", PHONE, [202])
    crm.leads[202] = _lead(202, "Telegram Synthetic", contact_id=20, created_at=2000)
    crm.chat_links.append({"contact_id": 20, "chat_id": "chat"})
    if problem == "secondary":
        crm.contacts[30] = _phone_contact(30, "Extra", "+998909999999", [303])
        crm.leads[303] = _lead(303, "Extra", contact_id=30, created_at=3000)
        crm.leads[303]["_embedded"]["contacts"].append({"id": 10})
    if problem == "third":
        crm.contacts[30] = _phone_contact(30, "Extra", PHONE, [303])
        crm.leads[303] = _lead(303, "Extra", contact_id=30, created_at=3000)
    if problem in ("third", "additional"):
        crm.contacts[30 if problem == "third" else 20]["custom_fields_values"][0]["values"].append(
            {"value": "+998909999999"}
        )
    elif problem == "stale_cache":
        await bridge.store.upsert_chat_link(713, amo_chat_id="chat", phone=PHONE, linked_contact_id=99)
    elif problem == "user_busy":
        await bridge.store.upsert_chat_link(713, amo_chat_id="chat", phone=PHONE, linked_contact_id=20)
        await pin(bridge, "ext:tg:713")
    elif problem == "old_receipt":
        await bridge.store.record_merge(source_lead_id=202, target_lead_id=888, source_contact_id=20,
                                        target_contact_id=99, phone=PHONE, status="merged", tg_user_id=713)
    elif problem == "missing":
        crm.get_contact_details_async = AsyncMock(side_effect=lambda cid: crm.contacts.get(cid) if cid == 10 else None)
        crm.leads[202]["name"] = "Telegram +" + PHONE
    report = await scan_and_merge_existing(bridge)
    assert report.merged == report.linked_only == report.errors == 0
    assert not crm.closed_leads and not crm.added_notes and not crm.linked_contacts


async def test_link_only_keeps_the_verified_active_telegram_chat(bridge):
    crm = bridge.crm
    crm.leads[101]["status_id"] = 142
    crm.contacts[20] = _phone_contact(20, "Telegram", "", [202])
    crm.leads[202] = _lead(202, "Telegram Synthetic", contact_id=20, created_at=2000)
    crm.chat_links.append({"contact_id": 20, "chat_id": "chat"})
    assert (await send(bridge)).status == "linked_only"
    for force in (False, True):
        result = await send(bridge, force=force)
        assert result.status == "cached" and result.target_contact_id == 20 and result.target_lead_id == 202
    assert crm.linked_contacts == [(202, 10)] and not crm.closed_leads
    crm.leads[202]["_embedded"]["contacts"] = [{"id": 20}]

    outcome = await send(bridge)
    assert not outcome.phone and outcome.reason == "phone_binding_review"


async def test_unrelated_sellers_do_not_pin_post_claims(bridge):
    crm = bridge.crm
    crm.contacts[20] = _phone_contact(20, "Telegram", PHONE, [202])
    crm.leads[202] = _lead(202, "Telegram Synthetic", contact_id=20, created_at=2000)
    crm.chat_links.append({"contact_id": 20, "chat_id": "chat"})
    for lid in (101, 202):
        crm.leads[lid]["custom_fields_values"] = seller_field_payload(lid)
    await scan_and_merge_existing(bridge)
    assert not crm.linked_contacts
    assert not await bridge.store._db().execute("SELECT 1 FROM hunter_keys WHERE reserved_at IS NOT NULL")
