"""Synthetic CRM receipts and real isolated SQLite. Never contact live services."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from src.services.core.crm.amocrm import phone_lookup
from src.services.core.instagram import leadgen_delivery as delivery
from src.services.core.instagram import leadgen_router as router
from src.services.core.instagram.leadgen_custom_fields import FIELD_META_LEAD_ID
from src.services.core.leads.hunter import SALES_NEW_STATUS_ID, SALES_PIPELINE_ID

MID = "1234567890123456"
PHONE = "+998900000000"
EVENT = {"leadgen_id": MID, "field_data": [
    {"name": "full_name", "values": ["Synthetic Test"]},
    {"name": "phone_number", "values": [PHONE]},
]}
BLOCK = "Hrana: Operation was blocked: SQL read operations are forbidden (reads are blocked)"


@pytest.fixture
def outage(monkeypatch, tmp_path):
    from src.services.core.amocrm_mcp.client import ReadOnlyAmoClient
    pool = SimpleNamespace(execute=AsyncMock(side_effect=ValueError(BLOCK)))
    monkeypatch.setattr("src.database_pool.db_pool", pool)
    monkeypatch.setattr(delivery, "_DB_PATH", tmp_path / "delivery.db")
    amo = Mock()
    amo.create_contact.return_value = 47
    amo.create_lead_for_contact.return_value = 81
    amo.add_lead_tag = AsyncMock()
    amo.update_lead_status = AsyncMock()
    state = SimpleNamespace(pool=pool, amo=amo, exact=None, active=None, deals=[], notes=[], phone=PHONE,
                            tg=Mock(return_value=True), sheets=Mock(return_value=True))

    def create_contact(*args, **kwargs):
        state.exact = {"id": 47, "_embedded": {"leads": []}}
        return 47

    def create(*args, **kwargs):
        lead = {"id": 81, "status_id": SALES_NEW_STATUS_ID, "pipeline_id": SALES_PIPELINE_ID,
                "_embedded": {"contacts": [{"id": 47}]}, "custom_fields_values": kwargs["custom_fields"]}
        state.deals.append(lead)
        state.active = lead
        return 81

    def note(lid, text):
        state.notes.append({"params": {"text": text}})
        return True

    async def get(self, path, params=None):
        if path.endswith("/notes"):
            return {"_embedded": {"notes": state.notes}}
        if path.endswith("/contacts/47"):
            return {"id": 47, "custom_fields_values": [
                {"field_code": "PHONE", "values": [{"value": state.phone}]}]}
        if path == "/api/v4/leads":
            return {"_embedded": {"leads": state.deals}}
        return next(row for row in state.deals if path.endswith("/" + str(row["id"])))

    amo.create_contact.side_effect = create_contact
    amo.create_lead_for_contact.side_effect = create
    amo.add_lead_note.side_effect = note
    monkeypatch.setattr(ReadOnlyAmoClient, "get", get)
    monkeypatch.setattr(phone_lookup, "exact_contact", lambda *_: state.exact)
    monkeypatch.setattr(phone_lookup, "active_lead", lambda *_: state.active)
    monkeypatch.setattr(router, "_amocrm_instance", lambda: amo)
    monkeypatch.setattr(router, "_notify_telegram", state.tg)
    monkeypatch.setattr(router, "append_lead_to_sheet", state.sheets)
    monkeypatch.setattr(router, "is_leadgen_processed", lambda _: False)
    monkeypatch.setattr(router, "mark_leadgen_processed", Mock())
    for key in ("resolve_ad_name", "save_attribution", "estimate_cost_per_lead"):
        monkeypatch.setattr(router, key, Mock(return_value=None))
    monkeypatch.setattr(router.leadgen_capi, "is_enabled", lambda: False)
    monkeypatch.setattr(router.leadgen_capi, "schedule_lead_event", Mock())
    return state


@pytest.mark.asyncio
async def test_quota_delivers_three_channels_and_replay_is_inert(outage):
    result = await router.route_leadgen_event(EVENT, "synthetic")
    assert result["ok"] and result["lead_id"] == 81
    assert delivery.is_delivery_complete(MID)
    assert (await router.route_leadgen_event(EVENT, "synthetic"))["skipped"]
    args = outage.amo.create_lead_for_contact.call_args.kwargs
    assert (args["pipeline_id"], args["status_id"]) == (SALES_PIPELINE_ID, SALES_NEW_STATUS_ID)
    assert args["allow_field_fallback"] is False
    assert any(f["field_id"] == FIELD_META_LEAD_ID and f["values"][0]["value"] == MID
               for f in args["custom_fields"])
    outage.amo.create_contact.assert_called_once()
    outage.amo.create_lead_for_contact.assert_called_once()
    outage.amo.add_lead_note.assert_called_once()
    outage.tg.assert_called_once()
    outage.sheets.assert_called_once()
    assert MID in outage.tg.call_args.args[0]
    assert outage.sheets.call_args.args[:2] == (MID, 81)


@pytest.mark.asyncio
async def test_existing_active_deal_gets_only_one_note(outage):
    outage.active = {"id": 77}
    res = await router.route_leadgen_event(EVENT, "synthetic")
    assert res["ok"] and res["lead_id"] == 77
    assert MID in outage.notes[0]["params"]["text"]
    outage.amo.update_lead_status.assert_not_called()
    outage.amo.create_contact.assert_not_called()
    outage.amo.create_lead_for_contact.assert_not_called()
    assert "Kim oladi?" not in outage.tg.call_args.args[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [429, 503, TimeoutError()])
async def test_repeat_note_retries_only_definite_rejections(outage, monkeypatch, failure):
    from src.services.core.crm.amocrm import tasks_notes

    outage.active = {"id": 77}
    amo = outage.amo
    amo.base_url = "https://example.invalid"
    amo.add_lead_note.side_effect = lambda lid, note: tasks_notes.AmoCRMTasksNotesMixin._add_note(
        amo, "leads", lid, note
    )
    failed = failure if isinstance(failure, Exception) else Mock(status_code=failure, text="")
    post = Mock(side_effect=[failed, Mock(status_code=201)])
    monkeypatch.setattr(tasks_notes.requests, "post", post)
    assert not (await router.route_leadgen_event(EVENT, "synthetic"))["ok"]
    outage.tg.assert_not_called()
    outage.sheets.assert_not_called()
    outage.pool.execute.side_effect = AssertionError("must resume local receipt")
    result = await router.route_leadgen_event(EVENT, "synthetic", force=True)
    if failure == 429:
        assert result["ok"] and result["lead_id"] == 77
        assert post.call_count == 2 and delivery.is_delivery_complete(MID)
        outage.tg.assert_called_once()
        outage.sheets.assert_called_once()
    else:
        assert not result["ok"] and post.call_count == 1
        assert not delivery.is_delivery_complete(MID)
    amo.create_lead_for_contact.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("where", ["deal", "contact"])
async def test_lost_response_reconciled_after_quota_reset(outage, where):
    target = {"deal": outage.amo.create_lead_for_contact, "contact": outage.amo.create_contact}[where]
    real = target.side_effect

    def lost(*args, **kwargs):
        real(*args, **kwargs)
        raise TimeoutError

    target.side_effect = lost
    assert not (await router.route_leadgen_event(EVENT, "synthetic"))["ok"]
    assert delivery.get_crm_checkpoint(MID) is None
    outage.tg.assert_not_called()
    outage.sheets.assert_not_called()
    outage.pool.execute.side_effect = AssertionError("must resume local receipt")
    assert (await router.route_leadgen_event(EVENT, "synthetic", force=True))["ok"]
    outage.amo.create_contact.assert_called_once()
    outage.amo.create_lead_for_contact.assert_called_once()
    outage.amo.add_lead_note.assert_called_once()
    assert delivery.is_delivery_complete(MID)


@pytest.mark.asyncio
async def test_no_blind_repeat_if_amo_receipt_is_missing(outage):
    outage.amo.create_lead_for_contact.side_effect = TimeoutError
    for _ in range(2):
        assert not (await router.route_leadgen_event(EVENT, "synthetic", force=True))["ok"]
    outage.amo.create_lead_for_contact.assert_called_once()
    outage.tg.assert_not_called()
    outage.sheets.assert_not_called()
    assert delivery.get_crm_checkpoint(MID) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("problem", ["ambiguous", "invalid", "excluded", "lookup_error", "foreign"])
async def test_does_not_publish_unverified_contact(outage, monkeypatch, problem):
    event = EVENT
    if problem == "ambiguous":
        monkeypatch.setattr(phone_lookup, "active_lead", Mock(side_effect=phone_lookup.AmbiguousPhone))
    elif problem == "invalid":
        event = dict(EVENT, field_data=[{"name": "phone", "values": ["0"]}])
    elif problem == "excluded":
        monkeypatch.setattr("src.services.core.instagram.leadgen_quota.is_excluded_phone", lambda _: True)
    elif problem == "lookup_error":
        monkeypatch.setattr(phone_lookup, "exact_contact", Mock(side_effect=TimeoutError))
    else:
        outage.deals.append({"id": 81, "_embedded": {"contacts": [{"id": 999}]},
                             "custom_fields_values": [{"field_id": FIELD_META_LEAD_ID,
                                                       "values": [{"value": MID}]}]})
    assert not (await router.route_leadgen_event(event, "synthetic"))["ok"]
    outage.amo.create_contact.assert_not_called()
    outage.amo.create_lead_for_contact.assert_not_called()
    outage.amo.add_lead_note.assert_not_called()
    outage.tg.assert_not_called()
    assert delivery.get_crm_checkpoint(MID) is None


@pytest.mark.asyncio
async def test_quota_does_not_hide_other_errors(outage):
    outage.pool.execute.side_effect = TimeoutError
    with pytest.raises(TimeoutError):
        await router.route_leadgen_event(EVENT, "synthetic")
    outage.amo.create_contact.assert_not_called()


@pytest.mark.asyncio
async def test_sheet_retry_preserves_telegram_receipt(outage, monkeypatch):
    from src.services.core.instagram import leadgen_watchdog as watchdog
    outage.sheets.side_effect = [False, True]
    assert not (await router.route_leadgen_event(EVENT, "synthetic"))["ok"]
    monkeypatch.setattr(watchdog, "_IN_FLIGHT_GRACE_SEC", 0)
    monkeypatch.setattr(router, "_fetch_leadgen_payload", lambda *args: EVENT)
    monkeypatch.setenv("META_PAGE_ACCESS_TOKEN", "synthetic")
    monkeypatch.setattr("src.services.core.instagram.leadgen_sheets.append_lead_to_sheet", outage.sheets)
    monkeypatch.setattr("src.services.core.instagram.leadgen_dedup.mark_leadgen_processed", Mock())
    assert await watchdog.retry_pending_leadgen_deliveries() == 1
    assert delivery.is_delivery_complete(MID)
    outage.tg.assert_called_once()
    outage.amo.create_lead_for_contact.assert_called_once()
    assert outage.sheets.call_count == 2


@pytest.mark.asyncio
async def test_retry_worker_does_not_duplicate_recovered_submission(outage, monkeypatch):
    from src.services.core.leads import hunter_retry
    assert (await router.route_leadgen_event(EVENT, "synthetic"))["ok"]
    row = {"id": 1, "source": "meta_lead_ads", "external_id": "leadgen:" + MID}
    monkeypatch.setattr(hunter_retry, "pending_rows", AsyncMock(return_value=[row]))
    monkeypatch.setattr(hunter_retry, "claim_retry", AsyncMock(return_value=True))
    send = AsyncMock()
    monkeypatch.setattr(hunter_retry, "submit_checked", send)
    await hunter_retry.retry_rows(None, 1, {})
    send.assert_not_called()
    hunter_retry.claim_retry.assert_awaited_once_with(None, 1, "retried")


@pytest.mark.asyncio
async def test_optional_note_failure_does_not_block_verified_new_deal(outage):
    outage.amo.add_lead_note.side_effect = TimeoutError
    assert (await router.route_leadgen_event(EVENT, "synthetic"))["ok"]
    assert delivery.is_delivery_complete(MID)


@pytest.mark.asyncio
@pytest.mark.parametrize("where", ["contact", "deal"])
async def test_definite_rejection_allows_retry(outage, where):
    from src.services.core.crm.parallel.intake import rejected

    target = {"deal": outage.amo.create_lead_for_contact, "contact": outage.amo.create_contact}[where]
    original = target.side_effect
    target.side_effect = lambda *args, **kwargs: rejected(429)
    assert not (await router.route_leadgen_event(EVENT, "synthetic"))["ok"]
    target.side_effect = original
    assert (await router.route_leadgen_event(EVENT, "synthetic", force=True))["ok"]
    assert len(outage.deals) == 1 and len(outage.notes) == 1
    assert outage.amo.create_contact.call_count == (1 if where == "deal" else 2)


@pytest.mark.asyncio
async def test_contact_mismatch_stops_before_deal_post(outage):
    outage.phone = "+998900000099"
    assert not (await router.route_leadgen_event(EVENT, "synthetic"))["ok"]
    outage.amo.create_lead_for_contact.assert_not_called()


@pytest.mark.asyncio
async def test_malformed_match_is_not_permission_to_create(outage):
    outage.deals.append({"id": 0, "custom_fields_values": [
        {"field_id": FIELD_META_LEAD_ID, "values": [{"value": MID}]}]})
    assert not (await router.route_leadgen_event(EVENT, "synthetic"))["ok"]
    outage.amo.create_contact.assert_not_called()
