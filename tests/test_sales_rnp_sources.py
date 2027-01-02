"""Synthetic sales, stage events, receipts and messages. No live writes or sends."""
import asyncio
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from src.services.command_center import daily_closing
from src.services.core.crm import sales_rnp as r, sales_rnp_finance as finance, sales_rnp_source as source
from src.services.core.crm.parallel.store import Store
from src.services.core.sales_analytics import snapshot
from tests.test_parallel_crm import SQLitePool, lead, seller

NOW = datetime(2026, 12, 10, 19, 30, tzinfo=snapshot.TASHKENT)
END = int(NOW.timestamp()) - 60
DAY = int(NOW.replace(hour=0, minute=0).timestamp())
MONTH = int(NOW.replace(day=1, hour=0, minute=0).timestamp())
FIN = {"sigmona": 1234000, "tetamura": 0, "omeganzerin": 0}
SLUGS = {5: ("A", "sigmona"), 6: ("B", "tetamura"), 7: ("C", "omeganzerin")}


def _deal(key, enum=5, **updates):
    return lead(key, **{"pipeline_id": snapshot.SALES_PIPELINE_ID, "updated_at": END,
                       "custom_fields_values": seller(enum), "created_at": MONTH, **updates})


def _event(key, lead_id=1, when=DAY):
    return {"id": key, "entity_id": lead_id, "entity_type": "lead", "created_at": when,
            "type": "lead_status_changed", "value_after": [{"lead_status": {"id": source.ST_TALK}}]}


def _response(payload, status=200):
    return httpx.Response(status, json=payload, request=httpx.Request("GET", "https://synthetic.invalid"))


def _events(*items, more=False):
    return _response({"_embedded": {"events": list(items)}, "_links": {"next": { "href": "synthetic" }} if more else {}})


@pytest.fixture
def mirror(monkeypatch):
    monkeypatch.setenv("OISHA_CRM_PARALLEL_ENABLED", "1")
    for module in (snapshot, snapshot.reports):
        monkeypatch.setattr(module, "time", SimpleNamespace(time=lambda: END + 60))
    monkeypatch.setattr(source, "active_sellers", lambda: SLUGS)
    store = Store(SQLitePool())

    async def init():
        await store.init()
        await store.set_metadata({"sync": {"state": "ready"}, "account": {"currency": "UZS"},
                                  "cursor_leads": END, "checked_leads": END + 20})
        await store.upsert_many("leads", [
            _deal(1, 6, created_at=DAY), _deal(2, created_at=MONTH-1, status_id=142, closed_at=MONTH, price=100),
            _deal(3, 99, created_at=END), _deal(4, custom_fields_values=seller(5)+seller(6)),
            _deal(5, created_at=END+1), _deal(6, is_deleted=True), lead(7),
            _deal(8, created_at=MONTH, closed_at=MONTH-1, status_id=142),
        ], END)
    asyncio.run(init())
    return store


@pytest.mark.asyncio
async def test_fresh_oisha_projection_and_optional_bounded_status_history(monkeypatch, mirror):
    get = AsyncMock(side_effect=[_events(_event("a"), _event("old", 8), more=True),
                                _events(_event("b"), _event("c", 3), _event("d", 7))])
    monkeypatch.setattr(daily_closing, "_amo_request_page", get)
    data = await source.fetch_data(SimpleNamespace(base_url="https://synthetic.invalid"), NOW, store=mirror)
    assert data.covered_until == END and data.inconsistent_dates == 1
    assert len(data.created) == 3 and sum(x["seller"] is None for x in data.created) == 2
    assert data.won == [{"seller": "sigmona", "price": 100}]
    assert data.transitions == {1: "tetamura", 3: None}
    for call in get.await_args_list:
        assert call.args[1].endswith("/api/v4/events")
        params = dict(call.args[2])
        assert params["filter[created_at][from]"] == DAY and params["filter[created_at][to]"] == END
    data = await source.fetch_data(None, NOW, store=mirror)
    assert data.transitions is None and len(data.won) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("pages", [
    [_events(_event("x"), more=True), _events(_event("x"))],
    [_events(_event("x", when=END+1))], [_response({})], [_response({}, 503)],
    [_events(_event("x"), more=True), _response({}, 204)],
])
async def test_bad_event_pages_leave_count_unknown(monkeypatch, pages):
    monkeypatch.setattr(daily_closing, "_amo_request_page", AsyncMock(side_effect=pages))
    client = SimpleNamespace(base_url="https://synthetic.invalid")
    assert await source._talks(client, DAY, END, {1: "sigmona"}) is None


@pytest.mark.asyncio
async def test_missing_roster_or_stale_snapshot_fails_before_reporting(monkeypatch, mirror):
    monkeypatch.setattr(source, "active_sellers", lambda: {5: ("A", "sigmona")})
    with pytest.raises(snapshot.SalesUnavailable):
        await source.fetch_data(None, NOW, store=mirror)
    monkeypatch.setattr(source, "active_sellers", lambda: SLUGS)
    await mirror.set_meta("progress_leads", {"page": 1})
    with pytest.raises(snapshot.SalesUnavailable):
        await source.fetch_data(None, NOW, store=mirror)


def _receipt(key="tx1", value=1234000, links=None):
    return {"id": key, "fields": {r.FIN_TURI: "Kirim", r.FIN_MONTH: "2026-12",
                                  r.FIN_NET: value, r.FIN_SELLER: links or ["recDbMupPcviBctAd"]}}


@pytest.mark.parametrize("rows", [
    [], [_receipt(), _receipt()], [_receipt(value=None)], [_receipt(value=True)],
    [_receipt(value=-1)], [_receipt(value="123")],
    [_receipt(links=["recDbMupPcviBctAd", "rec8fmSHRpZi5Rx9N"])],
    [_receipt(links=["recDbMupPcviBctAd", "unverified"])],
])
def test_incomplete_ambiguous_or_invalid_receipts_cannot_fund_bonus(rows):
    with pytest.raises(r.ReceiptsUnavailable):
        r.fin_revenue_from_records(rows, "2026-12")


def test_converted_receipt_drops_tiyin_instead_of_blocking_the_report():
    rows = [_receipt(value=8227785.27), _receipt("tx2", 100)]
    assert r.fin_revenue_from_records(rows, "2026-12")["sigmona"] == 8227885


def test_two_verified_links_for_same_seller_count_once():
    result = r.fin_revenue_from_records([_receipt(links=["recndwD6R8Wk3CNtY", "recCgwPlaJzIS6UcE"])], "2026-12")
    assert result["omeganzerin"] == 1234000 and sum(result.values()) == 1234000


@pytest.mark.asyncio
async def test_complete_paging_no_transaction_date_cutoff(monkeypatch):
    monkeypatch.setattr(finance.asyncio, "sleep", AsyncMock())
    first = _response({"records": [_receipt()], "offset": "cursor"})
    last = _response({"records": [_receipt("tx2", 100)]})
    client = SimpleNamespace(get=AsyncMock(side_effect=[first, last]))
    rows = await finance._pages(client, "https://synthetic.invalid", [r.FIN_MONTH], by_id=True)
    assert r.fin_revenue_from_records(rows, "2026-12")["sigmona"] == 1234100
    assert dict(client.get.await_args.kwargs["params"])["offset"] == "cursor"
    assert "filterByFormula" not in dict(client.get.await_args.kwargs["params"])
    for limit, pages in [(1, [first]), (2, [first, first])]:
        monkeypatch.setattr(finance, "MAX_PAGES", limit)
        client.get = AsyncMock(side_effect=pages)
        with pytest.raises(r.ReceiptsUnavailable):
            await finance._pages(client, "https://synthetic.invalid", [])


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["good", "missing", "duplicate", "amount_mismatch"])
async def test_update_preserves_seller_row_identity_and_requires_readback(monkeypatch, case):
    import src.config as config
    monkeypatch.setattr(config, "AIRTABLE_BASE_ID", finance.BASE_ID)
    monkeypatch.setattr(finance, "airtable_request_headers", lambda: {})
    stats = r.compute([], [], None, dict.fromkeys(FIN, 60_000_000), NOW, FIN)
    rows = [dict(row, id=f"synthetic{index}") for index, row in enumerate(r.airtable_records(stats, NOW))]
    before = list(rows)
    if case == "missing":
        before.pop()
    if case == "duplicate":
        before.append(rows[0])
    patch = AsyncMock(return_value=_response({"records": rows}))
    after = [dict(row, fields=dict(row["fields"])) for row in rows]
    if case == "amount_mismatch":
        after[0]["fields"]["Fakt tushum"] += 1
    client = AsyncMock()
    client.__aenter__.return_value = client
    client.get = AsyncMock(side_effect=[_response({"records": before}), _response({"records": after})])
    client.patch = patch
    monkeypatch.setattr(finance.httpx, "AsyncClient", lambda **kwargs: client)
    if case in ("missing", "duplicate"):
        with pytest.raises(r.ReceiptsUnavailable):
            await r.sync_airtable(stats, NOW)
        patch.assert_not_called()
        return
    assert await r.sync_airtable(stats, NOW) is (case == "good")
    patch.assert_awaited_once()
    for record in patch.await_args.kwargs["json"]["records"]:
        assert "id" in record and "Xodim" not in record["fields"]


@pytest.mark.asyncio
async def test_failed_finance_has_no_side_effects(monkeypatch):
    data = source.ReportData([], [{"price": 99999999, "seller": "sigmona"}], {}, END, 0)
    monkeypatch.setattr(r, "fetch_data", AsyncMock(return_value=data))
    monkeypatch.setattr(r, "fetch_fin_revenue", AsyncMock(side_effect=RuntimeError("synthetic")))
    monkeypatch.setattr(r, "sync_airtable", AsyncMock())
    bot = SimpleNamespace(send_message=AsyncMock())
    db = SimpleNamespace(claim_job_run=AsyncMock(return_value=True), release_job_run=AsyncMock())
    with pytest.raises(r.ReceiptsUnavailable):
        await r.run_rnp(None, db, bot, NOW, mode="live")
    r.sync_airtable.assert_not_called()
    bot.send_message.assert_not_called()
    db.release_job_run.assert_awaited_once()


@pytest.mark.asyncio
async def test_private_preview_and_shared_counts_use_verified_recipients(monkeypatch):
    from src.services.core.crm import stage_sla
    import src.config as config
    monkeypatch.setattr(config, "OWNER_ID", 123)
    report = {"group": "Synthetic counts", "owner": "Synthetic bonus"}
    bot = SimpleNamespace(send_message=AsyncMock(return_value=SimpleNamespace(chat_id=r.SALES_GROUP_ID, message_id=12)))
    assert await r._deliver(bot, "live", report)
    assert bot.send_message.await_args.kwargs["text"] == "Synthetic counts"
    monkeypatch.setattr(stage_sla, "_leader_chat", lambda: -100)
    assert not await r._deliver(bot, "shadow", report)
    assert bot.send_message.await_count == 1
    monkeypatch.setattr(stage_sla, "_leader_chat", lambda: 123)
    assert not await r._deliver(bot, "shadow", report)  # receipt for a different chat
    bot.send_message.return_value = SimpleNamespace(chat_id=123, message_id=13)
    assert await r._deliver(bot, "shadow", report)
    assert "Synthetic bonus" in bot.send_message.await_args.kwargs["text"]


def test_out_of_scope_and_missing_assignment_cannot_masquerade_as_zero():
    other = _receipt("other", links=["outside"])
    with pytest.raises(r.ReceiptsUnavailable):
        r.fin_revenue_from_records([other], "2026-12")
    unlinked = _receipt("no-seller")
    del unlinked["fields"][r.FIN_SELLER]
    with pytest.raises(r.ReceiptsUnavailable):
        r.fin_revenue_from_records([_receipt(), unlinked], "2026-12")
    mixed = r.fin_revenue_from_records([other, _receipt()], "2026-12")
    assert mixed.other_links == 1 and mixed == FIN


@pytest.mark.asyncio
async def test_no_write_for_unavailable_plan_or_conflicting_bonus(monkeypatch):
    monkeypatch.setattr(finance, "airtable_request_headers", lambda: pytest.fail("unexpected request"))
    stats = r.compute([], [], None, {}, NOW, FIN)
    assert not await r.sync_airtable(stats, NOW)
    unconfirmed = {**FIN, "sigmona": 79_000_000}
    stats = r.compute([], [], None, dict.fromkeys(FIN, 80_000_000), NOW, unconfirmed)
    assert stats["sigmona"]["bonus"] is None
    assert not await r.sync_airtable(stats, NOW)
    with pytest.raises(r.ReceiptsUnavailable):
        r.airtable_records(stats, NOW)


def test_readback_distinguishes_boolean_null_or_different_plan():
    values = {"Sotuv soni": 1, "Yangilandi": NOW.isoformat(), "Reja": 60_000_000}
    actual = {**values, "Yangilandi": "2026-12-10T14:30:00.000Z"}
    assert finance._readback_matches(values, actual)
    assert not finance._readback_matches(values, {**actual, "Reja": None})
    assert not finance._readback_matches(values, {**actual, "Sotuv soni": True})


@pytest.mark.asyncio
async def test_readonly_preview_is_separate_from_delivery(monkeypatch):
    data = source.ReportData([], [{"seller": "sigmona", "price": 99999999}], None, END, 1)
    monkeypatch.setattr(r, "fetch_data", AsyncMock(return_value=data))
    monkeypatch.setattr(r, "fetch_fin_revenue", AsyncMock(return_value=FIN))
    monkeypatch.setattr(r, "load_targets", lambda month: dict.fromkeys(FIN, 40_000_000))
    monkeypatch.setattr(r, "sync_airtable", AsyncMock())
    monkeypatch.setattr(r, "_deliver", AsyncMock())
    report = await r.preview(None, NOW)
    assert report["date_conflicts"] == 1
    assert "1 234 000" in report["owner"] and "1 234 000" not in report["group"]
    assert all(name not in report["group"] for name in r.SELLER_NAMES.values())
    assert "noma\u02bclum" in report["group"]
    r.sync_airtable.assert_not_called()
    r._deliver.assert_not_called()


@pytest.mark.asyncio
async def test_ambiguous_writes_do_not_release_claim(monkeypatch):
    db = SimpleNamespace(claim_job_run=AsyncMock(return_value=True), release_job_run=AsyncMock())
    monkeypatch.setattr(r, "preview", AsyncMock(return_value={"stats": {}}))
    monkeypatch.setattr(r, "sync_airtable", AsyncMock(side_effect=TimeoutError()))
    monkeypatch.setattr(r, "_deliver", AsyncMock(side_effect=TimeoutError()))
    result = await r.run_rnp(None, db, None, NOW, mode="shadow")
    assert not result["airtable"] and result["sent"] == 0
    db.release_job_run.assert_not_called()
    r.sync_airtable.assert_awaited_once()
    r._deliver.assert_awaited_once()


@pytest.mark.asyncio
async def test_conflicting_date_cannot_enter_current_won_count(mirror):
    await mirror.upsert("leads", _deal(91, created_at=DAY, closed_at=DAY-1, status_id=142), END)
    with pytest.raises(snapshot.SalesUnavailable):
        await source.fetch_data(None, NOW, store=mirror)


def test_plan_is_read_only_and_owner_session_only(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from src.api import security
    from src.api.rbac import Principal, Role
    from src.api.crm.routes import parallel_crm

    app = FastAPI()
    app.include_router(parallel_crm.router)
    client = TestClient(app)
    current = [None]
    monkeypatch.setattr(security, "authorize_connection", lambda req: current[0])
    route = "/api/crm/parallel/sales-plan"
    data = source.ReportData([], [{"seller": "sigmona", "price": 99999999}], None, END, 1)
    monkeypatch.setattr(r, "fetch_data", AsyncMock(return_value=data))
    monkeypatch.setattr(r, "fetch_fin_revenue", AsyncMock(return_value=FIN))
    monkeypatch.setattr(r, "load_targets", lambda month: dict.fromkeys(FIN, 40_000_000))
    monkeypatch.setattr(r, "sync_airtable", AsyncMock())
    monkeypatch.setattr(r, "_deliver", AsyncMock())
    for role, auth in [(Role.ADMIN, "session"), (Role.SELLER, "session"), (Role.OWNER, "bearer")]:
        current[0] = Principal("11", role, auth)
        denied = client.get(route)
        assert denied.status_code == 403 and "1234000" not in denied.text
    r.fetch_data.assert_not_called()
    current[0] = Principal("11", Role.OWNER, "session")
    result = client.get(route)
    assert result.status_code == 200 and result.headers["cache-control"] == "no-store"
    assert result.json()["rows"][0]["revenue"] == 1234000
    assert result.json()["date_conflicts"] == 1 and "99999999" not in result.text
    assert "seller_id" not in result.text and "Kalit" not in result.text
    assert r.fetch_data.await_args.args[0] is None
    r.fetch_fin_revenue.side_effect = RuntimeError("synthetic private source")
    failure = client.get(route)
    assert failure.status_code == 503 and "synthetic private" not in failure.text
    r.sync_airtable.assert_not_called()
    r._deliver.assert_not_called()
