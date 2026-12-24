"""Synthetic identity histories. No production reads, notes or assignments."""
from dataclasses import replace
from unittest.mock import AsyncMock

import pytest

from src.services.core.leads import hunter, meta_replay
from tests.test_hunter_claims import pair as pair

pytestmark = pytest.mark.asyncio

EVENT = hunter.Candidate(hunter.INSTAGRAM, "Synthetic", phone="901234567", external_id="ig:500")
PHONE, SENDER = hunter.identity_keys(EVENT)
USERNAME = "user:synthetic"


async def bind(writer, bindings):
    for key, lead_id in bindings:
        await writer._bind([key], lead_id)


async def held(pair, candidate):
    writer, _, api = pair
    query = "SELECT key,lead_id FROM hunter_keys WHERE lead_id IS NOT NULL ORDER BY key"
    before = await writer._sql(query)
    result = await writer.submit(candidate)
    assert (result.ok, result.state, result.error, result.lead_id) == (False, "review", "identity_conflict", None)
    assert not api.notes and not api.ensured and not api.standalone
    writer._assign.assert_not_awaited()
    assert await writer._sql(query) == before
    assert not await writer._sql("SELECT 1 FROM hunter_keys WHERE claim_owner IS NOT NULL")
    assert not await meta_replay.pending_rows(writer, 9999999999, 8)
    assert await writer._sql("SELECT state, lead_id FROM hunter_candidates ORDER BY id DESC LIMIT 1") == [
        {"state": "review", "lead_id": None}
    ]


@pytest.mark.parametrize("source", [hunter.INSTAGRAM, hunter.TELEGRAM_DM, "site", "meta_lead_ads"])
@pytest.mark.parametrize("newest", [PHONE, SENDER, None])
async def test_conflicting_active_keys_never_follow_most_recent_or_first(pair, source, newest):
    writer, _, api = pair
    event = replace(EVENT, source=source, external_id={
        hunter.TELEGRAM_DM: "tg:500", "meta_lead_ads": "leadgen:500",
    }.get(source, EVENT.external_id))
    phone, sender = hunter.identity_keys(event)
    await bind(writer, [(phone, 31), (sender, 32)])
    await writer._sql("UPDATE hunter_keys SET updated_at=1")
    if newest:
        await writer._sql("UPDATE hunter_keys SET updated_at=2 WHERE key=?", [phone if newest == PHONE else sender])
    api.active_by_phone["+998901234567"] = {"id": 32 if newest == SENDER else 31}
    await held(pair, event)


async def test_username_sender_conflict_without_phone(pair):
    writer, _, _ = pair
    await bind(writer, [(USERNAME, 41), (SENDER, 42)])
    await held(pair, replace(EVENT, phone=None, username="Synthetic"))


@pytest.mark.parametrize("invalid", [None, {"id": 89, "status_id": 142}, {"id": 32, "status_id": "143"},
                                    {"id": 32, "status_id": 142, "is_deleted": True}, "timeout"])
async def test_unknown_competing_binding_is_not_closed_history(pair, invalid):
    writer, _, api = pair
    await bind(writer, [(PHONE, 31), (SENDER, 32)])
    api.active_by_phone["+998901234567"] = {"id": 31}

    async def lookup(lead_id):
        if lead_id == 31:
            return {"id": 31, "status_id": 12}
        if invalid == "timeout":
            raise TimeoutError("synthetic")
        return invalid

    api.get_lead = lookup
    await held(pair, EVENT)


@pytest.mark.parametrize("closed", [142, 143])
async def test_only_verified_closed_history_is_ignored(pair, closed):
    writer, _, api = pair
    await bind(writer, [(PHONE, 31), (SENDER, 32), (USERNAME, 32)])
    api.lead_status[31] = closed
    api.active_by_phone["+998901234567"] = {"id": 32}
    api.get_lead = AsyncMock(wraps=api.get_lead)
    result = await writer.submit(replace(EVENT, username="Synthetic"))
    assert result.ok and result.lead_id == 32 and result.state == hunter.DUPLICATE
    assert sorted(c.args[0] for c in api.get_lead.await_args_list) == [31, 32]
    assert len(api.notes) == 1 and not api.ensured


async def test_all_closed_history_can_resolve_to_current_live_deal(pair):
    writer, _, api = pair
    await bind(writer, [(PHONE, 31), (SENDER, 32)])
    api.lead_status.update({31: 143, 32: 142})
    api.active_by_phone["+998901234567"] = {"id": 33}
    result = await writer.submit(EVENT)
    assert result.ok and result.lead_id == 33 and len(api.notes) == 1 and not api.ensured


async def test_closed_history_does_not_override_sender_requirement(pair):
    writer, _, api = pair
    await bind(writer, [(PHONE, 31), (SENDER, 32)])
    api.lead_status[32] = 143
    api.active_by_phone["+998901234567"] = {"id": 31}
    result = await writer.submit(replace(EVENT, require_sender_match=True))
    assert not result.ok and result.error == "unverified_sender" and result.lead_id is None
    assert not api.notes and not api.ensured


@pytest.mark.parametrize("failure", ["missing", "network", "malformed", "note_failed", "dm_missing"])
async def test_username_cannot_disappear_on_retry(pair, failure):
    writer, _, api = pair
    await writer._bind([USERNAME], 73)
    event = replace(EVENT, username="@synthetic")
    if failure in ("missing", "dm_missing"):
        api.lead_status[73] = None
        if failure == "dm_missing":
            event = replace(event, source=hunter.TELEGRAM_DM, external_id="tg:500")
            api.active_by_phone["+998901234567"] = {"id": 84}
    elif failure == "network":
        api.get_lead = AsyncMock(side_effect=TimeoutError("synthetic"))
    elif failure == "malformed":
        api.get_lead = AsyncMock(return_value={"id": 99, "status_id": 142})
    else:
        api.active_by_phone["+998901234567"] = {"id": 73}
        api.note_ok = False
    result = await writer.submit(event)
    assert not result.ok and result.state == "review" and result.lead_id is None
    assert await writer._known_lead([USERNAME]) == 73
    await writer._sql("UPDATE hunter_candidates SET changed_at=0")
    api.active_by_phone["+998901234567"] = {"id": 84}
    api.note_ok = True
    assert (await writer.retry_pending())["retried"] == 0
    assert len(api.notes) == int(failure == "note_failed")
    assert not api.ensured and not api.standalone
