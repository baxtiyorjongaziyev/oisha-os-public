"""Izohdan boshlangan DM suhbati: qisqa javob, telefon raqami, CRM va jamoa.

Xabarlar Conversations API orqali faqat shu yerda ochilgan suhbatlardan
oʻqiladi. Boshqa Direct suhbatlariga tegilmaydi. Meta Advanced Access
(instagram_manage_messages) boʻlmasa oʻqib boʻlmaydi, shuning uchun flag alohida:
INSTAGRAM_LEAD_DIALOG_ENABLED. Jamoadan kimdir oʻsha
suhbatga yozsa, avtomat toʻxtaydi.
"""
from __future__ import annotations

import asyncio
import os
import re
import time
from datetime import datetime, timezone
from typing import Any, Optional

import requests
import structlog

from src.services.utils.scan_shutdown import scan_checkpoint
from src.services.core.instagram import comment_brain as brain
from src.services.core.instagram.dm_policy import crm_reply_mode
from src.services.core.instagram.graph_version import graph_base
from src.services.core.instagram.lead_qualifier import _to_latin

logger = structlog.get_logger("InstagramLeadDialog")

_STATE = "ig_lead_dialogs"
_DM_JOB = "ig_lead_dm"
_REPLY_WINDOW_SEC = 23 * 3600  # Meta 24 soat beradi, bir soat zaxira
_OPEN_DAYS_SEC = 7 * 86400
_TYPING_PAUSE_SEC = 20  # odam ketma-ket yozayotgan boʻlishi mumkin
_AI_GIVE_UP_SEC = 1800
_MAX_TURNS = 5
_MAX_POLLS = 10
_CHECK_SEC = 3600
_next_poll: dict[str, float] = {}
_readable = False  # Meta oʻqishga ruxsat bergani koʻrilmaguncha yoʻq deb olinadi
_next_check = 0.0

THANKS = "Rahmat! Tez orada qoʻngʻiroq qilamiz."
PHONE_HINT = "Mijoz raqam bersa, uni shu xabarga javob qilib yozing."
TO_TEAM = "Bunga hamkasbim shu yerda javob beradi."
NO_PRESSURE = "Mayli. Savol boʻlsa, yozavering."

_OPERATOR = re.compile(r"\b(?:operator|menejer|menedjer|manager|odam bilan|jonli odam|mutaxassis bilan)", re.IGNORECASE)
_REFUSAL = re.compile(r"\b(?:kerak emas|kerakmas|yozmang|bezovta qilmang|qiziqmayman|ne nado|otstan)", re.IGNORECASE)
_PHONE = re.compile(r"(?<!\d)(?:\+?998[\s\-()]*)?\(?(20|33|5[05]|6[1-9]|7\d|8[78]|9\d)\)?[\s\-]*(\d{3})[\s\-]*(\d{2})[\s\-]*(\d{2})(?!\d)")
_NO_CONTACT = re.compile(r"\b(?:yozmang|bezovta qilmang|(?:telefon|qo.?ng.?iroq) qilmang|otstan)", re.IGNORECASE)
_FOREIGN_PHONE = re.compile(r"\+(?!998)[\d\s\-()]{9,18}")


def lead_dialog_enabled() -> bool:
    """Suhbat Meta orqali. amoCRM yoʻli yoqilsa jim turadi: mijozga ikki joydan javob ketmasin."""
    wanted = os.getenv("INSTAGRAM_LEAD_DIALOG_ENABLED", "0").strip().lower() in {"1", "true", "yes", "on"}
    return wanted and crm_reply_mode() != "on"


def dialog_works() -> bool:
    """Directdagi javobni Oisha oʻzi oʻqiydi: amoCRM orqali yoki Meta haqiqatan oʻqitsa, toʻgʻridan-toʻgʻri."""
    return crm_reply_mode() == "on" or (lead_dialog_enabled() and _readable)


COMMENT_PHONE_ASK = "Raqamingizni shu yerga yozsangiz, oʻzimiz qoʻngʻiroq qilamiz. Izoh darhol yashiriladi."
COMMENT_PHONE_THANKS = "Rahmat, raqamingizni oldik. Mutaxassisimiz tez orada qoʻngʻiroq qiladi."


def contact_phone(text: str) -> str:
    """Matndagi raqam, agar odam «qoʻngʻiroq qilmang» demagan boʻlsa."""
    phone = extract_phone(text)
    return "" if phone and _NO_CONTACT.search(_to_latin(text.lower())) else phone


def ask_phone_in_comment(ack: str) -> str:
    """Direct javobini oʻqib boʻlmasa, raqam ochiq izohda soʻraladi (bot uni oʻqiy oladi)."""
    if not ack or dialog_works():
        return ack
    return f"{ack} {COMMENT_PHONE_ASK}"


def extract_phone(text: str) -> str:
    match = _PHONE.search(text)
    if match:
        return "+998" + "".join(match.groups())
    match = _FOREIGN_PHONE.search(text)
    digits = re.sub(r"\D", "", match.group(0)) if match else ""
    return f"+{digits}" if 10 <= len(digits) <= 15 else ""


async def _load(db: Any) -> dict[str, dict]:
    state = await db.get_state(_STATE)
    return state if isinstance(state, dict) else {}


async def _store(db: Any, user_id: str, dialog: Optional[dict]) -> None:
    state = await _load(db)
    if dialog is None:
        state.pop(user_id, None)
        _next_poll.pop(user_id, None)
    else:
        state[user_id] = dialog
    await db.set_state(_STATE, state)


async def has_dialog(db: Any, user_id: str) -> bool:
    return lead_dialog_enabled() and _readable and user_id in await _load(db)


async def open_dialog(
    db: Any, user_id: str, name: str, media_id: str, caption: str, comment: str, first_dm: str,
) -> None:
    if not user_id or not lead_dialog_enabled():
        return
    now = time.time()
    dialog = {
        "name": name, "media_id": media_id, "caption": caption[:1500], "comment": comment[:300],
        "opened": now, "seen": now - 5, "done": [], "sent": [first_dm], "turns": 0, "asked": False,
    }
    try:
        await _store(db, user_id, dialog)
    except Exception as exc:  # noqa: BLE001 - DM ketib boʻlgan, jamoa bilsin
        logger.error("[IG-DM] Suhbat saqlanmadi", error=type(exc).__name__)
        await _notify(user_id, dialog, comment, "SUHBAT SAQLANMADI. Directʼni qoʻlda kuzating.")


def fetch_thread(user_id: str, token: str) -> Optional[list[dict]]:
    """Bitta odam bilan oxirgi xabarlar, eskisi birinchi. None: oʻqib boʻlmadi."""
    try:
        resp = requests.get(
            f"{graph_base()}/me/conversations",
            params={
                "platform": "instagram", "user_id": user_id, "access_token": token,
                "fields": "messages.limit(20){id,created_time,from,message}",
            },
            timeout=(5, 35),
        )
        if resp.status_code != 200:
            logger.warning("[IG-DM] Suhbat oʻqilmadi", status_code=resp.status_code)
            return None
        threads = resp.json().get("data") or []
    except (requests.RequestException, ValueError) as exc:
        logger.warning("[IG-DM] Suhbat oʻqilmadi", error=type(exc).__name__)
        return None
    messages = []
    for item in ((threads[0].get("messages") or {}).get("data") or []) if threads else []:
        try:
            sent_at = datetime.strptime(str(item.get("created_time")), "%Y-%m-%dT%H:%M:%S%z")
        except ValueError:
            return None
        messages.append({
            "id": str(item.get("id") or ""), "ts": sent_at.astimezone(timezone.utc).timestamp(),
            "client": str((item.get("from") or {}).get("id") or "") == user_id,
            "text": str(item.get("message") or "").strip(),
        })
    return sorted(messages, key=lambda m: m["ts"])


def _same(text: str) -> str:
    return " ".join(text.split())


async def _notify(user_id: str, dialog: dict, text: str, note: str) -> None:
    from src.services.core.instagram_agent import notify_crm
    await asyncio.to_thread(notify_crm, "Instagram DM", dialog["name"], user_id, text, note)


async def _send(user_id: str, text: str, token: str) -> bool:
    from src.services.core.instagram.api_helpers import send_ig_message_payload
    return await asyncio.to_thread(send_ig_message_payload, {"id": user_id}, text, token, "Lead DM")


async def _save_lead(user_id: str, dialog: dict, thread: list[dict], text: str, phone: str) -> None:
    from src.database_pool import db_pool
    from src.services.core.instagram.lead_qualifier import sync_lead_to_amocrm
    from src.services.core.leads.ready_leads import add_ready_lead
    said = "\n".join(m["text"] for m in thread if m["client"] and m["text"] and m["ts"] >= dialog["opened"])
    details = f"Izoh: {dialog['comment']}\nDM: {(said or text)[-500:]}\nInstagram: {dialog['name']}"
    from .dm_phones import phones

    from . import direct_events
    await direct_events.capture(user_id, text, thread[-1]["ts"] if thread else None)
    lead_id = await sync_lead_to_amocrm(
        dialog["name"], phone, f"Instagram izoh: {dialog['name']}", details, ig_user_id=user_id, callbacks=phones(text), direct=True,
    )
    crm = direct_events.status(lead_id)
    try:
        added = await add_ready_lead(
            db_pool, client_id=user_id, name=dialog["name"], phone=phone, details=details, amo_id=lead_id)
    except Exception as exc:  # noqa: BLE001 - lid yoʻqolmasin, eski xabar ketadi
        logger.error("[IG-DM] Tayyor lid saqlanmadi", error=type(exc).__name__)
        added = False
        if not lead_id:
            crm = "KARTOCHKA TUSHMADI. amoCRMʼdagi murojaatni tekshiring."
    if not added:  # xato yoki qaytgan mijoz
        await _notify(user_id, dialog, text, f"TELEFON: {phone}. {crm}")


async def _close(db: Any, user_id: str, dialog: dict, text: str, note: str, reply: str, token: str) -> None:
    """Avtomat toʻxtaydi. Holat xabar yuborishdan oldin yopiladi."""
    await _store(db, user_id, None)
    if reply and not await _send(user_id, reply, token):
        note = f"{note} DM YUBORILMADI.".strip()
    if note:
        await _notify(user_id, dialog, text, note)


async def _answer(db: Any, user_id: str, dialog: dict, thread: list[dict], new: list[dict], token: str) -> None:
    text = "\n".join(m["text"] for m in new if m["text"])
    latin, phone = _to_latin(text.lower()), extract_phone(text)
    decision: Optional[tuple[str, str]] = None
    if phone and _NO_CONTACT.search(latin):
        phone, decision = "", ("rad", "")  # raqam bor, lekin bogʻlanmaslikni soʻragan
    elif not phone:
        if _REFUSAL.search(latin):
            decision = ("rad", "")
        elif not text or _OPERATOR.search(latin) or dialog["turns"] >= _MAX_TURNS:
            decision = ("jamoa", "")
        else:
            from src.services.core.instagram.reel_transcripts import reel_context
            history = [{"kim": "mijoz" if m["client"] else "men", "matn": m["text"][:500]} for m in thread]
            context = await reel_context(dialog["media_id"], dialog["caption"], token, db)
            decision = await brain.decide_dm(history, context, dialog["asked"])
            if decision is None and time.time() - new[-1]["ts"] < _AI_GIVE_UP_SEC:
                return  # AI hozir ishlamayapti, keyingi aylanishda
            decision = decision or ("jamoa", "")
    if not await db.claim_job_run(_DM_JOB, new[-1]["id"]):
        # Oldingi urinish yarmida uzilgan: qayta yubormaymiz, jamoa tekshiradi
        await _close(db, user_id, dialog, text, "AVTOMAT UZILDI. Suhbatni tekshiring.", "", token)
        return
    if phone:
        await _save_lead(user_id, dialog, thread, text, phone)
        await _close(db, user_id, dialog, text, "", THANKS, token)
        return
    action, reply = decision
    if action == "rad":
        await _close(db, user_id, dialog, text, "Rad etdi, avtomat toʻxtadi.", NO_PRESSURE, token)
    elif action == "jamoa":
        await _close(db, user_id, dialog, text, "JAMOA JAVOB BERSIN.", TO_TEAM, token)
    else:
        dialog.update(
            seen=new[-1]["ts"], done=[m["id"] for m in new], turns=dialog["turns"] + 1, sent=[*dialog["sent"], reply],
            asked=dialog["asked"] or action == "telefon",
        )
        await _store(db, user_id, dialog)
        if not await _send(user_id, reply, token):
            await _close(db, user_id, dialog, text, "DM YUBORILMADI. Qoʻlda javob bering.", "", token)


async def _poll_one(db: Any, user_id: str, dialog: dict, token: str) -> Optional[bool]:
    """False: Direct oʻqilmadi."""
    thread = await asyncio.to_thread(fetch_thread, user_id, token)
    if not thread:  # birinchi xabarni oʻzimiz yozganmiz: suhbat boʻsh koʻrinsa ham, Meta uni bizga koʻrsatmayapti
        return False
    ours = {_same(t) for t in dialog["sent"]}
    if any(not m["client"] and m["ts"] >= dialog["opened"] and _same(m["text"]) not in ours for m in thread):
        logger.info("[IG-DM] Suhbatda odam yozgan, avtomat toʻxtadi")
        await _store(db, user_id, None)
        return
    now = time.time()
    new = [m for m in thread if m["client"] and m["ts"] >= dialog["seen"] and m["id"] not in dialog["done"]]
    if not new:
        if now - max(dialog["opened"], dialog["seen"]) > _OPEN_DAYS_SEC:
            await _store(db, user_id, None)
        return
    if now - new[-1]["ts"] < _TYPING_PAUSE_SEC:
        _next_poll[user_id] = 0
        return
    if now - new[-1]["ts"] > _REPLY_WINDOW_SEC:
        text = "\n".join(m["text"] for m in new)
        await _close(db, user_id, dialog, text, "24 SOAT OʻTGAN. Qoʻlda javob bering.", "", token)
        return
    await _answer(db, user_id, dialog, thread, new, token)


async def _drop_expired(db: Any) -> None:
    """Oʻqib boʻlmagan eski suhbatlarni yopadi, aks holda roʻyxat cheksiz oʻsadi."""
    state = await _load(db)
    fresh = {user: item for user, item in state.items()
             if time.time() - max(item["opened"], item["seen"]) <= _OPEN_DAYS_SEC}
    if len(fresh) < len(state):
        await db.set_state(_STATE, fresh)


async def poll_dialogs(db: Any, token: str) -> None:
    """Ochiq suhbatlarni oʻqiydi. Yangi suhbat tez-tez, jim turgani kamroq.

    Meta oʻqishga ruxsat bermasa, har soatda bitta suhbatda tekshiriladi: javobsiz soʻrovlar izohlarni kutdirmasin."""
    global _readable, _next_check
    if db is None or not token or not lead_dialog_enabled() or time.monotonic() < _next_check:
        return
    polled = 0
    for user_id, dialog in sorted((await _load(db)).items(), key=lambda item: -item[1]["seen"]):
        scan_checkpoint()
        if time.monotonic() < _next_poll.get(user_id, 0):
            continue
        if polled >= _MAX_POLLS:
            break
        polled += 1
        active = time.time() - dialog["seen"] < 3600
        _next_poll[user_id] = time.monotonic() + (45 if active else 600)
        try:
            read = await _poll_one(db, user_id, dialog, token)
        except Exception as exc:  # noqa: BLE001 - bitta suhbat qolganlarini toʻxtatmasin
            logger.error("[IG-DM] Suhbat xatosi", error=type(exc).__name__)
            continue
        if read is False:
            _next_check = time.monotonic() + (60 if _readable else _CHECK_SEC)  # ishlab turgan boʻlsa, tez qaytiladi
            _readable = False
            logger.info("[IG-DM] direct readable=False")
            await _drop_expired(db)
            return
        if not _readable:
            logger.info("[IG-DM] direct readable=True")
        _readable = True
