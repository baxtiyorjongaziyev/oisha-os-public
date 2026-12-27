"""Synthetic forms and an isolated in-memory CRM writer. No external calls."""
from dataclasses import replace
from unittest.mock import AsyncMock

import pytest

from src.services.core.instagram.leadgen_custom_fields import (
    FIELD_BRAND_NAME,
    extract_lead_custom_fields,
)
from src.services.core.leads import hunter, meta_replay
from tests.test_hunter_writer import FakeAmo, MemPool


@pytest.fixture
def case(monkeypatch):
    monkeypatch.setenv("LEAD_ASSIGNMENT_ENABLED", "0")
    monkeypatch.setattr(hunter, "is_quiet_hours", lambda: False)
    amo, pool = FakeAmo(), MemPool()
    current = hunter.Candidate(source="meta_lead_ads", name="Synthetic", phone="901234567",
                               external_id="leadgen:701", note="Synthetic response",
                               custom_fields=extract_lead_custom_fields({}, "701"))
    brand = {"field_id": FIELD_BRAND_NAME, "values": [{"value": "Synthetic brand"}]}
    original = replace(current, custom_fields=[*current.custom_fields, brand])
    return amo, pool, hunter.HunterWriter(amo, pool), original, current


@pytest.mark.asyncio
async def test_removed_brand_reuses_unique_confirmed_send_without_crm_writes(case, monkeypatch):
    amo, pool, writer, original, current = case
    first = await writer.submit(original)
    assert first.ok and first.state == hunter.SENT
    check = AsyncMock(return_value="event_seen")
    monkeypatch.setattr(meta_replay, "_phone_check", check)
    result = await writer.submit(current)
    assert result.ok and result.replayed and result.lead_id == first.lead_id
    assert len(amo.ensured) == 1 and not amo.notes
    assert len(await pool.execute("SELECT id FROM hunter_candidates")) == 1
    check.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["duplicate", "conflict", "other_event"])
async def test_never_reissue_attribution_for_existing_or_conflicting_deals(case, monkeypatch, state):
    amo, pool, writer, original, current = case
    first = await writer.submit(original)
    if state == "duplicate":
        await pool.execute("UPDATE hunter_candidates SET state='duplicate'")
    else:
        extra = replace(original, external_id="leadgen:702") if state == "other_event" else original
        lid = first.lead_id if state == "other_event" else first.lead_id + 1
        await writer._log(extra, "test", extra.name, hunter.normalize_phone(extra.phone),
                          hunter.SENT, lid, None, "2026-12-21")
    monkeypatch.setattr(meta_replay, "_phone_check", AsyncMock(return_value=None))
    for attempt in (1, 2):
        result = await writer._submit(current, attempts=attempt)
        assert not result.ok and result.state == "review"
    assert len(amo.ensured) == 1 and not amo.notes


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["phone", "name", "note", "meta", "source", "add_brand",
                                    "replace_brand", "review", "pending", "blank", "other_field"])
async def test_never_relax_identity_corrections_or_holds(case, change):
    _, pool, writer, original, current = case
    if change == "add_brand":
        original, current = current, original
    elif change == "other_field":
        original.custom_fields[-1]["field_id"] = 123
    elif change == "blank":
        original.custom_fields[-1]["values"][0]["value"] = ""
    await writer.submit(original)
    if change in ("review", "pending"):
        await pool.execute("UPDATE hunter_candidates SET state=?,error='event_seen'", [change])
    elif change in ("phone", "name", "note"):
        current = replace(current, **{change: "901234568" if change == "phone" else "Edited"})
    elif change == "meta":
        current = replace(current, custom_fields=extract_lead_custom_fields({}, "702"))
    elif change == "source":
        current = replace(current, custom_fields=current.custom_fields[1:])
    elif change == "replace_brand":
        current = replace(current, custom_fields=[*current.custom_fields,
                          {"field_id": FIELD_BRAND_NAME, "values": [{"value": "Edited"}]}])
    assert await meta_replay.prior_result(writer, current) is None
