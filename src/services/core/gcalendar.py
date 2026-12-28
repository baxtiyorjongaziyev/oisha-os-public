import logging
import os
import uuid
from typing import Any, Dict, Optional

from src.services.core.gcalendar_schedule import (
    CALENDAR_TIMEZONE,
    GoogleCalendarScheduleMixin,
    _is_missing_event_error,
    _stringify_private,
)
from src.services.core.google_oauth import (
    GOOGLE_USER_SCOPES,
    load_user_credentials,
)

try:
    from google.oauth2.service_account import Credentials as ServiceAccountCredentials
    from src.services.core.google_client import build
except ImportError:
    ServiceAccountCredentials = None
    build = None

logger = logging.getLogger(__name__)

DEFAULT_CALENDAR_ID = "primary"
DEFAULT_CREDENTIALS_PATH = "service_account.json"
DEFAULT_CREDENTIALS_ENV = "GOOGLE_CALENDAR_CREDENTIALS_PATH"
DEFAULT_CREDENTIALS_FALLBACKS = (
    "/home/ubuntu/oisha-secrets/service_account_calendar.json",
    "/home/ubuntu/.secrets/service_account_calendar.json",
)
DEFAULT_OAUTH_FILE = "token.json"


class GoogleCalendarSync(GoogleCalendarScheduleMixin):
    def __init__(
        self,
        credentials_path: Optional[str] = None,
        calendar_id: Optional[str] = None,
        token_path: Optional[str] = None,
    ):
        self.credentials_path_env = os.getenv(DEFAULT_CREDENTIALS_ENV, "").strip()
        # Keep the public attribute env-first for existing callers, but retain
        # the constructor/default path for a real on-disk fallback.
        self.credentials_path_fallback = credentials_path or DEFAULT_CREDENTIALS_PATH
        self.credentials_path = (
            self.credentials_path_env or self.credentials_path_fallback
        )
        self.calendar_id = (
            calendar_id or os.getenv("GOOGLE_CALENDAR_ID") or DEFAULT_CALENDAR_ID
        )
        self.token_path = token_path or os.getenv(
            "GOOGLE_CALENDAR_TOKEN_PATH", DEFAULT_OAUTH_FILE
        )
        self.service = None
        self.scopes = list(GOOGLE_USER_SCOPES)
        self._authenticate()

    def _service_account_candidates(self) -> list[str]:
        """Calendar service-account keys, env-scoped key first."""
        candidates = [
            self.credentials_path_env,
            self.credentials_path_fallback,
            *DEFAULT_CREDENTIALS_FALLBACKS,
        ]
        unique: list[str] = []
        for path in candidates:
            if path and path not in unique:
                unique.append(path)
        return unique

    def _authenticate(self) -> None:
        """Google API bilan avtorizatsiya (JSON token yoki Service Account)."""
        creds = load_user_credentials(self.token_path, self.scopes)
        if creds:
            logger.info("[GCALENDAR OK] Shaxsiy Google akkaunti (Token) ishga tushdi.")

        if not creds:
            checked = self._service_account_candidates()
            for path in checked:
                if not os.path.exists(path):
                    continue
                try:
                    creds = ServiceAccountCredentials.from_service_account_file(
                        path, scopes=self.scopes
                    )
                    logger.info(
                        f"[GCALENDAR OK] Service Account ulandi ({path})."
                    )
                    break
                except Exception as e:
                    logger.error(
                        "[GCALENDAR] Service Account avtorizatsiyasida xato "
                        f"({path}): {e}"
                    )
            if not creds:
                logger.warning(
                    "[GCALENDAR] Avtorizatsiya fayli topilmadi: "
                    f"{self.token_path} yoki {', '.join(checked)}"
                )

        if creds:
            self.service = build("calendar", "v3", credentials=creds)
            logger.info(f"[GCALENDAR] Kalendar ID: {self.calendar_id}")
        else:
            logger.error("[GCALENDAR] Avtorizatsiya muvaffaqiyatsiz tugadi.")

    def _build_event_body(
        self,
        summary: str,
        start_time: str,
        end_time: str,
        description: str = "",
        location: str = "",
        extended_properties: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        body: Dict[str, Any] = {
            "summary": summary,
            "location": location,
            "description": description,
            "start": {"dateTime": start_time, "timeZone": CALENDAR_TIMEZONE},
            "end": {"dateTime": end_time, "timeZone": CALENDAR_TIMEZONE},
            "conferenceData": {
                "createRequest": {
                    "requestId": str(uuid.uuid4()),
                    "conferenceSolutionKey": {"type": "hangoutsMeet"},
                }
            },
            "reminders": {"useDefault": True},
        }
        private = _stringify_private(extended_properties)
        if private:
            body["extendedProperties"] = {"private": private}
        return body

    def _insert_event(self, body: Dict[str, Any]) -> Dict[str, Any]:
        try:
            return self.service.events().insert(
                calendarId=self.calendar_id, body=body, conferenceDataVersion=1
            ).execute()
        except Exception as conference_exc:
            if "Invalid conference type value" not in str(conference_exc):
                raise
            logger.warning(
                "[GCALENDAR] Meet link yaratilmadi; oddiy event bilan qayta uriniladi."
            )
            fallback = dict(body)
            fallback.pop("conferenceData", None)
            return self.service.events().insert(
                calendarId=self.calendar_id, body=fallback
            ).execute()

    def create_event(
        self,
        summary: str,
        start_time: str,
        end_time: str,
        description: str = "",
        location: str = "",
        extended_properties: Optional[Dict[str, Any]] = None,
    ) -> Optional[Dict[str, Any]]:
        """Yangi kalendar tadbiri yaratadi va event resursini qaytaradi.

        start_time va end_time ISO formatda boʻlishi kerak
        (masalan: 2026-05-14T13:00:00+05:00).
        """
        if not self.service:
            logger.error("[GCALENDAR] Service ulanmagan.")
            return None

        try:
            body = self._build_event_body(
                summary=summary,
                start_time=start_time,
                end_time=end_time,
                description=description,
                location=location,
                extended_properties=extended_properties,
            )
            event = self._insert_event(body)
            logger.info(f"[GCALENDAR OK] Tadbir yaratildi: {event.get('htmlLink')}")
            return event
        except Exception as e:
            logger.error(f"[GCALENDAR ERROR] Tadbir yaratishda xato: {e}")
            return None

    def update_event(
        self,
        event_id: str,
        summary: Optional[str] = None,
        start_time: Optional[str] = None,
        end_time: Optional[str] = None,
        description: Optional[str] = None,
        location: Optional[str] = None,
        extended_properties: Optional[Dict[str, Any]] = None,
    ) -> Optional[Dict[str, Any]]:
        """Mavjud tadbirni qisman yangilaydi (patch) va event resursini qaytaradi."""
        if not self.service or not event_id:
            logger.error("[GCALENDAR] Tadbirni yangilash uchun service yoki ID yoʻq.")
            return None

        body: Dict[str, Any] = {}
        if summary is not None:
            body["summary"] = summary
        if description is not None:
            body["description"] = description
        if location is not None:
            body["location"] = location
        if start_time is not None:
            body["start"] = {"dateTime": start_time, "timeZone": CALENDAR_TIMEZONE}
        if end_time is not None:
            body["end"] = {"dateTime": end_time, "timeZone": CALENDAR_TIMEZONE}
        private = _stringify_private(extended_properties)
        if private:
            body["extendedProperties"] = {"private": private}
        if not body:
            return None

        try:
            event = self.service.events().patch(
                calendarId=self.calendar_id, eventId=str(event_id), body=body
            ).execute()
            logger.info(f"[GCALENDAR OK] Tadbir yangilandi: {event_id}")
            return event
        except Exception as e:
            logger.error(f"[GCALENDAR ERROR] Tadbirni yangilashda xato: {e}")
            return None

    def delete_event(self, event_id: str) -> bool:
        """Tadbirni oʻchiradi. Allaqachon oʻchirilgan boʻlsa ham True qaytaradi."""
        if not self.service or not event_id:
            logger.error("[GCALENDAR] Tadbirni oʻchirish uchun service yoki ID yoʻq.")
            return False

        try:
            self.service.events().delete(
                calendarId=self.calendar_id, eventId=str(event_id)
            ).execute()
            logger.info(f"[GCALENDAR OK] Tadbir oʻchirildi: {event_id}")
            return True
        except Exception as e:
            if _is_missing_event_error(e):
                logger.info(f"[GCALENDAR] Tadbir allaqachon yoʻq: {event_id}")
                return True
            logger.error(f"[GCALENDAR ERROR] Tadbirni oʻchirishda xato: {e}")
            return False


__all__ = [
    "CALENDAR_TIMEZONE",
    "DEFAULT_CALENDAR_ID",
    "DEFAULT_CREDENTIALS_ENV",
    "DEFAULT_CREDENTIALS_FALLBACKS",
    "DEFAULT_CREDENTIALS_PATH",
    "DEFAULT_OAUTH_FILE",
    "GOOGLE_USER_SCOPES",
    "GoogleCalendarScheduleMixin",
    "GoogleCalendarSync",
    "ServiceAccountCredentials",
    "_is_missing_event_error",
    "_stringify_private",
    "build",
    "load_user_credentials",
]
