"""Internal role play. The public channel quiz and these exercises are independent."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time
from zoneinfo import ZoneInfo

from src.services.core.academy_cases_1 import CASES as FOUNDATIONS
from src.services.core.academy_cases_2 import CASES as APPLICATION

_START = date(2026, 12, 27)
_UZT = ZoneInfo("Asia/Tashkent")
_CASES = FOUNDATIONS + APPLICATION
# Fixed order so an in-flight attempt remains valid after an app restart.
_ANSWERS = "2311322131323122" "3122132132113312" "1233132122313213" "2112332131223131"


@dataclass(frozen=True)
class Lesson:
    day: int
    title: str
    question: str
    choices: tuple[str, str, str]
    correct: int
    why: str
    exercise: str


def released_day(now: datetime | None = None) -> int:
    """Practice opens at 09:00 local time. This does not assert delivery or attendance."""
    current = (now or datetime.now(_UZT)).astimezone(_UZT)
    elapsed = (current.date() - _START).days + int(current.time() >= time(9))
    return min(len(_CASES), max(0, elapsed))


def lesson(day: int) -> Lesson:
    if type(day) is not int or not 1 <= day <= len(_CASES):
        raise ValueError("day outside curriculum")
    title, question, answer, alt_a, alt_b, drill = _CASES[day - 1]
    correct = int(_ANSWERS[day - 1])
    options = [alt_a, alt_b]
    options.insert(correct - 1, answer)
    why = f"Qoʻllanadigan usul — {title.lower()}."
    return Lesson(day, title, question, (options[0], options[1], options[2]), correct, why, drill)
