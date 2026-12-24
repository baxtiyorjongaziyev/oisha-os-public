"""Aiogram handler: seller replies with clarified client phone -> auto-fills amoCRM Contact."""
from __future__ import annotations

import asyncio
import html
import logging
import re
from typing import Any, Callable, Optional, Tuple

from src.handlers.group_lead_assign import allowed_sales_group_ids
from src.services.core.crm.phone_hunter.alert_store import (
    claim_reply_lease,
    find_lead_by_prompt_msg,
    mark_phone_resolved,
    release_reply_claim,
    renew_reply_lease,
)
from src.services.core.crm.phone_hunter.amo_binder import bind_phone_to_lead
from src.services.core.crm.phone_hunter.context_extractor import (
    OWNER_SELF,
    extract_candidate_phones,
    extract_shared_contact,
)
from src.services.core.crm.team_roster import find_staff
from src.services.core.daily_priority.team import find_member

logger = logging.getLogger("OishaMissingPhoneReply")

_LEAD_ID_TAG_RE = re.compile(r"(?:#|leads/detail/)(\d{6,11})")
_PROMPT_HEADER_MARKER = "telefon raqami yoʻq sdelka"


def _msg_text(message: Any) -> str:
    return (getattr(message, "text", None) or getattr(message, "caption", None) or "").strip()


def _is_authorized_staff(user: Any, is_admin: Callable[[int], bool]) -> bool:
    if user is None or getattr(user, "is_bot", False):
        return False
    uid = int(getattr(user, "id", 0) or 0)
    if uid <= 0:
        return False
    if is_admin(uid) or find_member(uid) is not None:
        return True
    uname = getattr(user, "username", None)
    return find_staff(uid) is not None or (bool(uname) and find_staff(uname) is not None)


def _extract_phone_and_name(message: Any) -> Tuple[str, str]:
    shared = extract_shared_contact(message)
    text = _msg_text(message)
    if shared:
        return shared.phone, shared.full_name
    cleaned = _LEAD_ID_TAG_RE.sub(" ", text)
    cleaned_no_mentions = re.sub(r"@[a-zA-Z0-9_]{3,}", " ", cleaned)
    phones = extract_candidate_phones(cleaned)
    if not phones:
        return "", ""
    name_part = re.sub(r"[\d+()\-.,:;/@#]+", " ", cleaned_no_mentions).strip()
    words = [w for w in name_part.split() if len(w) >= 2 and w.lower() not in {"tel", "telefon", "raqam", "raqami", "mijoz", "ism"}]
    person_name = " ".join(words[:3]).strip()
    return phones[0], person_name


async def _resolve_target_lead_id(message: Any, db_pool: Any) -> Tuple[Optional[int], str]:
    """Find target `lead_id` and fallback `lead_name` from reply prompt or explicit `#lead_id`."""
    reply = getattr(message, "reply_to_message", None)
    chat_id = int(getattr(getattr(message, "chat", None), "id", 0) or 0)
    if reply is not None:
        reply_mid = int(getattr(reply, "message_id", 0) or 0)
        row = await find_lead_by_prompt_msg(db_pool, chat_id, reply_mid)
        if row and row.get("lead_id"):
            return int(row["lead_id"]), str(row.get("lead_name") or "")
        reply_txt = _msg_text(reply)
        if _PROMPT_HEADER_MARKER in reply_txt.lower():
            m = _LEAD_ID_TAG_RE.search(reply_txt)
            if m:
                return int(m.group(1)), ""

    text = _msg_text(message)
    m_direct = _LEAD_ID_TAG_RE.search(text)
    if m_direct:
        return int(m_direct.group(1)), ""
    return None, ""


def _clean_fallback_name(lead_name: str) -> str:
    clean = str(lead_name or "").strip()
    if clean.lower().startswith("dm lead:"):
        clean = clean[8:].strip()
    return clean or "Mijoz"


def _default_missing_phone_group_ids() -> set[int]:
    from src.schedulers.remote_staff_checkin_scheduler import SALES_GROUP_ID

    return set(allowed_sales_group_ids()) | {SALES_GROUP_ID}


_LEASE_RENEW_INTERVAL_SEC = 30.0


async def _keep_reply_lease_alive(
    db_pool: Any,
    lead_id: int,
    claim_token: str,
    lease_lost: asyncio.Event,
    interval: Optional[float] = None,
) -> None:
    wait_sec = _LEASE_RENEW_INTERVAL_SEC if interval is None else interval
    while True:
        await asyncio.sleep(wait_sec)
        try:
            if not await renew_reply_lease(db_pool, lead_id, claim_token=claim_token):
                lease_lost.set()
                return
        except Exception:
            logger.debug("[MISSING-PHONE-REPLY] lease renew xato lead=%s", lead_id, exc_info=True)


async def _run_with_reply_lease(
    *,
    db_pool: Any,
    lead_id: int,
    claim_token: str,
    amocrm: Any,
    phone: str,
    explicit_name: str,
    stored_title: str,
    actor: str,
    db: Any,
) -> Tuple[Any, bool]:
    lease_lost = asyncio.Event()
    hb_task = (
        asyncio.create_task(_keep_reply_lease_alive(db_pool, lead_id, claim_token, lease_lost))
        if db_pool is not None and claim_token
        else None
    )
    try:
        fallback_title = stored_title
        if not explicit_name and not fallback_title and hasattr(amocrm, "get_lead"):
            try:
                lead_obj = await amocrm.get_lead(lead_id)
                fallback_title = str((lead_obj or {}).get("name") or "")
            except Exception as exc:
                logger.debug("[MISSING-PHONE-REPLY] get_lead fallback xato lead=%s: %s", lead_id, type(exc).__name__)
        if lease_lost.is_set():
            return None, True
        res = await bind_phone_to_lead(
            amocrm,
            lead_id=lead_id,
            phone=phone,
            person_name=explicit_name or _clean_fallback_name(fallback_title),
            owner_kind=OWNER_SELF,
            source=f"sotuvchi_kiritdi:{actor}",
            db=db,
            db_pool=db_pool,
        )
        return res, lease_lost.is_set()
    finally:
        if hb_task is not None:
            hb_task.cancel()
            await asyncio.gather(hb_task, return_exceptions=True)


async def _persist_resolved_reply(
    db_pool: Any, lead_id: int, phone: str, *, claim_token: str = ""
) -> str:
    for attempt in range(2):
        try:
            saved = await mark_phone_resolved(db_pool, lead_id, phone, claim_token=claim_token)
            return "ok" if saved else "lost"
        except Exception as exc:
            logger.warning(
                "[MISSING-PHONE-REPLY] mark_phone_resolved xato (urinish %d) lead=%s: %s",
                attempt + 1, lead_id, type(exc).__name__,
            )
            if attempt == 0:
                await asyncio.sleep(0.2)
    return "db_error"


async def _process_seller_phone_submission(
    message: Any, *, get_amocrm_client: Callable[[], Any], db: Any
) -> None:
    from src.database_pool import db_pool

    amocrm = get_amocrm_client() if get_amocrm_client else None
    if amocrm is None:
        await message.reply("❌ amoCRM ulanmagan.", parse_mode=None)
        return
    phone, explicit_name = _extract_phone_and_name(message)
    lead_id, stored_title = await _resolve_target_lead_id(message, db_pool)
    if not lead_id or not phone:
        return

    claim_state, claim_token = await claim_reply_lease(db_pool, int(lead_id))
    if claim_state == "already_resolved":
        await message.reply(f"ℹ️ Bitim #{lead_id} uchun telefon raqami allaqachon kiritilgan.", parse_mode=None)
        return
    if claim_state == "already_claiming":
        await message.reply(f"⏳ Bitim #{lead_id} uchun raqam hozir kiritilmoqda.", parse_mode=None)
        return

    actor = getattr(message.from_user, "first_name", None) or "Sotuvchi"
    try:
        res, lost_before_finish = await _run_with_reply_lease(
            db_pool=db_pool, lead_id=int(lead_id), claim_token=claim_token, amocrm=amocrm,
            phone=phone, explicit_name=explicit_name, stored_title=stored_title, actor=actor, db=db,
        )
    except Exception:
        await release_reply_claim(db_pool, int(lead_id), claim_token=claim_token)
        raise
    if res is None or lost_before_finish:
        await message.reply(f"⏳ Bitim #{lead_id} uchun navbat muddati tugadi; iltimos holatni tekshiring.", parse_mode=None)
        return
    if not res.ok:
        await release_reply_claim(db_pool, int(lead_id), claim_token=claim_token)
        await message.reply(f"⚠️ Bitim #{lead_id} ga telefon raqamini kiritib boʻlmadi ({res.reason}).", parse_mode=None)
        return

    persist_state = await _persist_resolved_reply(db_pool, int(lead_id), res.phone, claim_token=claim_token)
    if persist_state == "lost":
        await message.reply(f"⏳ Bitim #{lead_id} boʻyicha yangi soʻrov ustuvor boʻldi; natijani CRMʼdan tekshiring.", parse_mode=None)
        return
    subdomain = getattr(amocrm, "subdomain", "") or "jonbranding"
    link = f"https://{subdomain}.amocrm.ru/leads/detail/{lead_id}"
    db_warn = "\n⚠️ Eslatma: mahalliy DB holati vaqtincha yangilanmadi." if persist_state == "db_error" else ""
    await message.reply(
        f"✅ Telefon raqami (<code>{html.escape(res.phone)}</code>) "
        f"<a href=\"{html.escape(link)}\">amoCRM bitimi #{lead_id}</a> kontaktiga kiritildi.{db_warn}",
        parse_mode="HTML",
        disable_web_page_preview=True,
    )


def register_missing_phone_reply_handlers(
    dispatcher: Any,
    *,
    get_amocrm_client: Callable[[], Any],
    is_admin: Callable[[int], bool],
    db: Any = None,
    group_ids_getter: Callable[[], set[int]] = _default_missing_phone_group_ids,
) -> None:
    """Register seller reply/phone submission handler before generic check-in/team-DM handlers."""
    msg_router = getattr(dispatcher, "message", None)
    if msg_router is None:
        return

    async def _matches(message: Any) -> bool:
        try:
            chat = getattr(message, "chat", None)
            user = getattr(message, "from_user", None)
            if chat is None or not _is_authorized_staff(user, is_admin):
                return False
            is_private = getattr(chat, "type", None) == "private"
            if not is_private and int(getattr(chat, "id", 0) or 0) not in group_ids_getter():
                return False
            if not _extract_phone_and_name(message)[0]:
                return False
            from src.database_pool import db_pool

            return bool((await _resolve_target_lead_id(message, db_pool))[0])
        except Exception:
            logger.debug("[MISSING-PHONE-REPLY] filter skipped", exc_info=True)
            return False

    async def _handle(message: Any) -> None:
        await _process_seller_phone_submission(message, get_amocrm_client=get_amocrm_client, db=db)

    msg_router.register(_handle, _matches)
    logger.info("[MISSING-PHONE-REPLY] Sotuvchi telefon kiritish handleri faol.")
