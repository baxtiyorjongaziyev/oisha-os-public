"""
TelegramMeetingScheduler main orchestrator for message events and dialog scans.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo
import structlog

from src.services.core.meetings.models import (
    TZ,
    ContextMessage,
    MeetingCandidate,
    _clean_text,
    extract_meeting_candidate,
)
from src.services.core.meetings.crm_sync import MeetingCrmSyncMixin
from src.services.core.meetings.invite_workflow import MeetingInviteWorkflow

logger = structlog.get_logger()


class TelegramMeetingScheduler(MeetingCrmSyncMixin):
    """
    Telegram suhbatlaridagi uchrashuvlarni avtomatik aniqlab kalendarga kiritadi.
    """

    def __init__(
        self,
        db: Any,
        gcalendar: Any,
        admin_notifier: Any = None,
        amocrm: Any = None,
        lead_detector: Any = None,
        invite_owner_id: int = 0,
        invite_notify: Any = None,
    ):
        self.db = db
        self.gcalendar = gcalendar
        self.admin_notifier = admin_notifier
        self.amocrm = amocrm
        self.lead_detector = lead_detector
        self.invite_owner_id = int(invite_owner_id or 0)
        self.invites = MeetingInviteWorkflow(db, gcalendar, invite_notify) if self.invite_owner_id and db and gcalendar else None

    async def process_event(self, event: Any, client: Any) -> Optional[MeetingCandidate]:
        if os.getenv("ENABLE_CALENDAR_AUTOSCHEDULE", "1").strip().lower() in {
            "0",
            "false",
            "no",
            "off",
        }:
            return None
        if not getattr(event, "is_private", False):
            return None
        message = getattr(event, "message", None)
        if not message or not getattr(message, "text", None):
            return None

        chat_id = getattr(event, "chat_id", None)
        if chat_id is None:
            return None

        peer = await self._get_peer(event)
        participant_name = self._peer_name(peer)
        reference = self._event_reference(message)
        invite_enabled = await self._invite_authorized(client, chat_id, peer)
        if invite_enabled and getattr(event, "sender_id", None) == chat_id and not getattr(event, "out", False):
            if await self.invites.receive_email(chat_id, message.text, reference, incoming=True,
                                                forwarded=bool(getattr(message, "fwd_from", None))):
                return None
        messages = await self._recent_context(client, chat_id, participant_name)
        if invite_enabled:
            if await self.invites.observe(chat_id, participant_name, messages, datetime.now(TZ)):
                return None  # draft workflow, not a legacy auto-created event
            if await self.invites.active_or_cancel(chat_id, message.text, reference,
                                                   forwarded=bool(getattr(message, "fwd_from", None))):
                return None
        candidate = extract_meeting_candidate(messages, reference, participant_name)
        if not candidate:
            return None

        return await self._create_calendar_and_sync(
            chat_id=chat_id,
            peer=peer,
            participant_name=participant_name,
            messages=messages,
            candidate=candidate,
        )

    async def _invite_authorized(self, client: Any, chat_id: int, peer: Any) -> bool:
        if (not self.invites or chat_id == self.invite_owner_id or not peer or getattr(peer, "bot", False)
                or getattr(peer, "id", None) != chat_id):
            return False
        try:
            me = await client.get_me()
            return getattr(me, "id", None) == self.invite_owner_id
        except Exception:
            return False

    async def scan_recent_dialogs(
        self,
        client: Any,
        dialog_limit: int = 80,
        message_limit: int = 12,
        max_age_hours: int = 72,
    ) -> Dict[str, Any]:
        """Scan recent private chats and schedule clear meeting agreements."""
        if os.getenv("ENABLE_CALENDAR_AUTOSCAN", "1").strip().lower() in {
            "0",
            "false",
            "no",
            "off",
        }:
            return {"enabled": False, "scanned": 0, "created": 0}

        scanned = 0
        created = 0
        skipped_old = 0
        errors = 0
        now = datetime.now(TZ)
        newest_allowed = now - timedelta(hours=max_age_hours)

        async for dialog in client.iter_dialogs(limit=max(1, int(dialog_limit))):
            entity = getattr(dialog, "entity", None)
            if not getattr(dialog, "is_user", False) or getattr(entity, "bot", False):
                continue
            chat_id = getattr(dialog, "id", None)
            if chat_id is None:
                continue
            scanned += 1
            participant_name = self._peer_name(entity)

            try:
                messages = await self._recent_context(
                    client, chat_id, participant_name, limit=message_limit
                )
                if not messages:
                    continue
                latest_at = max(
                    (msg.created_at for msg in messages if msg.created_at),
                    default=None,
                )
                if latest_at and latest_at < newest_allowed:
                    skipped_old += 1
                    continue

                reference = latest_at or now
                if await self._invite_authorized(client, chat_id, entity):
                    if await self.invites.observe(chat_id, participant_name, messages, now):
                        continue
                    if await self.invites.active_or_cancel(chat_id, "", now):
                        continue
                candidate = extract_meeting_candidate(
                    messages, reference, participant_name
                )
                if not candidate:
                    continue
                if candidate.start_time < now - timedelta(hours=2):
                    skipped_old += 1
                    continue

                result = await self._create_calendar_and_sync(
                    chat_id=chat_id,
                    peer=entity,
                    participant_name=participant_name,
                    messages=messages,
                    candidate=candidate,
                )
                if result:
                    created += 1
            except Exception as exc:
                errors += 1
                logger.warning(
                    f"[MEETING SCAN] Dialog skipped chat={chat_id}: {type(exc).__name__}: {exc}"
                )

        return {
            "enabled": True,
            "scanned": scanned,
            "created": created,
            "skipped_old": skipped_old,
            "errors": errors,
        }

    async def _create_calendar_and_sync(
        self,
        chat_id: int,
        peer: Any,
        participant_name: str,
        messages: List[ContextMessage],
        candidate: MeetingCandidate,
    ) -> Optional[MeetingCandidate]:
        dedupe_key = f"calendar:auto:{chat_id}:{candidate.start_time.isoformat()}"
        if self.db and str(await self.db.get_state(dedupe_key, "")):
            logger.info(f"[MEETING] Duplicate calendar event skipped chat={chat_id}")
            return candidate

        previous = await self._load_scheduled_event(chat_id)
        if previous and previous.get("start_time") == candidate.start_time.isoformat():
            if self.db:
                await self.db.set_state(dedupe_key, "created")
            logger.info(f"[MEETING] Meeting already scheduled chat={chat_id}")
            return candidate

        created_event = self._schedule_calendar_event(
            chat_id=chat_id,
            participant_name=participant_name,
            candidate=candidate,
            previous=previous,
        )
        if not created_event:
            logger.warning("[MEETING] Google Calendar event was not created.")
            return None

        if self.db:
            await self._store_calendar_state(chat_id, candidate, created_event)
            await self.db.set_state(dedupe_key, "created")
            await self._save_meeting_state(peer, participant_name, candidate)

        await self._sync_crm_lead_if_needed(peer, participant_name, messages, candidate)
        await self._notify_admin(candidate, participant_name)
        logger.info(
            "[MEETING] Calendar event created chat=%s start=%s",
            chat_id,
            candidate.start_time.isoformat(),
        )
        return candidate

    def _schedule_calendar_event(
        self,
        chat_id: int,
        participant_name: str,
        candidate: MeetingCandidate,
        previous: Optional[Dict[str, Any]],
    ) -> Any:
        if not self.gcalendar:
            return None
        if previous:
            deleted = self._delete_scheduled_event(previous)
            if not deleted and previous.get("event_id"):
                moved = self._move_scheduled_event(previous, candidate)
                if moved:
                    return moved
        return self.gcalendar.create_event(
            summary=candidate.summary,
            start_time=candidate.start_time.isoformat(),
            end_time=candidate.end_time.isoformat(),
            description=candidate.description,
            location=candidate.location,
            extended_properties={
                "oisha_source": "telegram",
                "telegram_chat_id": chat_id,
                "participant": participant_name,
                "reason": candidate.reason,
            },
        )

    def _move_scheduled_event(
        self, state: Dict[str, Any], candidate: MeetingCandidate
    ) -> Any:
        update_event = getattr(self.gcalendar, "update_event", None)
        if not callable(update_event):
            return None
        try:
            moved = update_event(
                str(state.get("event_id")),
                summary=candidate.summary,
                start_time=candidate.start_time.isoformat(),
                end_time=candidate.end_time.isoformat(),
                description=candidate.description,
                location=candidate.location,
            )
        except Exception as exc:
            logger.warning(f"[MEETING] Old calendar event move failed: {exc}")
            return None
        if moved:
            logger.info(f"[MEETING] Old calendar event moved: {state.get('event_id')}")
        return moved

    async def _load_scheduled_event(self, chat_id: int) -> Optional[Dict[str, Any]]:
        if not self.db:
            return None
        raw = await self.db.get_state(f"calendar:event:{chat_id}", "")
        if not raw:
            return None
        try:
            state = json.loads(str(raw))
        except (TypeError, ValueError):
            logger.warning("[MEETING] Invalid calendar state chat=%s", chat_id)
            return None
        return state if isinstance(state, dict) else None

    def _delete_scheduled_event(self, state: Dict[str, Any]) -> bool:
        event_id = state.get("event_id")
        if not event_id or not self.gcalendar:
            return False
        delete_event = getattr(self.gcalendar, "delete_event", None)
        if not callable(delete_event):
            logger.warning("[MEETING] Calendar client cannot delete old events.")
            return False
        try:
            deleted = bool(delete_event(str(event_id)))
        except Exception as exc:
            logger.warning(f"[MEETING] Old calendar event delete failed: {exc}")
            return False
        if deleted:
            logger.info(f"[MEETING] Old calendar event deleted: {event_id}")
        return deleted

    async def _store_calendar_state(
        self,
        chat_id: int,
        candidate: MeetingCandidate,
        created_event: Any,
    ) -> None:
        event_id = ""
        if isinstance(created_event, dict):
            event_id = str(created_event.get("id") or "")
        await self.db.set_state(
            f"calendar:event:{chat_id}",
            json.dumps(
                {
                    "event_id": event_id,
                    "start_time": candidate.start_time.isoformat(),
                    "summary": candidate.summary,
                }
            ),
        )

    async def _recent_context(
        self, client: Any, chat_id: int, participant_name: str, limit: int = 10
    ) -> List[ContextMessage]:
        raw_messages = await client.get_messages(chat_id, limit=max(1, int(limit)))
        items: List[ContextMessage] = []
        for msg in reversed(raw_messages or []):
            text = getattr(msg, "text", None) or getattr(msg, "message", None) or ""
            geo_text = self._geo_text(msg)
            if geo_text:
                text = f"{text}\n{geo_text}".strip()
            if not text:
                continue
            created_at = self._event_reference(msg)
            items.append(
                ContextMessage(
                    text=text,
                    is_outgoing=bool(getattr(msg, "out", False)),
                    sender_name="Baxtiyorjon" if getattr(msg, "out", False) else participant_name,
                    created_at=created_at,
                    is_forwarded=bool(getattr(msg, "fwd_from", None)),
                )
            )
        return items

    def _event_reference(self, message: Any) -> datetime:
        value = getattr(message, "date", None)
        if isinstance(value, datetime):
            if value.tzinfo is None:
                value = value.replace(tzinfo=ZoneInfo("UTC"))
            return value.astimezone(TZ)
        return datetime.now(TZ)

    async def _get_peer(self, event: Any) -> Any:
        try:
            return await event.get_chat()
        except Exception:
            logger.error("Exception handled in %s", __name__, exc_info=True)
            try:
                return await event.get_sender()
            except Exception:
                logger.error("Exception handled in %s", __name__, exc_info=True)
                return None

    def _peer_name(self, peer: Any) -> str:
        first = getattr(peer, "first_name", "") or ""
        last = getattr(peer, "last_name", "") or ""
        title = getattr(peer, "title", "") or ""
        username = getattr(peer, "username", "") or ""
        return _clean_text(f"{first} {last}") or title or username or "Mijoz"

    def _geo_text(self, msg: Any) -> str:
        media = getattr(msg, "media", None)
        geo = getattr(media, "geo", None) or getattr(msg, "geo", None)
        lat = getattr(geo, "lat", None)
        lon = getattr(geo, "long", None) or getattr(geo, "lon", None)
        if lat is None or lon is None:
            return ""
        return f"Geo: https://maps.google.com/maps?q={lat},{lon}"
