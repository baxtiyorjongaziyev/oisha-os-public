"""Suhbatni Oisha olib borayotganda sotuvchi «javob bering» deb shoshiltirilmaydi, navbat unga kelganda esa eslatiladi."""
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from src.schedulers import speed_to_lead as stl
from src.services.core.instagram import crm_inbox, crm_reply
from tests.test_instagram_crm_reply import ASK, LEAD, crm, message  # noqa: F401
from tests.test_instagram_crm_reply_notes import turn
from tests.test_instagram_crm_reply_team import notes
from tests.test_speed_to_lead import _FakeAmo, _run, harness  # noqa: F401


@pytest.fixture
def remind(crm, monkeypatch, harness):  # noqa: F811
    """Bitim bir soat oldin ochilgan. `later` daqiqadan keyin sotuv guruhiga nima ketishini qaytaradi."""
    monkeypatch.setattr(stl, "elapsed_business_min", lambda since, now: max(0.0, (now - since) / 60))
    monkeypatch.setattr(stl, "is_work_time", lambda now: True)

    def run(later=0, events=()):
        now = time.time() + later * 60
        stl.save_state({"since": time.time() - 7200, "leads": {}}, now)  # eslatma bitimdan oldin yoqilgan
        harness.clear()
        lead = {"id": LEAD, "created_at": int(time.time()) - 3600, "status_id": 1, "responsible_user_id": 7}
        with ThreadPoolExecutor(1) as other:  # bu yerda oʻz sikli ishlayapti, _run esa yangisini ochadi
            other.submit(_run, _FakeAmo([lead], {}), {LEAD: list(events)}, monkeypatch, now=now).result()
        return [action for action, _ in harness]
    return run


@pytest.mark.asyncio
async def test_seller_is_not_hurried_while_oisha_leads(crm, monkeypatch, remind):  # noqa: F811
    assert remind() == ["escalate"]  # Oisha yozishmagan bitim: odatdagi eslatma
    await turn(crm, monkeypatch, "Logo kerak", ASK, "m1")
    assert remind() == remind(later=300) == []


@pytest.mark.asyncio
async def test_seller_time_starts_when_the_number_is_given(crm, monkeypatch, remind):  # noqa: F811
    await turn(crm, monkeypatch, "Raqamim 90 123 45 67", "Rahmat!", "m1")
    assert [remind(later=minutes) for minutes in (5, 20, 50)] == [[], ["remind"], ["escalate"]]
    call = {"type": "outgoing_chat_message", "created_by": 7, "created_at": int(time.time()) + 600}
    assert remind(later=20, events=[call]) == ["answered"]  # raqamdan keyin 10 daqiqada


@pytest.mark.asyncio
async def test_seller_is_reminded_when_oisha_called_for_a_person(crm, monkeypatch, remind):  # noqa: F811
    await turn(crm, monkeypatch, "Pulimni qaytaring", "Jamoamiz koʻradi.", "m1", service_request=False, odam="shikoyat")
    assert [remind(later=minutes) for minutes in (5, 20)] == [[], ["remind"]]


@pytest.mark.asyncio
async def test_finished_talk_needs_nobody(crm, monkeypatch, remind):  # noqa: F811
    await turn(crm, monkeypatch, "Logo kerak", "Kerak boʻlsa yozing.", "m1")
    await turn(crm, monkeypatch, "👍", "x", "m2")
    assert remind(later=60) == []


@pytest.mark.asyncio
async def test_reminder_survives_a_broken_database_and_the_switch_off(crm, monkeypatch, remind):  # noqa: F811
    await turn(crm, monkeypatch, "Logo kerak", ASK, "m1")
    monkeypatch.setenv("INSTAGRAM_CRM_REPLY", "0")
    assert remind() == ["escalate"]
    monkeypatch.setenv("INSTAGRAM_CRM_REPLY", "1")
    monkeypatch.setattr(crm_inbox, "seller_clock", lambda *_: 1 / 0)
    assert remind() == ["escalate"] and crm_reply.mode() == "on"


@pytest.mark.asyncio
@pytest.mark.parametrize("said,answer,tag", [
    ("Odam bilan gaplashsam boʻladimi?", "Jamoamizdan yozishadi. Nima kerak edi?", {"odam": "odam soʻradi"}),
    ("6 oyga boʻlsa boʻladimi?", "Buni jamoadan aniqlab aytamiz. Logo kerakmi?", {}),
    ("Ofisga boraman", "Seshanba 11:00 da uchrashamiz, jamoamiz vaqtni tasdiqlaydi.", {}),
    ("Raqamim 90 123 45 678", "Rahmat!", {}),
    ("Pulimni qaytaring", "Jamoamiz koʻradi.", {"service_request": False, "odam": "shikoyat"}),
])
async def test_seller_is_reminded_when_oisha_answered_but_the_team_must_act(crm, monkeypatch, remind, said, answer, tag):  # noqa: F811
    await turn(crm, monkeypatch, said, answer, "m1", **tag)
    assert len(notes(crm)) == 1
    await turn(crm, monkeypatch, "Xoʻp, kutaman", "Yaxshi, savol boʻlsa yozing.", "m2")  # suhbat davom etaversa ham
    await turn(crm, monkeypatch, "🙏", "x", "m3")
    crm_inbox.clean(time.time() + 12 * 3600)  # tunda yozgan mijoz ertalab eslatiladi
    assert [remind(later=minutes) for minutes in (5, 20, 50)] == [[], ["remind"], ["escalate"]]


def test_client_who_keeps_writing_does_not_push_the_reminder_away(crm):  # noqa: F811
    now = int(time.time())
    for number, minute in enumerate((0, 10, 20)):
        at = now + minute * 60
        crm_inbox._add(f"m{number}", "chat", 5, LEAD, "Ali", crm_inbox.CLIENT, "Pulimni qaytaring", at)
        crm_inbox.hold(crm_inbox.Talk("chat", 5, LEAD, "Ali", f"m{number}", at, "Pulimni qaytaring"), at)
        crm_inbox.first("chat", at)
    assert crm_inbox.seller_clock(LEAD, now + 1500) == now


def test_only_the_end_of_an_endless_talk_is_read(crm):  # noqa: F811
    now = int(time.time())
    for number in range(500):
        side = crm_inbox.CLIENT if number % 2 else crm_inbox.OISHA
        crm_inbox._add(f"m{number}", "chat", 5, LEAD, "Ali", side, f"gap {number}", now - 1000 + number)
    talk, = crm_inbox.waiting(now, pause=1, human_wait=1, window=86400)
    assert (talk.text, len(talk.history), talk.history[-1]["content"]) == ("gap 499", 199, "gap 498")
