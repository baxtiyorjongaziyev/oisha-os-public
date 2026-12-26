"""
Instagram / Meta Webhook Event Processor Submodule
Handles DMs, mentions, and comment entries asynchronously.
"""
from __future__ import annotations

import asyncio
import os
import time as time
from typing import Any, Optional
import structlog

from src.settings import settings
from src.services.core.instagram.webhook_events import (
    _ad_senders as _ad_senders, _auto_reply_log as _auto_reply_log, _dm_reply_log as _dm_reply_log,
    _seen_dm_ids as _seen_dm_ids, _mark_ad_sender, _is_ad_sender, _iter_dm_events, _iter_postbacks, event_kinds,
    REVIEW_SENDER, split_review_code, allow_auto_reply, allow_dm_reply, is_duplicate_dm, is_safe_public_reply,
    AUTO_REPLY_LIMIT_PER_HOUR as AUTO_REPLY_LIMIT_PER_HOUR, DM_REPLY_LIMIT_PER_HOUR as DM_REPLY_LIMIT_PER_HOUR,
    MAX_PUBLIC_REPLY_CHARS as MAX_PUBLIC_REPLY_CHARS, _AD_WINDOW_SECONDS as _AD_WINDOW_SECONDS,
)
from src.services.core.instagram import dm_media, dm_unsend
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

logger = structlog.get_logger("InstagramWebhookProcessor")

_sender_locks: dict[str, asyncio.Lock] = {}


async def _best_effort_log(db: Optional[Any], user_id: str, text: str, is_ai: bool) -> None:
    """DB xatosi javob yoʻlini toʻxtatmaydi."""
    if not db:
        return
    try:
        await db.log_message(user_id, text, is_ai=is_ai)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[META] DM log failed", error=type(exc).__name__)


def _get_meta_credentials() -> tuple[str, str]:
    """Retrieves access token and account ID from environment or settings."""
    access_token = (
        os.environ.get("PAGE_ACCESS_TOKEN", "").strip()
        or os.environ.get("META_PAGE_ACCESS_TOKEN", "").strip()
        or (settings.PAGE_ACCESS_TOKEN.get_secret_value() if getattr(settings, "PAGE_ACCESS_TOKEN", None) else "")
        or (settings.META_PAGE_ACCESS_TOKEN.get_secret_value() if getattr(settings, "META_PAGE_ACCESS_TOKEN", None) else "")
    )
    my_ig_id = (
        os.environ.get("INSTAGRAM_USER_ID", "").strip()
        or os.environ.get("META_INSTAGRAM_USER_ID", "").strip()
        or getattr(settings, "INSTAGRAM_USER_ID", None)
        or getattr(settings, "META_INSTAGRAM_USER_ID", None)
        or getattr(settings, "META_INSTAGRAM_ACCOUNT_ID", None)
        or ""
    )
    return access_token, my_ig_id


def _record_chat_manager(sender_id: str, text: str, direction: str, author: str) -> None:
    """IG DM'ni AI Chat Manager dialoglariga yozadi; xato DM oqimini to'xtatmaydi."""
    if not (text or "").strip():
        return
    try:
        from src.services.core.chat_manager import store
        store.record_message("instagram", sender_id, text, direction=direction, author=author)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[META] chat-manager record failed", error=str(exc))



async def _handle_dm_event(
    sender_id: str, text: str, my_ig_id: str, db: Optional[Any], mid: str = "", ad_id: str = "",
    media: Optional[list[tuple[str, str]]] = None,
) -> None:
    """Bitta mijoz xabarlari navbat bilan ishlanadi (javoblar tartibi buzilmasin)."""
    if is_duplicate_dm(mid):
        logger.info("[META] Duplicate DM delivery skipped", sender_id=sender_id)
        return
    review, text = split_review_code(text) if my_ig_id else (False, text)
    if ad_id or review:
        await _mark_ad_sender(sender_id, ad_id or REVIEW_SENDER)
    if media and not await _is_ad_sender(sender_id):
        media = []  # shaxsiy suhbatdagi fayl yuklanmaydi va AIʼga bormaydi
    if text == dm_media.PLACEHOLDER and not media:
        return
    async with _sender_locks.setdefault(sender_id, asyncio.Lock()):
        if dm_unsend.is_unsent(mid):
            return
        text = await dm_media.enrich(sender_id, text, media or [])
        if dm_unsend.is_unsent(mid):
            return
        await dm_unsend.remember(mid, sender_id, text)
        await _process_dm(sender_id, text, my_ig_id, db, mid)


async def _handle_unsent(sender_id: str, mid: str, db: Optional[Any]) -> None:
    """Mijoz qaytarib olgan xabar: navbatdagi ish tugagach saqlangan nusxasi oʻchiriladi."""
    dm_unsend.mark_unsent(mid)
    async with _sender_locks.setdefault(sender_id, asyncio.Lock()):
        await dm_unsend.erase(sender_id, mid, db)


async def _process_dm(sender_id: str, text: str, my_ig_id: str, db: Optional[Any], mid: str = "") -> None:
    """Processes a single incoming Instagram Direct Message."""
    from src.services.core.instagram_agent import strip_bracket_tags, notify_crm
    if my_ig_id and sender_id == str(my_ig_id):
        logger.info("[META] Skipping own DM (loop protection)", sender_id=sender_id)
        return

    user_id_str = f"ig_{sender_id}"
    logger.info("[META] Received Instagram DM", sender_id=sender_id)
    if my_ig_id:
        from . import direct_events
        await direct_events.capture(sender_id, text)

    # Joriy xabar tarixga yozilishidan oldin oldingi suhbatni olamiz.
    history: list[dict] = []
    if db:
        try:
            rows = await db.get_recent_messages(user_id_str, limit=12)
            for r in (rows or []):
                role = "assistant" if r.get("role") == "model" else "user"
                parts = r.get("parts") or []
                content = parts[0].get("text", "") if parts else r.get("content", "")
                if content:
                    history.append({"role": role, "content": content})
        except Exception:
            history = []

    await _best_effort_log(db, user_id_str, text, False)

    _record_chat_manager(sender_id, text, "in", "client")

    from src.services.core.instagram import follow_gate, keyword_store
    if mid and await asyncio.to_thread(keyword_store.seen, keyword_store.DIRECT, mid):
        return  # kalit soʻz qoidasi: javobni navbat yuboradi
    if await follow_gate.handle_message(sender_id, text, _get_meta_credentials()[0]):
        return

    from src.services.core.instagram import dm_manager
    ai_reply, _lead, outcome = await dm_manager.handle_dm(sender_id, text, history)

    clean_reply = strip_bracket_tags(ai_reply.partition("[LEAD_DATA:")[0].strip())

    sent = False
    duplicate = False
    in_scope = bool(my_ig_id) and await _is_ad_sender(sender_id)
    if dm_manager.autoreply_enabled() and not in_scope:
        logger.info("[META] DM auto-reply skipped: not an ad conversation", sender_id=sender_id)
    if (dm_manager.autoreply_enabled() and in_scope and _lead.serious
            and dm_manager.can_send_reply(ai_reply, clean_reply, history)):
        from src.services.core import instagram_agent
        from src.services.core.chat_manager import store as chat_store

        access_token, _ = _get_meta_credentials()
        claim = None
        if access_token and clean_reply.strip():
            try:
                claim = await asyncio.to_thread(chat_store.reserve_instagram_reply, sender_id, clean_reply)
                duplicate = claim is None
            except Exception as exc:  # noqa: BLE001
                logger.warning("[META] DM guard unavailable, kept as draft", error=type(exc).__name__)
        sent = bool(claim) and allow_dm_reply(sender_id) and await asyncio.to_thread(
            instagram_agent.send_ig_reply, sender_id, clean_reply, access_token
        )
        if sent and claim:
            try:
                await asyncio.to_thread(chat_store.confirm_instagram_reply, sender_id, claim)
            except Exception as exc:  # noqa: BLE001
                logger.warning("[META] DM guard could not record confirmation", error=type(exc).__name__)
        if duplicate:
            logger.info("[META] Repeated automatic DM skipped", sender_id=sender_id)
        else:
            if sent:
                await _best_effort_log(db, user_id_str, clean_reply, True)
            _record_chat_manager(sender_id, clean_reply, "out", "ai" if sent else "ai_draft")
    else:
        _record_chat_manager(sender_id, clean_reply, "out", "ai_draft")

    logger.info("[IG-SALES] DM", stage=outcome or "conversation", contact=bool(_lead.data.get("phone")),
                delivered=sent)
    person = str((dm_manager.parse_lead_data(ai_reply) or {}).get("odam") or "").strip()[:80]
    if not duplicate and in_scope and (person or not sent) and _lead.serious:
        note = f"{person}. Oisha javob berdi, siz ham yozing." if sent else "Avtomatik javob yuborilmadi. Suhbatni tekshiring."
        await asyncio.to_thread(notify_crm, "Instagram DM / Menejer javobi kerak", "Mijoz", sender_id, text, note)
    elif not duplicate and outcome is None and not _lead.data:
        # Hali hech narsa yigʻilmagan birinchi xabar: eski "hali tayyor lid emas" xabari.
        notify_crm("Instagram DM", "Foydalanuvchi", sender_id, text, ai_reply)


async def _dispatch_comment_reply(
    comment_id: str,
    clean_reply: str,
    access_token: str,
    commenter_id: str,
    commenter_name: str,
    comment_text: str,
) -> None:
    """Ochiq javob 24/7 ketadi (egasi, 2026-12-06): faqat xavfsizlik va limit tekshiriladi."""
    from src.services.core.instagram_agent import reply_to_comment
    if (
        _contains_sensitive_terms(comment_text)
        or not is_safe_public_reply(clean_reply)
        or not allow_auto_reply(commenter_id)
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

    await _dispatch_comment_reply(comment_id, clean_reply, access_token, commenter_id, commenter_name, comment_text)
    source = "Instagram Mention" if field in {"mentions", "mention"} else "Instagram Comment"
    notify_crm(source, commenter_name, commenter_id, comment_text, ai_reply)


async def _handle_postback(sender_id: str, payload: str, access_token: str) -> None:
    from src.services.core.instagram import follow_gate
    async with _sender_locks.setdefault(sender_id, asyncio.Lock()):
        if not await follow_gate.handle_postback(sender_id, payload, access_token):
            logger.info("[META] Unknown postback ignored", sender_id=sender_id)


def _extract_dm_events(entry: dict) -> list[tuple[str, str]]:
    """Extracts direct messaging event tuples from a webhook entry."""
    return [(s, t) for s, t, _mid, _ad in _iter_dm_events(entry)]


async def process_instagram_webhook(payload: dict, db: Optional[Any] = None) -> None:
    """Asynchronously processes entry events from Meta webhook payload."""
    if not payload:
        return
    logger.info("[META] webhook kinds", kinds=event_kinds(payload))

    if db is None:
        try:
            from src.api.routes.state import api_state
            db = api_state.db_instance
        except Exception:
            db = None

    access_token, my_ig_id = _get_meta_credentials()

    for entry in payload.get("entry", []):
        entry_id = str(entry.get("id") or "")
        dm_account = my_ig_id if entry_id == str(my_ig_id) else ""
        # Tugma va undan keyingi xabar bitta paketda kelsa, asl tartibda ishlanadi.
        for event in entry.get("messaging", []) or []:
            for sender_id, mid in dm_unsend.iter_unsent({"messaging": [event]}):
                await _handle_unsent(sender_id, mid, db)
            for sender_id, postback in _iter_postbacks({"messaging": [event]}):
                await _handle_postback(sender_id, postback, access_token)
            for sender_id, text, mid, ad_id in _iter_dm_events({"messaging": [event]}):
                await _handle_dm_event(sender_id, text, dm_account, db, mid=mid, ad_id=ad_id if dm_account else "",
                                       media=dm_media.collect(event) if dm_account else [])
        for sender_id, text, mid, ad_id in _iter_dm_events({"changes": entry.get("changes") or []}):
            await _handle_dm_event(sender_id, text, dm_account, db, mid=mid, ad_id=ad_id if dm_account else "")

        for change in entry.get("changes", []):
            await _handle_comment_event(change, entry_id, my_ig_id, access_token, db)
