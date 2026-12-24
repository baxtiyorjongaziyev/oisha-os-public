"""Instagram comments backfill operations."""
from __future__ import annotations

import asyncio
import os
import re
import time
import requests
import structlog

from src.services.utils.scan_shutdown import scan_checkpoint
from src.settings import settings
from src.services.core.agent_policy import SENSITIVE_NEGOTIATION_WORDS
from src.services.core.instagram.comment_ai import answer_comment, comment_ai_enabled, thread_replies
from src.services.core.instagram.graph_client import InstagramGraphClient
from src.services.core.instagram.emoji_utils import get_mirror_emoji_reply
from src.services.core.instagram.graph_version import graph_base
from src.services.core.instagram.older_posts import next_older_posts, recent_comments
from src.services.core.instagram import follow_gate
from src.services.core.instagram.reel_campaigns import (
    _resolve_db,
    REEL_CAMPAIGNS,
    campaign_for_permalink,
    handle_reel_keyword,
    plan_reply,
    shortcode_of,
    with_facts,
)

logger = structlog.get_logger("InstagramBackfill")


def _contains_sensitive_terms(*texts: str) -> bool:
    """True if any text mentions price/contract/payment-type topics — those
    need a human review before a reply is posted publicly, same bar as
    agent_policy's client-facing sensitive-terms gate."""
    combined = " ".join(t or "" for t in texts).lower()
    return any(term in combined for term in SENSITIVE_NEGOTIATION_WORDS)

# Seconds to wait between two outgoing replies so we do not burst the free-AI
# providers (Groq caps ~8k tokens/min) or Meta's write rate limits.
_REPLY_THROTTLE_SEC = float(os.getenv("IG_BACKFILL_REPLY_THROTTLE_SEC", "5"))


def _fetch_comment_replies(comment_id: str, access_token: str) -> list:
    """Returns the reply objects on a comment (id, text, from)."""
    url = f"{graph_base()}/{comment_id}/replies"
    params = {"fields": "id,text,from,timestamp", "access_token": access_token}
    try:
        resp = requests.get(url, params=params, timeout=15)
        if resp.status_code == 200:
            return resp.json().get("data", []) or []
        logger.warning("[META] Failed to fetch comment replies", status_code=resp.status_code)
    except Exception as exc:
        logger.error("[META] Exception in _fetch_comment_replies", error=str(exc))
    return []


_partly_fetched: set[str] = set()  # izohlari oxirigacha oʻqilmagan postlar


def _fetch_media_comments(media_id: str, access_token: str) -> list:
    """Returns top-level comments on a post, following pagination."""
    url = f"{graph_base()}/{media_id}/comments"
    params = {
        "fields": "id,text,from,timestamp,like_count,replies.limit(50){id,from,text,timestamp}",
        "limit": 50,
        "access_token": access_token,
    }
    out: list = []
    _partly_fetched.add(media_id)
    try:
        while url:
            resp = requests.get(url, params=params, timeout=15)
            if resp.status_code != 200:
                logger.warning("[META] Failed to fetch media comments", status_code=resp.status_code)
                break
            body = resp.json()
            out.extend(body.get("data", []) or [])
            url = (body.get("paging") or {}).get("next", "")
            params = {}
        else:
            _partly_fetched.discard(media_id)
    except Exception as exc:
        logger.error("[META] Exception in _fetch_media_comments", error=str(exc))
    return out


# Skaner har 20 soniyada ishlaydi: topilgan reel saqlanadi, topilmagani kam qidiriladi.
_campaign_media: dict[str, dict] = {}
_MEDIA_SEARCH_RETRY_SEC = 600
_MEDIA_SEARCH_MAX_PAGES = 40  # 25 tadan 1000 ta post
_next_media_search = 0.0


async def _older_campaign_media(client, first_page: dict) -> list[dict]:
    """Eng yangi postlar sahifasidan tushib qolgan kampaniya reellari."""
    global _next_media_search

    def remember(page: dict) -> set[str]:
        found = set()
        for media in page.get("data", []):
            code = shortcode_of(media.get("permalink"))
            if code in REEL_CAMPAIGNS and media.get("id"):
                # comments_count eskiradi, saqlanmaydi
                _campaign_media[code] = {k: media.get(k) for k in ("id", "permalink", "caption")}
                found.add(code)
        return found

    codes = set(REEL_CAMPAIGNS)  # bitta kampaniyada bir nechta reel boʻlishi mumkin
    recent = remember(first_page)
    if codes - _campaign_media.keys() and time.monotonic() >= _next_media_search:
        page = first_page
        for _ in range(_MEDIA_SEARCH_MAX_PAGES):
            scan_checkpoint()
            paging = page.get("paging") or {}
            after = (paging.get("cursors") or {}).get("after")
            if not paging.get("next") or not after or not codes - _campaign_media.keys():
                break
            page = await asyncio.to_thread(client.list_media, limit=25, after=after)
            if not page.get("ok"):
                break
            remember(page)
        missing = codes - _campaign_media.keys()
        if missing:
            _next_media_search = time.monotonic() + _MEDIA_SEARCH_RETRY_SEC
            logger.warning("[META] Campaign reel not found in account media", reels=sorted(missing))
    return [_campaign_media[code] for code in sorted(codes - recent) if code in _campaign_media]


async def backfill_unanswered_comments(
    db=None,
    *,
    media_limit: int = 15,
    max_replies: int = 200,
    dry_run: bool = False,
    generate_reply_fn=None,
    like_comment_fn=None,
    reply_to_comment_fn=None,
) -> dict:
    """Scan recent posts, find comments with no reply from us, like + reply to them."""
    # Scheduler bot_runtime.db ni beradi, u boʻlmasa API holatidagi baza olinadi:
    # bazasiz answer_comment hamma izohni "held" qilib, hech kimga javob yozmaydi.
    db = _resolve_db(db)
    client = InstagramGraphClient()
    if not getattr(client, "configured", False):
        return {"ok": False, "error": "instagram_not_configured"}

    token = client.access_token
    own_id = str(
        getattr(client, "instagram_account_id", "")
        or getattr(settings, "META_INSTAGRAM_USER_ID", "")
        or ""
    )
    summary = {
        "scanned_media": 0,
        "scanned_comments": 0,
        "answered": 0,
        "skipped": 0,
        "skipped_own": 0,
        "skipped_already_replied": 0,
        "skipped_sensitive": 0,
        "errors": 0,
        "dry_run": dry_run,
    }

    if not dry_run:
        try:
            await follow_gate.retry_pending_leads()
        except Exception as exc:  # noqa: BLE001 - izohlar skani toʻxtamasin
            logger.error("[META] follow-gate lead retry failed", error=type(exc).__name__)

    scan_checkpoint()
    media_res = await asyncio.to_thread(client.list_media, limit=media_limit)
    if not media_res.get("ok"):
        return {"ok": False, "error": media_res.get("error", "media_fetch_failed")}

    older = await _older_campaign_media(client, media_res)
    posts = [*media_res.get("data", []), *older]
    always_scanned = {str(m.get("id")) for m in posts}
    if comment_ai_enabled():
        posts += await next_older_posts(client, media_res, always_scanned)
    for media in posts:
        scan_checkpoint()
        media_id = str(media.get("id") or "")
        if not media_id:
            continue
        if media.get("comments_count") == 0:
            continue
        summary["scanned_media"] += 1
        campaign = campaign_for_permalink(media.get("permalink"))
        caption = with_facts(campaign, media.get("caption", "") or "")

        comments = await asyncio.to_thread(_fetch_media_comments, media_id, token)
        if comment_ai_enabled():
            comments = [*comments, *thread_replies(comments, own_id)]
        if media_id not in always_scanned:
            comments = recent_comments(media, comments, complete=media_id not in _partly_fetched)
        for comment in comments:
            scan_checkpoint()
            if summary["answered"] >= max_replies:
                logger.info("[META] Backfill hit max_replies cap", cap=max_replies)
                return {"ok": True, **summary}

            comment_id = str(comment.get("id") or "")
            text = (comment.get("text") or "").strip()
            frm = comment.get("from") or {}
            commenter_id = str(frm.get("id") or "")
            commenter_name = frm.get("username") or frm.get("name") or "Foydalanuvchi"

            if not comment_id or not text:
                continue
            summary["scanned_comments"] += 1

            if own_id and commenter_id == own_id:
                summary["skipped"] += 1
                summary["skipped_own"] += 1
                continue

            replies_data = (comment.get("replies") or {}).get("data")
            if replies_data is not None:
                replies = replies_data
            else:
                replies = await asyncio.to_thread(_fetch_comment_replies, comment_id, token)

            already = any(
                (r.get("from") or {}).get("id") == own_id
                or (r.get("from") or {}).get("username") == "baxtiyorjongaziyev"
                for r in replies
            )
            if already:
                summary["skipped"] += 1
                summary["skipped_already_replied"] += 1
                continue

            if dry_run:
                logger.info(
                    "[META] Backfill would answer",
                    comment_id=comment_id,
                    commenter=commenter_name,
                    text=text[:60],
                    reel_campaign=campaign.code if campaign and plan_reply(campaign, text) else "",
                )
                summary["answered"] += 1
                continue

            outcome = await follow_gate.try_comment(
                media.get("permalink"), comment_id=comment_id, comment_text=text,
                commenter_id=commenter_id, commenter_name=commenter_name, access_token=token,
                timestamp=comment.get("timestamp"),
            )
            if outcome is None and comment_ai_enabled():
                outcome = await answer_comment(
                    media_id=media_id, caption=caption, campaign=campaign, comment=comment,
                    commenter_name=commenter_name, token=token, db=db,
                )
            elif outcome is None:
                outcome = await handle_reel_keyword(
                    campaign, comment_id=comment_id, comment_text=text, commenter_id=commenter_id,
                    commenter_name=commenter_name, access_token=token, db=db,
                )
            if outcome:
                summary[{"sent": "answered", "failed": "errors"}.get(outcome, "skipped")] += 1
                if outcome != "held" and _REPLY_THROTTLE_SEC > 0:
                    await asyncio.sleep(_REPLY_THROTTLE_SEC)
                continue

            if _contains_sensitive_terms(text):
                logger.warning(
                    "[META] Backfill skipping auto-post — sensitive terms, needs human review",
                    comment_id=comment_id,
                    commenter=commenter_name,
                    text=text[:60],
                )
                summary["skipped"] += 1
                continue

            try:
                summary["skipped_sensitive"] += 1
                emoji_mirror = get_mirror_emoji_reply(text)
                if emoji_mirror:
                    clean = emoji_mirror
                elif generate_reply_fn:
                    ai_reply = await generate_reply_fn(text, caption, commenter_name)
                    clean = re.sub(r"\[.*?\]", "", ai_reply).strip()
                else:
                    from src.services.core.instagram_agent import generate_comment_reply
                    ai_reply = await generate_comment_reply(text, caption, commenter_name)
                    clean = re.sub(r"\[.*?\]", "", ai_reply).strip()
                from src.services.core.instagram_agent import is_safe_public_reply

                if not is_safe_public_reply(clean):
                    logger.warning(
                        "[META] Backfill skipping auto-post — unsafe AI reply (link/mention/phone)",
                        comment_id=comment_id,
                    )
                    summary["skipped"] += 1
                    continue
                if reply_to_comment_fn:
                    ok = await asyncio.to_thread(reply_to_comment_fn, comment_id, clean, token)
                else:
                    from src.services.core.instagram_agent import reply_to_comment
                    ok = await asyncio.to_thread(reply_to_comment, comment_id, clean, token)
                if ok:
                    summary["answered"] += 1
                    if db:
                        user_id_str = f"ig_comment_{commenter_id}"
                        await db.log_message(user_id_str, f"COMMENT: {text}", is_ai=False)
                        await db.log_message(user_id_str, clean, is_ai=True)
                else:
                    summary["errors"] += 1
            except Exception as exc:
                logger.error("[META] Backfill reply failed", comment_id=comment_id, error=str(exc))
                summary["errors"] += 1

            # Space out real sends so we never burst the AI providers / Meta.
            if not dry_run and _REPLY_THROTTLE_SEC > 0:
                await asyncio.sleep(_REPLY_THROTTLE_SEC)

    logger.info("[META] Backfill complete", **summary)
    return {"ok": True, **summary}
