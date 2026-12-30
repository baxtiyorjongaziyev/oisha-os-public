"""Bir nechta bitimi bor kontakt qoʻngʻiroqlari tahlildan tushib qolmasin."""
import time
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.services.call_analytics.contact_routing import (
    ROUTING_KEY, choose_lead, dispatch_flags, route_shared_contact_call,
)
from src.services.core.call_analyzer import CallAnalyzer

WON, LOST, OPEN = 142, 143, 88871066
MAIN = {"id": 1, "name": "Asosiy", "status_id": WON, "price": 9_000_000, "created_at": 100}
PAYMENT = {"id": 2, "name": "Toʻlov", "status_id": WON, "price": 0, "created_at": 200}
REPEAT = {"id": 3, "name": "Takror", "status_id": WON, "price": 0, "created_at": 300}


def _note(age: int = 60, duration: int = 94) -> dict:
    return {
        "id": 70, "entity_id": 30, "note_type": "call_in", "created_at": int(time.time()) - age,
        "params": {"uniq": "555", "duration": duration, "link": "https://cdn.example.com/a.mp3"},
    }


def _analyzer(leads: list, processed: bool = False) -> CallAnalyzer:
    by_id = {ld["id"]: ld for ld in leads}
    amocrm = MagicMock()
    amocrm.get_contact_linked_leads = AsyncMock(return_value=[{"id": i} for i in by_id])
    amocrm.get_lead = AsyncMock(side_effect=lambda lead_id: by_id.get(lead_id))
    analyzer = CallAnalyzer(amocrm=amocrm, db=MagicMock())
    analyzer._is_call_processed = AsyncMock(return_value=processed)
    analyzer.process_call_recordings_for_lead = AsyncMock(return_value=1)
    return analyzer


def test_closed_contact_uses_the_biggest_won_lead():
    assert choose_lead([MAIN, PAYMENT, REPEAT]) == (MAIN, False)


def test_open_lead_wins_over_closed_ones():
    fresh = {"id": 4, "name": "Qadoq", "status_id": OPEN, "price": 0, "created_at": 50}
    assert choose_lead([MAIN, fresh, REPEAT]) == (fresh, False)


def test_two_open_leads_take_the_newest_and_are_marked():
    first = {"id": 4, "name": "A", "status_id": OPEN, "created_at": 50}
    second = {"id": 5, "name": "B", "status_id": OPEN, "created_at": 60}
    assert choose_lead([first, second]) == (second, True)


def test_lost_lead_is_used_only_when_nothing_else_is_left():
    lost = {"id": 6, "name": "C", "status_id": LOST, "price": 90_000_000, "created_at": 400}
    assert choose_lead([lost, PAYMENT])[0] == PAYMENT
    assert choose_lead([lost])[0] == lost
    assert choose_lead([]) == (None, False)


def test_synthetic_leads_are_never_chosen():
    fake = {"id": 7, "name": "Synthetic test 1", "status_id": OPEN, "created_at": 500}
    assert choose_lead([fake, MAIN]) == (MAIN, False)
    assert choose_lead([fake, {**fake, "id": 8}]) == (None, False)


@pytest.mark.asyncio
async def test_scan_analyzes_a_fresh_call_of_a_contact_with_several_leads():
    analyzer = _analyzer([PAYMENT, REPEAT, MAIN])
    analyzer.amocrm.get_recent_contact_call_notes = AsyncMock(return_value=[_note()])

    stats = await analyzer.analyze_recent_contact_calls(limit=20, min_call_duration_seconds=10)

    assert (stats["contact_calls_processed"], stats["contact_calls_ambiguous"]) == (1, 0)
    call = analyzer.process_call_recordings_for_lead.await_args
    assert call.args == (1,)
    assert call.kwargs["call_notes_override"][0][ROUTING_KEY] == {"several_open": False}


@pytest.mark.asyncio
@pytest.mark.parametrize("note, processed", [
    (_note(age=25 * 3600), False),  # eski qoʻngʻiroq guruhga toʻkilmaydi
    (_note(duration=4), False),
    (_note(), True),
])
async def test_old_short_and_done_calls_cost_no_lead_requests(note, processed):
    analyzer = _analyzer([MAIN, PAYMENT], processed)
    lead, _ = await route_shared_contact_call(analyzer, note, [{"id": 1}, {"id": 2}], 10)
    assert lead is None
    analyzer.amocrm.get_lead.assert_not_awaited()


@pytest.mark.asyncio
async def test_unreadable_lead_leaves_the_call_for_the_next_scan():
    analyzer = _analyzer([MAIN])
    assert (await route_shared_contact_call(analyzer, _note(), [{"id": 1}, {"id": 99}]))[0] is None


def test_dispatch_flags_protect_unclear_leads_and_private_calls():
    assert dispatch_flags(_note(), "Shaxsiy") == {}  # bitta bitimli kontakt: avvalgidek
    clear = {**_note(), ROUTING_KEY: {"several_open": False}}
    assert dispatch_flags(clear, "Mijoz") == {"automate": True, "notify": True}
    assert dispatch_flags(clear, "Shaxsiy")["notify"] is False
    assert dispatch_flags({**_note(), ROUTING_KEY: {"several_open": True}}, "Mijoz")["automate"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("flags, posted, automated", [
    ({}, 1, 1), ({"automate": False, "notify": True}, 1, 0), ({"automate": True, "notify": False}, 0, 1),
])
async def test_direct_write_respects_the_flags(monkeypatch, flags, posted, automated):
    route = AsyncMock()
    monkeypatch.setattr("src.services.call_analytics.runner.route_call_crm", route)
    analyzer = _analyzer([MAIN])
    analyzer.amocrm.add_lead_tag = AsyncMock()
    for name in ("_create_follow_up_task", "_log_call_analysis", "_notify_telegram_call_analysis", "_sync_call_to_customer_360"):
        setattr(analyzer, name, AsyncMock(return_value=""))
    await analyzer._dispatch_direct_crm_write(
        1, "", "555", 94, None, "", "", "Mijoz", "x", "Ijobiy", "N/A", "matn", {}, ["izoh"], **flags,
    )
    assert analyzer._notify_telegram_call_analysis.await_count == posted
    assert route.await_count == automated
    analyzer.amocrm.add_lead_note.assert_called_once()
