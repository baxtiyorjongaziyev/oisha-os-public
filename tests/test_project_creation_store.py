"""Synthetic Airtable transport for idempotent project creation."""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from src.services.core.finance import price_store as ps
from src.services.core.finance import project_creation_store as store
from src.services.core.finance.project_intake import Draft

TX = "recAAAAAAAAAAAAAA"
PROJECT = "recBBBBBBBBBBBBBB"
SELLER = "recCCCCCCCCCCCCCC"
OTHER = "recDDDDDDDDDDDDDD"
DRAFT = Draft("Namuna", "Logo", SELLER)
FIELDS = {ps.NAME: DRAFT.title, ps.SERVICES: ["Logo"], ps.SELLER: [SELLER], ps.TXS: [TX]}


def card(rid=PROJECT, **changes):
    return {"id": rid, "fields": {**FIELDS, **changes}}


class Claims:
    def __init__(self):
        self.seen = set()

    async def claim_job_run(self, key, slot):
        if (key, slot) in self.seen:
            return False
        self.seen.add((key, slot))
        return True

    async def release_job_run(self, key, slot):
        self.seen.remove((key, slot))


@pytest.fixture
def ctx(monkeypatch):
    state = SimpleNamespace(
        db=Claims(), still_open=AsyncMock(return_value=True), sent=[],
        code=200, body={"id": PROJECT}, catalogue=AsyncMock(side_effect=[[], [], [card()]]),
    )
    monkeypatch.setattr(store.price_store, "catalogue", state.catalogue)
    monkeypatch.setattr(store, "airtable_request_headers", dict)
    monkeypatch.setattr(store, "settings", SimpleNamespace(AIRTABLE_BASE_ID="synthetic"))

    def post(request):
        assert request.method == "POST"
        assert request.url.path == f"/v0/synthetic/{store.pr.PROJ_TABLE}"
        state.sent.append(json.loads(request.content))
        if state.code == "timeout":
            raise httpx.ReadTimeout("uncertain")
        return httpx.Response(state.code, json=state.body)

    client = httpx.AsyncClient
    monkeypatch.setattr(store.httpx, "AsyncClient", lambda **kw: client(transport=httpx.MockTransport(post)))
    return state


async def ensure(ctx, tx=TX, draft=DRAFT):
    return await store.ensure_project(draft, tx, ctx.db, ctx.still_open)


@pytest.mark.asyncio
async def test_single_create_with_only_identity_and_income_link(ctx):
    assert await ensure(ctx) == card()
    assert ctx.sent == [{"fields": FIELDS}]
    ctx.still_open.assert_awaited_once_with()
    assert ctx.catalogue.await_count == 3
    assert len(ctx.db.seen) == 2
    assert "Namuna" not in str(ctx.db.seen)


@pytest.mark.asyncio
@pytest.mark.parametrize("appeared", [False, True])
async def test_existing_card_is_reused_before_or_during_claim(ctx, appeared):
    existing = card(**{ps.TXS: [OTHER]})
    ctx.catalogue.side_effect = [[], [existing]] if appeared else [[existing]]
    assert await ensure(ctx) == existing
    assert not ctx.sent and not ctx.db.seen


@pytest.mark.asyncio
async def test_ambiguous_catalogue_or_another_backlink_prevents_create(ctx):
    ctx.catalogue.side_effect = [
        [{"id": OTHER}],
        [card(), card(OTHER)],
        [card(**{ps.NAME: "Different — Logo"})],
    ]
    assert await ensure(ctx) is None
    assert await ensure(ctx) is None
    assert await ensure(ctx) is None
    assert not ctx.sent and not ctx.db.seen


@pytest.mark.asyncio
async def test_race_during_reservation_rechecks_competing_project(ctx):
    ctx.catalogue.side_effect = [[], [card(OTHER, **{ps.NAME: "Different — Logo"})]]
    assert await ensure(ctx) is None
    assert not ctx.sent and not ctx.db.seen
    ctx.still_open.assert_not_awaited()


@pytest.mark.asyncio
async def test_income_change_or_failure_before_send_leaves_no_claim(ctx):
    ctx.catalogue.side_effect = [[], [], [], []]
    ctx.still_open.side_effect = [False, RuntimeError("unavailable")]
    assert await ensure(ctx) is None
    with pytest.raises(RuntimeError, match="unavailable"):
        await ensure(ctx)
    assert not ctx.sent and not ctx.db.seen


@pytest.mark.asyncio
@pytest.mark.parametrize("code", ["timeout", 500, 503])
async def test_reconciles_uncertain_delivery_by_verified_backlink(ctx, code):
    ctx.code = code
    assert await ensure(ctx) == card()
    assert len(ctx.sent) == 1 and ctx.db.seen


@pytest.mark.asyncio
async def test_timeout_and_delayed_visibility_never_post_twice_even_across_payments(ctx):
    ctx.code = "timeout"
    ctx.catalogue.side_effect = [[], [], [], [], [], [], [card()]]
    assert await ensure(ctx) is None
    assert await ensure(ctx, tx=OTHER) is None
    assert await ensure(ctx) == card()
    assert len(ctx.sent) == 1 and ctx.db.seen


@pytest.mark.asyncio
async def test_uncertain_payment_cannot_create_under_a_different_title(ctx):
    ctx.code = "timeout"
    ctx.catalogue.side_effect = [[], [], [], [], []]
    assert await ensure(ctx) is None
    assert await ensure(ctx, draft=Draft("Other", "Patent", SELLER)) is None
    assert len(ctx.sent) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("code", [400, 422, 429])
async def test_definite_rejection_can_be_retried_after_recheck(ctx, code):
    ctx.code = code
    ctx.catalogue.side_effect = [[], [], [], [], [card()]]
    assert await ensure(ctx) is None
    assert not ctx.db.seen
    ctx.code = 201
    assert await ensure(ctx) == card()
    assert len(ctx.sent) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("rows", [
    [], [card(OTHER)], [card(**{ps.TXS: [OTHER]})], [card(**{ps.SELLER: [OTHER]})],
    [card(**{ps.SERVICES: ["Patent"]})], [card(), card(OTHER)], [card(**{ps.NAME: "Different"})],
])
async def test_mismatched_or_unverifiable_readback_never_reports_success(ctx, rows):
    ctx.catalogue.side_effect = [[], [], rows]
    assert await ensure(ctx) is None
    assert len(ctx.sent) == 1 and ctx.db.seen


@pytest.mark.asyncio
async def test_bad_record_ids_never_reach_airtable(ctx):
    assert await ensure(ctx, tx="bad") is None
    assert await ensure(ctx, draft=Draft("Namuna", "Logo", "bad")) is None
    ctx.catalogue.assert_not_awaited()
    assert not ctx.sent and not ctx.db.seen
