"""Har izohga video mazmunidan javob. Standart holatda oʻchiq.

INSTAGRAM_COMMENT_AI_ENABLED=1 boʻlsa ishlaydi (INSTAGRAM_ bilan boshlangan
sozlamalar deployda saqlanadi).
"""
from __future__ import annotations

import asyncio
import math
import os
import re
import time
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional, Sequence

import structlog

from src.services.core.instagram import comment_brain as brain
from src.services.core.instagram.lead_dialog import (
    COMMENT_PHONE_THANKS,
    PHONE_HINT,
    ask_phone_in_comment,
    contact_phone,
    dialog_works,
    has_dialog,
    open_dialog,
)
from src.services.core.instagram.reel_campaigns import (
    _CLAIM_JOB,
    ReelCampaign,
    _words,
    handle_reel_keyword,
    plan_reply,
)
from src.services.core.instagram.reel_transcripts import reel_context

logger = structlog.get_logger("InstagramCommentAI")

PUBLIC_ACK = "Rahmat! Directʼga yozdim."
OBJECTION_ACK = "Tushunaman. Directʼga yozdim."
ALSO_DM = "Directʼga ham yozdim."  # izohda javob ham berilgan
# DM yuborib boʻlmasa ham odam javobsiz qolmaydi
DM_INVITE = "Izohingizni koʻrdim. Menga Directʼda yozing, oʻsha yerda davom ettiramiz."
# botning oʻz javobi, jamoa javobi emas
_ACK_START = (PUBLIC_ACK.rstrip("."), OBJECTION_ACK.rstrip("."), DM_INVITE)
_OWN_USERNAME = "baxtiyorjongaziyev"
_PRIVATE_REPLY_WINDOW = timedelta(days=7)  # Meta qoidasi
_FIRST_DM_JOB = "ig_lead_first_dm"  # bitta odamga bitta reel boʻyicha bitta DM
_THREAD_DMS = 4  # javobimiz ostida yozishib turgan odamga esa koʻpi bilan shuncha
_DM_TEXTS = "ig_comment_dms"  # oʻsha odamga yozgan DM matnlari: model bir savolni qayta bermasin
_AI_RETRY_SEC = 600
_ai_retry_at: dict[str, float] = {}
_ALERT_JOB = "ig_comment_alert"  # bitta izohga jamoaga bitta xabar
_alerted: set[str] = set()  # baza yozuvi yoʻqolsa ham bir jarayonda takror yoʻq


async def _alert_once(db: Any, comment_id: str, source: str, name: str, user_id: str, text: str, note: str) -> None:
    """Jamoaga izoh xabari, har izoh uchun bir marta (bazada va xotirada)."""
    if comment_id in _alerted:
        return
    _alerted.add(comment_id)
    try:
        if not await db.claim_job_run(_ALERT_JOB, comment_id):
            return
    except Exception as exc:  # noqa: BLE001 - holat saqlanmasa xabar yuborilmaydi
        logger.error("[IG-AI] Xabar holati saqlanmadi", comment_id=comment_id, error=str(exc))
        return
    from src.services.core.instagram_agent import notify_crm
    await asyncio.to_thread(notify_crm, source, name, user_id, text, note)


def comment_ai_enabled() -> bool:
    """Yagona yoʻl backfill, u oʻchiq boʻlsa eski webhook yoʻli ishlayveradi."""
    if os.getenv("IG_COMMENT_BACKFILL_ENABLED", "1").strip().lower() in {"0", "false", "no", "off"}:
        return False
    return os.getenv("INSTAGRAM_COMMENT_AI_ENABLED", "0").strip().lower() in {"1", "true", "yes", "on"}


def parse_time(value: Any) -> Optional[datetime]:
    try:
        return datetime.strptime(str(value), "%Y-%m-%dT%H:%M:%S%z").astimezone(timezone.utc)
    except ValueError:
        return None


def is_recent(timestamp: Any) -> bool:
    written = parse_time(timestamp)
    return written is not None and datetime.now(timezone.utc) - written < _PRIVATE_REPLY_WINDOW


def _automatic(message: dict) -> bool:
    text = str(message.get("text") or "")
    return text.startswith(_ACK_START) or text.endswith(ALSO_DM)


def _written(message: dict) -> str:
    return str(message.get("timestamp") or "")


def _to_us(reply: dict, before: list[dict], ours: Callable[[dict], bool]) -> bool:
    """Gap bizga yozilganmi: bizni belgilagan yoki undan oldingi boshqa odam gapi bizniki."""
    mention = re.match(r"\s*@([\w.]+)", str(reply.get("text") or ""))
    if mention:
        return mention.group(1).lower() == _OWN_USERNAME
    others = [m for m in before if (m.get("from") or {}).get("id") != reply["from"]["id"]]
    return bool(others) and ours(others[-1])


def thread_replies(comments: list[dict], own_id: str) -> list[dict]:
    """Izoh ostidagi javoblar alohida izoh koʻrinishida. Jamoa keyin oʻzi yozgan boʻlsa, olinmaydi."""
    def ours(message: dict) -> bool:
        author = message.get("from") or {}
        return str(author.get("id") or "") == own_id or author.get("username") == _OWN_USERNAME

    found = []
    for comment in comments:
        replies = (comment.get("replies") or {}).get("data") or []
        by_team = [_written(r) for r in replies if ours(r) and not _automatic(r)]
        for reply in replies:
            if not (reply.get("from") or {}).get("id") or ours(reply) or not is_recent(reply.get("timestamp")):
                continue
            if any(written > _written(reply) for written in by_team):
                continue
            before = sorted((m for m in (comment, *replies) if _written(m) < _written(reply)), key=_written)
            talk = [f"{'biz' if ours(m) else 'odam'}: {str(m.get('text') or '')[:300]}" for m in before[-6:]]
            found.append({**reply, "replies": {"data": []}, "in_thread": True,
                          "to_us": _to_us(reply, before, ours), "talk": talk})
    return found


async def _dm_turn(
    db: Any, user_id: str, comment_id: str, media_id: str, timestamp: Any, talking: bool = False,
) -> int:
    """Shu odamga shu reel boʻyicha nechanchi DM; joyi band qilinadi. 0: DM ketmaydi.

    7 kundan eski izohga DM yoʻq (Meta qoidasi). Keyingi DM faqat javobimiz ostida yozishib turgan odamga."""
    if not is_recent(timestamp) or await has_dialog(db, user_id):
        return 0
    key = f"{user_id or comment_id}:{media_id}"
    for turn in range(1, (_THREAD_DMS if talking else 1) + 1):
        if await db.claim_job_run(_FIRST_DM_JOB, key if turn == 1 else f"{key}:{turn}"):
            return turn
    return 0


async def _sent_dms(db: Any, user_id: str, media_id: str) -> list[str]:
    try:
        saved = await db.get_state(f"{_DM_TEXTS}:{user_id}:{media_id}")
    except Exception as exc:  # noqa: BLE001 - eslab qolinmasa ham javob ketaveradi
        logger.warning("[IG-AI] Oldingi DM oʻqilmadi", error=type(exc).__name__)
        return []
    return [str(text) for text in saved] if isinstance(saved, list) else []


async def _remember_dm(db: Any, user_id: str, media_id: str, dm: str) -> None:
    if not user_id:
        return
    try:
        texts = [*await _sent_dms(db, user_id, media_id), dm][-_THREAD_DMS:]
        await db.set_state(f"{_DM_TEXTS}:{user_id}:{media_id}", texts)
    except Exception as exc:  # noqa: BLE001 - DM ketib boʻlgan
        logger.warning("[IG-AI] DM matni saqlanmadi", error=type(exc).__name__)


async def answer_comment(
    *, media_id: str, caption: str, campaign: Optional[ReelCampaign], comment: dict,
    commenter_name: str, token: str, db: Any,
) -> str:
    """"sent", "failed" yoki "held" (hech narsa yuborilmadi)."""
    if db is None:
        return "held"
    comment_id, text = str(comment["id"]), str(comment.get("text") or "").strip()
    user_id = str((comment.get("from") or {}).get("id") or "")
    try:
        if await db.is_job_run(_CLAIM_JOB, comment_id):
            return "held"  # koʻrilgan, AI qayta chaqirilmaydi
    except Exception as exc:  # noqa: BLE001 - holat oʻqilmasa yubormaymiz
        logger.error("[IG-AI] Izoh holati oʻqilmadi", comment_id=comment_id, error=str(exc))
        return "held"
    if time.monotonic() < _ai_retry_at.get(comment_id, 0):
        return "held"
    phone = contact_phone(text) if user_id else ""
    if phone:
        return await _capture_phone(comment, phone, user_id, commenter_name, token, db)
    plan = plan_reply(campaign, text) if campaign else None
    if plan and plan[0] and len(_words(text)) == 1:  # nom yoki savol ham yozilgan boʻlsa, AI ajratadi
        if not await _dm_turn(db, user_id, comment_id, media_id, comment.get("timestamp")):
            _ai_retry_at[comment_id] = math.inf  # belgi bazadan yoʻqolsa ham bir marta chaqiriladi
            if not await db.claim_job_run(_CLAIM_JOB, comment_id):
                return "held"
            return await _reply("held", DM_INVITE, "", brain.LEAD, comment, user_id, commenter_name, token, db)
        outcome = await handle_reel_keyword(
            campaign, comment_id=comment_id, comment_text=text, commenter_id=user_id,
            commenter_name=commenter_name, access_token=token, db=db,
            in_dialog=dialog_works() and bool(user_id),
        )
        if outcome == "sent":
            await _remember_dm(db, user_id, media_id, plan[0])
            await open_dialog(db, user_id, commenter_name, media_id, caption, text, plan[0])
        return outcome or "held"

    context = await reel_context(media_id, caption, token, db)
    _ai_retry_at[comment_id] = time.monotonic() + _AI_RETRY_SEC  # baza yozmasa ham har 20 soniyada soʻralmaydi
    talk = comment.get("talk") or []
    if comment.get("to_us"):
        talk = [*talk, *(f"biz (Direct): {dm}" for dm in await _sent_dms(db, user_id, media_id))]
    decision = await brain.decide_comment(text, context, talk)
    if decision is None:
        return "held"
    try:
        claimed = await db.claim_job_run(_CLAIM_JOB, comment_id)
    except Exception as exc:  # noqa: BLE001 - holat saqlanmasa yubormaymiz
        logger.error("[IG-AI] Izoh holati saqlanmadi", comment_id=comment_id, error=str(exc))
        return "held"
    _ai_retry_at[comment_id] = math.inf  # qaror chiqdi: belgi bazadan yoʻqolsa ham model qayta soʻralmaydi
    if not claimed:
        return "held"
    if comment.get("in_thread") and decision.kind != brain.LEAD and not decision.unusable:
        # odamlarning oʻzaro suhbatiga aralashilmaydi, bizga yozilgan savol va eʼtiroz esa davom ettiriladi
        if not comment.get("to_us") or decision.kind in {brain.OPINION, brain.SPAM}:
            return "held"
    return await _send(decision, comment, media_id, caption, user_id, commenter_name, token, db)


def public_line(decision: brain.Decision, talk: Sequence[str] = ()) -> str:
    """Directʼga yozilgandan keyin izoh ostida koʻrinadigan gap, bir suhbatda takrorlanmaydi.

    Raqam faqat xarid qilmoqchi odamdan soʻraladi."""
    if decision.public:
        line = f"{decision.public} {ALSO_DM}"
    elif decision.kind == brain.OBJECTION:
        line = OBJECTION_ACK
    else:
        line = ask_phone_in_comment(PUBLIC_ACK) if decision.kind == brain.LEAD else PUBLIC_ACK
    return next((text for text in (line, ALSO_DM) if f"biz: {text}" not in talk), "")


async def _send(
    decision: brain.Decision, comment: dict, media_id: str, caption: str,
    user_id: str, name: str, token: str, db: Any,
) -> str:
    from src.services.core.instagram_agent import send_ig_private_reply
    comment_id, text = str(comment["id"]), str(comment.get("text") or "")
    public = decision.public if is_recent(comment.get("timestamp")) else ""  # eski izohga kech javob yozilmaydi
    result, note, talk = "held", "", comment.get("talk") or []
    if decision.dm:
        turn = await _dm_turn(
            db, user_id, comment_id, media_id, comment.get("timestamp"), talking=bool(comment.get("to_us")))
        if turn > 1:  # salom va tayyor savol faqat birinchi xabarda
            turn = 0 if decision.dm == brain.OPENER else turn
            decision = replace(decision, dm=brain.without_greeting(decision.dm))
        if not turn:
            public = public or DM_INVITE
            if public == DM_INVITE and f"biz: {DM_INVITE}" in talk:  # bir gap ikki marta aytilmaydi
                public, note = "", "Directʼga chaqirilgan, yana izohda yozdi. Izohga qoʻlda javob bering."
        elif await asyncio.to_thread(send_ig_private_reply, comment_id, decision.dm, token):
            await _remember_dm(db, user_id, media_id, decision.dm)
            await open_dialog(db, user_id, name, media_id, caption, text, decision.dm)
            result, public = "sent", public_line(decision, talk)
            if not (dialog_works() and user_id):  # suhbatni oʻzimiz oʻqisak, jamoa tayyor lidni kutadi
                note = f"Javobini Directʼda odam kutib oladi. {PHONE_HINT}\n\n{decision.dm}"
        else:
            result, public, note = "failed", public or DM_INVITE, "DM YUBORILMADI. Izohning oʻzida javob berildi."
    elif decision.kind == brain.TEAM:
        note = "AVTOJAVOB YOʻQ. Izohga qoʻlda javob bering."
    return await _reply(result, public, note, decision.kind, comment, user_id, name, token, db)


async def _reply(
    result: str, public: str, note: str, kind: str, comment: dict, user_id: str, name: str, token: str, db: Any,
) -> str:
    """Ochiq javob va kerak boʻlsa jamoaga xabar."""
    from src.services.core.instagram.webhook_processor import allow_auto_reply
    from src.services.core.instagram_agent import reply_to_comment
    comment_id, text = str(comment["id"]), str(comment.get("text") or "")
    if public and not allow_auto_reply(user_id):
        note = note or "AVTOJAVOB CHEKLOVI. Izohga qoʻlda javob bering."
    elif public:
        if await asyncio.to_thread(reply_to_comment, comment_id, public, token):
            result = "sent"
        else:
            result = "failed" if result == "held" else result
            note = f"{note}\n\nOCHIQ JAVOB CHIQMADI. Izohga qoʻlda javob bering.".strip()
    if note and kind != brain.OPINION:  # fikr va emoji lid emas, sotuv guruhiga yozilmaydi
        await _alert_once(db, comment_id, f"Instagram izoh: {kind}", name, user_id, text, note)
    logger.info("[IG-AI] Izoh koʻrildi", comment_id=comment_id, kind=kind, result=result, public=public)
    return result



async def _capture_phone(comment: dict, phone: str, user_id: str, name: str, token: str, db: Any) -> str:
    """Izohda raqam: izoh yashiriladi, lid amoCRM ga va «Kim oladi?» guruhiga tushadi."""
    from src.database_pool import db_pool
    from src.services.core.instagram.api_helpers import hide_comment
    from src.services.core.instagram.lead_qualifier import sync_lead_to_amocrm
    from src.services.core.instagram_agent import notify_crm, send_ig_private_reply
    from src.services.core.leads.ready_leads import add_ready_lead

    comment_id, text = str(comment["id"]), str(comment.get("text") or "")
    try:
        if not await db.claim_job_run(_CLAIM_JOB, comment_id):
            return "held"
    except Exception as exc:  # noqa: BLE001 - holat saqlanmasa keyingi aylanishda qayta uriniladi
        logger.error("[IG-AI] Raqamli izoh holati saqlanmadi", comment_id=comment_id, error=str(exc))
        return "held"
    notes = []
    if not await asyncio.to_thread(hide_comment, comment_id, token):
        notes.append("IZOH YASHIRILMADI: raqam ochiq turibdi, Instagramʼda qoʻlda yashiring.")
    details = f"Instagram izohi: {text[:300]}"
    amo_id = await sync_lead_to_amocrm(name, phone, f"Instagram izoh: {name}", details, ig_user_id=user_id)
    try:
        added = await add_ready_lead(db_pool, client_id=user_id, name=name, phone=phone,
                                     details=details, amo_id=amo_id)
    except Exception as exc:  # noqa: BLE001 - lid yoʻqolmasin, jamoaga raqam bilan boradi
        logger.error("[IG-AI] Tayyor lid saqlanmadi", comment_id=comment_id, error=type(exc).__name__)
        added = False
    if is_recent(comment.get("timestamp")):
        await asyncio.to_thread(send_ig_private_reply, comment_id, COMMENT_PHONE_THANKS, token)
    if not added:  # xato yoki raqam oldin qoʻshilgan
        notes.insert(0, f"TELEFON: {phone}. " + (f"AmoCRM: {amo_id}" if amo_id else "AMOCRMʼGA TUSHMADI"))
    if notes:
        await asyncio.to_thread(notify_crm, "Instagram izoh", name, user_id, text, "\n".join(notes))
    logger.info("[IG-AI] Izohdan raqam olindi", comment_id=comment_id, ready=added)
    return "sent"
