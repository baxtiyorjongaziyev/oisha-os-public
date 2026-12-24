"""Isolated secondary contact routing. No Telegram, live CRM or shared database."""
import asyncio
from copy import deepcopy
from unittest.mock import AsyncMock

import pytest

from src.services.core.crm.phone_hunter import amo_binder as binder
from src.services.core.crm.phone_hunter import context_extractor as ctx
from src.services.core.crm.seller_field import seller_field_payload
from src.services.core.leads.hunter import HunterWriter
from tests.test_phone_hunter import FakeAmoCRM, FakePool
from tests.test_phone_hunter_self_binding import KEY, PHONE, SENDER, contact, lead, mappings, seed

pytestmark = pytest.mark.asyncio


def person(cid, name, lid, number=None):
    return dict(contact(cid, number), name=name, _embedded={"leads": [{"id": lid}]})


def card(lid, name, cid):
    obj = dict(lead(lid, contacts=(cid,)), name=name, custom_fields_values=seller_field_payload(7))
    obj["_embedded"]["contacts"][0]["is_main"] = True
    return obj


@pytest.fixture
def case():
    crm, pool = FakeAmoCRM(), FakePool()
    crm.leads[11] = card(11, "DM Lead: Origin", 70)
    crm.contacts[70] = person(70, "Origin", 11)
    crm.leads[22] = card(22, "Example Project - Partner", 71)
    crm.contacts[71] = person(71, "Partner", 22)
    bridge = AsyncMock()
    bridge.get_chat_link.return_value = {"linked_lead_id": 11}
    try:
        yield crm, pool, bridge
    finally:
        pool.conn.close()


async def send(case, other=False, hint="Example Project", name="Partner"):
    crm, pool, bridge = case
    item = ctx.PhoneOwnership(PHONE, ctx.OWNER_OTHER_CARD if other else ctx.OWNER_DEAL_CONTACT,
                              name, target_hint=hint if other else "", role_note="Role")
    return await binder.apply_ownership_to_amocrm(
        crm, item, sender_id=713, username="synthetic", sender_name="Origin",
        db_pool=pool, bridge_store=bridge, db=bridge,
    )


async def held(case, **kwargs):
    crm, pool, bridge = case
    before = deepcopy((crm.contacts, crm.leads, crm.notes, mappings(pool)))
    result = await send(case, **kwargs)
    assert not result.ok and result.phone == "" and not result.contact_id and not result.lead_id
    assert (crm.contacts, crm.leads, crm.notes, mappings(pool)) == before
    bridge.upsert_chat_link.assert_not_awaited()
    bridge.upsert_user.assert_not_awaited()


@pytest.mark.parametrize("mode", ["suffix", "many", "elsewhere", "orphan", "primary",
                                  "search_failed", "same_name", "unindexed", "empty", "closed"])
async def test_never_reuse_a_phone_as_identity_or_assume_empty_results(case, mode):
    crm, _, _ = case
    if mode in {"suffix", "many", "elsewhere", "orphan"}:
        crm.contacts[72] = person(72, "Partner", 22, "+44901234567" if mode == "suffix" else PHONE)
        if mode == "many":
            crm.contacts[73] = person(73, "Partner", 11, PHONE)
        if mode == "orphan":
            crm.contacts[72]["_embedded"]["leads"] = []
    elif mode == "primary":
        crm.contacts[70] = person(70, "Origin", 11, PHONE)
    elif mode == "search_failed":
        crm.find_contacts_by_phone_async = AsyncMock(side_effect=TimeoutError)
    elif mode in {"same_name", "unindexed"}:
        crm.leads[11]["_embedded"]["contacts"].append({"id": 75})
        crm.contacts[75] = person(75, "Partner" if mode == "same_name" else "Someone", 11,
                                  PHONE if mode == "unindexed" else None)
        crm.find_contacts_by_phone_async = AsyncMock(return_value=[])
    elif mode == "empty":
        crm.leads[11] = lead(11, contacts=())
    else:
        crm.leads[11]["status_id"] = 143
    await held(case)


@pytest.mark.parametrize("mode", ["unknown", "username_only", "bridge_conflict", "phone_conflict", "busy"])
async def test_sender_must_be_verified_and_claims_must_agree(case, mode):
    crm, pool, bridge = case
    if mode in ("unknown", "username_only"):
        bridge.get_chat_link.return_value = None
        if mode == "username_only":
            await seed(pool, "user:synthetic", 11)
    elif mode == "busy":
        from src.services.core.leads.hunter_claims import ensure_schema
        writer = HunterWriter(crm, pool)
        await ensure_schema(writer._sql)
        claim = await writer._reserve([KEY])
        await claim.arm()
    else:
        await seed(pool, KEY if mode == "phone_conflict" else SENDER, 22)
    await held(case)


@pytest.mark.parametrize("hint,name", [("", "Partner"), ("Project", "Other"), ("Missing", "Partner"),
                                        ("Example Project", "Part"), ("Example", ""), ("amp", "Partner")])
async def test_mismatched_hints_never_fall_back_to_sender_or_a_partial_name(case, hint, name):
    await held(case, other=True, hint=hint, name=name)


@pytest.mark.parametrize("mode", ["ambiguous", "wrong_name", "shared_contact", "other_phone",
                                  "wrong_seller", "missing_seller", "unreadable", "renamed"])
async def test_other_card_requires_unique_corroboration_and_current_ownership(case, mode):
    crm = case[0]
    if mode == "ambiguous":
        crm.leads[23] = card(23, "Example Project - Another", 72)
    elif mode == "wrong_name":
        crm.contacts[71]["name"] = "Another"
    elif mode == "shared_contact":
        crm.contacts[71]["_embedded"]["leads"].append({"id": 11})
    elif mode == "other_phone":
        crm.contacts[71] = person(71, "Partner", 22, "+998907654321")
    elif mode == "wrong_seller":
        crm.leads[22]["custom_fields_values"] = seller_field_payload(8)
    elif mode == "missing_seller":
        del crm.leads[22]["custom_fields_values"]
    elif mode == "unreadable":
        crm.search_leads = AsyncMock(side_effect=TimeoutError)
    elif mode == "renamed":
        crm.search_leads = AsyncMock(return_value=[deepcopy(crm.leads[22])])
        crm.leads[22]["name"] = "Different"
    await held(case, other=True)


@pytest.mark.parametrize("other", [False, True])
async def test_replay_is_read_only_and_never_changes_sender_identity(case, other):
    crm, pool, bridge = case
    await seed(pool, SENDER, 11)
    lid = 22 if other else 11
    first = await send(case, other)
    assert first.ok and first.lead_id == lid
    assert first.action == ("added_to_contact" if other else "created_and_linked")
    assert crm.contacts[70]["custom_fields_values"] == []
    assert crm.leads[11]["name"] == "DM Lead: Origin"
    assert "Origin" not in crm.notes[lid][0]
    before = deepcopy((crm.leads, crm.contacts, crm.notes))
    again = await send(case, other)
    assert again.ok and again.action == "already_present" and again.contact_id == first.contact_id
    assert (crm.leads, crm.contacts, crm.notes) == before
    assert mappings(pool) == {SENDER: 11}
    assert not pool.conn.execute("SELECT 1 FROM hunter_keys WHERE claim_owner IS NOT NULL").fetchall()
    bridge.upsert_chat_link.assert_not_awaited()
    bridge.upsert_user.assert_not_awaited()


@pytest.mark.parametrize("mode", ["link_failed", "link_timeout", "false_success", "changed_contact"])
async def test_uncertain_mutation_cannot_be_blindly_repeated(case, mode):
    crm, pool, _ = case
    if mode == "changed_contact":
        crm.add_phone_to_contact_async = AsyncMock(return_value=True)
    else:
        crm.link_contact_to_lead_async = AsyncMock(return_value=mode == "false_success",
                                                  side_effect=TimeoutError if mode == "link_timeout" else None)
    for _ in range(2):
        assert not (await send(case, other=mode == "changed_contact")).ok
    assert pool.conn.execute("SELECT claim_owner FROM hunter_keys WHERE key=?", [KEY]).fetchone()[0].startswith("post:")
    assert not crm.notes and not mappings(pool)
    if mode == "changed_contact":
        crm.add_phone_to_contact_async.assert_awaited_once()
    else:
        crm.link_contact_to_lead_async.assert_awaited_once()


async def test_concurrent_submission_fences_self_and_hunter(case):
    crm, pool, _ = case
    entered, resume = asyncio.Event(), asyncio.Event()
    link = crm.link_contact_to_lead_async

    async def wait(*args):
        entered.set()
        await resume.wait()
        return await link(*args)

    crm.link_contact_to_lead_async = wait
    first = asyncio.create_task(send(case))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        assert not await HunterWriter(crm, pool)._reserve([KEY])
        assert not (await send(case)).ok
    finally:
        resume.set()
        assert (await first).ok
    assert len(crm.notes[11]) == 1


@pytest.mark.parametrize("mode", ["invented", "contradictory", "ignore", "duplicate"])
async def test_ai_output_must_belong_to_current_message_and_agree(monkeypatch, mode):
    item = ctx.PhoneOwnership(PHONE, ctx.OWNER_DEAL_CONTACT, "Partner")
    second = ctx.PhoneOwnership(PHONE, ctx.OWNER_IGNORE if mode == "ignore" else ctx.OWNER_SELF, "Origin")
    output = [item, item if mode == "duplicate" else second]
    if mode == "invented":
        output = [ctx.PhoneOwnership("+998907654321", ctx.OWNER_DEAL_CONTACT, "Other")]
    monkeypatch.setattr(ctx, "_classify_with_ai", AsyncMock(return_value=output))
    result = await ctx.classify_phones_in_context(
        current_text="Partner " + PHONE, recent_turns=[], sender_id=713, sender_name="Origin",
    )
    assert result == ([item] if mode == "duplicate" else [])


@pytest.mark.parametrize("change", [{"tg_user_id": 989}, {"linked_contact_id": 71},
                                     {"linked_contact_id": True}, {"phone": PHONE}])
async def test_cached_sender_has_to_agree_with_contact_and_identity(case, change):
    case[2].get_chat_link.return_value.update(change)
    await held(case)


async def test_bridge_reassignment_during_planning_stops_before_any_mutation(case):
    case[2].get_chat_link.side_effect = [{"linked_lead_id": 11}, {"linked_lead_id": 22}]
    await held(case)


async def test_prior_phone_mapping_is_not_evidence_of_a_missing_secondary_contact(case):
    await seed(case[1], KEY, 11)
    await held(case)


async def test_lookup_accepts_only_complete_fresh_evidence(case):
    from types import SimpleNamespace

    crm = case[0]
    crm.base_url = "https://example.invalid"

    def reply(body, status=200):
        return SimpleNamespace(status_code=status, json=lambda: body)

    target = crm.leads[22]
    rows = {"_embedded": {"leads": [target]}}
    for response in [None, reply(rows, 429), reply({}), reply(dict(rows, _links={"next": {"href": "more"}})),
                     reply({"_embedded": {"leads": [target] * 250}}),
                     reply({"_embedded": {"leads": [dict(target, is_deleted=True)]}})]:
        crm._authed_request = AsyncMock(return_value=response)
        found = await binder.find_target_card_by_hint(crm, target_hint="Example Project", person_name="Partner")
        assert found == (None, None, None)
    crm._authed_request = AsyncMock(side_effect=[reply(rows), reply(rows), reply(target)])
    found = await binder.find_target_card_by_hint(crm, target_hint="Example Project", person_name="Partner")
    assert found == (22, 71, target)
    assert all(call.args[0].__name__ == "get" for call in crm._authed_request.await_args_list)


@pytest.mark.parametrize("change", ["partial", "guessed_person", "missing"])
async def test_other_card_requires_words_actually_supplied_by_the_client(monkeypatch, change):
    item = ctx.PhoneOwnership(PHONE, ctx.OWNER_OTHER_CARD, "Partner", target_hint="Example")
    monkeypatch.setattr(ctx, "_classify_with_ai", AsyncMock(return_value=[item]))
    text = {"partial": "Examples Partner", "guessed_person": "Example", "missing": "Partner"}[change]
    assert await ctx.classify_phones_in_context(
        current_text=text + " " + PHONE, recent_turns=[ctx.ChatTurn("manager", "Example Partner")],
        sender_id=713, sender_name="Origin",
    ) == []


async def test_shared_contact_cannot_be_reclassified_as_sender(monkeypatch):
    item = ctx.PhoneOwnership(PHONE, ctx.OWNER_SELF, "Origin")
    monkeypatch.setattr(ctx, "_classify_with_ai", AsyncMock(return_value=[item]))
    assert await ctx.classify_phones_in_context(
        current_text="Partner", recent_turns=[], sender_id=713, sender_name="Origin",
        shared_contact=ctx.SharedContactMeta(PHONE, first_name="Partner", user_id=714),
    ) == []


async def test_simultaneous_different_numbers_do_not_overwrite_one_other_card(case):
    crm, pool, _ = case
    crm.leads[12] = card(12, "Origin Two", 72)
    await seed(pool, "ext:tg:714", 12)
    entered, resume = asyncio.Event(), asyncio.Event()
    add = crm.add_phone_to_contact_async

    async def pause(*args):
        entered.set()
        await resume.wait()
        return await add(*args)

    crm.add_phone_to_contact_async = pause
    first = asyncio.create_task(send(case, other=True))
    try:
        await asyncio.wait_for(entered.wait(), 4)
        item = ctx.PhoneOwnership("+998907654321", ctx.OWNER_OTHER_CARD, "Partner",
                                  target_hint="Example Project")
        result = await asyncio.wait_for(binder.apply_ownership_to_amocrm(
            crm, item, sender_id=714, username="second", sender_name="Origin Two", db_pool=pool,
        ), 3)
        assert not result.ok
    finally:
        resume.set()
        assert (await first).ok
    assert len(crm.notes[22]) == 1


@pytest.mark.parametrize("label", ["Somebody", "", "Partner Plus"])
async def test_matching_secondary_number_cannot_confirm_a_different_person(case, label):
    crm = case[0]
    crm.leads[11]["_embedded"]["contacts"].append({"id": 72})
    crm.contacts[72] = person(72, label, 11, PHONE)
    await held(case)


async def test_guessed_extra_contact_name_cannot_be_persisted(monkeypatch):
    item = ctx.PhoneOwnership(PHONE, ctx.OWNER_DEAL_CONTACT, "Unmentioned")
    monkeypatch.setattr(ctx, "_classify_with_ai", AsyncMock(return_value=[item]))
    assert await ctx.classify_phones_in_context(
        current_text="Partner " + PHONE, recent_turns=[], sender_id=713, sender_name="Origin",
    ) == []


@pytest.mark.parametrize("mode", ["member", "elsewhere", "different", "malformed"])
async def test_do_not_link_even_a_successful_create_receipt_without_fresh_proof(case, mode):
    crm = case[0]
    crm.contacts[73] = person(73, "Partner (Role)", 22, PHONE)
    if mode == "different":
        crm.contacts[73] = dict(contact(73, "+998907654321"), name="Partner (Role)")
    if mode == "malformed":
        crm.contacts[73]["_embedded"]["leads"] = None
    crm.find_contacts_by_phone_async = AsyncMock(return_value=[])
    crm.create_contact = lambda *a, **kw: 70 if mode == "member" else 73
    crm.link_contact_to_lead_async = AsyncMock(return_value=True)
    assert not (await send(case)).ok
    crm.link_contact_to_lead_async.assert_not_awaited()
    assert not crm.notes


@pytest.mark.parametrize("mode", ["renamed", "other_link", "phone_added"])
async def test_production_patch_revalidates_fresh_details(case, mode):
    from src.services.core.crm.amocrm.chats import AmoCRMChatsMixin

    class Client(FakeAmoCRM, AmoCRMChatsMixin):
        add_phone_to_contact_async = AmoCRMChatsMixin.add_phone_to_contact_async

    crm = Client()
    crm.leads, crm.contacts = case[0].leads, case[0].contacts
    case = crm, case[1], case[2]
    before = deepcopy(crm.contacts[71])
    changed = deepcopy(before)
    if mode == "renamed":
        changed["name"] = "Someone else"
    if mode == "other_link":
        changed["_embedded"]["leads"].append({"id": 11})
    if mode == "phone_added":
        changed["custom_fields_values"] = contact(71, "+998907654321")["custom_fields_values"]
    crm.base_url = "https://example.invalid"
    async def get(url_method, url, **kwargs):
        from types import SimpleNamespace
        assert url_method.__name__ == "get"
        if "query" in kwargs["params"]:
            data = {"_embedded": {"leads": [crm.leads[22]]}}
        else:
            data = crm.leads[int(url.rsplit("/", 1)[1])]
        return SimpleNamespace(status_code=200, json=lambda: data)

    crm._authed_request = AsyncMock(side_effect=get)
    crm.get_contact_details_async = AsyncMock(side_effect=[before, changed, changed])
    await held(case, other=True)
    assert all(call.args[0].__name__ == "get" for call in crm._authed_request.await_args_list)
    assert crm.get_contact_details_async.await_count == 2
    assert not case[1].conn.execute("SELECT 1 FROM hunter_keys WHERE claim_owner IS NOT NULL").fetchone()


@pytest.mark.parametrize("peer,shared,name", [(713, 714, ""), (None, 714, "Partner"),
                                              (713, None, "Partner"), (713, None, "")])
@pytest.mark.parametrize("text", ["", "Shared card", PHONE])
async def test_unknown_or_foreign_shared_card_never_defaults_to_self(peer, shared, name, text):
    picks = await ctx.classify_phones_in_context(
        current_text=text, recent_turns=[], sender_id=peer, sender_name="Origin",
        shared_contact=ctx.SharedContactMeta(PHONE, first_name=name, user_id=shared),
    )
    assert not any(i.owner_kind == ctx.OWNER_SELF for i in picks)
