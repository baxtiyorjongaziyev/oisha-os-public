"""Keyingi qadam matnidan follow-up muddatini aniqlash."""
import re
from datetime import datetime, timedelta
from typing import Optional

from src.time_utils import get_local_now, get_local_timezone

_ISO_DATE = re.compile(r"(?<!\d)(\d{4}-\d{2}-\d{2})(?!\d)")
_MAX_DAYS_AHEAD = 366
_DEFAULT_HOUR = 10


def infer_followup_due(next_steps: str, now: Optional[datetime] = None) -> Optional[datetime]:
    """Matndagi eng kech kelajak sanasini (10:00) qaytaradi.

    Bu kelishilgan vaqt emas — faqat vazifa muddati. Eng kech sana olinadi,
    chunki matndagi oldingi sanalar odatda kontekst, follow-up esa oxirgisi.
    """
    now = now or get_local_now()
    tz = get_local_timezone()
    candidates = []
    for raw in _ISO_DATE.findall(next_steps or ""):
        try:
            day = datetime.strptime(raw, "%Y-%m-%d")
        except ValueError:
            continue
        due = day.replace(hour=_DEFAULT_HOUR, tzinfo=tz)
        if now < due <= now + timedelta(days=_MAX_DAYS_AHEAD):
            candidates.append(due)
    return max(candidates) if candidates else None
