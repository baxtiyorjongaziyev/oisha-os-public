"""Internal group unanswered-reply detector & Harness-loop escalation."""
from __future__ import annotations

import os
import re
import sqlite3
from dataclasses import dataclass
from typing import Callable, Iterable, Optional, Sequence

import requests

MIN_WAIT_SEC = 120
MAX_AGE_SEC = 3600

_ATTENDANCE_PREFIXES = ("davomat",)
_CORRECTION_HINTS = ("onlayn", "online", "masofaviy", "ishlaydi", "kelgan", "sabab")


@dataclass(frozen=True)
class Policy:
    groups: frozenset[int]
    owners: frozenset[int]
    bots: frozenset[int]


@dataclass(frozen=True)
class Message:
    group_id: int
    id: int
    user_id: int
    at: int
    text: str
    reply_to: Optional[int] = None
    is_bot: bool = False


@dataclass(frozen=True)
class Draft:
    group_id: int
    reply_to: int
    text: str
    kind: str


def _ensure_table(db: sqlite3.Connection) -> None:
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS internal_reply_shadow (
            group_id INTEGER NOT NULL,
            message_id INTEGER NOT NULL,
            state TEXT NOT NULL,
            created_at INTEGER NOT NULL,
            PRIMARY KEY (group_id, message_id)
        )
        """
    )


def _classify_target(msg: Message, source: Optional[Message]) -> Optional[str]:
    if source is None:
        return None
    low = (msg.text or "").lower()
    src_low = re.sub(r"^[^a-z0-9а-яёўқғҳ]+", "", (source.text or "").strip().lower())
    if any(src_low.startswith(p) for p in _ATTENDANCE_PREFIXES) and any(
        h in low for h in _CORRECTION_HINTS
    ):
        return "attendance_correction"
    if "?" in low:
        return "targeted_question"
    return None


def _draft_text_for(kind: str) -> str:
    if kind == "attendance_correction":
        return (
            "Rahmat. Ofisga kelish qaydi yoʻqligi ishga chiqmaganini anglatmaydi. "
            "Masofaviy jadvalni tekshirish kerak; hozircha davomat oʻzgartirilmadi."
        )
    return "Xabaringiz qabul qilindi. Hozir tekshirib, aniq maʼlumot bilan javob beraman."


def collect_drafts(
    db: sqlite3.Connection,
    *,
    policy: Policy,
    chat_id: int,
    messages: Iterable[Message],
    now: int,
    covered_from: int,
    complete: bool,
) -> list[Draft]:
    """Detect unanswered internal replies/questions after 2m and atomically claim drafts."""
    if not complete or chat_id not in policy.groups:
        return []

    rows: Sequence[Message] = [m for m in messages if m.group_id == chat_id]
    by_id = {m.id: m for m in rows}
    _ensure_table(db)

    # Close pending drafts if a trusted bot already replied directly to the user message
    for m in rows:
        if m.is_bot and m.user_id in policy.bots and m.reply_to is not None:
            db.execute(
                "UPDATE internal_reply_shadow SET state = 'answered' "
                "WHERE group_id = ? AND message_id = ? AND state != 'answered'",
                (chat_id, m.reply_to),
            )

    drafts: list[Draft] = []
    for m in rows:
        if m.is_bot or m.user_id not in policy.owners or m.reply_to is None:
            continue
        age = now - m.at
        if age < MIN_WAIT_SEC or age > MAX_AGE_SEC:
            continue
        source = by_id.get(m.reply_to)
        if source is None or not source.is_bot or source.user_id not in policy.bots:
            continue
        if covered_from > source.at:
            continue
        has_trusted_answer = any(
            r.is_bot and r.user_id in policy.bots and r.reply_to == m.id
            for r in rows
        )
        if has_trusted_answer:
            continue
        kind = _classify_target(m, source)
        if kind is None:
            continue

        cur = db.execute(
            "INSERT OR IGNORE INTO internal_reply_shadow "
            "(group_id, message_id, state, created_at) VALUES (?, ?, 'drafted', ?)",
            (chat_id, m.id, now),
        )
        if cur.rowcount == 1:
            drafts.append(
                Draft(
                    group_id=chat_id,
                    reply_to=m.id,
                    text=_draft_text_for(kind),
                    kind=kind,
                )
            )
    db.commit()
    return drafts


def escalate_to_harness(
    draft: Draft,
    *,
    repo: str = "baxtiyorjongaziyev/oisha-os",
    post_fn: Optional[Callable[..., object]] = None,
) -> dict[str, object]:
    """Create a sanitized GitHub issue payload for Dot/Claude harness-loop agents."""
    title = f"[harness-escalation] Oisha javobsiz qoldirgan xabar ({draft.kind}, msg #{draft.reply_to})"
    body = (
        "Oisha ichki ish guruhida xabarga 2 daqiqa ichida javob bermadi.\n\n"
        f"- **Turi:** `{draft.kind}`\n"
        f"- **Guruh ID:** `{draft.group_id}`\n"
        f"- **Xabar ID:** `{draft.reply_to}`\n"
        f"- **Tavsiya etilgan zaxira javob:** {draft.text}\n\n"
        "Harness-loop: tegishli handler va testlarni tekshirib, PR orqali tuzating."
    )
    payload: dict[str, object] = {"title": title, "body": body, "labels": ["harness-loop"]}
    if os.getenv("INTERNAL_REPLY_ESCALATE_GITHUB", "0") != "1":
        return {"sent": False, "payload": payload}

    token = (os.getenv("GITHUB_TOKEN") or os.getenv("REPO_ADMIN_PAT") or "").strip()
    if not token:
        return {"sent": False, "reason": "missing_token", "payload": payload}

    sender = post_fn or requests.post
    resp = sender(
        f"https://api.github.com/repos/{repo}/issues",
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
        },
        json=payload,
        timeout=15,
    )
    return {"sent": True, "status_code": getattr(resp, "status_code", None), "payload": payload}
