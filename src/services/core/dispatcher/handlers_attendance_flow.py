"""Davomat yuz tekshiruvi, ulanish soʻrovi va hisobot handlerlari."""
from __future__ import annotations

import io
import logging
from datetime import datetime, timezone
from typing import Any

from src.private_identity import real_text
from src.services.core.attendance import face_engine, face_verify, repo

logger = logging.getLogger(__name__)

_FACE_MSGS = {
    "not_linked": "Avval /ulanish Ism Familiya bilan davomatga ulaning.",
    "already_enrolled": "Yuzingiz allaqachon roʻyxatdan oʻtgan. Oʻzgartirish uchun rahbarga murojaat qiling.",
    "not_enrolled": "Avval /yuz yozib, yuzingizni roʻyxatdan oʻtkazing.",
    "enroll_start": "📸 Yorugʻ joyda, kameraga toʻgʻri qarab, bitta selfi yuboring.",
    "verify_start": ("📸 Yuzni tasdiqlash: avval kameraga toʻgʻri qarab selfi yuboring. "
                     "2 daqiqa ichida bajaring."),
    "enrolled": "✅ Yuzingiz roʻyxatdan oʻtdi. Endi /keldim bilan davomat qilishingiz mumkin.",
    "need_turn": "✅ Mos keldi. Endi boshingizni yon tomonga (taxminan 30°) burib, yana bitta selfi yuboring.",
    "verified": "✅ Yuz tasdiqlandi. 10 daqiqa ichida pastdagi 📍 tugmani bosing.",
    "no_face": "Rasmda yuz topilmadi. Yorugʻroq joyda qayta yuboring.",
    "many_faces": "Rasmda bitta yuz boʻlishi kerak. Qayta yuboring.",
    "not_frontal": "Kameraga toʻgʻri qarab selfi yuboring.",
    "no_match": "Yuz roʻyxatdagi yuzga mos kelmadi. Qayta urinib koʻring.",
    "not_turned": "Boshingizni yon tomonga ancha burib selfi yuboring.",
    "too_many": "Urinishlar koʻp boʻldi. /keldim yozib, boshidan boshlang.",
    "forwarded": "Forward qilingan rasm qabul qilinmaydi. Selfini oʻzingiz oling.",
    "stale": "Rasm eskirgan. Yangi selfi oling.",
    "engine_down": "Yuz tekshiruvi hozir ishlamayapti. Rahbarga xabar bering.",
    "error": "Xatolik yuz berdi. Keyinroq qayta urinib koʻring.",
}
_KELDIM_BUTTON = "📍 Keldim"
MAX_LOCATION_AGE_S = 120  # eski yoki forward qilingan lokatsiya bilan "keldi" qoʻyilmaydi


def _location_keyboard() -> Any:
    from aiogram.types import KeyboardButton, ReplyKeyboardMarkup

    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=_KELDIM_BUTTON, request_location=True)]],
        resize_keyboard=True, one_time_keyboard=True)


def _owner_id() -> int:
    from src.settings import settings

    return int(settings.OWNER_ID or 0)


def _markup(buttons: dict) -> Any:
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(**b) for b in row] for row in buttons["inline_keyboard"]])


async def handle_face_enroll(message: Any) -> None:
    """/yuz — yuzni bir marta roʻyxatdan oʻtkazish."""
    from src.database_pool import db_pool

    if getattr(message.chat, "type", "") != "private" or message.from_user is None:
        return
    emp = await repo.employee_by_telegram(db_pool, str(message.from_user.id))
    if emp is None:
        await message.answer(_FACE_MSGS["not_linked"])
        return
    if not await face_verify.start_enroll(db_pool, int(emp["id"])):
        await message.answer(_FACE_MSGS["already_enrolled"])
        return
    await message.answer(_FACE_MSGS["enroll_start"])


async def handle_photo(message: Any) -> Any:
    """Yuz roʻyxati/tasdiq rasmi. Faol soʻrov boʻlmasa — boshqa handlerlarga oʻtkazadi."""
    from aiogram.dispatcher.event.bases import UNHANDLED

    from src.database_pool import db_pool

    if getattr(message.chat, "type", "") != "private" or message.from_user is None:
        return UNHANDLED
    emp = await repo.employee_by_telegram(db_pool, str(message.from_user.id))
    if emp is None or await face_verify.get_challenge(db_pool, int(emp["id"])) is None:
        return UNHANDLED
    stamp = getattr(message, "date", None)
    if getattr(message, "forward_origin", None) or getattr(message, "forward_date", None):
        await message.answer(_FACE_MSGS["forwarded"])
        return None
    if isinstance(stamp, datetime):
        stamp = stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)
        if abs((datetime.now(timezone.utc) - stamp).total_seconds()) > MAX_LOCATION_AGE_S:
            await message.answer(_FACE_MSGS["stale"])
            return None
    buf = io.BytesIO()
    await message.bot.download(message.photo[-1], destination=buf)
    try:
        code = await face_verify.submit_photo(db_pool, face_engine.get_engine(), int(emp["id"]), buf.getvalue())
    except face_engine.FaceEngineUnavailable:
        logger.error("[AUTO-ATT] yuz dvigateli oʻrnatilmagan (requirements-face.txt)")
        await message.answer(_FACE_MSGS["engine_down"])
        return None
    except Exception as exc:
        logger.warning("[AUTO-ATT] yuz rasmi ishlanmadi: %s", type(exc).__name__)
        await message.answer(_FACE_MSGS["error"])
        return None
    if code == "verified":
        await message.answer(_FACE_MSGS[code], reply_markup=_location_keyboard())
    else:
        await message.answer(_FACE_MSGS.get(code, _FACE_MSGS["error"]))
    return None


async def handle_face_reset(message: Any) -> None:
    """/yuz_reset Ism Familiya — faqat rahbar: yuzni qayta roʻyxatdan oʻtkazish uchun tozalaydi."""
    from src.database_pool import db_pool

    if message.from_user is None or int(message.from_user.id) != _owner_id():
        return
    parts = (message.text or "").split(maxsplit=1)
    name = parts[1].strip() if len(parts) > 1 else ""
    rows = await db_pool.execute("SELECT id, name FROM employees WHERE lower(name) = lower(?) AND is_active = 1",
                                 [name]) if name else []
    if len(rows) != 1:
        await message.answer("Ism-familiyani aniq yozing: /yuz_reset Ism Familiya")
        return
    await face_verify.reset(db_pool, int(rows[0]["id"]))
    await message.answer("Yuz maʼlumoti tozalandi. Xodim /yuz bilan qayta roʻyxatdan oʻtadi.")


async def handle_link(message: Any) -> None:
    """/ulanish Ism Familiya — xodim davomatga ulanish soʻrovini yuboradi."""
    from src.database_pool import db_pool
    from src.services.core.attendance import bot_flow
    from src.services.core.attendance.service import AttendanceError

    if getattr(message.chat, "type", "") != "private" or message.from_user is None:
        return
    parts = (message.text or "").split(maxsplit=1)
    name = parts[1].strip() if len(parts) > 1 else ""
    if len(name) < 2:
        try:  # ulangan yoki soʻrovi kutilayotgan xodimdan ism soʻralmaydi
            known = await bot_flow.link_state_text(db_pool, int(message.from_user.id))
        except Exception as exc:  # noqa: BLE001 — baza ishlamasa ham ism soʻrovi chiqadi
            logger.warning("[ATTENDANCE] /ulanish holati oʻqilmadi: %s", exc)
            known = None
        if known:
            await message.answer(known, parse_mode="HTML")
            return
        await message.answer(real_text("Ism-familiyangizni yozing, masalan:\n/ulanish Sigmona Sigmayeva"))
        return
    try:
        req = await bot_flow.request_link(db_pool, int(message.from_user.id), name)
    except AttendanceError as e:
        await message.answer(bot_flow.error_text(e), parse_mode="HTML")
        return
    owner = _owner_id()
    if owner:
        await message.bot.send_message(
            owner, bot_flow.owner_request_text(req["name"], message.from_user.username),
            parse_mode="HTML", reply_markup=_markup(bot_flow.owner_buttons(req["id"])))
    await message.answer("✅ Soʻrov yuborildi. Rahbar tasdiqlagach, sizga xabar keladi.")


async def handle_link_decision(callback: Any) -> None:
    from src.database_pool import db_pool
    from src.services.core.attendance import bot_flow
    from src.services.core.attendance.service import AttendanceError

    if callback.from_user is None or int(callback.from_user.id) != _owner_id():
        await callback.answer("Faqat rahbar tasdiqlaydi", show_alert=True)
        return
    try:
        text, employee_tg = await bot_flow.decide(db_pool, actor=str(callback.from_user.id), data=callback.data)
    except AttendanceError as e:
        await callback.answer(bot_flow.error_text(e), show_alert=True)
        return
    await callback.message.edit_text(text, parse_mode="HTML")
    await callback.answer()
    if employee_tg:
        approved = callback.data.startswith(bot_flow.CB_APPROVE)
        msg = "✅ Davomatga ulandingiz.\n" + bot_flow.LIVE_HOWTO if approved else "❌ Soʻrovingiz rad etildi."
        try:
            await callback.bot.send_message(employee_tg, msg, parse_mode="HTML")
        except Exception as exc:
            logger.warning("[ATT-LINK] xodimga xabar ketmadi: %s", type(exc).__name__)


async def handle_report(message: Any) -> None:
    """/davomat — bugun; /davomat oy — oylik xulosa. Faqat rahbar."""
    from src.database_pool import db_pool
    from src.services.core.attendance import bot_flow

    if message.from_user is None or int(message.from_user.id) != _owner_id():
        return
    monthly = "oy" in (message.text or "").lower().split()[1:]
    text = await (bot_flow.month_text(db_pool) if monthly else bot_flow.today_text(db_pool))
    await message.answer(text, parse_mode="HTML")
