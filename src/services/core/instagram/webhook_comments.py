"""Comment and mention event handling extracted from webhook_processor."""
from __future__ import annotations

import asyncio
from typing import Any, Callable, Optional

import structlog

from src.services.core.instagram.agent_constants import (
    KEYWORD_AUTOMATION_PUBLIC_ACK,
    match_comment_keyword_automation as _match_comment_keyword_automation,
)
from src.services.core.instagram.backfill import _contains_sensitive_terms
from src.services.core.instagram.comment_ai import comment_ai_enabled
from src.services.core.instagram.reel_campaigns import (
    campaign_for_media,
    campaign_of_media,
    handle_reel_keyword,
    permalink_of_media,
    with_facts,
)
from src.services.core.instagram.webhook_events import (
    allow_auto_reply,
    is_safe_public_reply,
)

logger = structlog.get_logger("InstagramWebhookProcessor")


async def _dispatch_comment_reply(
    comment_id: str,
    clean_reply: str,
    access_token: str,
    commenter_id: str,
    commenter_name: str,
    comment_text: str,
    *,
    allow_auto_reply_fn: Optional[Callable[[str], bool]] = None,
) -> None:
    """Ochiq javob 24/7 ketadi (egasi, 2026-12-06): faqat xavfsizlik va limit tekshiriladi."""
    from src.services.core.instagram_agent import reply_to_comment

    check_auto = allow_auto_reply_fn or allow_auto_reply
    if (
        _contains_sensitive_terms(comment_text)
        or not is_safe_public_reply(clean_reply)
        or not check_auto(commenter_id)
    ):
        logger.warning(
            "[META] Auto-post skipped — sensitive/unsafe text or rate limit",
            comment_id=comment_id,
            commenter=commenter_name,
        )
    else:
        reply_to_comment(comment_id, clean_reply, access_token)


async def _handle_keyword_flow(
    comment_id: str,
    commenter_id: str,
    commenter_name: str,
    comment_text: str,
    keyword_template: str,
    field: Optional[str],
    value: dict,
    access_token: str,
    db: Optional[Any],
) -> None:
    """Executes keyword-triggered private reply and public ack."""
    from src.services.core.instagram_agent import send_ig_private_reply, reply_to_comment, notify_crm
    user_id_str = f"ig_comment_{commenter_id}"
    sent = send_ig_private_reply(comment_id, keyword_template, access_token)
    if sent:
        reply_to_comment(comment_id, KEYWORD_AUTOMATION_PUBLIC_ACK, access_token)
    if db:
        await db.log_message(user_id_str, keyword_template, is_ai=False)
    source = "Instagram Mention" if field in {"mentions", "mention"} else "Instagram Comment"
    ad_id = str((value.get("media") or {}).get("ad_id") or "")
    if ad_id:
        source = f"Instagram Reklama (ad_id: {ad_id})"
    notify_crm(f"{source} (keyword automation)", commenter_name, commenter_id, comment_text, keyword_template)


async def _handle_reel_campaign(
    media_id: str, comment_id: str, comment_text: str, commenter_id: str, commenter_name: str,
    access_token: str, db: Optional[Any],
) -> bool:
    """True: izoh reel qoidasiga tegishli, boshqa avtojavob yozilmaydi."""
    try:
        campaign = await campaign_for_media(media_id, comment_text, access_token)
    except LookupError as exc:
        logger.warning("[META] Permalink fetch failed, left for backfill", comment_id=comment_id, error=str(exc))
        return True
    return bool(await handle_reel_keyword(
        campaign, comment_id=comment_id, comment_text=comment_text, commenter_id=commenter_id,
        commenter_name=commenter_name, access_token=access_token, db=db,
    ))


async def _handle_follow_gate(
    media_id: str, comment_id: str, comment_text: str, commenter_id: str, commenter_name: str,
    access_token: str,
) -> bool:
    """True: izoh admin sahifasidagi obuna-darvoza oqimiga tegishli."""
    from src.services.core.instagram import follow_gate, keyword_store
    if await asyncio.to_thread(keyword_store.seen, keyword_store.COMMENT, comment_id):
        return True
    if not media_id or not await asyncio.to_thread(follow_gate.any_keyword, comment_text):
        return False
    try:
        permalink = await permalink_of_media(media_id, access_token)
    except LookupError as exc:
        logger.warning("[META] Permalink fetch failed, left for backfill", comment_id=comment_id, error=str(exc))
        return True
    return bool(await follow_gate.try_comment(
        permalink, comment_id=comment_id, comment_text=comment_text, commenter_id=commenter_id,
        commenter_name=commenter_name, access_token=access_token,
    ))


async def _post_context(media_id: str, access_token: str) -> str:
    """AI uchun post mazmuni, kampaniya reelida tasdiqlangan faktlar bilan."""
    if not media_id:
        return ""
    from src.services.core.instagram.video_analyzer import analyze_media_content
    caption = await analyze_media_content(media_id, access_token)
    try:
        return with_facts(await campaign_of_media(media_id, access_token), caption)
    except LookupError as exc:
        logger.warning("[META] Permalink fetch failed, reply without facts", error=str(exc))
        return caption


async def _handle_comment_event(
    change: dict,
    entry_id: str,
    my_ig_id: str,
    access_token: str,
    db: Optional[Any],
    *,
    allow_auto_reply_fn: Optional[Callable[[str], bool]] = None,
) -> None:
    """Processes a single incoming comment change event."""
    if comment_ai_enabled() and change.get("field") not in {"mentions", "mention"}:
        return  # yagona yoʻl: backfill har 20 soniyada koʻradi
    from src.services.core.instagram_agent import strip_bracket_tags, notify_crm, generate_comment_reply
    field = change.get("field")
    if field and field not in {"feed", "comments", "mentions", "mention"}:
        return
    value = change.get("value", {})
    if value.get("verb") and value.get("verb") != "add":
        return

    from_obj = value.get("from", {})
    commenter_id = str(from_obj.get("id") or "")
    commenter_name = from_obj.get("name") or from_obj.get("username") or "Foydalanuvchi"
    comment_text = value.get("text") or value.get("message") or ""
    comment_id = str(value.get("id") or value.get("comment_id") or "")

    if (my_ig_id and commenter_id == str(my_ig_id)) or (entry_id and commenter_id == entry_id):
        return
    if not (comment_text and comment_id and commenter_id):
        return

    user_id_str = f"ig_comment_{commenter_id}"
    logger.info("[META] Received Instagram Comment", commenter=commenter_name, text=comment_text[:50])
    if db:
        await db.log_message(user_id_str, f"COMMENT: {comment_text}", is_ai=False)

    media_id = str((value.get("media") or {}).get("id") or "")
    if await _handle_follow_gate(media_id, comment_id, comment_text, commenter_id, commenter_name, access_token):
        return
    if await _handle_reel_campaign(media_id, comment_id, comment_text, commenter_id, commenter_name, access_token, db):
        return
    keyword_template = _match_comment_keyword_automation(comment_text)
    if keyword_template:
        await _handle_keyword_flow(
            comment_id, commenter_id, commenter_name, comment_text,
            keyword_template, field, value, access_token, db
        )
        return

    post_caption = await _post_context(media_id, access_token)

    from src.services.core.instagram.emoji_utils import get_mirror_emoji_reply
    emoji_mirror = get_mirror_emoji_reply(comment_text)
    from src.services.core.instagram import astra_sales, comment_brain
    if astra_sales.enabled() and not emoji_mirror:
        decision = await comment_brain.decide_comment(comment_text, post_caption)
        if not decision or not decision.public:
            return
        emoji_mirror = decision.public
    clean_reply = ai_reply = emoji_mirror if emoji_mirror else strip_bracket_tags(
        await generate_comment_reply(comment_text=comment_text, post_caption=post_caption, commenter_name=commenter_name)
    )

    if db:
        await db.log_message(user_id_str, clean_reply, is_ai=True)

    await _dispatch_comment_reply(
        comment_id, clean_reply, access_token, commenter_id, commenter_name, comment_text,
        allow_auto_reply_fn=allow_auto_reply_fn,
    )
    source = "Instagram Mention" if field in {"mentions", "mention"} else "Instagram Comment"
    notify_crm(source, commenter_name, commenter_id, comment_text, ai_reply)
