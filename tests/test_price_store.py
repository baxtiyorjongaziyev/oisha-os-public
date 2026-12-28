"""Synthetic catalogue and receipts; no network or production credentials."""
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from src.services.core.finance import price_store as ps

RID = "recAAAAAAAAAAAAAA"
TX = "recBBBBBBBBBBBBBB"
OTHER = "recCCCCCCCCCCCCCC"
ROW = {
    "id": RID, "createdTime": "2025-01-02T21:00:00Z",
    "fields": {ps.NAME: "Namuna — Logo", ps.CODE: "PRJ-999", ps.SERVICES: ["Logo"], ps.TXS: [TX]},
}


def project(fields):
    return {**ROW, "fields": {**ROW["fields"], **fields}}


def receipt(**kwargs):
    fields = {"Kurs": 12345.25, "Turi": "Kirim", "Loyiha": [RID], "Sana": "2025-01-05", "Valyuta": "USD"}
    return {"id": TX, "fields": {**fields, **kwargs}}


@pytest.fixture
def env(monkeypatch):
    row = deepcopy(ROW)
    ledger = AsyncMock(return_value=[receipt()])
    official = Mock(return_value=12340.5)
    monkeypatch.setattr(ps.pr, "_airtable_list", ledger)
    monkeypatch.setattr(ps.cbu_exchange_rate, "usd_rate_on", official)
    monkeypatch.setattr(ps, "airtable_request_headers", dict)
    monkeypatch.setattr(ps, "settings", SimpleNamespace(AIRTABLE_BASE_ID="synthetic"))
    writes = []

    def serve(request):
        assert request.url.path.endswith(f"/{ps.pr.PROJ_TABLE}/{RID}")
        if request.method == "PATCH":
            import json

            writes.append(json.loads(request.content))
            row["fields"].update(writes[-1]["fields"])
        else:
            assert request.method == "GET" and request.url.params["returnFieldsByFieldId"] == "true"
        return httpx.Response(200, json=row)

    client = httpx.AsyncClient(transport=httpx.MockTransport(serve))
    monkeypatch.setattr(ps.httpx, "AsyncClient", lambda **kwargs: client)
    return SimpleNamespace(row=row, ledger=ledger, official=official, writes=writes)


@pytest.mark.asyncio
async def test_catalogue_does_not_filter_out_duplicate_priced_titles(env):
    env.ledger.return_value = [ROW, {**project({ps.PRICE: 100}), "id": OTHER}]
    assert await ps.catalogue() == env.ledger.return_value
    table, fields = env.ledger.await_args.args
    assert table == ps.pr.PROJ_TABLE
    assert all(key == "fields[]" for key, _ in fields)


@pytest.mark.parametrize("fields", [
    {ps.NAME: " "}, {ps.CODE: ""}, {ps.PRICE: 0}, {ps.PRICE: 200},
    {ps.STAGE: "Vaqtinchalik toʻxtatilgan"}, {ps.STAGE: "To‘xtatilgan"},
    {ps.STAGE: "Bekor qilingan"}, {ps.STAGE: "Yakunlangan"}, {ps.STAGE: "Feedback olindi"},
])
def test_ineligible_project(fields):
    assert not ps.eligible(project(fields))
    assert not ps.eligible({**ROW, "id": "bad"})
    assert ps.eligible(ROW)


def test_snapshot_holds_identity_and_terms_but_not_receipts():
    assert ps.snapshot(ROW) == ps.snapshot(project({ps.TXS: [OTHER]}))
    for field in (ps.NAME, ps.CODE, ps.SELLER, ps.SERVICES, ps.STAGE, ps.START, ps.PRICE, ps.RATE, ps.CURRENCY):
        assert ps.snapshot(ROW) != ps.snapshot(project({field: "changed"}))


@pytest.mark.asyncio
async def test_successful_readback_and_earliest_linked_rate(env):
    env.row["fields"][ps.TXS].append(OTHER)
    env.ledger.return_value = [receipt(), {**receipt(Sana="2025-01-04", Kurs=12344.12), "id": OTHER}]
    assert await ps.apply_price(RID, ps.snapshot(ROW), 210, "USD") == "saved"
    assert env.writes == [{"fields": {ps.PRICE: 210, ps.RATE: 12344.12, ps.CURRENCY: "USD"}}]
    env.official.assert_not_called()


@pytest.mark.asyncio
async def test_existing_currency_and_rate_never_overwritten(env):
    env.row["fields"].update({ps.CURRENCY: "UZS", ps.RATE: 12345.5})
    assert await ps.apply_price(RID, ps.snapshot(env.row), 600000, "UZS") == "saved"
    assert env.writes == [{"fields": {ps.PRICE: 600000}}]
    env.ledger.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("change,expected", [
    ({ps.CURRENCY: "USD"}, "conflict"), ({ps.RATE: 0}, "conflict"), ({ps.PRICE: 0}, "stale"),
    ({ps.PRICE: 500}, "stale"), ({ps.SELLER: ["new"]}, "stale"),
])
async def test_no_overwrites(env, change, expected):
    env.row["fields"].update(change)
    original = env.row if expected == "conflict" else ROW
    assert await ps.apply_price(RID, ps.snapshot(original), 200000, "UZS") == expected
    assert not env.writes


@pytest.mark.asyncio
@pytest.mark.parametrize("tx", [
    receipt(Loyiha=[OTHER]), receipt(Turi="Chiqim"), receipt(Holat="Bekor qilingan"),
    receipt(Holat={"name": "Bekor qilingan"}),
    receipt(Kurs=0), receipt(Kurs=None), receipt(Valyuta=""), {**receipt(), "id": OTHER},
])
async def test_invalid_receipt_uses_historical_rate_in_local_timezone(env, tx):
    env.ledger.return_value = [tx]
    assert await ps.apply_price(RID, ps.snapshot(ROW), 600000, "UZS") == "saved"
    env.official.assert_called_once_with("2025-01-03")
    assert env.writes[0]["fields"][ps.RATE] == 12340.5


@pytest.mark.asyncio
@pytest.mark.parametrize("official", [None, 12342.7])
async def test_conflicting_first_day_rates_only_use_that_day(env, official):
    env.row["fields"][ps.TXS].append(OTHER)
    env.ledger.return_value = [
        receipt(Turi={"name": "Kirim"}, Valyuta={"name": "USD"}, Holat={"name": "Tasdiqlandi"}),
        {**receipt(Kurs=12341.8), "id": OTHER},
    ]
    env.official.return_value = official
    status = await ps.apply_price(RID, ps.snapshot(ROW), 210, "USD")
    env.official.assert_called_once_with("2025-01-05")
    if official is None:
        assert status == "retry" and not env.writes
    else:
        assert status == "saved" and env.writes[0]["fields"][ps.RATE] == official


def test_malformed_rate_is_never_used():
    for value in (10 ** 1000, float("inf"), float("nan"), False, None, "bad rate"):
        assert not ps._positive(value)


@pytest.mark.asyncio
async def test_unavailable_historical_rate_leaves_card_untouched(env):
    env.row["fields"][ps.START] = "2025-01-01"
    env.ledger.return_value = []
    env.official.return_value = None
    assert await ps.apply_price(RID, ps.snapshot(env.row), 530, "USD") == "retry"
    env.official.assert_called_once_with("2025-01-01")
    assert not env.writes


@pytest.mark.asyncio
async def test_new_price_during_lookup_prevents_patch(env):
    async def edited(*args, **kwargs):
        env.row["fields"][ps.PRICE] = 315
        return [receipt()]

    env.ledger.side_effect = edited
    assert await ps.apply_price(RID, ps.snapshot(ROW), 310, "USD") == "stale"
    assert not env.writes


@pytest.mark.asyncio
async def test_receipt_set_changed_during_rate_lookup_requires_new_scan(env, monkeypatch):
    monkeypatch.setattr(ps, "_read", AsyncMock(side_effect=[ROW, project({ps.TXS: [OTHER]})]))
    assert await ps.apply_price(RID, ps.snapshot(ROW), 500, "USD") == "retry"
    assert not env.writes


@pytest.mark.asyncio
async def test_never_report_success_without_exact_readback(env, monkeypatch):
    other = {**project({ps.PRICE: 300, ps.CURRENCY: "USD", ps.RATE: 12345.25}), "id": OTHER}
    monkeypatch.setattr(ps, "_read", AsyncMock(side_effect=[ROW, ROW, other]))
    assert await ps.apply_price(RID, ps.snapshot(ROW), 300, "USD") == "retry"


@pytest.mark.asyncio
async def test_readback_must_match_exact_rate_including_decimals(env, monkeypatch):
    rounded = project({ps.PRICE: 300, ps.CURRENCY: "USD", ps.RATE: 12345})
    monkeypatch.setattr(ps, "_read", AsyncMock(side_effect=[ROW, ROW, rounded]))
    assert await ps.apply_price(RID, ps.snapshot(ROW), 300, "USD") == "conflict"


@pytest.mark.asyncio
@pytest.mark.parametrize("amount,currency", [(0, "USD"), (True, "USD"), (-1, "UZS"), (15.5, "USD"), (50, "GBP")])
async def test_invalid_terms_never_write(env, amount, currency):
    assert await ps.apply_price(RID, ps.snapshot(ROW), amount, currency) == "conflict"
    assert not env.writes
