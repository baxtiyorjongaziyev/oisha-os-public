from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from types import SimpleNamespace as NS

import pytest

from src.services.core.meetings.models import ContextMessage
from src.services.core.meetings import invite_workflow as invite

TZ = ZoneInfo("Asia/Tashkent")
NOW = datetime(2026, 12, 22, 13, 7, tzinfo=TZ)


def context(*texts):
    return [ContextMessage(t, out, created_at=NOW) for out, t in texts]


def agreed():
    return context((True, "Biz U-enterdamiz, shanba qulaymi?"), (False, "Bo‘ladi 2-3"),
                   (True, "Unday bo‘lsa shanba kuni soat 14:00 da U-enterda ko‘rishamiz. Kelishdik."),
                   (False, "Lokatsiya tashab qo‘ying"))


def test_confirmed_weekday_meeting_uses_exact_time_and_no_transcript():
    candidate = invite.confirmed_meeting(agreed(), NOW, "Artur")
    assert candidate.start_time.isoformat() == "2026-12-26T14:00:00+05:00"
    assert "U-ENTER" in candidate.location
    assert "Lokatsiya tashab" not in candidate.description
    assert candidate.end_time == candidate.start_time + timedelta(hours=1)


@pytest.mark.parametrize("texts", [
    [(True, "Shanba yoki yakshanba soat 14:00 da uchrashsak?"), (False, "Bo‘ladi")],
    [(False, "shanba soat 14:00 U-enterda ko‘rishamiz. Kelishdik")],
    [(True, "Shanba 14:00 da ko‘rishamiz. Kelishdik"), (False, "Yo‘q, kelolmayman")],
    [(False, "Bo‘ladi"), (True, "Shanba 14:00 yoki 15:00 da uchrashamiz. Kelishdik")],
])
def test_ambiguous_or_rejected_meeting_not_drafted(texts):
    assert invite.confirmed_meeting(context(*texts), NOW, "Artur") is None


class DB:
    def __init__(self): self.state = {}
    async def get_state(self, key, default=""): return self.state.get(key, default)
    async def set_state(self, key, value): self.state[key] = value


class Calendar:
    def __init__(self): self.calls = []
    def invite_guest(self, **kwargs):
        self.calls.append(kwargs)
        return {"id": "abc", "attendees": [{"email": kwargs["email"]}]}


@pytest.mark.asyncio
async def test_draft_email_and_invite_each_require_approval_and_dedupe():
    messages, requests = [], []
    async def notify(text): messages.append(text)
    async def send(chat_id, text): requests.append((chat_id, text))
    db, cal = DB(), Calendar()
    flow = invite.MeetingInviteWorkflow(db, cal, notify_owner=notify)
    assert await flow.observe(101, "Artur", agreed(), NOW)
    assert len(messages) == 1 and not requests and not cal.calls
    assert await flow.observe(101, "Artur", agreed(), NOW)
    assert len(messages) == 1
    row = await flow.load(101)
    assert await flow.approve_email(101, row["token"], now=NOW, send=send)
    assert len(requests) == 1
    assert not await flow.approve_email(101, row["token"], now=NOW, send=send)
    assert await flow.receive_email(101, "artur@example.com", NOW, incoming=True, forwarded=False)
    assert len(messages) == 2 and not cal.calls
    row = await flow.load(101)
    assert await flow.approve_invite(101, row["token"], now=NOW)
    assert len(cal.calls) == 1
    assert not await flow.approve_invite(101, row["token"], now=NOW)
    assert cal.calls[0]["email"] == "artur@example.com"
    assert "Lokatsiya tashab" not in cal.calls[0]["description"]


@pytest.mark.asyncio
async def test_email_from_wrong_chat_forward_or_outgoing_cannot_invite():
    flow = invite.MeetingInviteWorkflow(DB(), Calendar())
    assert await flow.observe(101, "Artur", agreed(), NOW)
    assert not await flow.receive_email(102, "other@example.com", NOW, incoming=True, forwarded=False)
    assert not await flow.receive_email(101, "other@example.com", NOW, incoming=False, forwarded=False)
    assert not await flow.receive_email(101, "other@example.com", NOW, incoming=True, forwarded=True)
    assert not await flow.receive_email(101, "a@x.com b@x.com", NOW, incoming=True, forwarded=False)


def test_calendar_attendee_invites_once_and_no_raw_chat():
    from src.services.core.gcalendar import GoogleCalendarSync
    from tests.test_gcalendar import _Execute

    class Events:
        def __init__(self): self.saved, self.calls = None, []
        def get(self, **kw):
            return _Execute(result=self.saved) if self.saved else _Execute(error=RuntimeError("404 not found"))
        def list(self, **kw): return _Execute(result={"items": []})
        def insert(self, **kw):
            self.calls.append(kw)
            self.saved = kw["body"]
            return _Execute(result=self.saved)

    events = Events()
    cal = GoogleCalendarSync.__new__(GoogleCalendarSync)
    cal.service = NS(events=lambda: events, calendarList=lambda: NS(list=lambda **kw: _Execute(result={"items": []})))
    cal.calendar_id = "primary"
    args = dict(event_key="a"*64, chat_id=101, email="artur@example.com", summary="Artur - Uchrashuv",
                start_time="2026-12-26T14:00:00+05:00", end_time="2026-12-26T15:00:00+05:00",
                location="U-ENTER", description="Telegram orqali kelishilgan uchrashuv.")
    assert cal.invite_guest(**args)["id"] == "a"*64
    assert cal.invite_guest(**args)["id"] == "a"*64
    assert len(events.calls) == 1
    call = events.calls[0]
    assert call["sendUpdates"] == "all" and call["body"]["attendees"] == [{"email": "artur@example.com"}]
    assert "conferenceData" not in call["body"]


async def test_scheduler_captures_email_after_context_has_rolled_out():
    from src.services.core.meetings.scheduler import TelegramMeetingScheduler

    notes = []
    async def notify(text): notes.append(text)
    db, cal = DB(), Calendar()
    scheduler = TelegramMeetingScheduler(db, cal, invite_owner_id=42, invite_notify=notify)
    # No actual Telegram or Calendar API calls; only mock local events and DB.
    flow = scheduler.invites
    await flow.observe(101, "Artur", agreed(), NOW)
    class Event:
        is_private, chat_id, sender_id, out = True, 101, 101, False
        message = NS(text="artur@example.com", date=NOW, fwd_from=None, out=False)
        async def get_chat(self): return NS(id=101, first_name="Artur", bot=False)
    class Client:
        async def get_me(self): return NS(id=42)
        async def get_messages(self, chat_id, limit=10): return []
    # Timestamp is fixed to the fixture; no other context is available.
    await scheduler.process_event(Event(), Client())
    assert (await flow.load(101))["status"] == "ready"
    assert len(notes) == 2 and not cal.calls


async def test_revised_email_invalidates_old_approval():
    flow = invite.MeetingInviteWorkflow(DB(), Calendar())
    await flow.observe(101, "Artur", agreed(), NOW)
    assert await flow.receive_email(101, "first@example.com", NOW, incoming=True, forwarded=False)
    first = await flow.load(101)
    assert await flow.receive_email(101, "second@example.com", NOW, incoming=True, forwarded=False)
    assert not await flow.approve_invite(101, first["token"], now=NOW)
    second = await flow.load(101)
    assert second["email"] == "second@example.com" and second["token"] != first["token"]


def test_other_explicit_venue_is_supported():
    messages = context((True, "Manzil: Amir Temur ko‘chasi 10"), (False, "Bo‘ladi"),
                       (True, "Shanba soat 14:00 da ko‘rishamiz. Kelishdik."))
    assert invite.confirmed_meeting(messages, NOW, "Aziz").location == "Amir Temur ko‘chasi 10"


async def test_cancelled_pending_meeting_cannot_be_invited():
    flow = invite.MeetingInviteWorkflow(DB(), Calendar())
    await flow.observe(101, "Artur", agreed(), NOW)
    await flow.receive_email(101, "artur@example.com", NOW, incoming=True, forwarded=False)
    old = await flow.load(101)
    assert await flow.active_or_cancel(101, "Bugun kelolmayman", NOW)
    assert not await flow.approve_invite(101, old["token"], now=NOW)
    assert not flow.calendar.calls


def test_payment_agreement_is_not_a_meeting():
    messages = context((True, "Biz U-ENTERdamiz"), (False, "Bo‘ladi"),
                       (True, "Shanba kuni 14:00 da pul to‘laysiz. Kelishdik."))
    assert invite.confirmed_meeting(messages, NOW, "Aziz") is None


async def test_owner_command_rejects_other_chat():
    flow = invite.MeetingInviteWorkflow(DB(), Calendar())
    await flow.observe(101, "Artur", agreed(), NOW)
    row = await flow.load(101)
    event = NS(is_private=True, out=True, sender_id=42, chat_id=101,
               message=NS(text=f"/calendar_email 101 {row['token']}"))
    assert await invite.handle_owner_command(event, None, flow, 42)
    assert (await flow.load(101))["status"] == "needs_email"

@pytest.mark.parametrize("text", [
    "Mana emailim: artur@example.com",
    "Mening Gmailim artur@example.com.",
    "Emailim artur@example.com, shu.",
])
def test_accept_explicit_address_in_sentence(text):
    assert invite._one_email(text) == "artur@example.com"


@pytest.mark.parametrize("text", [
    "Boshqa odamning emaili: artur@example.com",
    "Mana emailim: a@x.com yoki b@x.com",
    "Emailim: artur@example.com, lekin bunga yubormang",
    "https://example.com/artur@example.com",
])
def test_decline_ambiguous_or_unrelated_email_sentence(text):
    assert invite._one_email(text) is None


def test_calendar_overlap_blocks_different_title_but_allows_work_hours_and_touching_lunch():
    from src.services.core.gcalendar import GoogleCalendarSync
    from tests.test_gcalendar import _Execute

    def item(id, title, start, end, **extra):
        return dict(id=id, summary=title, start={"dateTime": start}, end={"dateTime": end}, **extra)

    class Events:
        def __init__(self):
            self.calls = []
            self.conflicts = []
        def get(self, **kw): return _Execute(error=RuntimeError("404 not found"))
        def list(self, **kw):
            if kw["calendarId"] == "primary":
                return _Execute(result={"items": [
                    item("work", "Asosiy ish vaqti", "2026-12-26T10:00:00+05:00", "2026-12-26T19:00:00+05:00", recurringEventId="daily"),
                    item("lunch", "Obed", "2026-12-26T13:00:00+05:00", "2026-12-26T14:00:00+05:00"),
                ]})
            return _Execute(result={"items": self.conflicts})
        def insert(self, **kw):
            self.calls.append(kw)
            return _Execute(result=kw["body"])

    events = Events()
    cal = GoogleCalendarSync.__new__(GoogleCalendarSync)
    cal.service = NS(events=lambda: events, calendarList=lambda: NS(list=lambda **kw: _Execute(result={"items": [
        {"id":"owner", "primary":True, "selected":True}, {"id":"other", "selected":True}, {"id":"hidden", "selected":False},
    ]})))
    cal.calendar_id = "primary"
    args = dict(event_key="a"*64, chat_id=101, email="artur@example.com", summary="Artur - Uchrashuv",
                start_time="2026-12-26T14:00:00+05:00", end_time="2026-12-26T15:00:00+05:00",
                location="U-ENTER", description="Telegram orqali kelishilgan uchrashuv.")
    events.conflicts = [item("appointment", "Team meeting", "2026-12-26T14:15:00+05:00", "2026-12-26T14:45:00+05:00")]
    assert cal.invite_guest(**args) == {"conflict": True}
    assert not events.calls
    events.conflicts = []
    assert cal.invite_guest(**args)["id"] == "a"*64
    assert len(events.calls) == 1


async def test_conflict_is_distinguished_from_uncertain_delivery():
    db = DB()
    cal = Calendar()
    cal.invite_guest = lambda **kwargs: {"conflict": True}
    flow = invite.MeetingInviteWorkflow(db, cal)
    await flow.observe(101, "Artur", agreed(), NOW)
    await flow.receive_email(101, "artur@example.com", NOW, incoming=True, forwarded=False)
    old = await flow.load(101)
    assert not await flow.approve_invite(101, old["token"], now=NOW)
    assert (await flow.load(101))["status"] == "calendar_conflict"
    assert not await flow.approve_invite(101, old["token"], now=NOW)
