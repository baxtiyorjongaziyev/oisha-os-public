"""Record an employee's own same-day absence notice to the owner, not leave approval."""
from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta
from typing import Any

from src.services.core.attendance import presence_chat as pc

logger = logging.getLogger(__name__)

_WORK = r"(?:ishga|ofisga|ishxonaga)\s+"
_TODAY = r"bugun\s+"
_CANNOT = r"(?:kelolmayman|kelolmiyman|kelomiman|kela\s+olmayman|kelolmayapman|kelmayman|borolmayman|borolmiyman|bora\s+olmayman|bormayman|chiqolmayman|chiqa\s+olmayman)"
_NOTICE = re.compile(rf"\b(?:{_TODAY}(?:men\s+)?(?:{_WORK})?|{_WORK}{_TODAY}){_CANNOT}\b")
_NOTICE_REASON = re.compile(rf"\bbugun\s+[^.!?\n]{{1,65}}?{_WORK}{_CANNOT}\b")
_AMBIGUOUS = re.compile(r"\b(?:deb|dedi|mijoz|uchrashuv|kechroq)\b")
_REMOTE = re.compile(r"\b(?:uydan|masofadan|onlayn|online)\s+ishla(?:yman|yapman|moqchiman)\b")
_REMOTE_WORD = re.compile(r"\b(?:uydan|masofadan|onlayn|online|uydaman)\b")


def notice_status(text: str) -> str | None:
    plain = pc._plain(text)
    if "?" in plain or _AMBIGUOUS.search(plain) or not (_NOTICE.search(plain) or _NOTICE_REASON.search(plain)):
        return None
    if _REMOTE.search(plain):
        return pc.REMOTE
    return None if _REMOTE_WORD.search(plain) else pc.OFF


def is_absence(text: str) -> bool:
    return notice_status(text) is not None


async def capture(db: Any, *, owner_id: int, account_id: int, sender_id: int, chat_id: int,
                  private: bool, incoming: bool, forwarded: bool, bot: bool,
                  sent_at: datetime, now: datetime, text: str) -> str | None:
    """Return recorded/failed for a qualifying notice; otherwise leave existing routing untouched.

    Only a verified roster ID in the owner's own private inbox can qualify. The
    text is never sent to a model or stored in the attendance record. No reply,
    approved leave, check-in, payroll, CRM write or external message is created.
    """
    if (not pc.enabled() or not owner_id or account_id != owner_id or not private or not incoming
            or forwarded or bot or not sender_id or sender_id == owner_id or chat_id != sender_id):
        return None
    if not isinstance(sent_at, datetime) or sent_at.tzinfo is None or now.tzinfo is None:
        return None
    if sent_at.astimezone(now.tzinfo).date() != now.date() or sent_at > now + timedelta(minutes=1):
        return None
    status = notice_status(text)
    if status is None or sender_id not in {p.telegram_id for p in pc.staff()}:
        return None
    try:
        if db is None:
            return "failed"
        await pc.init_table(db)
        await db.execute(
            "INSERT INTO attendance_presence_chat (day, telegram_id, status, asks, unclear, last_ask_at) "
            "VALUES (?, ?, ?, 0, 0, 0) ON CONFLICT (day, telegram_id) "
            "DO UPDATE SET status = excluded.status, unclear = 0",
            [now.date().isoformat(), sender_id, status],
        )
        await db.commit()
        row = await pc.get(db, now.date().isoformat(), sender_id)
        return "recorded" if row is not None and row["status"] == status else "failed"
    except Exception:
        logger.warning("[PRESENCE] Owner inbox absence notice could not be recorded.", exc_info=True)
        return "failed"


async def capture_userbot(db: Any, event: Any, *, owner_id: int, account_id: int, now: datetime) -> str | None:
    message = event.message
    return await capture(
        db, owner_id=owner_id, account_id=account_id, sender_id=event.sender_id or 0,
        chat_id=event.chat_id or 0, private=event.is_private, incoming=not event.out,
        forwarded=bool(getattr(message, "fwd_from", None)), bot=bool(getattr(getattr(event, "sender", None), "bot", False)),
        sent_at=getattr(message, "date", None), now=now, text=message.message or "",
    )


async def capture_business(db: Any, message: dict, *, owner_id: int, account_id: int, now: datetime) -> str | None:
    sender, chat = message.get("from") or {}, message.get("chat") or {}
    try:
        sent_at = datetime.fromtimestamp(int(message.get("date") or 0), tz=now.tzinfo)
        sender_id, chat_id = int(sender.get("id") or 0), int(chat.get("id") or 0)
    except (TypeError, ValueError, OverflowError, OSError):
        return None
    return await capture(
        db, owner_id=owner_id, account_id=account_id, sender_id=sender_id, chat_id=chat_id,
        private=chat.get("type") == "private", incoming=not message.get("sender_business_bot"),
        forwarded=bool(message.get("forward_origin") or message.get("forward_date")),
        bot=bool(sender.get("is_bot")), sent_at=sent_at, now=now, text=str(message.get("text") or ""),
    )
