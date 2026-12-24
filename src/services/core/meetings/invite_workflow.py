"""Owner-approved Calendar invitations from concrete private-chat agreements."""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import secrets
from datetime import datetime, timedelta
from typing import Any, Callable, Awaitable

from .models import ContextMessage, MeetingCandidate, TZ, _parse_explicit_date, _parse_time

_DAYS = {"dushanba": 0, "seshanba": 1, "chorshanba": 2, "payshanba": 3,
         "juma": 4, "shanba": 5, "yakshanba": 6}
_EMAIL = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
_ASK = "Uchrashuvni Google Calendar orqali belgilash uchun emailingizni yubora olasizmi?"
_UENTER = "U-ENTER Innovation Center, Shahrisabz 25, Toshkent"


def _plain(text: str) -> str:
    return re.sub(r"[ʻʼ‘’`']", "", text.lower())


def _date(text: str, reference: datetime) -> datetime | None:
    days = {day for day in _DAYS if re.search(rf"\b{day}(?:ga|da|gi)?\b", text.lower())}
    if len(days) > 1:
        return None
    explicit = _parse_explicit_date(text, reference)
    if explicit:
        return explicit
    if not days:
        return None
    delta = (_DAYS[next(iter(days))] - reference.weekday()) % 7
    return (reference + timedelta(days=delta)).replace(hour=0, minute=0, second=0, microsecond=0)


def _owner_location(messages: list[ContextMessage]) -> str:
    owner = [m.text for m in messages if m.is_outgoing]
    for text in reversed(owner):
        if re.search(r"\bu[\s-]*enter\w*", _plain(text)):
            return _UENTER
        for line in text.splitlines():
            match = re.fullmatch(r"\s*(?:manzil|uchrashuv manzili|lokatsiya)\s*:\s*(.{4,150})\s*", line, re.I)
            if match and not _EMAIL.search(match.group(1)):
                return match.group(1).strip()
    return ""


def confirmed_meeting(messages: list[ContextMessage], now: datetime, name: str) -> MeetingCandidate | None:
    """Owner's actual final agreement, with participant assent and single exact time."""
    usable = [m for m in messages if not getattr(m, "is_forwarded", False)]
    for i in range(len(usable) - 1, -1, -1):
        msg = usable[i]
        text = _plain(msg.text)
        if not msg.is_outgoing or "?" in text or not re.search(r"\b(?:kelishdik|belgiladik|yozib qoydim)\b", text):
            continue
        if re.search(r"\b(?:yoki|balki|ikkilan|emas)\b", text):
            return None
        if not re.search(r"\b(?:korishamiz|uchrashamiz|uchrashuv|keling|kelishingiz|suhbat)\b", text):
            continue
        when = (msg.created_at or now).astimezone(TZ)
        date, clock = _date(msg.text, when), _parse_time(msg.text)
        if not date or not clock:
            continue
        if not any(re.search(r"\b(?:boladi|qulay|kelaman|roziman|mayli|hop|xop|ha)\b", _plain(m.text))
                   for m in usable[max(0, i-6):i] if not m.is_outgoing):
            # A direct confirmation after the owner's final proposal is also valid.
            if not any(re.search(r"\b(?:boladi|qulay|kelaman|roziman|mayli|hop|xop|ha)\b", _plain(m.text))
                       for m in usable[i+1:] if not m.is_outgoing):
                return None
        if any(re.search(r"\b(?:kelolmayman|kela olmayman|bekor|qoldiraylik|boshqa vaqt|yoq)\b", _plain(m.text))
               for m in usable[i+1:]):
            return None
        start = date.replace(hour=clock[0], minute=clock[1], second=0, microsecond=0)
        if start <= now or start > now + timedelta(days=60):
            return None
        # The known office address is owner-confirmed. Do not copy message text into guest-visible Calendar.
        location = _owner_location(usable[:i+1])
        if not location:
            return None  # no inferred venue or automatic online meeting
        return MeetingCandidate(summary=f"{name} - Uchrashuv", start_time=start, end_time=start+timedelta(hours=1),
                                location=location, description="Telegram orqali kelishilgan uchrashuv.", confidence=1.0)
    return None


def _one_email(text: str) -> str | None:
    if len(text) > 250 or "\n" in text or re.search(r"https?://", text, re.I):
        return None
    matches = _EMAIL.findall(text)
    if len(matches) != 1:
        return None
    # Accept a plain address or a short explicit email label; never infer from unrelated message text.
    cleaned = text.strip().strip(" .")
    if not re.fullmatch(r"(?:(?:(?:mana|mening)\s+)?(?:email|e-mail|gmail|pochta|emailim|gmailim|pochtam)\s*[:=-]?\s*)?" + re.escape(matches[0]) + r"(?:,?\s+shu)?[.!]?", cleaned, re.I):
        return None
    return matches[0].lower()


class MeetingInviteWorkflow:
    def __init__(self, db: Any, calendar: Any, notify_owner: Callable[[str], Awaitable[Any]] | None = None):
        self.db, self.calendar, self.notify_owner = db, calendar, notify_owner
        self.lock = asyncio.Lock()

    async def load(self, chat_id: int) -> dict:
        raw = await self.db.get_state(f"meeting:invite:{chat_id}", "")
        return json.loads(raw) if raw else {}

    async def _save(self, chat_id: int, row: dict) -> None:
        await self.db.set_state(f"meeting:invite:{chat_id}", json.dumps(row, ensure_ascii=False))

    async def _notify(self, text: str) -> None:
        if self.notify_owner:
            await self.notify_owner(text)

    async def observe(self, chat_id: int, name: str, messages: list[ContextMessage], now: datetime) -> bool:
        candidate = confirmed_meeting(messages, now, name)
        if candidate is None:
            return False
        async with self.lock:
            old = await self.load(chat_id)
            start = candidate.start_time.isoformat()
            if old.get("start") == start:
                return True
            if old.get("status") in ("inviting", "invited", "invite_unverified") and datetime.fromisoformat(old["start"]) > now:
                return True  # an existing invitation requires a separately approved reschedule
            row = {"name": name, "summary": candidate.summary, "start": start,
                   "end": candidate.end_time.isoformat(), "location": candidate.location,
                   "description": candidate.description, "created": now.isoformat(),
                   "status": "needs_email", "token": secrets.token_hex(6)}
            await self._save(chat_id, row)
        await self._notify(f"📅 {name}: {candidate.start_time:%d.%m %H:%M}, {candidate.location}. "
                           f"Davomiylik: taxminiy 1 soat. Email soʻrash: «{_ASK}». "
                           f"Tasdiqlash uchun Saved Messages: /calendar_email {chat_id} {row['token']}")
        return True

    async def active_or_cancel(self, chat_id: int, text: str, now: datetime, *, forwarded: bool = False) -> bool:
        async with self.lock:
            row = await self.load(chat_id)
            if not row or datetime.fromisoformat(row["start"]) <= now:
                return False
            if not forwarded and re.search(r"\b(?:kelolmayman|kela olmayman|bekor|qoldiraylik|boshqa vaqt)\b", _plain(text)):
                if row.get("status") in ("needs_email", "email_requested", "ready"):
                    row.update(status="cancelled", token=secrets.token_hex(6))
                    await self._save(chat_id, row)
            return True

    async def approve_email(self, chat_id: int, token: str, *, now: datetime, send: Callable) -> bool:
        async with self.lock:
            row = await self.load(chat_id)
            if row.get("status") != "needs_email" or row.get("token") != token or datetime.fromisoformat(row["start"]) <= now:
                return False
            row["status"] = "email_requested"
            await self._save(chat_id, row)
        # Claim before sending; an ambiguous response must never lead to automatic repeat.
        try:
            result = await send(chat_id, _ASK)
            return result is not False
        except Exception:
            return False

    async def receive_email(self, chat_id: int, text: str, now: datetime, *, incoming: bool, forwarded: bool) -> bool:
        email = _one_email(text) if incoming and not forwarded else None
        if not email:
            return False
        async with self.lock:
            row = await self.load(chat_id)
            if row.get("status") not in ("needs_email", "email_requested", "ready") or not row.get("start"):
                return False
            if not datetime.fromisoformat(row["created"]) <= now < datetime.fromisoformat(row["start"]):
                return False
            if row.get("status") == "ready" and row.get("email") == email:
                return True
            row.update(email=email, status="ready", token=secrets.token_hex(6))
            await self._save(chat_id, row)
        await self._notify(f"📅 {row['name']}: {row['start']} · {row['location']}. Taklif qabul qiluvchi: {email}. "
                           f"Tasdiqlash uchun Saved Messages: /calendar_invite {chat_id} {row['token']}")
        return True

    async def approve_invite(self, chat_id: int, token: str, *, now: datetime) -> bool:
        async with self.lock:
            row = await self.load(chat_id)
            if row.get("status") != "ready" or row.get("token") != token or datetime.fromisoformat(row["start"]) <= now:
                return False
            row["status"] = "inviting"
            await self._save(chat_id, row)
        key = hashlib.sha256(f"telegram:{chat_id}:{row['start']}".encode()).hexdigest()
        result = None
        try:
            previous = json.loads(await self.db.get_state(f"calendar:event:{chat_id}", "") or "{}")
            existing = previous.get("event_id") if previous.get("start_time") == row["start"] else None
            result = await asyncio.to_thread(self.calendar.invite_guest, event_key=key, chat_id=chat_id,
                                             email=row["email"], summary=row["summary"], start_time=row["start"],
                                             end_time=row["end"], description=row["description"], location=row["location"],
                                             existing_event_id=existing)
        except Exception:
            pass  # uncertain send result must not be retried automatically
        verified = bool(result and result.get("id") and any((a.get("email") or "").lower() == row["email"]
                        for a in result.get("attendees", [])))
        async with self.lock:
            latest = await self.load(chat_id)
            if latest.get("token") == token:
                latest.update(status="invited" if verified else ("calendar_conflict" if (result or {}).get("conflict") else "invite_unverified"),
                              event_id=(result or {}).get("id"))
                await self._save(chat_id, latest)
                if verified:
                    await self.db.set_state(f"calendar:event:{chat_id}", json.dumps({"event_id":result["id"],
                                                "start_time":row["start"], "summary":row["summary"]}))
                    await self.db.set_state(f"calendar:auto:{chat_id}:{row['start']}", "created")
        return verified


async def handle_owner_command(event: Any, client: Any, flow: MeetingInviteWorkflow | None, owner_id: int) -> bool:
    text = str(getattr(getattr(event, "message", None), "text", "") or "")
    if not text.startswith(("/calendar_email", "/calendar_invite")):
        return False
    if not (owner_id and event.is_private and event.out and event.sender_id == owner_id and event.chat_id == owner_id):
        return True
    match = re.fullmatch(r"/(calendar_email|calendar_invite) (\d+) ([0-9a-f]{12})", text.strip())
    if not match or flow is None:
        await event.respond("Uchrashuv qoralamasi yoki tasdiqlash kodi topilmadi.")
        return True
    me = await client.get_me()
    if getattr(me, "id", None) != owner_id:
        return True
    action, raw_id, token = match.groups()
    if action == "calendar_email":
        # Explicit owner command authorizes this exact private-chat message, not autonomous userbot replies.
        result = await flow.approve_email(int(raw_id), token, now=datetime.now(TZ), send=client.send_message)
        await event.respond("Email soʻrovi yuborildi." if result else "Email soʻrovi tasdiqlanmadi; takror yuborilmadi.")
    else:
        result = await flow.approve_invite(int(raw_id), token, now=datetime.now(TZ))
        if result:
            await event.respond("Calendar taklifi ishtirokchi bilan qayd etildi.")
        elif (await flow.load(int(raw_id))).get("status") == "calendar_conflict":
            await event.respond("Taqvimda ustma-ust kelgan uchrashuv bor. Taklif yuborilmadi; vaqtni alohida tekshiring.")
        else:
            await event.respond("Taklif tasdiqlanmadi; qayta joʻnatilmadi.")
    return True
