"""Synthetic bridge tests. No Telegram, network or persistent CRM connections."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.services.core.crm.tg_amo_bridge import inbound, phone_enrichment
from src.services.core.crm.tg_amo_bridge.automerge import TelegramDealAutoMerger
from src.services.core.crm.tg_amo_bridge.store import MessageStore
from tests.test_phone_hunter_self_binding import KEY, PHONE, contact, lead, mappings, seed
from tests.test_phone_hunter import FakeAmoCRM, FakePool

pytestmark = pytest.mark.asyncio
ROW = {"contact_id": 70, "entity_type": "lead", "entity_id": 11, "chat_id": "chat"}


class Pool(FakePool):
    async def execute(self, query, params=None):
        return self.conn.execute(query, params or []).fetchall()


@pytest.fixture
def bridge():
    crm, pool = FakeAmoCRM(), Pool()
    crm.leads[11] = lead(11)
    crm.contacts[70] = contact(70)
    crm.get_contact_chats = AsyncMock(return_value=[ROW])
    crm.add_phone_to_contact_async = AsyncMock(wraps=crm.add_phone_to_contact_async)
    try:
        yield TelegramDealAutoMerger(crm, None, MessageStore(pool))
    finally:
        pool.conn.close()


async def send(bridge, **kwargs):
    return await bridge.ensure_chat_linked_before_send(
        peer_id=713, client_name="Synthetic", username="synthetic",
        message_text=PHONE, **kwargs,
    )


async def cached(bridge, **kwargs):
    await bridge.store.upsert_chat_link(713, amo_chat_id="chat", **kwargs)
    return await bridge.store.get_chat_link(713)


async def refused(bridge):
    before = await bridge.store.get_chat_link(713)
    result = await send(bridge)
    assert result.status == "not_resolved" and result.reason == "phone_binding_review"
    assert not result.phone and not result.target_contact_id and not result.target_lead_id
    assert await bridge.store.get_chat_link(713) == before
    assert not bridge.crm.notes


@pytest.mark.parametrize("case", [
    "chat_empty", "wrong_chat", "multi", "wrong_primary", "closed", "unverified",
    "cached_contact", "cached_lead", "private", "linked_elsewhere", "read_error",
    KEY, "ext:tg:713", "user:synthetic",
])
async def test_refusal_never_writes_or_caches_identity(bridge, case, monkeypatch):
    crm = bridge.crm
    await cached(bridge, linked_contact_id=72 if case == "cached_contact" else 70,
                 linked_lead_id=12 if case == "cached_lead" else 11)
    crm.leads[12] = lead(12)
    if case == "chat_empty":
        crm.get_contact_chats.return_value = []
    elif case == "wrong_chat":
        crm.get_contact_chats.return_value = [dict(ROW, chat_id="other")]
    elif case == "multi":
        crm.get_contact_chats.return_value = [ROW, dict(ROW, entity_id=12)]
    elif case == "wrong_primary":
        crm.leads[11] = lead(11, contacts=(71,))
    elif case == "closed":
        crm.leads[11] = lead(11, status=142)
    elif case == "unverified":
        crm.leads.clear()
    elif case == "private":
        monkeypatch.setattr(phone_enrichment, "is_private_contact", lambda **kw: kw.get("contact_id") == 70)
    elif case == "linked_elsewhere":
        crm.contacts[70]["_embedded"] = {"leads": [{"id": 11}, {"id": 12}]}
    elif case == "read_error":
        crm.get_contact_chats.side_effect = TimeoutError()
    elif case in (KEY, "ext:tg:713", "user:synthetic"):
        await seed(bridge.store._db(), case, 12)
    await refused(bridge)
    crm.add_phone_to_contact_async.assert_not_awaited()


@pytest.mark.parametrize("name", ["@synthetic_extra", "Synthetic", "a@synthetic", "t.me/synthetic2"])
async def test_partial_username_or_name_cannot_choose_deal(bridge, name):
    bridge.crm.contacts[70].update(name=name, _embedded={"leads": [{"id": 11}]})
    bridge.crm.leads[11]["name"] = "DM Lead: Synthetic"
    result = await send(bridge)
    assert result.reason == "no_crm_contact"
    bridge.crm.add_phone_to_contact_async.assert_not_awaited()
    assert not (await bridge.store.get_chat_link(713))["linked_contact_id"]


async def test_two_exact_username_matches_are_not_a_target(bridge):
    for cid in (70, 71):
        bridge.crm.contacts[cid] = dict(contact(cid, PHONE), name="Test (@Synthetic)")
    assert await bridge.resolve_client_phone(peer_id=713, username="synthetic") == ("", "phone_binding_review")
    for row in bridge.crm.contacts.values():
        row.update(custom_fields_values=[], _embedded={"leads": [{"id": 11}]})
    await refused(bridge)
    bridge.crm.add_phone_to_contact_async.assert_not_awaited()


@pytest.mark.parametrize("case", ["missing", "receipt", "changed", "cache_race"])
async def test_uncertain_mutations_pin_claim_and_skip_publication(bridge, case):
    before = await cached(bridge)
    pool = bridge.store._db()

    async def patch(cid, phone):
        if case == "receipt":
            return False
        if case == "changed":
            bridge.crm.leads[11] = lead(11, contacts=(72,))
        if case == "cache_race":
            await bridge.store.upsert_chat_link(713, linked_contact_id=800)
        if case != "missing":
            bridge.crm.contacts[cid] = contact(cid, phone)
        return True

    bridge.crm.add_phone_to_contact_async.side_effect = patch
    outcome = await send(bridge)
    assert outcome.reason == "phone_binding_review" and not outcome.phone
    if case == "cache_race":
        before["linked_contact_id"] = 800
    assert await bridge.store.get_chat_link(713) == before
    assert not bridge.crm.notes
    assert pool.conn.execute("SELECT count(*) FROM hunter_keys WHERE claim_owner LIKE 'post:%'").fetchone()[0] == 3


async def test_concurrent_phone_write_and_readback(bridge):
    await cached(bridge)
    entered, resume = asyncio.Event(), asyncio.Event()

    async def patch(cid, phone):
        entered.set()
        await asyncio.wait_for(resume.wait(), 5)
        bridge.crm.contacts[cid] = contact(cid, phone)
        return True

    bridge.crm.add_phone_to_contact_async.side_effect = patch
    task = asyncio.create_task(send(bridge))
    try:
        await asyncio.wait_for(entered.wait(), 3)
        await refused(bridge)
    finally:
        resume.set()
        result = await task
    assert result.status == "phone_enriched" and result.target_contact_id == 70
    assert mappings(bridge.store._db()) == {KEY: 11}
    bridge.crm.add_phone_to_contact_async.assert_awaited_once()
    assert (await bridge.store.get_chat_link(713))["linked_lead_id"] == 11


@pytest.mark.parametrize("present", [True, False])
async def test_dry_run_does_not_publish_or_claim(bridge, present):
    before = await cached(bridge)
    crm = bridge.crm
    if present:
        crm.contacts[70] = contact(70, PHONE)
    bridge.dry_run = True
    await phone_enrichment.enrich_contact_phone_from_context(
        crm, bridge.store, peer_id=713, phone=PHONE, phone_source="message_text",
        cached=before, amo_chat_id="chat", username="synthetic", client_name="Synthetic", dry_run=True,
    )
    crm.add_phone_to_contact_async.assert_not_awaited()
    assert await bridge.store.get_chat_link(713) == before
    assert not bridge.store._db().conn.execute("SELECT * FROM hunter_keys").fetchall()


@pytest.mark.parametrize("read_error", [False, True])
async def test_conflict_or_failed_lookup_never_forwards_profile_or_text(bridge, monkeypatch, read_error):
    await cached(bridge, linked_contact_id=800)
    if read_error:
        bridge.store.get_chat_link = AsyncMock(side_effect=TimeoutError())
    event = SimpleNamespace(is_private=True, out=False, chat_id=713,
                            message=SimpleNamespace(id=20, raw_text=PHONE),
                            get_sender=AsyncMock(return_value=SimpleNamespace(phone=PHONE, username="synthetic")))
    prepare = AsyncMock(return_value=(None, PHONE))
    monkeypatch.setattr(inbound, "_prepare_media_payload", prepare)
    forward = AsyncMock(return_value=True)
    monkeypatch.setattr(inbound, "_send_and_record", forward)
    assert not await inbound.handle_message(event, SimpleNamespace(source_external_id=None),
                                            AsyncMock(), bridge.store, merger=bridge)
    prepare.assert_not_awaited()
    forward.assert_not_awaited()

@pytest.mark.parametrize("status,body", [
    (503, {}), (200, {}), (200, {"_embedded": {"contacts": []}, "_links": {"next": "more"}}),
])
async def test_failed_or_partial_username_search_is_not_no_match(bridge, status, body):
    from src.services.core.crm.amocrm.chats import AmoCRMChatsMixin

    client = AmoCRMChatsMixin()
    client.base_url = "https://example.invalid"
    client._authed_request = AsyncMock(return_value=SimpleNamespace(status_code=status, json=lambda: body))
    bridge.crm.find_contacts_by_query_async = client.find_contacts_by_query_async
    await refused(bridge)
    bridge.crm.add_phone_to_contact_async.assert_not_awaited()
    assert await client.find_contacts_by_query_async("synthetic") == []


async def test_custom_field_text_is_not_a_handle(bridge):
    crm = bridge.crm
    row = dict(contact(70), custom_fields_values=[{"field_code": "CITY", "values": [{"value": "synthetic"}]}])
    crm.find_contacts_by_query_async = AsyncMock(return_value=[row])
    assert (await send(bridge)).reason == "no_crm_contact"
    crm.add_phone_to_contact_async.assert_not_awaited()


async def test_trusted_sender_key_can_recover_target_without_title_matching(bridge):
    await seed(bridge.store._db(), "ext:tg:713", 11)
    bridge.crm.add_lead_note_async = AsyncMock(side_effect=TimeoutError())
    result = await send(bridge)
    assert result.status == "phone_enriched" and result.target_contact_id == 70
    assert (await bridge.store.get_chat_link(713))["linked_lead_id"] == 11
    assert mappings(bridge.store._db()) == {KEY: 11, "ext:tg:713": 11}
    assert not bridge.store._db().conn.execute("SELECT 1 FROM hunter_keys WHERE claim_owner IS NOT NULL").fetchall()


async def test_already_present_verified_without_another_note_or_patch(bridge):
    before = await cached(bridge)
    crm = bridge.crm
    crm.contacts[70] = contact(70, PHONE)
    result = await phone_enrichment.enrich_contact_phone_from_context(
        crm, bridge.store, peer_id=713, phone=PHONE, phone_source="message_text",
        cached=before, amo_chat_id="chat", username="synthetic", client_name="Synthetic",
    )
    assert result == (True, 70, 11)
    assert (await bridge.store.get_chat_link(713))["phone"] == PHONE[1:]
    crm.add_phone_to_contact_async.assert_not_awaited()
    assert not crm.notes


@pytest.mark.parametrize("dry", [True, False])
async def test_first_message_without_hunter_startup(bridge, dry):
    import sqlite3

    class Fresh(Pool):
        def __init__(self):
            self.conn = sqlite3.connect(":memory:")
            self.conn.row_factory = sqlite3.Row

    pool = Fresh()
    try:
        bridge.store = MessageStore(pool)
        bridge.dry_run = dry
        result = await send(bridge)
        assert result.reason == "no_crm_contact"
        row = await bridge.store.get_chat_link(713)
        if dry:
            assert row is None
            assert not await pool.execute("SELECT 1 FROM sqlite_master WHERE name='hunter_keys'")
        else:
            assert row["phone"] == PHONE[1:] and not row["linked_contact_id"]
            assert not await pool.execute("SELECT 1 FROM hunter_keys WHERE claim_owner IS NOT NULL")
        bridge.crm.add_phone_to_contact_async.assert_not_awaited()
    finally:
        pool.conn.close()
