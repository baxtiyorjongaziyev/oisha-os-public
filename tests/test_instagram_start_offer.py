"""START deb yozgan odam sinov holatida ham bitta tasdiqlangan javob oladi, boshqa yozishmasi saqlanmaydi."""
import time
from datetime import datetime, timezone

import pytest

from src.services.core.instagram import crm_inbox, crm_reply, start_offer
from tests.test_instagram_crm_deal import stored
from tests.test_instagram_crm_reply import crm, message, state  # noqa: F401

DEADLINE = start_offer.UNTIL


@pytest.fixture(autouse=True)
def trial_mode(crm, monkeypatch):  # noqa: F811
    monkeypatch.setenv("INSTAGRAM_CRM_REPLY", "test")
    monkeypatch.setattr(start_offer, "UNTIL", time.time() + 3600)


def test_only_the_word_itself():
    for text in ("START", " start! ", "Старт", "«START» 🔥"):
        assert start_offer.matches(text), text
    for text in ("startap", "qachon start?", "@start", "#start", "START paket qancha", "", None):
        assert not start_offer.matches(text), text


@pytest.mark.asyncio
async def test_start_is_answered_once_and_the_team_is_told(crm):  # noqa: F811
    message("START", chat="a")
    assert [await crm_reply.run_once(crm) for _ in range(2)] == [1, 0]
    assert crm.runs == [start_offer.TEXT]
    crm.model.assert_not_awaited()
    assert "START" in crm.team.call_args[0][0]
    message(start_offer.TEXT, uid="out", ago=0, chat="a", side="outgoing_message")
    assert state() == ["yuborildi"]
    message("Kafe ochyapman, 90 123 45 67", uid="m2", chat="a")
    message("start", uid="m3", chat="a")
    crm_inbox.clean(time.time())
    assert await crm_reply.run_once(crm) == 0
    assert stored() == [("mijoz", "START"), ("oisha", start_offer.TEXT)]


@pytest.mark.asyncio
async def test_waiting_start_survives_cleaning_and_a_person_goes_first(crm):  # noqa: F811
    message("START", chat="a")
    crm_inbox.clean(time.time())
    message("Salom, men yozaman", uid="t1", ago=0, chat="a", side="outgoing_message")
    assert await crm_reply.run_once(crm) == 0
    assert crm.runs == []


@pytest.mark.asyncio
async def test_other_clients_stay_untouched(crm):  # noqa: F811
    message("Logo qancha?", chat="b")
    message("startap uchun logo", uid="m2", chat="b")
    assert await crm_reply.run_once(crm) == 0
    assert stored() == []


@pytest.mark.asyncio
async def test_offer_stops_by_itself(crm, monkeypatch):  # noqa: F811
    message("START", chat="a")
    monkeypatch.setattr(start_offer, "UNTIL", time.time() - 1)
    message("START", uid="m2", chat="b")
    assert await crm_reply.run_once(crm) == 0
    assert crm.runs == [] and stored() == [("mijoz", "START")]


@pytest.mark.asyncio
async def test_start_without_an_open_deal_reaches_the_team(crm, monkeypatch):  # noqa: F811
    async def find(talk, crm):
        raise crm_reply.deals.NoDeal("")

    monkeypatch.setattr(crm_reply.deals, "find", find)
    message("START", ago=400, chat="a")
    assert await crm_reply.run_once(crm) == 0
    assert crm.runs == [] and crm.team.call_count == 1


@pytest.mark.asyncio
async def test_start_in_full_mode_is_not_repeated(crm, monkeypatch):  # noqa: F811
    monkeypatch.setenv("INSTAGRAM_CRM_REPLY", "1")
    message("START", chat="a")
    assert await crm_reply.run_once(crm) == 1
    message(start_offer.TEXT, uid="out", ago=0, chat="a", side="outgoing_message")
    message("START", uid="m2", ago=25, chat="a")
    await crm_reply.run_once(crm)
    crm.model.assert_awaited_once()
    assert crm.runs.count(start_offer.TEXT) == 1


def test_deadline_is_the_end_of_31_december_in_tashkent():
    assert datetime.fromtimestamp(DEADLINE, timezone.utc).isoformat() == "2026-12-31T19:00:00+00:00"
