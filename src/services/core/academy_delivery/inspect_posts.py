"""Check the private course plan and identify Telegram posts without network access."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from typing import Any

from .policy import START, ZONE

_LABELS = {"video": "Pro Sotuvchi", "pdf": "Mashq daftari"}
_TAG = re.compile(r"(?<!\S)#PS_([0-9]{2})(?!\S)", re.IGNORECASE)
_NUMBER = re.compile(r"(?<!\d)([0-9]{1,2})\s*/\s*64\b")
_HEADER = re.compile(r"^([0-9]{2})/64 · (Pro Sotuvchi|Mashq daftari)\b", re.IGNORECASE)


class Conflict(ValueError):
    """There is evidence of a post, but it is unsafe to classify it as delivered."""


def _text(value: Any) -> str:
    return " ".join(value.split()) if isinstance(value, str) else ""


def _valid_text(value: Any, limit: int) -> bool:
    return bool(_text(value)) and len(value) <= limit


def _validate_quiz(quiz: dict, nn: str) -> None:
    if not isinstance(quiz, dict) or not quiz:
        raise ValueError("Missing quiz")
    question, choices = quiz.get("question"), quiz.get("options")
    correct = quiz.get("correct_option")
    if (
        not _valid_text(question, 255)
        or not _text(question).startswith(f"PS {nn}/64 · ")
        or not isinstance(choices, list)
        or not 2 <= len(choices) <= 10
        or not all(_valid_text(c, 100) for c in choices)
        or len({_text(c) for c in choices}) != len(choices)
        or type(correct) is not int
        or not 1 <= correct <= len(choices)
        or not _valid_text(quiz.get("explanation"), 200)
    ):
        raise ValueError(f"Invalid quiz for day {nn}")


def _validate_file(row: dict, kind: str, nn: str) -> None:
    caption = row.get("caption" if kind == "video" else "pdf_caption")
    size, digest = row.get(kind + "_bytes"), row.get(kind + "_sha256")
    limit = 49_000_000 if kind == "pdf" else 4 * 1024**3
    if (
        not _valid_text(caption, 1024)
        or not _text(caption).startswith(f"{nn}/64 · {_LABELS[kind]} ")
        or _TAG.findall(caption) != [nn]
        or row["tag"] not in caption.split()
        or type(size) is not int
        or not 0 < size < limit
        or not isinstance(digest, str)
        or not re.fullmatch(r"[0-9a-f]{64}", digest)
    ):
        raise ValueError(f"Invalid {kind} for day {nn}")


def validate(rows: list) -> None:
    """Reject invalid or ambiguous input before a job can attempt publication."""
    if not isinstance(rows, list) or len(rows) != 64:
        raise ValueError("Expected 64 lessons")
    for day, row in enumerate(rows, 1):
        nn = f"{day:02d}"
        if (
            not isinstance(row, dict)
            or type(row.get("day")) is not int
            or row["day"] != day
            or row.get("date") != (START + timedelta(days=day - 1)).isoformat()
            or row.get("tag") != f"#PS_{nn}"
            or not isinstance(row.get("pdf_id"), str)
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,255}", row["pdf_id"])
        ):
            raise ValueError(f"Invalid lesson for day {nn}")
        for kind in _LABELS:
            _validate_file(row, kind, nn)
        _validate_quiz(row.get("quiz"), nn)
    # A file's byte length is also used to recognize owner-edited captions.
    for key in ("video_bytes", "pdf_bytes", "video_sha256", "pdf_sha256", "pdf_id"):
        if len({row[key] for row in rows}) != len(rows):
            raise ValueError(f"Ambiguous {key}")


def _file_kind(message: Any) -> tuple[str | None, int | None]:
    doc = getattr(message, "document", None) or getattr(getattr(message, "media", None), "document", None)
    video = getattr(message, "video", None)
    file = getattr(message, "file", None)
    mime = _text(getattr(doc, "mime_type", None) or getattr(file, "mime_type", None)).lower()
    size = getattr(doc, "size", None) or getattr(video, "size", None) or getattr(file, "size", None)
    if video or mime.startswith("video/"):
        return "video", size
    if mime == "application/pdf":
        return "pdf", size
    if doc and mime in ("", "application/octet-stream"):
        names = [getattr(a, "file_name", "") for a in getattr(doc, "attributes", [])]
        names.append(getattr(file, "name", ""))
        if any(_text(name).lower().endswith(".pdf") for name in names):
            return "pdf", size
    return None, size


def _same_day(message: Any, row: dict) -> bool:
    stamp = getattr(message, "date", None)
    if not isinstance(stamp, datetime):
        return False
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=UTC)
    return stamp.astimezone(ZONE).date().isoformat() == row["date"]


def _quiz_match(message: Any, poll: Any, row: dict, caption: str) -> bool:
    raw = getattr(poll, "question", None)
    question = _text(getattr(raw, "text", raw))
    expected = _text(row["quiz"]["question"])
    if question == expected:
        if not getattr(poll, "quiz", False) or getattr(poll, "public_voters", False):
            raise Conflict("Expected anonymous quiz")
        answers = getattr(poll, "answers", None)
        if answers is not None:
            texts = [_text(getattr(answer.text, "text", answer.text)) for answer in answers]
            if texts != [_text(option) for option in row["quiz"]["options"]]:
                raise Conflict("Quiz options changed")
        return True
    day = row["day"]
    joined = f"{question} {caption}"
    if (
        day in map(int, _NUMBER.findall(joined))
        or day in map(int, _TAG.findall(joined))
        or (not question and _same_day(message, row))
        or (question and question == expected.partition(" · ")[2])
    ):
        raise Conflict("Uncertain quiz identity")
    return False


def _file_match(message: Any, row: dict, kind: str, caption: str) -> bool:
    # Telegram exposes a link preview's video via the same shortcut as an upload.
    if getattr(getattr(message, "media", None), "webpage", None) is not None:
        return False
    actual, size = _file_kind(message)
    header = _HEADER.match(caption)
    declared = None
    if header:
        declared = "video" if header[2].lower() == "pro sotuvchi" else "pdf"
    day = row["day"]
    tags = set(map(int, _TAG.findall(caption)))
    numbers = set(map(int, _NUMBER.findall(caption)))
    tagged = day in tags
    numbered = day in numbers
    sized = size == row[f"{kind}_bytes"]
    if actual != kind:
        if sized or (declared == kind and (tagged or numbered)):
            raise Conflict(f"Incorrect media for {kind}")
        # Plain-text lesson links in the pinned index are not failed uploads.
        if actual is None and not declared and (tagged or numbered) and getattr(message, "media", None):
            raise Conflict(f"Missing media for {kind}")
        return False
    if not (sized or tagged or numbered):
        title = _text(row.get("title"))
        if _same_day(message, row) and (not caption or (title and title in caption)):
            raise Conflict(f"Edited {kind} without reliable markers")
        return False
    if tags - {day} or numbers - {day} or (declared and declared != kind):
        raise Conflict(f"Contradictory {kind} markers")
    if kind == "pdf" and size is not None and not sized:
        raise Conflict("PDF size changed")
    # Telegram Web may transcode a video. Its caption still identifies the lesson.
    if sized or tagged or (declared == kind and numbered):
        return True
    raise Conflict(f"Incomplete {kind} caption")


def matches(messages: list, row: dict, kind: str) -> list:
    """Return raw matching messages, retaining duplicate IDs for caller inspection."""
    if kind not in ("video", "pdf", "quiz"):
        raise ValueError("Unknown material kind")
    result = []
    for message in messages:
        caption = _text(
            getattr(message, "raw_text", None)
            or getattr(message, "message", None)
            or getattr(message, "text", None)
        )
        poll = getattr(getattr(message, "media", None), "poll", None)
        if kind == "quiz":
            if poll is not None and _quiz_match(message, poll, row, caption):
                result.append(message)
            elif poll is None and caption.startswith(f"PS {row['day']:02d}/64"):
                raise Conflict("Expected poll media")
        elif poll is None and _file_match(message, row, kind, caption):
            result.append(message)
    return result
