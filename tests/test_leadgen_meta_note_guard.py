"""Synthetic events only. A note can block a write but cannot confirm it."""
import json
from unittest.mock import AsyncMock, Mock

import pytest

from src.services.core.leads import meta_replay
from src.services.core.leads.hunter import Candidate
from tests.test_leadgen_quota import EVENT, MID, PHONE, outage as outage, router
from tests.test_leadgen_quota_mirror import _untouched, mirror as mirror
from tests.test_parallel_crm_delivery_notes import HEADER


async def marker(mirror, status=142, *, key=MID, deleted=False, deleted_note=False, text=None):
    await mirror.upsert("leads", {"id": 31, "status_id": status, "is_deleted": deleted}, 1)
    await mirror.upsert("notes", {"id": 41, "entity_id": 31, "note_type": "common",
                        "is_deleted": deleted_note,
                        "params": {"text": text or f"Intro\r\n{HEADER}\r\nLeadgen ID: {key}\r\nSynthetic"}}, 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [142, 143, 12])
async def test_note_alone_blocks_new_writes_without_confirming_delivery(mirror, outage, status):
    await marker(mirror, status)
    for force in [False, True]:
        assert not (await router.route_leadgen_event(EVENT, "synthetic", force=force))["ok"]
        _untouched(outage)


@pytest.mark.asyncio
@pytest.mark.parametrize("attempt", [1, 2])
async def test_hunter_cannot_republish_event_seen_only_in_formatted_note(mirror, attempt):
    await marker(mirror)
    event = Candidate(source="meta_lead_ads", name="Synthetic", phone=PHONE, external_id="leadgen:" + MID)
    writer = Mock(_sql=AsyncMock(return_value=[]), _submit=AsyncMock(), _log=AsyncMock())
    result = await meta_replay.submit_checked(writer, event, attempts=attempt,
                                              log=writer._log, send=writer._submit)
    writer._submit.assert_not_awaited()
    assert not result.ok and result.state == "review" and result.error == "event_seen"
    writer._log.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("changes", [
    {"key": MID + "0"}, {"key": "0" + MID}, {"text": "Leadgen ID: " + MID},
    {"deleted": True}, {"deleted_note": True}, {"key": MID + " extra"},
])
async def test_unrelated_note_is_not_a_positive_match(mirror, outage, changes):
    await marker(mirror, **changes)
    assert (await router.route_leadgen_event(EVENT, "synthetic"))["ok"]
    outage.amo.create_lead_for_contact.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("parent", ["31", True, 31.0, None, 999])
async def test_broken_note_parent_does_not_authorize_a_second_write(mirror, outage, parent):
    await marker(mirror)
    await mirror.sql(
        "UPDATE parallel_crm_entities SET payload=json_set(payload,'$.entity_id',json(?)) WHERE kind='notes'",
        [json.dumps(parent)],
    )
    assert not (await router.route_leadgen_event(EVENT, "synthetic"))["ok"]
    _untouched(outage)


@pytest.mark.asyncio
async def test_invalid_deletion_flag_does_not_clear_a_note_hold(mirror, outage):
    await marker(mirror, deleted_note="true")
    assert not (await router.route_leadgen_event(EVENT, "synthetic"))["ok"]
    _untouched(outage)


@pytest.mark.asyncio
async def test_partial_note_projection_cannot_authorize_new_write(mirror, outage, monkeypatch):
    await marker(mirror)
    original = mirror.sql

    async def missing(query, params=None):
        if "kind='notes'" in query:
            return []
        return await original(query, params)

    monkeypatch.setattr(mirror, "sql", missing)
    assert not (await router.route_leadgen_event(EVENT, "synthetic"))["ok"]
    _untouched(outage)
