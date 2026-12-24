"""Synthetic Meta forms and isolated receipt stores. No external requests."""
import sqlite3
from contextlib import closing
from unittest.mock import AsyncMock, Mock

import pytest

from src.services.core.instagram import leadgen_capi as capi, leadgen_delivery as delivery
from src.services.core.instagram import leadgen_parser as parser, leadgen_quota as quota
from src.services.core.instagram import leadgen_receipts as receipts, leadgen_sheets as sheets
from src.services.core.instagram import leadgen_watchdog as watchdog
from src.services.core.leads import hunter_retry
from tests.test_leadgen_quota import EVENT, MID, PHONE, router
from tests.test_leadgen_quota import outage as outage


OTHER = "+998910000001"


def field(*values, key="phone"):
    return {"name": key, "values": list(values)}


@pytest.mark.parametrize("values", [
    [field("1234567", "8901234")], [field("90000", "0000")],
    [field("ref-998900000000")], [field("998900000000 x123")],
    [field("+0998900000000")], [field("+8998900000000")], [field("1234567 8901234")],
    [field("900 000 000 / 1")], [field("+998900000000\n91")],
    [field("+998900000000.5")], [field("+998901234")], [field("+998900000000000")],
    [field("９００００００００")], [field({"value": PHONE})],
    [field(900000000.0)], [field("0099890000")], [field("0123456789")],
    [field(PHONE, OTHER)], [field(PHONE), field(OTHER)],
    [field(PHONE, key="phone number"), field(OTHER, key="phone_number")],
    [dict(field(PHONE), value=OTHER)], [field(PHONE, "client " + OTHER)],
])
def test_no_invented_or_arbitrarily_selected_phone(values):
    for data in (values, list(reversed(values))):
        flat = parser.flatten_field_data(data)
        assert not parser._pick_phone(flat)
        assert not sheets._extract_summary_fields(flat)["phone"]


@pytest.mark.parametrize("values,expected", [
    ([field("900000000", "+998 90 000 00 00", "(+998)90-000-00-00")], PHONE),
    ([field("1234567"), field("998900000000.0", key="telefon")], PHONE),
    ([field(""), field("00998900000000", key="mobile_phone")], PHONE),
    ([field(None, " ", 998900000000)], PHONE),
    ([{"name": "telefon_raqamingiz", "value": "90 000-00-00"}], PHONE),
    ([field("+44 (7000) 000 000")], "+447000000000"),
    ([field("00447000000000")], "+447000000000"),
    ([field("998900000000", key="tel"), field(PHONE)], PHONE),
])
def test_unique_phone_survives_separate_answers_and_preserves_non_phone_fields(values, expected):
    for data in (values, list(reversed(values))):
        flat = parser.flatten_field_data(data + [field("A", "B", key="service")])
        assert parser._pick_phone(flat) == expected
        assert flat["service"] == "A, B"
        assert sheets._extract_summary_fields(flat)["phone"] == expected


def test_standalone_sheet_cannot_resurrect_conflicting_answers():
    assert not sheets._extract_summary_fields({"phone": PHONE, "tel": OTHER})["phone"]
    assert not sheets._extract_summary_fields({"phone": "number " + PHONE})["phone"]


@pytest.mark.asyncio
@pytest.mark.parametrize("item,reason", [
    (field(PHONE, OTHER), "phone_conflict"), (field("90000", "0000"), "invalid_phone"),
    (field("customer:" + PHONE), "invalid_phone"),
])
async def test_unreadable_phone_opens_one_deal_without_contact(outage, item, reason):
    from unittest.mock import AsyncMock

    outage.amo.create_standalone_lead = AsyncMock(return_value=91)
    event = dict(EVENT, field_data=[EVENT["field_data"][0], item])
    for force in (False, True):
        result = await router.route_leadgen_event(event, "synthetic", force=force)
        assert result["lead_id"] == 91
    outage.amo.create_standalone_lead.assert_awaited_once()
    outage.amo.create_contact.assert_not_called()
    outage.amo.create_lead_for_contact.assert_not_called()
    outage.pool.execute.assert_not_awaited()
    assert delivery.get_crm_checkpoint(MID) is not None and receipts.receipt(MID) is None
    with closing(sqlite3.connect(delivery._DB_PATH)) as db:
        assert [row[1] for row in db.execute("PRAGMA table_info(meta_phone_holds)")] == [
            "leadgen_id", "reason", "first_seen", "last_seen"]
        assert db.execute("SELECT leadgen_id,reason FROM meta_phone_holds").fetchall() == [(MID, reason)]
    row = {"external_id": "leadgen:" + MID, "source": "meta_lead_ads", "changed_at": 1}
    # Bitim ochilgan: Hunter navbati uni endi qayta yozmaydi.
    assert hunter_retry._retry_state(row) == "retried"
    assert not hunter_retry._local_delivery({**row, "external_id": "leadgen:0" + MID})
    assert not hunter_retry._local_delivery({**row, "source": "other"})


@pytest.mark.asyncio
async def test_malformed_form_does_not_overwrite_uncertain_reservation(outage):
    receipts.advance(MID, None, "contact_post")
    event = dict(EVENT, field_data=[field(PHONE), field(OTHER, key="telefon")])
    result = await router.route_leadgen_event(event, "synthetic", force=True)
    assert not result["ok"]
    assert receipts.receipt(MID)[0] == "contact_post"
    assert not outage.amo.mock_calls


@pytest.mark.asyncio
@pytest.mark.parametrize("value", ["label " + PHONE, "9989000, 00000", PHONE + "\n", {"x": PHONE}])
async def test_quota_contact_must_have_a_real_matching_phone(value):
    reader = Mock(get=AsyncMock(return_value={"id": 11, "custom_fields_values": [
        {"field_code": "PHONE", "values": [{"value": value}]}]}))
    with pytest.raises(quota.Unconfirmed):
        await quota._verify_contact(reader, 11, PHONE)


@pytest.mark.asyncio
@pytest.mark.parametrize("data", [[field(PHONE, OTHER)], [field("12345", "6789")], [], [field("X" + PHONE)]])
async def test_watchdog_never_marks_a_stale_id_or_forwards_bad_forms(outage, monkeypatch, data):
    monkeypatch.setattr(capi, "schedule_capi_recovery", Mock())
    monkeypatch.setenv("META_PAGE_ACCESS_TOKEN", "synthetic")
    monkeypatch.setattr(watchdog, "_IN_FLIGHT_GRACE_SEC", 0)
    monkeypatch.setattr(watchdog, "send_lead_sos_alert", Mock())
    monkeypatch.setattr(watchdog, "mark_leadgen_processed", Mock())
    monkeypatch.setattr(sheets, "append_lead_to_sheet", outage.sheets)
    monkeypatch.setattr(router, "_fetch_leadgen_payload", lambda mid, *_: (
        {"field_data": data} if mid == MID else EVENT))
    outage.amo.ensure_lead = AsyncMock(return_value=93)
    for mid, ok in [(MID, False), ("900121", True)]:
        delivery.record_delivery_status(mid, 93, ok, False, False, destination="inhouse")
    assert await watchdog.retry_pending_leadgen_deliveries() == 1
    outage.amo.ensure_lead.assert_not_awaited()
    outage.sheets.assert_called_once()
    assert outage.sheets.call_args.args[0] == "900121"
    outage.tg.assert_called_once()
    watchdog.send_lead_sos_alert.assert_not_called()
    pending = delivery.get_pending_deliveries()
    assert len(pending) == 1 and pending[0]["leadgen_id"] == MID
    assert not any(pending[0][key] for key in ("amocrm_ok", "sheets_ok", "telegram_ok", "retries"))


@pytest.mark.asyncio
async def test_unconfirmed_watchdog_target_is_never_republished_even_with_valid_phone(outage, monkeypatch):
    monkeypatch.setattr(capi, "schedule_capi_recovery", Mock())
    monkeypatch.setenv("META_PAGE_ACCESS_TOKEN", "synthetic")
    monkeypatch.setattr(watchdog, "_IN_FLIGHT_GRACE_SEC", 0)
    monkeypatch.setattr(watchdog, "mark_leadgen_processed", Mock())
    monkeypatch.setattr(watchdog, "send_lead_sos_alert", Mock())
    monkeypatch.setattr(sheets, "append_lead_to_sheet", outage.sheets)
    monkeypatch.setattr(router, "_fetch_leadgen_payload", lambda *_: EVENT)
    outage.amo.ensure_lead = AsyncMock(return_value=94)
    for mid, ok, target in [(MID, False, 91), ("900122", True, 0)]:
        delivery.record_delivery_status(mid, target, ok, False, False, destination="inhouse")
    before = delivery.get_pending_deliveries()
    assert await watchdog.retry_pending_leadgen_deliveries() == 0
    outage.amo.ensure_lead.assert_not_awaited()
    outage.sheets.assert_not_called()
    outage.tg.assert_not_called()
    assert delivery.get_pending_deliveries() == before


@pytest.mark.asyncio
async def test_held_forms_rotate_without_refreshing_delivery_timestamps(outage, monkeypatch):
    monkeypatch.setattr(watchdog, "_queue_cursor", 0)
    monkeypatch.setattr(capi, "schedule_capi_recovery", Mock())
    monkeypatch.setenv("META_PAGE_ACCESS_TOKEN", "synthetic")
    monkeypatch.setattr(watchdog, "_IN_FLIGHT_GRACE_SEC", 0)
    monkeypatch.setattr(watchdog, "mark_leadgen_processed", Mock())
    monkeypatch.setattr(sheets, "append_lead_to_sheet", outage.sheets)
    monkeypatch.setattr(router, "_fetch_leadgen_payload", lambda mid, *_: (
        EVENT if mid == MID else {"field_data": [field(PHONE, OTHER)]}))
    for index in range(20):
        delivery.record_delivery_status(str(900000+index), 71, True, False, False, destination="inhouse")
    delivery.record_delivery_status(MID, 72, True, False, False, destination="inhouse")
    before = delivery.get_pending_deliveries()
    assert await watchdog.retry_pending_leadgen_deliveries() == 0
    assert delivery.get_pending_deliveries() == before
    assert await watchdog.retry_pending_leadgen_deliveries() == 1
    assert delivery.get_pending_deliveries() == before[:-1]
    outage.sheets.assert_called_once()
    outage.tg.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["new_target", "completed", "ledger_conflict", "timeout"])
async def test_watchdog_checks_delivery_again_after_the_fetch(outage, monkeypatch, change):
    import requests

    monkeypatch.setattr(capi, "schedule_capi_recovery", Mock())
    monkeypatch.setenv("META_PAGE_ACCESS_TOKEN", "synthetic")
    monkeypatch.setattr(watchdog, "_IN_FLIGHT_GRACE_SEC", 0)
    monkeypatch.setattr(watchdog, "mark_leadgen_processed", Mock())
    monkeypatch.setattr(sheets, "append_lead_to_sheet", outage.sheets)
    delivery.record_delivery_status(MID, 12, True, False, False, destination="inhouse")

    def fetch(*_):
        if change == "new_target":
            delivery.save_crm_checkpoint(MID, 13)
        if change == "completed":
            delivery.mark_channel_delivered(MID, "telegram")
        if change == "ledger_conflict":
            receipts.advance(MID, None, "deal_post", 3, 19)
        if change == "timeout":
            raise requests.Timeout
        return EVENT

    monkeypatch.setattr(router, "_fetch_leadgen_payload", fetch)
    assert await watchdog.retry_pending_leadgen_deliveries() == 0
    outage.sheets.assert_not_called()
    outage.tg.assert_not_called()
    assert not outage.amo.mock_calls
