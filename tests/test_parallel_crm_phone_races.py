"""Only isolated mirror files and synthetic API clients, without real credentials or writes."""
import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from src.api.crm import phone_check as crm_phone_check
from src.api.crm import lead_create as crm_lead_create
from src.services.core.crm.parallel import duplicates
from src.services.core.crm.seller_field import seller_field_payload
from src.services.core.leads import meta_replay
from tests.test_parallel_crm_phone_aliases import (
    ALPHA, BASE, BODY, CREATES, PHONE, _add, _check, panel as panel,
)

CHECK = BASE + "/phone-check"
OVERLAPS = BASE + "/overlaps"


def _request(panel, path, *, confirm=False):
    panel.who[0] = ALPHA
    if path == OVERLAPS:
        return panel.client.get(path)
    return panel.client.post(path, json={**BODY, "confirm_separate": confirm})


def _assert_uncertain(reply, path):
    if path == CHECK:
        assert reply.status_code == 200 and reply.json() == {"matched": None}
    elif path == OVERLAPS:
        assert reply.status_code == 503
    else:
        assert reply.status_code == 409
    assert "lead_id" not in reply.text and "101" not in reply.text and PHONE not in reply.text


def _remap(monkeypatch):
    monkeypatch.setenv("OISHA_CRM_SELLER_ENUM_MAP_JSON", json.dumps({"alpha": 21, "beta": 11}))


def _lead(seller):
    return {"id": 99, "pipeline_id": crm_lead_create.SALES_PIPELINE_ID,
            "custom_fields_values": seller_field_payload(seller)}


@pytest.mark.parametrize("path", [CHECK, OVERLAPS, *CREATES])
@pytest.mark.parametrize("change", ["move", "sync", "cursor", "contact"])
def test_discard_changed_phone_set_even_if_timestamps_are_equal(panel, path, change, monkeypatch):
    if path in (CHECK, OVERLAPS):
        _add(panel, 1, 10, PHONE)
        _add(panel, 2, 10, PHONE)
    else:
        _add(panel, 1, 11, PHONE)
    real_scan = duplicates.phone_snapshot

    async def changing(store, scope):
        result = await real_scan(store, scope)
        if change == "sync":
            assert await store.lease("synthetic")
        elif change == "cursor":
            await store.set_meta("cursor_leads", panel.now - 1)
        elif change == "contact":
            await store.upsert("contacts", {"id": 1}, panel.now)
        else:
            lead = await store.get("leads", 101)
            target = 11 if path in (CHECK, OVERLAPS) else 10
            lead["custom_fields_values"] = seller_field_payload(target)
            await store.upsert("leads", lead, panel.now)
        return result

    monkeypatch.setattr(duplicates, "phone_snapshot", changing)
    _assert_uncertain(_request(panel, path), path)
    panel.writer.create_lead.assert_not_awaited()


@pytest.mark.parametrize("expired", [False, True])
def test_unfinished_sync_cannot_claim_absence_or_publish_a_meta_lead(panel, expired, monkeypatch):
    assert asyncio.run(panel.store.lease("synthetic"))
    if expired:
        asyncio.run(panel.store.sql("UPDATE parallel_crm_lease SET expires=1"))
    scan = AsyncMock(wraps=duplicates.phone_snapshot)
    monkeypatch.setattr(duplicates, "phone_snapshot", scan)
    for path in (CHECK, OVERLAPS, *CREATES):
        _assert_uncertain(_request(panel, path), path)
    assert asyncio.run(meta_replay._phone_check(PHONE)) == "phone_check_failed"
    scan.assert_not_awaited()
    panel.writer.create_lead.assert_not_awaited()
    asyncio.run(panel.store.release("synthetic"))
    assert _check(panel, ALPHA, PHONE)["matched"] is False


@pytest.mark.parametrize("path", [CHECK, OVERLAPS, *CREATES])
def test_scope_change_while_reading_discards_ids_and_conditional_warning(panel, path, monkeypatch):
    _add(panel, 1, 10, PHONE)
    _add(panel, 2, 10, PHONE)
    scan = duplicates.phone_snapshot

    async def changing(store, scope):
        data = await scan(store, scope)
        _remap(monkeypatch)
        return data

    monkeypatch.setattr(duplicates, "phone_snapshot", changing)
    response = _request(panel, path)
    assert response.status_code == 403
    assert not any(value in response.text for value in ("lead_id", "101", "102", PHONE, "matched"))
    panel.writer.create_lead.assert_not_awaited()


@pytest.mark.parametrize("path", [CHECK, *CREATES])
def test_website_lookup_cannot_outlive_seller_access(panel, path, monkeypatch):
    async def change(*args):
        _remap(monkeypatch)
        return False

    monkeypatch.setattr(crm_phone_check, "website_match", change)
    assert _request(panel, path).status_code == 403
    panel.writer.create_lead.assert_not_awaited()


@pytest.mark.parametrize("path", CREATES)
def test_confirming_a_separate_contact_cannot_bypass_remapping(panel, path, monkeypatch):
    async def change(*args):
        _remap(monkeypatch)
        return {}

    monkeypatch.setattr(panel.store, "meta", change)
    assert _request(panel, path, confirm=True).status_code == 403
    panel.writer.create_lead.assert_not_awaited()


@pytest.mark.parametrize("event", ["during_create", "during_read", "during_note", "transferred"])
def test_inflight_seller_change_after_publishing_does_not_expose_lead_or_retry(panel, event, monkeypatch):
    async def create(**kwargs):
        if event == "during_create":
            _remap(monkeypatch)
        return 99

    async def read(_):
        if event == "during_read":
            _remap(monkeypatch)
        if event == "transferred" and panel.writer.add_lead_note.called:
            return _lead(11)
        return _lead(10)

    def note(*args):
        if event == "during_note":
            _remap(monkeypatch)
        return True

    panel.writer.create_lead.side_effect = create
    panel.writer.get_lead = AsyncMock(side_effect=read)
    panel.writer.add_lead_note.side_effect = note
    response = _request(panel, CREATES[0])
    assert response.status_code in (403, 404, 409)
    assert "lead_id" not in response.text and "99" not in response.text
    assert "tekshiring" in response.json()["detail"]
    assert panel.writer.add_lead_note.call_count == int(event in ("during_note", "transferred"))
    panel.writer.create_lead.assert_awaited_once()


@pytest.mark.parametrize("path", [CHECK, OVERLAPS, *CREATES])
@pytest.mark.parametrize("lost", ["all", "last"])
def test_truncated_phone_scan_never_counts_as_a_clean_result(panel, path, lost, monkeypatch):
    _add(panel, 1, 10, PHONE)
    read = panel.store.sql

    async def short_result(sql, params=None):
        rows = await read(sql, params)
        if "AS phone" in sql and "visible" in sql:
            return [] if lost == "all" else rows[:-1]
        return rows

    monkeypatch.setattr(panel.store, "sql", short_result)
    _assert_uncertain(_request(panel, path), path)
    panel.writer.create_lead.assert_not_awaited()


def test_revoked_website_match_not_visible_after_final_mirror_read(panel, monkeypatch):
    from src.services.core.crm.parallel import phone_guard
    from src.services.core.leads import callback_assignments as assignments, callback_receipts as receipts

    receipts.receive("Synthetic", PHONE, {}, local_only=True)

    def assign(seller):
        row = receipts.review()["items"][0]
        assignments.change(row["id"], row["version"], row["stamp"], seller, "owner")

    assign("a" * 64)
    assert _check(panel, ALPHA, PHONE)["website_match"]
    read = phone_guard.checkpoint
    calls = []

    async def revoke(store):
        calls.append(1)
        if len(calls) == 2:
            assign(None)
        return await read(store)

    monkeypatch.setattr(phone_guard, "checkpoint", revoke)
    result = _check(panel, ALPHA, PHONE)
    assert len(calls) >= 2 and "website_match" not in result and "warning" not in result
    assert result["matched"] is None


def test_revision_survives_reinitialization_and_skip_unrelated_or_identical_rows(panel):
    from src.services.core.crm.parallel import phone_guard

    async def exercise(store):
        before = await phone_guard.checkpoint(store)
        assert before is not None
        await store.upsert("tasks", {"id": 1}, panel.now)
        assert await phone_guard.checkpoint(store) == before
        rows = [{"id": 1}, {"id": 2}]
        await store.upsert_many("contacts", rows, panel.now)
        after = await phone_guard.checkpoint(store)
        assert after["phone_revision"] > before["phone_revision"]
        await store.init()
        await store.upsert_many("contacts", rows, panel.now + 1)
        assert await phone_guard.checkpoint(store) == after
        await store.sql("DELETE FROM parallel_crm_entities WHERE kind='contacts' AND id=2")
        removed = await phone_guard.checkpoint(store)
        assert removed["phone_revision"] > after["phone_revision"]
        await store.sql("DELETE FROM parallel_crm_meta WHERE key='phone_revision'")
        assert await phone_guard.checkpoint(store) is None

    asyncio.run(exercise(panel.store))
