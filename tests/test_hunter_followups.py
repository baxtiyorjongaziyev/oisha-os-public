"""Synthetic Instagram follow-ups. No network or production journal."""
import asyncio
from dataclasses import replace

import pytest

from src.services.core.leads import hunter, meta_replay
from tests.test_hunter_claims import pair as pair, pause

pytestmark = pytest.mark.asyncio

INCOMING = hunter.Candidate(
    source=hunter.INSTAGRAM, name="Synthetic", phone="901234567",
    external_id="ig:900", note="Synthetic first",
)
SECOND = replace(INCOMING, note="Synthetic second")


async def overlap(pair, monkeypatch, *events, bound=True):
    left, right, api = pair
    api.active_by_phone["+998901234567"] = {"id": 91}
    if bound:
        await left._bind(hunter.identity_keys(INCOMING), 91)
    entered, resume = pause(monkeypatch, left, "_bind")
    first = asyncio.create_task(left.submit(INCOMING))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        for event in events:
            held = await right.submit(event)
            assert not held.ok and held.lead_id is None
    finally:
        resume.set()
        assert (await first).state == hunter.DUPLICATE
    assert len(api.notes) == 1
    await right._sql("UPDATE hunter_candidates SET changed_at=0")
    return right, api


async def test_only_distinct_same_sender_note_is_retried_once(pair, monkeypatch):
    writer, api = await overlap(pair, monkeypatch, INCOMING, SECOND, SECOND)
    pending = await meta_replay.pending_rows(writer, 1, 10)
    assert [(r["note"], r["attempts"]) for r in pending] == [(SECOND.note, 0)]
    assert (await writer.retry_pending())["sent"] == 1
    assert not (await writer.retry_pending())["retried"]
    assert len(api.notes) == 2 and api.notes[-1][0] == 91 and SECOND.note in api.notes[-1][1]
    assert not api.ensured
    writer._assign.assert_not_awaited()


@pytest.mark.parametrize("change", ["closed", "unknown", "different", "rebound", "absent"])
async def test_queued_append_never_creates_or_follows_reassignment(pair, monkeypatch, change):
    writer, api = await overlap(pair, monkeypatch, SECOND)
    if change == "closed":
        api.lead_status[91] = 142
    elif change == "unknown":
        api.lead_status[91] = None
    elif change == "different":
        api.active_by_phone["+998901234567"] = {"id": 92}
    elif change == "rebound":
        await writer._bind(hunter.identity_keys(SECOND), 92)
        api.active_by_phone["+998901234567"] = {"id": 92}
    else:
        api.active_by_phone.clear()
    assert not (await writer.retry_pending())["sent"]
    assert len(api.notes) == 1 and not api.ensured
    assert await writer._sql("SELECT 1 FROM hunter_candidates WHERE state='review' AND note=?", [SECOND.note])


async def test_other_sender_or_restricted_details_not_queued(pair, monkeypatch):
    writer, api = await overlap(
        pair, monkeypatch, replace(SECOND, external_id="ig:901"),
        replace(SECOND, require_sender_match=True), replace(SECOND, username="synthetic"),
        replace(SECOND, phone="901234568"), replace(SECOND, custom_fields=[{"field_id": 1}]),
    )
    assert not await meta_replay.pending_rows(writer, 1, 10)
    assert not (await writer.retry_pending())["sent"] and len(api.notes) == 1


async def test_newer_confirmed_same_note_suppresses_delayed_retry(pair, monkeypatch):
    writer, api = await overlap(pair, monkeypatch, SECOND)
    assert (await writer.submit(SECOND)).ok
    assert not (await writer.retry_pending())["sent"]
    assert len(api.notes) == 2 and not api.ensured


async def test_retry_busy_keeps_one_original_and_no_spurious_attempt(pair, monkeypatch):
    writer, api = await overlap(pair, monkeypatch, SECOND)
    held = await pair[0]._reserve(hunter.identity_keys(SECOND))
    try:
        assert not (await writer.retry_pending())["sent"]
        assert len(await meta_replay.pending_rows(writer, 1, 10)) == 1
    finally:
        await held.release()
    assert (await writer.retry_pending())["sent"] == 1 and len(api.notes) == 2


async def test_release_between_contention_and_queue_preserves_review(pair, monkeypatch):
    from src.services.core.leads import hunter_followups

    left, right, _ = pair
    held = await left._reserve(hunter.identity_keys(INCOMING), stamp=hunter_followups.stamp(INCOMING))
    original = hunter_followups.enqueue

    async def late(*args):
        await held.release()
        return await original(*args)

    monkeypatch.setattr(hunter_followups, "enqueue", late)
    assert (await right.submit(SECOND)).state == hunter.BUSY
    assert await right._sql("SELECT 1 FROM hunter_candidates WHERE state='review' AND note=?", [SECOND.note])
    assert not await meta_replay.pending_rows(right, 9999999999, 5)


async def test_retry_encounters_stale_post_has_explicit_review(pair, monkeypatch):
    writer, api = await overlap(pair, monkeypatch, SECOND)
    held = await pair[0]._reserve(hunter.identity_keys(SECOND))
    await held.arm()
    await writer._sql("UPDATE hunter_keys SET reserved_at=1")
    assert not (await writer.retry_pending())["sent"]
    assert await writer._sql("SELECT 1 FROM hunter_candidates WHERE state='review' AND note=?", [SECOND.note])
    assert len(api.notes) == 1
