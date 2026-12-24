"""
Shared observation inbox for the repetition advisor.

Amina (Hermes) and Mr.Jon (OpenClaw) see chats Oisha's userbot does not.
They push the messages they see here (POST /api/observations, or Mr.Jon
directly via openclaw_bridge), and the daily repetition advisor reads them
together with its own scan, so one detector covers all three assistants.

Personal data (phones, emails, card numbers, links, @handles) is redacted
before anything is stored, so it never reaches the AI router either.
"""

from __future__ import annotations

import json
import logging
import re
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

logger = logging.getLogger(__name__)

OBS_PATH = Path(__file__).resolve().parents[4] / "data" / "observations.jsonl"
KEEP_DAYS = 8
MAX_TEXT = 1000
DEDUP_SECONDS = 120  # identical row from the same bot+chat within this window = a retry
BOTS = frozenset({"oisha", "amina", "mrjon"})
ROLES = frozenset({"team", "client"})
_lock = threading.Lock()

_REDACTIONS = (
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"), "[email]"),
    (re.compile(r"https?://\S+|www\.\S+|t\.me/\S+"), "[link]"),
    (re.compile(r"(?<!\w)@\w{3,}"), "[user]"),
    (re.compile(r"\b(?:\d[ -]?){13,19}\b"), "[card]"),
    (re.compile(r"\+?\d[\d ()-]{7,}\d"), "[phone]"),
)


def redact(text: str) -> str:
    """Mask personal data. Repetition detection drops these parts anyway."""
    for pattern, repl in _REDACTIONS:
        text = pattern.sub(repl, text)
    return text


class ObservationStore:
    def __init__(self, path: Path | None = None):
        self.path = path or OBS_PATH

    def add(self, bot: str, text: str, chat: str, role: str = "client",
            date: datetime | None = None) -> bool:
        """Store one observation. Returns False when nothing was stored (empty text)."""
        if bot not in BOTS:
            raise ValueError("unknown_bot")
        if role not in ROLES:
            raise ValueError("invalid_role")
        text = redact((text or "").strip())[:MAX_TEXT]
        if not text:
            return False
        row = {"bot": bot, "text": text, "chat": str(chat)[:200], "role": role,
               "date": (date or datetime.now(timezone.utc)).isoformat()}
        with _lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        return True

    def recent(self, days: int = 7) -> list[dict]:
        """Rows from the last `days`, as advisor messages. Prunes rows older than
        KEEP_DAYS and collapses retries (same bot, chat and text within DEDUP_SECONDS)."""
        now = datetime.now(timezone.utc)
        keep_after, read_after = now - timedelta(days=KEEP_DAYS), now - timedelta(days=days)
        kept, out = [], []
        last_seen: dict[tuple, datetime] = {}
        with _lock:
            try:
                lines = self.path.read_text(encoding="utf-8").splitlines()
            except FileNotFoundError:
                return []
            for line in lines:
                try:
                    row = json.loads(line)
                    date = datetime.fromisoformat(row["date"])
                except (ValueError, KeyError, TypeError):
                    continue
                if date.tzinfo is None:
                    date = date.replace(tzinfo=timezone.utc)
                if date < keep_after:
                    continue
                kept.append(line)
                ident = (row.get("bot"), row.get("chat"), row["text"])
                prev = last_seen.get(ident)
                last_seen[ident] = date
                if prev is not None and abs((date - prev).total_seconds()) <= DEDUP_SECONDS:
                    continue
                if date >= read_after:
                    out.append({"text": row["text"], "date": date, "chat": row.get("chat", "?"),
                                "role": row.get("role", "client"), "sender_id": None,
                                "source": row.get("bot", "?")})
            if len(kept) != len(lines):
                self.path.write_text("".join(f"{x}\n" for x in kept), encoding="utf-8")
        return out


def record_observation(bot: str, text: str, chat: str, role: str = "client") -> None:
    """Fire-and-forget helper: never raises into the caller's message path."""
    try:
        ObservationStore().add(bot, text, chat, role)
    except Exception as exc:  # observation must never break a reply, but must be visible
        logger.warning("[OBSERVATION] not stored for %s: %s", bot, type(exc).__name__)
