"""
Repetition advisor: spots work the owner and team repeat by hand in Telegram
and proposes automating it in the "Biznes asisstant" group.

Flow (once a day):
  1. collect  - read-only scan of every dialog the userbot is in (last N days).
                Each message is tagged "team" (owner/staff) or "client".
                Team repeats = manual work; client repeats = the same question
                asked again and again. Raw client text is only sent (truncated)
                to the AI router; the group message never quotes it.
  2. detect   - group messages by a normalized signature; a pattern counts
                when it appears >= MIN_COUNT times on >= MIN_DAYS distinct days.
  3. propose  - the AI router turns each new pattern into: what the task is,
                how to automate it, what developers are missing, time saved.
  4. post     - at most MAX_PER_RUN proposals to the group, never in quiet
                hours, never the same pattern twice within RESEND_DAYS.

Advisory only: nothing is automated without a human.
"""

from __future__ import annotations

import asyncio
import hashlib
import html
import json
import logging
import os
import re
import tempfile
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from src.private_identity import real_id
from src.services.core.systematizer.proposal_guard import (
    LEAK_WINDOW,
    PROMPT_TEMPLATE as _PROMPT,
    SYSTEM_INSTRUCTION as _SYSTEM_INSTRUCTION,
    TRIVIAL_TOKENS as _TRIVIAL_TOKENS,
    is_echo_or_english as _is_echo_or_english,
    leaks_client_words,
    sanitize_sample as _sanitize_sample,
    validate_proposal as _validate,
)

logger = logging.getLogger(__name__)

DEFAULT_GROUP_ID = real_id(-1009000001002)  # "Biznes asisstant" forum supergroup
STORE_PATH = Path(__file__).resolve().parents[4] / "data" / "repetition_proposals.json"
MIN_COUNT = 3
MIN_DAYS = 2
MIN_TOKENS = 3
SIGNATURE_TOKENS = 12  # long enough that unrelated requests do not collapse together
MAX_PER_RUN = 3
RESEND_DAYS = 30
SAMPLE_CHARS = 160
LOCAL_TZ = ZoneInfo("Asia/Tashkent")
_run_lock = asyncio.Lock()

_URL_RE = re.compile(r"https?://\S+|www\.\S+")
_MENTION_RE = re.compile(r"[@#]\w+")
_NUM_RE = re.compile(r"\d+")
_NON_WORD_RE = re.compile(r"[^\w\s]")


@dataclass
class Pattern:
    key: str
    signature: str
    count: int
    days: int
    chats: set = field(default_factory=set)
    senders: set = field(default_factory=set)
    samples: list = field(default_factory=list)
    role: str = "team"
    sources: set = field(default_factory=set)


def signature(text: str) -> str:
    """Normalize a message to the part that repeats (numbers, links, names, greetings dropped)."""
    t = _URL_RE.sub(" ", text.lower())
    t = _MENTION_RE.sub(" ", t)
    t = _NUM_RE.sub(" ", t)
    t = _NON_WORD_RE.sub(" ", t.replace("ʻ", "").replace("ʼ", "").replace("'", ""))
    tokens = [w for w in t.split() if len(w) > 1]
    meaningful = [w for w in tokens if w not in _TRIVIAL_TOKENS]
    if len(tokens) < MIN_TOKENS or len(meaningful) < 2:
        return ""
    return " ".join(meaningful[:SIGNATURE_TOKENS])


def _local_day(dt: datetime):
    """Calendar day in Tashkent, so "different days" matches how the team works."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(LOCAL_TZ).date()


def find_repetitions(messages: Iterable[dict], min_count: int = MIN_COUNT,
                     min_days: int = MIN_DAYS) -> list[Pattern]:
    """messages: dicts with text, date (datetime), chat, sender_id, role.

    The same message seen by two assistants (same signature in the same minute)
    is counted once."""
    groups: dict[tuple, list[dict]] = defaultdict(list)
    seen_events: set[tuple] = set()
    for m in messages:
        sig = signature(m.get("text") or "")
        if not sig:
            continue
        event = (m.get("role", "team"), sig, m["date"].replace(second=0, microsecond=0))
        if event in seen_events:
            continue
        seen_events.add(event)
        groups[(m.get("role", "team"), sig)].append(m)
    found = []
    for (role, sig), items in groups.items():
        days = {_local_day(m["date"]) for m in items}
        if len(items) < min_count or len(days) < min_days:
            continue
        found.append(Pattern(
            key=hashlib.sha256(f"{role}|{sig}".encode()).hexdigest()[:12], role=role,
            signature=sig, count=len(items), days=len(days),
            chats={m.get("chat", "?") for m in items},
            senders={m.get("sender_id") for m in items},
            sources={m.get("source", "oisha") for m in items},
            samples=[(m["text"] or "")[:SAMPLE_CHARS] for m in items[:3]],
        ))
    return sorted(found, key=lambda p: (p.count, p.days), reverse=True)


from src.services.core.systematizer.collector import (  # noqa: E402  (re-exported)
    collect_messages,
    collect_team_sources,
    personal_entity_ids,
)

async def propose(pattern: Pattern, router: Any) -> tuple[str, dict | None]:
    """Returns ("ok", proposal), ("reject", None) when the AI judged it not worth
    automating, or ("error", None) when generation failed (retry next day)."""
    if pattern.role == "client":
        who = "Mijozlar"
        hint = "Mijozlar bir xil masalada murojaat qilmoqda: aniq avto-javob, FAQ yoki forma yechimini taklif qiling."
    else:
        who = "Jamoa aʼzolari"
        hint = "Jamoa ushbu ishni qoʻlda takrorlamoqda: jarayonning oʻzini avtomatlashtirish yoʻlini taklif qiling."
    safe_samples = "\n".join(f"- {_sanitize_sample(s)}" for s in pattern.samples)
    prompt = _PROMPT.format(who=who, hint=hint, count=pattern.count, days=pattern.days,
                            chats=len(pattern.chats), samples=safe_samples)
    try:
        from src.services.utils.free_ai_router import INTERNAL_TEXT_PROVIDERS
        res = await router.generate_text(prompt, system=_SYSTEM_INSTRUCTION, max_tokens=500,
                                         temperature=0.2, providers=INTERNAL_TEXT_PROVIDERS)
        raw = (getattr(res, "text", "") or "").strip()
        data = json.loads(raw[raw.find("{"): raw.rfind("}") + 1])
    except Exception as exc:
        logger.warning("[REPETITION] proposal failed for %s: %s", pattern.key, exc)
        return "error", None
    if not isinstance(data, dict):
        return "error", None
    if data.get("worth_it") is not True:
        return "reject", None
    clean = _validate(data)
    if clean is None:
        return "reject", None
    if _is_echo_or_english(clean):
        logger.warning("[REPETITION] discarded invalid/echo proposal for %s", pattern.key)
        return "error", None
    if pattern.role == "client" and leaks_client_words(clean, pattern.samples, LEAK_WINDOW):
        return "reject", None
    return "ok", clean


def format_proposal(pattern: Pattern, p: dict) -> str:
    e = lambda v: html.escape(str(v))
    missing = p.get("missing") or []
    if isinstance(missing, str):
        missing = [missing]
    lines = [
        "🔁 <b>Mijozlar takror soʻrayapti</b>" if pattern.role == "client" else "🔁 <b>Takroriy ish topildi</b>",
        f"<b>{'Savol' if pattern.role == 'client' else 'Ish'}:</b> {e(p['task'])}",
        f"<b>Qanchalik:</b> {pattern.count} marta, {pattern.days} kunda, {len(pattern.chats)} ta chatda",
        f"<b>Kim koʻrdi:</b> {e(', '.join(_BOT_NAMES.get(s, s) for s in sorted(pattern.sources)))}",
        "",
        f"⚙️ <b>Avtomatlashtirish:</b> {e(p.get('automation', ''))}",
    ]
    if missing:
        lines += ["", "🧩 <b>Dasturchilarga yetishmayapti:</b>"]
        lines += [f"• {e(x)}" for x in missing[:5]]
    if p.get("weekly_minutes"):
        lines += ["", f"⏱ <b>Tejaydi:</b> haftasiga ~{e(p['weekly_minutes'])} daqiqa"]
    lines += ["", f"<i>ID: {pattern.key} · Oisha faqat taklif qiladi, oʻzi hech narsani oʻzgartirmaydi.</i>"]
    return "\n".join(lines)


_BOT_NAMES = {"oisha": "Oisha", "amina": "Amina", "mrjon": "Mr.Jon"}


class ProposalStore:
    """Remembers which patterns were already posted, so none is repeated."""

    def __init__(self, path: Path = STORE_PATH):
        self.path = path
        try:
            self.data: dict = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            self.data = {}

    def is_fresh(self, key: str, now: datetime) -> bool:
        ts = self.data.get(key)
        if not ts:
            return True
        return now - datetime.fromisoformat(ts) > timedelta(days=RESEND_DAYS)

    def mark(self, key: str, now: datetime) -> None:
        """Atomic write: an interrupted save keeps the previous state file."""
        self.data[key] = now.isoformat()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=f".{self.path.name}.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(self.data, fh, indent=1)
            os.replace(tmp, self.path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise


def _staff_ids() -> set[int]:
    from src.services.core.crm.team_roster import all_known_staff, former_staff_tg_ids

    return {s.tg_user_id for s in all_known_staff() if s.tg_user_id} | set(former_staff_tg_ids())


def _group_id() -> int:
    try:
        return int(os.getenv("BUSINESS_ASSISTANT_GROUP_ID", DEFAULT_GROUP_ID))
    except ValueError:
        return DEFAULT_GROUP_ID


async def run_repetition_advisor(client: Any, bot: Any, router: Any = None,
                                 store: ProposalStore | None = None,
                                 obs_store: Any = None,
                                 now: datetime | None = None) -> int:
    """One daily pass. Returns the number of proposals posted.
    Runs are serialized, so overlapping triggers never post a pattern twice."""
    from src.time_utils import get_local_now, is_quiet_hours

    now = now or get_local_now()
    if os.getenv("REPETITION_ADVISOR_ENABLED", "1") != "1" or is_quiet_hours(now):
        return 0
    if _run_lock.locked():
        logger.info("[REPETITION] a run is already in progress; skipping")
        return 0
    async with _run_lock:
        return await _run_once(client, bot, router, store, obs_store, now)


async def _run_once(client: Any, bot: Any, router: Any, store: ProposalStore | None,
                    obs_store: Any, now: datetime) -> int:
    if router is None:
        from src.services.utils.free_ai_router import get_free_ai_router

        router = get_free_ai_router()
    store = store or ProposalStore()
    from src.services.core.systematizer.observations import ObservationStore

    exclude = await personal_entity_ids(client)
    if exclude is None:  # fail closed: never scan without the personal-folder guard
        logger.warning("[REPETITION] skipped: personal-folder guard unavailable")
        return 0
    messages = await collect_messages(client, _staff_ids(), exclude_ids=exclude)
    messages += await collect_team_sources()
    messages += (obs_store or ObservationStore()).recent()
    patterns = find_repetitions(messages)
    posted = 0
    for pattern in patterns:
        if posted >= MAX_PER_RUN:
            break
        if not store.is_fresh(pattern.key, now):
            continue
        status, proposal = await propose(pattern, router)
        if status == "error":
            continue  # transient: retry on the next run
        if status == "reject":
            store.mark(pattern.key, now)  # judged not worth it; do not ask again for 30 days
            continue
        try:
            await bot.send_message(_group_id(), format_proposal(pattern, proposal), parse_mode="html")
        except Exception as exc:
            logger.warning("[REPETITION] delivery failed for %s: %s", pattern.key, exc)
            continue  # not marked: retried next run
        store.mark(pattern.key, now)
        posted += 1
    logger.info("[REPETITION] %d patterns, %d proposals posted", len(patterns), posted)
    return posted
