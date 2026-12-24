"""Synthetic Meta events on temporary SQLite. No network or production writes."""
from unittest.mock import AsyncMock, Mock

import pytest

from src.services.core.crm.parallel import duplicates
from src.services.core.instagram import leadgen_quota as quota
from src.services.core.instagram.leadgen_custom_fields import FIELD_META_LEAD_ID
from src.services.core.leads import meta_replay
from src.services.core.leads.hunter import Candidate
from tests.test_amocrm_mcp import FakeResponse, _client
from tests.test_leadgen_quota import EVENT, MID, PHONE, outage as outage, router
from tests.test_leadgen_quota_mirror import _untouched, mirror as mirror


def _deal(value=MID, **kwargs):
    fields = [{"field_id": FIELD_META_LEAD_ID, "values": [{"value": value}]}]
    return {"id": 95, "status_id": 142, "custom_fields_values": fields, **kwargs}


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["contact", "lead", "note", "retry"])
async def test_local_event_on_closed_deal_prevents_new_quota_write(mirror, outage, path):
    await mirror.upsert("leads", _deal(), 1)
    if path == "lead":
        outage.exact = {"id": 47}
    if path in ("note", "retry"):
        outage.active = {"id": 77}
    if path == "retry":
        quota.journal.advance(MID, None, "repeat_retry", None, 77)
    before = quota.journal.receipt(MID)
    for force in (False, True):
        assert not (await router.route_leadgen_event(EVENT, "synthetic", force=force))["ok"]
        _untouched(outage)
        assert quota.journal.receipt(MID) == (before or ("ready", None, None))


@pytest.mark.asyncio
@pytest.mark.parametrize("value", [MID, int(MID), " " + MID + " "])
@pytest.mark.parametrize("attempt", [1, 2])
async def test_even_hunter_retry_cannot_republish_event_from_mirror(mirror, value, attempt):
    await mirror.upsert("leads", _deal(value), 1)
    candidate = Candidate(source="meta_lead_ads", name="Synthetic", phone=PHONE, external_id="leadgen:" + MID)
    writer = Mock(_sql=AsyncMock(return_value=[]), _submit=AsyncMock(), _log=AsyncMock())
    result = await meta_replay.submit_checked(writer, candidate, attempts=attempt,
                                              log=writer._log, send=writer._submit)
    writer._submit.assert_not_awaited()
    assert not result.ok and result.state == "review" and result.error == "event_seen"
    writer._log.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("other", [
    _deal("0" + MID), _deal(MID + "0"), _deal(is_deleted=True),
    _deal(custom_fields_values=[{"field_id": 1, "values": [{"value": MID}]}]),
])
async def test_unrelated_or_deleted_event_cannot_block_fresh_intake(mirror, outage, other):
    await mirror.upsert("leads", other, 1)
    assert (await router.route_leadgen_event(EVENT, "synthetic"))["ok"]
    outage.amo.create_lead_for_contact.assert_called_once()


@pytest.mark.asyncio
async def test_change_during_mirror_check_restarts_both_checks(mirror, outage, monkeypatch):
    original = duplicates.phone_index
    calls = []

    async def inject(*args):
        rows = await original(*args)
        if not calls:
            await mirror.upsert("leads", _deal(), 1)
        calls.append(True)
        return rows

    monkeypatch.setattr(duplicates, "phone_index", inject)
    assert not (await router.route_leadgen_event(EVENT, "synthetic"))["ok"]
    _untouched(outage)


@pytest.mark.asyncio
async def test_verified_remote_recovery_still_works_when_local_copy_matches(mirror, outage):
    lead = _deal(_embedded={"contacts": [{"id": 47}]})
    await mirror.upsert("leads", lead, 1)
    outage.deals.append(lead)
    result = await router.route_leadgen_event(EVENT, "synthetic")
    assert result["ok"] and result["lead_id"] == 95
    outage.amo.create_lead_for_contact.assert_not_called()
    outage.amo.create_contact.assert_not_called()
    outage.amo.add_lead_note.assert_not_called()


def _response(body):
    response = FakeResponse(200)
    response._payload = body
    return response


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid", [
    None, False, [], {}, {"_embedded": {"leads": []}, "_links": {"next": {"href": "next"}}},
    {"_embedded": {"leads": [{"id": 31}]}, "_links": {"next": {}}},
    {"_embedded": {"leads": [{"id": 31}]}, "_links": {"next": False}},
    {"_page": 3, "_embedded": {"leads": [{"id": 31}]}},
])
async def test_unknown_search_result_cannot_be_taken_as_no_duplicate(invalid):
    client, _, _ = _client([_response(invalid), _response({"_embedded": {"leads": []}})])
    with pytest.raises(quota.Unconfirmed):
        await quota._find(client, MID)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["leads", "notes"])
async def test_incomplete_continuation_is_not_success(kind):
    route = "/api/v4/leads" if kind == "leads" else "/api/v4/leads/47/notes"
    first = {"_embedded": {kind: [{"id": 34}]}, "_links": {"next": {"href": "next"}}}
    client, _, _ = _client([_response(first), _response({"_embedded": {kind: []}})])
    with pytest.raises(quota.Unconfirmed):
        [item async for item in quota._pages(client, route, {})]


@pytest.mark.asyncio
async def test_valid_no_content_and_paginated_exact_event():
    client, _, _ = _client([FakeResponse(204)])
    assert await quota._find(client, MID) is None
    first = {"_embedded": {"leads": [{"id": 34}]}, "_links": {"next": {"href": "next"}}}
    client, _, _ = _client([_response(first), _response({"_page": 2, "_embedded": {"leads": [_deal()]}})])
    assert await quota._find(client, MID) == 95


@pytest.mark.asyncio
@pytest.mark.parametrize("value", [int(MID), " " + MID + " "])
async def test_remote_event_recovery_precedes_local_propagation(mirror, outage, value):
    outage.deals.append(_deal(value, _embedded={"contacts": [{"id": 47}]}))
    result = await router.route_leadgen_event(EVENT, "synthetic")
    assert result["ok"] and result["lead_id"] == 95
    outage.amo.create_contact.assert_not_called()
    outage.amo.create_lead_for_contact.assert_not_called()
    outage.amo.add_lead_note.assert_not_called()


@pytest.mark.asyncio
async def test_local_event_scan_must_be_complete(mirror, outage, monkeypatch):
    original = mirror.sql

    async def truncate(query, params=None):
        if "WITH wanted AS" in query:
            return []
        return await original(query, params)

    monkeypatch.setattr(mirror, "sql", truncate)
    assert not (await router.route_leadgen_event(EVENT, "synthetic"))["ok"]
    _untouched(outage)


@pytest.mark.asyncio
async def test_event_observed_after_contact_creation_prevents_deal_write(mirror, outage, monkeypatch):
    original = quota._verify_contact

    async def update(*args):
        await original(*args)
        await mirror.upsert("leads", _deal(), 1)

    monkeypatch.setattr(quota, "_verify_contact", update)
    assert not (await router.route_leadgen_event(EVENT, "synthetic"))["ok"]
    outage.amo.create_contact.assert_called_once()
    outage.amo.create_lead_for_contact.assert_not_called()
    outage.amo.add_lead_note.assert_not_called()
    assert quota.journal.receipt(MID) == ("contact_ok", 47, None)
    outage.tg.assert_not_called()
    outage.sheets.assert_not_called()
