"""Aiogram handler: menejer "Eng muhim vazifalaringiz" xabariga reply qiladi -> amoCRM yangilanadi.

Faqat Oisha yuborgan va saqlangan digest xabariga qilingan reply qabul qilinadi.
Bir xil lid ikkinchi replyʼda qayta yangilanmaydi (qayta ishlangan lidlar holatda saqlanadi).
"""
from __future__ import annotations

import logging
from typing import Any, Callable, Optional

from src.handlers.missing_phone_reply import _is_authorized_staff, _msg_text
from src.services.core.crm.task_notifier import reply_followup as rf

logger = logging.getLogger("OishaTaskDigestReply")


def _reply_ref(message: Any) -> Optional[tuple]:
    reply = getattr(message, "reply_to_message", None)
    chat = getattr(message, "chat", None)
    if reply is None or chat is None:
        return None
    return int(getattr(chat, "id", 0) or 0), int(getattr(reply, "message_id", 0) or 0)


async def handle_digest_reply(message: Any, *, db: Any, amocrm: Any, is_admin: Callable[[int], bool], router: Any = None) -> str:
    """Natija kodi testlar uchun qaytariladi."""
    ref = _reply_ref(message)
    text = _msg_text(message)
    if not ref or not text:
        return "ignored"
    state = await rf.load_digest(db, *ref)
    if not state:
        return "ignored"
    user = getattr(message, "from_user", None)
    if not _is_authorized_staff(user, is_admin):
        return "not_staff"
    card = state["items"][0] if state["items"][0].get("card_owner") else None
    if card and user.id != card["card_owner"] and not is_admin(user.id):
        return "not_staff"
    if amocrm is None:
        await message.reply("⚠️ amoCRM ulanmagan, javobni hozir yozib boʻlmaydi.", parse_mode=None)
        return "no_crm"

    from src.time_utils import get_local_now

    now_local = get_local_now()
    done = set(state.get("done_leads") or [])
    items = [i for i in state["items"] if i["lead_id"] not in done]
    if not items:
        await message.reply("Bu roʻyxatdagi barcha lidlar allaqachon yangilangan.", parse_mode=None)
        return "nothing_left"
    try:
        outcomes, unmatched = await rf.analyze_reply(text, items, now_local, router=router)
    except Exception:
        logger.error("[TASK_REPLY] analyze failed", exc_info=True)
        await message.reply("⚠️ Javobni tahlil qila olmadim. Birozdan keyin shu xabarga qayta javob yozing.",
                            parse_mode=None)
        return "analyze_failed"
    claim = None
    if card and outcomes:
        from src.services.core.crm.task_notifier.cards import claim_card_reply, release_unchanged_reply

        claim = await claim_card_reply(db, amocrm, card, now_local)
        if not claim:
            await message.reply("Vazifa oʻzgargan yoki javob qayd etilgan. Holatini amoCRMda tekshiring.")
            return "stale_card"
    actor = getattr(user, "first_name", None) or getattr(user, "username", None) or "Menejer"
    report = await rf.apply_outcomes(amocrm, outcomes, items, actor, now_local, card_db=db if claim else None)
    if claim and report["failed"]:
        await release_unchanged_reply(db, amocrm, card, claim)

    done |= set(report["ok_ids"])
    state["done_leads"] = sorted(done)
    try:
        await db.set_state(rf.state_key(*ref), state)
    except Exception as e:
        logger.warning(f"[TASK_REPLY] state save failed: {e}")

    summary = rf.format_summary(report, unmatched, rf.missing_leads(items, outcomes))
    await message.reply(summary, parse_mode="HTML", disable_web_page_preview=True)
    logger.info(f"[TASK_REPLY] {state.get('slug')}: {len(outcomes)} matched, {len(unmatched)} unmatched")
    return "applied"


def register_task_digest_reply_handlers(
    dispatcher: Any, *, get_amocrm_client: Callable[[], Any], is_admin: Callable[[int], bool], db: Any
) -> None:
    msg_router = getattr(dispatcher, "message", None)
    if msg_router is None:
        return

    async def _matches(message: Any) -> bool:
        try:
            ref = _reply_ref(message)
            return bool(ref and _msg_text(message) and await rf.load_digest(db, *ref))
        except Exception:
            logger.debug("[TASK_REPLY] filter skipped", exc_info=True)
            return False

    async def _handle(message: Any) -> None:
        try:
            await handle_digest_reply(message, db=db, amocrm=get_amocrm_client(), is_admin=is_admin)
        except Exception:
            logger.error("[TASK_REPLY] Javobni qayta ishlashda xato.", exc_info=True)

    msg_router.register(_handle, _matches)
    logger.info("[TASK_REPLY] Vazifa digest javobi handleri faol.")
