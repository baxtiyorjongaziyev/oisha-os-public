"""Limit deletion to verified additional copies of one published course item."""
from __future__ import annotations

import hashlib
import logging

from telethon.errors import FloodWaitError

from .dispatch import KINDS
from .inspect_posts import Conflict, matches
from .policy import AUDIT_MINUTE, ZONE, minute

log = logging.getLogger("AcademyWatch")


def _text(value):
    return " ".join((getattr(value, "text", value) or "").split())


def _quiz(item, plan):
    poll = item.media.poll
    results = item.media.results
    votes = getattr(results, "total_voters", None)
    if (type(votes) is not int or votes < 0 or not poll.id or not poll.quiz or poll.public_voters
            or _text(item.message) or getattr(item.media, "attached_media", None)
            or getattr(results, "solution_media", None)
            or any(getattr(poll, flag, False) for flag in (
                "multiple_choice", "open_answers", "closed", "close_date", "close_period",
                "shuffle_answers", "subscribers_only", "hide_results_until_close", "countries_iso2",
            ))
            or _text(poll.question) != _text(plan["question"])
            or [_text(a.text) for a in poll.answers] != [_text(v) for v in plan["options"]]
            or any(getattr(a, "media", None) for a in poll.answers)):
        raise Conflict("Unverified quiz")
    # An anonymous quiz may hide the correct option until the user votes.
    solution = getattr(results, "solution", None)
    correct = [r.option for r in getattr(results, "results", None) or [] if r.correct]
    if ((solution and _text(solution) != _text(plan["explanation"]))
            or (correct and correct != [poll.answers[plan["correct_option"] - 1].option])):
        raise Conflict("Different quiz answer")
    return votes


def _document(item, row, kind):
    caption = row["caption" if kind == "video" else "pdf_caption"]
    doc = item.media.document
    if (_text(item.message) != _text(caption) or not doc.id or doc.size <= 0
            or (kind == "video" and not doc.mime_type.startswith("video/"))
            or (kind == "pdf" and (doc.mime_type != "application/pdf" or doc.size != row["pdf_bytes"]))):
        raise Conflict("Unverified course document")
    return doc.id, doc.size, doc.mime_type


def _copies(state, row, kind):
    items = matches(state[0], row, kind)
    if len(items) < 2 or matches(state[1], row, kind):
        return []
    if len({i.id for i in items}) != len(items):
        raise Conflict("Repeated record")
    for item in items:
        if (item.date.astimezone(ZONE).date().isoformat() != row["date"]
                or any(getattr(item, k, None) for k in (
                    "grouped_id", "fwd_from", "reply_to", "edit_date", "reply_markup",
                ))
                or getattr(item.media, "ttl_seconds", None)):
            raise Conflict("Unrelated, edited or grouped post")
    return items


def _choose(items, row, kind, verified):
    scores = {}
    if kind == "quiz":
        scores = {i.id: _quiz(i, row["quiz"]) for i in items}
    else:
        docs = {_document(i, row, kind) for i in items}
        if len(docs) != 1 and (kind != "pdf" or not docs <= verified):
            raise Conflict("Different documents")
    pinned = [i for i in items if getattr(i, "pinned", False)]
    if len(pinned) > 1:
        raise Conflict("Multiple pinned items")
    keep = max(items, key=lambda i: (scores.get(i.id, 0), bool(getattr(i, "pinned", False)), -i.id))
    if pinned and pinned[0].id != keep.id:
        raise Conflict("Pinned quiz has fewer votes")
    extra = max((i for i in items if i.id != keep.id), key=lambda i: i.id)
    return keep, extra


async def _verify_pdfs(channel, row, items):
    docs = {_document(i, row, "pdf"): i for i in items}
    if len(docs) > 1:
        for item in docs.values():
            raw = await channel.pdf_content(item, row["pdf_bytes"])
            if hashlib.sha256(raw).hexdigest() != row["pdf_sha256"]:
                raise Conflict("Different PDF contents")
    return set(docs)


async def _reduce(job, row, kind, state):
    items = _copies(state, row, kind)
    if not items:
        return state
    channel = job.channel
    verified = await _verify_pdfs(channel, row, items) if kind == "pdf" else set()
    expected = {i.id for i in items}
    # Do not carry a deletion decision across network calls. Re-elect the keeper
    # from the latest vote counts immediately before each single-ID request.
    state = await channel.snapshot()
    while len(expected) > 1:
        current = _copies(state, row, kind)
        if expected != {i.id for i in current}:
            break
        keep, extra = _choose(current, row, kind, verified)
        if not AUDIT_MINUTE <= minute(job.clock(), row["day"]) < 1440:
            break
        await channel.remove_copy(keep, extra)
        state = await channel.snapshot()
        expected.remove(extra.id)
        if ({i.id for i in matches(state[0], row, kind)} != expected
                or any(i.id == extra.id for i in state[0])):
            break
    return state


async def clean(job, row, state):
    for kind in KINDS:
        try:
            state = await _reduce(job, row, kind, state)
        except FloodWaitError:
            raise
        except Exception as exc:  # noqa: BLE001 - reconcile a possible lost Telegram ACK
            log.warning("[ACADEMY] copy check %s day=%d reason=%s", kind, row["day"], type(exc).__name__)
            state = await job.channel.snapshot()
    return state
