"""Remote staff hourly check-in scheduler.

Har bir sotuvchiga (Sigmon, Omeganzerin, Tetamura) Sales guruhidagi (-1009000001001)
o'z leads topic'iga soatlik xabar yozadi: MoiZvonki qo'ng'iroq faktlari va amoCRM'dagi
``AI_CALL_ANALYSIS`` xulosalari asosida konversiyani oshirishga yordam beradi.
"""
from __future__ import annotations

import asyncio
import hashlib
import html
import json
import logging
import os
from datetime import datetime
from typing import Any, Dict, List, Optional

from src.private_identity import real_id, real_text
from src.schedulers.remote_staff_checkin_helpers import (  # noqa: F401
    CONTEXT_FILE,
    MIN_CHECKIN_INTERVAL_SECONDS,
    STATE_FILE,
    SUMMARY_MAX_CHARS,
    _analysis_summary,
    addressee,
    can_dispatch_checkin,
    fetch_call_summaries,
    fetch_recent_calls_for_rep,
    format_duration,
    format_handle,
    format_phone,
    get_checkin_state,
    is_work_hour,
    save_checkin_dispatch,
)
from src.services.core.crm.staff_address import address_name
from src.settings import settings
from src.time_utils import get_local_now

logger = logging.getLogger("RemoteStaffCheckin")

SALES_GROUP_ID = real_id(-1009000001001)
# Sigmonaning shaxsiy sotuv-menejer topicʼi: check-in umumiy hisobot topicʼiga emas, shu yerga boradi.
REP_TOPIC_ID = 2976

DEFAULT_REP_NAME = real_text("Sigmon")
DEFAULT_REP_TG = real_text("@SigmonJonbranding")
DEFAULT_REP_EMAILS = [real_text("sigmona@jonbranding.uz")]

# Har bir sotuvchining oʻz leads topicʼi (owner 2026-10-28). Sigmon kalitlari eski fayl/kv nomlarida
# qoladi; boshqalar oʻz nomlarini oladi. REMOTE_CHECKIN_REPS (JSON roʻyxat) bilan almashtirsa boʻladi.
DEFAULT_REPS: List[Dict[str, Any]] = [
    {"key": real_text("sigmon"), "name": DEFAULT_REP_NAME, "tg": DEFAULT_REP_TG,
     "emails": DEFAULT_REP_EMAILS, "topic": REP_TOPIC_ID},
    {"key": real_text("omeganzerin"), "name": real_text("Omeganzerin"), "tg": "",
     "emails": [real_text("omeganzerin@jonbranding.uz")], "topic": 120},
    {"key": real_text("tetamura"), "name": real_text("Tetamura"), "tg": "",
     "emails": [real_text("tetamura@jonbranding.uz")], "topic": 122},
]


def get_reps() -> List[Dict[str, Any]]:
    raw = os.getenv("REMOTE_CHECKIN_REPS", "").strip()
    if raw:
        try:
            reps = json.loads(raw)
            if isinstance(reps, list) and reps:
                return reps
        except ValueError:
            logger.warning("[CHECKIN] REMOTE_CHECKIN_REPS JSON emas, standart ro'yxat ishlatiladi.")
    return DEFAULT_REPS


def rep_storage(rep_key: str) -> tuple[str, str, str]:
    """(state_file, kv_prefix, context_file) — Sigmon eski nomlarda qoladi."""
    if not rep_key or rep_key == real_text("sigmon"):
        return STATE_FILE, "CHECKIN", CONTEXT_FILE
    return (
        f"data/checkin_state_{rep_key}.json",
        f"CHECKIN_{rep_key.upper()}",
        f"data/checkin_context_{rep_key}.json",
    )


def is_enabled() -> bool:
    val = os.getenv("REMOTE_STAFF_CHECKIN_ENABLED", "1").strip().lower()
    return val in {"1", "true", "yes", "on"}


def get_target_destination() -> tuple[int, Optional[int]]:
    raw_grp = os.getenv("REMOTE_CHECKIN_GROUP_ID")
    group_id = int(raw_grp) if raw_grp else (getattr(settings, "CRM_SALES_REPORT_GROUP_ID", None) or SALES_GROUP_ID)

    raw_topic = os.getenv("REMOTE_CHECKIN_TOPIC_ID")
    if raw_topic is not None:
        topic_id = int(raw_topic) if raw_topic.strip() else None
    else:
        topic_id = REP_TOPIC_ID

    return group_id, topic_id


def build_checkin_message(
    seller_name: str,
    tg_handle: str,
    now: datetime,
    activity: Optional[Dict[str, Any]] = None,
) -> str:
    """Build a natural, human ROP message based on real MoiZvonki telephony data."""
    handle = format_handle(tg_handle)

    if not activity or activity.get("total", 0) == 0:
        return (
            f"Assalomu alaykum, {addressee(seller_name, handle)}! 😊\n\n"
            f"Oxirgi soatda telefoniyada qo'ng'iroq ko'rinmadi — yozishmalar bilan bandmisiz? "
            f"Qaysi mijoz ustida ishlayapsiz? Kimga qo'ng'iroq qilishni yoki nima deyishni "
            f"birga o'ylab ko'raylikmi?"
        )

    total = activity.get("total", 0)
    answered = activity.get("answered", 0)
    solid = activity.get("solid", 0)
    total_talk = activity.get("total_talk_sec", 0)
    answered_clients = activity.get("answered_clients", [])

    client_snippets = []
    for c in answered_clients[:3]:
        num_str = format_phone(c.get("number", ""))
        name = c.get("name")
        who = f"{name} ({num_str})" if name and name != num_str else num_str
        dur = format_duration(c.get("duration", 0))
        if dur and dur != "0 soniya":
            client_snippets.append(f"{who} — {dur}")
        else:
            client_snippets.append(who)

    clients_text = ", ".join(client_snippets)

    if answered > 0 and solid > 0:
        return (
            f"Assalomu alaykum, {addressee(seller_name, handle)}! 👏\n\n"
            f"Zo'r soat bo'libdi: {total} ta raqam terib, {answered} ta mijoz bilan yaxshi gaplashibsiz "
            f"({clients_text}; jami {format_duration(total_talk)}).\n\n"
            f"Nimalarga kelishdingiz? Shu xabarga reply qilib yozing — keyingi qadamni "
            f"qanday qilsak bitim yopiladi, birga o'ylaymiz."
        )

    if answered > 0 and solid == 0:
        msg = (
            f"Assalomu alaykum, {addressee(seller_name, handle)}! 😊\n\n"
            f"Oxirgi soatda {total} ta raqam terdingiz, {answered} tasi ko'tardi"
        )
        if clients_text:
            msg += f" ({clients_text})"
        msg += (
            f". Suhbatlar qisqa bo'libdi — band edimi yoki keyinroq gaplashamiz deyishdimi?\n\n"
            f"Shu xabarga reply qilib yozing, nima bo'lganini — keyingi qo'ng'iroqda "
            f"gapni qanday boshlash bo'yicha tayyor gap bilan yordam beraman!"
        )
        return msg

    return (
        f"Assalomu alaykum, {addressee(seller_name, handle)}! 😊\n\n"
        f"Oxirgi soatda {total} ta raqam terdingiz, hozircha hech kim ko'tarmadi — bu normal holat, "
        f"ruhingiz tushmasin!\n\n"
        f"Qayta terishda ko'tarish ehtimoli ko'proq bo'ladigan vaqt va birinchi gap bo'yicha "
        f"maslahat kerak bo'lsa, shu xabarga reply qilib yozing."
    )


async def send_remote_checkin(
    bot_runtime: Any,
    *,
    now_fn=get_local_now,
    seller_name: str = DEFAULT_REP_NAME,
    tg_handle: str = DEFAULT_REP_TG,
    rep_emails: Optional[List[str]] = None,
    rep_key: str = real_text("sigmon"),
    topic_id: Optional[int] = None,
    force: bool = False,
) -> bool:
    if not is_enabled() and not force:
        return False

    now = now_fn()
    if not is_work_hour(now) and not force:
        logger.info("[CHECKIN] Outside work hours (%02d:%02d), skipping.", now.hour, now.minute)
        return False

    from src.services.core.staff_schedule import is_in_office, schedule_prompt

    if not force and not is_in_office(rep_key, now):
        # Darsda yoki yoʼlda: javob kutilmaydi, check-in keyingi ofis soatiga qoladi.
        logger.info("[CHECKIN] %s ofisda emas (%02d:%02d, jadval), skipping.", rep_key, now.hour, now.minute)
        return False

    chat_id, default_topic = get_target_destination()
    topic_id = topic_id if topic_id is not None else default_topic
    if not chat_id or bot_runtime is None:
        logger.warning("[CHECKIN] Missing destination chat or bot_runtime.")
        return False

    state_file, kv_prefix, context_file = rep_storage(rep_key)
    # Email berilmagan sotuvchiga Sigmonning qoʻngʻiroqlari yozilmasin.
    emails = rep_emails or (DEFAULT_REP_EMAILS if rep_key == real_text("sigmon") else [])
    end_ts = int(now.timestamp())
    start_ts = end_ts - 3600
    calls_info = await asyncio.to_thread(fetch_recent_calls_for_rep, emails, start_ts, end_ts)
    if calls_info and calls_info.get("answered_clients"):
        calls_info["summaries"] = await fetch_call_summaries(calls_info["answered_clients"])

    if tg_handle:
        try:
            from src.services.core.sales_staff_copilot import auto_resolve_staff_id
            from src.context import app_ctx
            if getattr(app_ctx, "client", None):
                await auto_resolve_staff_id(client=app_ctx.client, username=tg_handle)
        except Exception as exc:
            logger.debug("[CHECKIN] Proactive staff id resolve notice: %s", exc)

    text = build_checkin_message(seller_name, tg_handle, now, calls_info)
    ai_text = None
    try:
        from src.services.core.checkin_composer import compose_checkin, load_context

        ai_text = await compose_checkin(
            seller_name, now, calls_info, context=load_context(context_file),
            schedule_note=schedule_prompt(rep_key, now),
        )
    except Exception as exc:
        logger.debug("[CHECKIN] AI composer unavailable: %s", exc)
    if ai_text:
        from src.services.core.staff_address import normalize_staff_address

        # Ism + link bilan murojaat (bildirishnoma borishi uchun), qolgani AI matni.
        text = f"{addressee(seller_name, format_handle(tg_handle))}, {html.escape(normalize_staff_address(ai_text))}"

    # Persistent deduplication check
    can_send, reason = can_dispatch_checkin(
        now, text, force=force, state_file=state_file, kv_prefix=kv_prefix
    )
    if not can_send:
        logger.info("[CHECKIN] Skipping checkin dispatch for %s: reason=%s", rep_key, reason)
        return False

    try:
        if topic_id:
            await bot_runtime.send_message(
                chat_id, text, parse_mode="HTML", message_thread_id=topic_id
            )
        else:
            await bot_runtime.send_message(chat_id, text, parse_mode="HTML")

        # Persist dispatch state
        hour_key = now.strftime("%Y-%m-%d-%H")
        text_hash = hashlib.sha256(text.strip().encode("utf-8")).hexdigest()
        save_checkin_dispatch(
            hour_key, int(now.timestamp()), text_hash, state_file=state_file, kv_prefix=kv_prefix
        )
        try:
            from src.services.core.checkin_composer import save_context

            save_context(
                {"date": now.strftime("%Y-%m-%d"), "last_checkin": text}, path=context_file
            )
        except Exception as exc:
            logger.debug("[CHECKIN] context save notice: %s", exc)

        logger.info("[CHECKIN] Dispatched hourly check-in for %s to chat=%s topic=%s", seller_name, chat_id, topic_id)
        return True
    except Exception as exc:
        logger.error("[CHECKIN] Failed to dispatch check-in: %s", exc)
        return False


async def remote_staff_checkin_loop(bot_runtime: Any) -> None:
    """Loop running every hour at :00 during business hours (10:00 - 19:00)."""
    await asyncio.sleep(5)
    logger.info("[CHECKIN] remote_staff_checkin_loop started (waiting for :00 mark).")

    while True:
        try:
            now = get_local_now()
            if is_work_hour(now) and now.minute == 0:
                for rep in get_reps():
                    key = str(rep.get("key") or "")
                    try:
                        await send_remote_checkin(
                            bot_runtime,
                            now_fn=get_local_now,
                            seller_name=address_name(key, str(rep.get("name") or key)),
                            tg_handle=str(rep.get("tg") or ""),
                            rep_emails=list(rep.get("emails") or []),
                            rep_key=key,
                            # Sigmon uchun REMOTE_CHECKIN_TOPIC_ID override saqlanadi.
                            topic_id=None if key == real_text("sigmon") else rep.get("topic"),
                        )
                    except Exception:
                        logger.exception("[CHECKIN] %s check-in failed", key)
        except Exception:
            logger.exception("[CHECKIN] loop iteration error")
        await asyncio.sleep(30)
