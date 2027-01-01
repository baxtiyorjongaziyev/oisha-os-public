"""Synthetic evidence for both stale warnings and the independent ownership writer."""
import pytest

from src.services.call_analytics import stale_leads as st
from tests.test_seller_ownership import (
    DAY,
    PHONE,
    FakeAmo,
    Resp,
    T,
    call,
    contact,
    lead,
    touch,
)
from tests.test_seller_ownership import run as assign
from tests.test_stale_leads import Amo, note, run


def connected(entity=50, ts=T - 10 * DAY, **params):
    return {"entity_id": entity, "created_at": ts, "note_type": "call_out",
            "params": {"duration": 31, "call_status": 4, **params}}


def callback(**fields):
    return {"entity_id": 7, "entity_type": "leads", "complete_till": T + 4 * DAY, "task_type_id": 1,
            "created_by": 12, "is_completed": False, "text": "Next week callback", **fields}


class Evidence:
    """Generic http fake reads pages and validates the bulk link projection."""
    def get(self, url, params, timeout):
        p = dict(params)
        if url.endswith("/leads"):
            assert p["with"] == "contacts"
        if url.endswith("/tasks"):
            assert p["filter[is_completed]"] == 0
            return Resp(200, {"_embedded": {"tasks": list(self.tasks)}})
        if url.endswith("/notes") and "filter[note_type][]" in p:
            kind = url.split("/")[-2]
            if kind == "contacts":
                if self.failure:
                    return self.failure
                pages = self.contact_pages
            else:
                pages = [self.on_lead]
            page = p["page"]
            links = {"next": {"href": "next"}} if page < len(pages) else {}
            return Resp(200, {"_links": links, "_embedded": {"notes": list(pages[page - 1])}})
        return super().get(url, params, timeout)

    failure = None
    contact_pages = ((),)
    on_lead = ()
    tasks = ()


class Morning(Evidence, Amo):
    pass


class Hourly(Evidence, FakeAmo):
    pass


def hourly():
    return Hourly([contact(50, PHONE, [7])], [lead(7, "Sigmon")])


def test_connected_call_on_second_page_prevents_reminder_and_pending_offer():
    crm = Morning([lead(7, "Sigmon", contacts=(23, 50)), lead(8, "Sigmon", contacts=(52,)),
                   lead(9, "Sigmon", contacts=(53,)), lead(10, "Sigmon", contacts=(54,))],
                  notes=[note(7, T - DAY, st.REMIND_PREFIX)])
    crm.contact_pages = [[connected(ts=T - DAY, duration=0, call_status=6)],
                         [connected(), connected(entity=52), connected(entity=54, duration=0)]]
    crm.on_lead = [connected(entity=9) | {"note_type": "call_in"}]
    p = run(crm)
    assert p.offer == [] and p.remind == {"sigmona": [(10, "L10")]}
    assert [url for url, _ in crm.posts] == ["https://x/api/v4/leads/10/notes"]


def test_old_false_marker_cannot_release_lead_when_recent_contact_ages_out():
    crm = Morning([lead(7, "Sigmon")], notes=[note(7, T - 6 * DAY, st.REMIND_PREFIX)])
    crm.contact_pages = [[connected(ts=T - 16 * DAY)]]
    p = run(crm)
    assert not p.offer and p.remind == {"sigmona": [(7, "L7")]}


def test_linked_call_also_prevents_hourly_transfer():
    crm = hourly()
    crm.contact_pages = [[connected(), connected(ts=T - DAY, duration=0, call_status=6)]]
    item, = assign(crm, [call(PHONE, 1, T - 300)])
    assert item.kind == "kept"
    assert not crm.patches and not crm.posts


@pytest.mark.parametrize("evidence", ["owner_at_11", "near_miss", "chat_at_miss", "chat_at_connection"])
def test_missed_attempt_does_not_hide_real_contact_before_first_connection(evidence):
    crm = hourly()
    missed, spoke = T - 6 * 3600, T - 3600  # 09:00, 14:00
    crm.lead_events = [touch(missed)]
    if evidence.startswith("chat"):
        ts = missed if evidence == "chat_at_miss" else spoke - 10
        crm.lead_events.append(touch(ts, "outgoing_chat_message"))
    else:
        crm.contact_pages = [[connected(ts=T - 4 * 3600 if evidence == "owner_at_11" else missed + 30)]]
    item, = assign(crm, [call(PHONE, 0, missed), call(PHONE, 1, spoke)])
    assert item.kind == "kept" and item.days == 0
    assert not crm.patches and not crm.posts


def test_callers_own_note_with_small_clock_skew_does_not_block_transfer():
    crm = hourly()
    crm.contact_pages = [[connected(ts=T - 320)]]
    item, = assign(crm, [call(PHONE, 1, T - 300)])
    assert item.kind == "reassigned" and item.applied
    assert len(crm.patches) == 1


@pytest.mark.parametrize("kind, expected", [("outgoing_call", "reassigned"), ("incoming_call", "kept")])
def test_missed_outgoing_attempt_explains_only_its_own_event(kind, expected):
    crm = hourly()
    missed, spoke = T - 6 * 3600, T - 300
    crm.lead_events = [touch(missed, kind)]
    item, = assign(crm, [dict(call(PHONE, 0, missed), direction=1), call(PHONE, 1, spoke)])
    assert item.kind == expected
    assert bool(crm.patches) == (expected == "reassigned")


@pytest.mark.parametrize("broken", [True, False])
def test_callback_added_during_lead_refresh_blocks_transfer(monkeypatch, broken):
    crm = hourly()
    get = crm.get
    reads = 0

    def delayed(url, params, timeout):
        nonlocal reads
        if url.endswith("/leads"):
            reads += 1
            if reads == 2:
                crm.tasks = [callback()]
        if broken and reads == 2 and url.endswith("/tasks"):
            return Resp(403)
        return get(url, params, timeout)

    monkeypatch.setattr(crm, "get", delayed)
    assert assign(crm, [call(PHONE, 1, T - 300)]) == []
    assert reads == 2 and not crm.patches and not crm.posts


def test_advertised_page_returning_204_blocks_both_writers(monkeypatch):
    am = Morning([lead(7, "Sigmon")], notes=[note(7, T - DAY, st.REMIND_PREFIX)])
    hr = hourly()

    def missing_page(crm):
        get = crm.get

        def fetch(url, params, timeout):
            if url.endswith("/contacts/notes") and dict(params)["page"] == 2:
                return Resp(204)
            return get(url, params, timeout)

        crm.contact_pages = [[connected(duration=0)], [connected()]]
        monkeypatch.setattr(crm, "get", fetch)

    missing_page(am)
    missing_page(hr)
    assert run(am) is None and not am.posts
    assert assign(hr, [call(PHONE, 1, T - 300)]) == [] and not hr.patches and not hr.posts


def test_open_manual_callback_protects_both_paths_without_claiming_a_call():
    am = Morning([lead(7, "Sigmon")], notes=[note(7, T - DAY, st.REMIND_PREFIX)])
    hr = hourly()
    am.tasks = hr.tasks = [callback(text="Next week aloqa")]
    p = run(am)
    assert not p.remind and not p.offer and not am.posts
    assert assign(hr, [call(PHONE, 1, T - 300)]) == [] and not hr.patches


def test_bot_tasks_completed_tasks_and_unrelated_activity_do_not_reset_clock():
    am = Morning([lead(7, "Sigmon")], notes=[note(7, T - DAY, st.REMIND_PREFIX)])
    am.tasks = [callback(is_completed=True), callback(created_by=0), callback(text="Oisha-OS: callback"),
                callback(complete_till=T - DAY), callback(text="Update cost"), callback(entity_id=8)]
    am.contact_pages = [[connected(entity=123), connected(ts=T - 22 * DAY), connected(duration=0)]]
    assert run(am).offer == [(7, "L7", "sigmona")]


@pytest.mark.parametrize("broken", [Resp(403), Resp(200, {"_embedded": {}})])
def test_unknown_history_cannot_trigger_writes(broken):
    am = Morning([lead(7, "Sigmon")], notes=[note(7, T - DAY, st.REMIND_PREFIX)])
    hr = hourly()
    am.failure = hr.failure = broken
    assert run(am) is None and not am.posts
    assert assign(hr, [call(PHONE, 1, T - 300)]) == [] and not hr.patches


def test_missing_contact_projection_is_not_silence():
    ld = lead(7, "Sigmon")
    del ld["_embedded"]["contacts"]
    crm = Morning([ld])
    assert run(crm) is None and not crm.posts
