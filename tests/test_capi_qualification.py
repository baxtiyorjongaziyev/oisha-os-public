"""Synthetic sales stage changes. No customer data or external requests."""
import sqlite3
from datetime import UTC, datetime
from unittest.mock import AsyncMock, Mock

import pytest

from src.services.core.instagram import leadgen_delivery as delivery
from src.services.core.marketing import capi_qualification as talk
from src.services.core.marketing import meta_capi_triggers as triggers


def _event(at, lid, pipeline=talk.SALES, status=talk.TALK):
    return {
        "type": "lead_status_changed", "entity_type": "lead", "entity_id": lid, "created_at": at,
        "value_before": [{"lead_status": {"pipeline_id": pipeline, "id": 89067962}}],
        "value_after": [{"lead_status": {"pipeline_id": pipeline, "id": status}}],
    }


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv("OISHA_CAPI_TALK_SINCE", "10000")
    monkeypatch.setattr(delivery, "_DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(talk.attribution_store, "_DB_PATH", tmp_path / "testattr.db")
    monkeypatch.setattr(talk, "time", Mock(time=Mock(return_value=11000)))
    monkeypatch.setattr(talk.meta_capi, "_config", lambda: {
        "enabled": True, "dataset_id": "synthetic", "test_code": "", "token": "mock",
    })
    monkeypatch.setattr(talk.meta_capi, "send_crm_event", AsyncMock())
    monkeypatch.setattr(talk, "moved_on_pickup", AsyncMock(return_value=False))
    monkeypatch.setattr("src.services.core.instagram.leadgen_router._amocrm_instance",
                        lambda: Mock(base_url="https://synthetic.invalid"))
    req = AsyncMock()
    monkeypatch.setattr("src.services.command_center.daily_closing._amo_request_page", req)
    for mid, lid, created in [("71", 77, 9300), ("72", 77, 10800), ("73", 99, 10100)]:
        delivery.save_crm_checkpoint(mid, lid)
        talk.attribution_store.save_attribution(
            mid, lid, "", "", "", "", datetime.fromtimestamp(created, UTC).isoformat(),
        )
    return req


def page(events, more=False):
    data = {"_embedded": {"events": events}, "_links": {"next": {"href": "more"}} if more else {}}
    return Mock(status_code=200, json=Mock(return_value=data))


@pytest.mark.asyncio
async def test_only_new_sales_talk_and_form_existing_at_transition(setup):
    same = _event(10200, 77)
    same["value_before"] = same["value_after"]
    setup.side_effect = [
        page([_event(9999, 77), _event(10100, 99, 11322658, 88756954), same], True),
        page([_event(10200, 77), _event(10200, 77), _event(10500, 80),
              _event(10300, 77, status=87609526), _event(10050, 99)]),
    ]
    await talk.scan()
    await talk.scan()
    assert setup.await_count == 2
    talk.meta_capi.send_crm_event.assert_awaited_once_with(
        "71", "QualifiedLead", amo_lead_id=77, source="amocrm_status", event_time=10200,
    )
    assert triggers._qualified_status_ids() == {87609522}
    assert await triggers.on_amo_status(77, 87609522, leadgen_id="71") is None
    assert triggers.event_for_status(88756954) is None
    assert triggers.event_for_status(142) == "Purchase"


@pytest.mark.asyncio
async def test_incomplete_history_cannot_advance_cursor(setup):
    setup.side_effect = [page([_event(10300, 77)], True), Mock(status_code=429)]
    with pytest.raises(ValueError):
        await talk.scan()
    with sqlite3.connect(delivery._DB_PATH) as db:
        assert not db.execute("SELECT * FROM capi_talk_cursor").fetchall()
    talk.meta_capi.send_crm_event.assert_not_awaited()


@pytest.mark.asyncio
async def test_off_by_default_no_history_backfill(setup, monkeypatch):
    monkeypatch.delenv("OISHA_CAPI_TALK_SINCE")
    await talk.scan()
    setup.assert_not_awaited()
    talk.meta_capi.send_crm_event.assert_not_awaited()


@pytest.mark.asyncio
async def test_old_telegram_card_cannot_bypass_transition(setup, monkeypatch):
    monkeypatch.setattr(triggers, "is_capi_operator", lambda uid: True)
    event = Mock(sender_id=1, answer=AsyncMock())
    assert [b["callback_data"] for b in triggers.capi_button_rows("71")[0]] == ["capi:p:71"]
    await triggers.handle_capi_callback(event, "capi:q:71")
    assert "Mazmunli suhbat" in event.answer.await_args.args[0]
    talk.meta_capi.send_crm_event.assert_not_awaited()


@pytest.mark.asyncio
async def test_overlapping_poll_does_not_rebind_or_skip_backoff(setup, monkeypatch):
    event = _event(10200, 77)
    event["value_before"][0]["lead_status"].pop("pipeline_id")
    assert not talk._talk(event, 10000, 11000)
    with sqlite3.connect(talk.attribution_store._DB_PATH) as db:
        db.execute("UPDATE lead_attribution SET created_at='bad-date' WHERE leadgen_id='72'")
    await talk._qualify("synthetic", 77, 10200)
    await talk.meta_capi_store.reserve("71", "QualifiedLead", 77, "amocrm_status", talk.meta_capi._config())
    monkeypatch.setattr(talk, "_match", Mock(side_effect=AssertionError("must retain original form")))
    await talk._qualify("synthetic", 77, 10200)
    talk.meta_capi.send_crm_event.assert_awaited_once()


def test_unconfirmed_recent_form_does_not_fall_through_to_previous_one(setup):
    with sqlite3.connect(delivery._DB_PATH) as db:
        db.execute("UPDATE deliveries SET amocrm_ok=0 WHERE leadgen_id='72'")
    assert talk._match(77, 10900) is None


@pytest.mark.asyncio
async def test_short_pickup_move_is_not_a_qualified_lead(setup, monkeypatch):
    seen = AsyncMock(side_effect=lambda lid, at: lid == 77)
    monkeypatch.setattr(talk, "moved_on_pickup", seen)
    setup.side_effect = [page([_event(10200, 77), _event(10300, 99)])]
    await talk.scan()
    talk.meta_capi.send_crm_event.assert_awaited_once_with(
        "73", "QualifiedLead", amo_lead_id=99, source="amocrm_status", event_time=10300,
    )
    seen.assert_any_await(77, 10200)
