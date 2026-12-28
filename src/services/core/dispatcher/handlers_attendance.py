"""Botga yuborilgan (jonli) lokatsiya → avtomatik keldi/ketdi. Koordinata saqlanmaydi."""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from src.services.core.attendance import face_engine, face_verify, repo  # noqa: F401
from src.services.core.dispatcher.handlers_attendance_flow import (  # noqa: F401
    MAX_LOCATION_AGE_S,
    _FACE_MSGS,
    _KELDIM_BUTTON,
    _location_keyboard,
    _markup,
    _owner_id,
    handle_face_enroll,
    handle_face_reset,
    handle_link,
    handle_link_decision,
    handle_photo,
    handle_report,
)

logger = logging.getLogger(__name__)

_LABELS = {
    "check_in": "✅ U-Enter hududidasiz, tasdiqladim. Keldingiz — qayd etildi",
    "check_out": "👋 Ketdingiz — qayd etildi",
    "face_required": "🙂 Avval yuzingizni tasdiqlang: /keldim yozing.",
}
_HOWTO = (
    "📍 Avtomatik davomat uchun <b>jonli lokatsiya</b> yuboring:\n"
    "📎 → Lokatsiya → «Jonli lokatsiyani ulashish» → «Toʻxtatmaguncha».\n"
    "Ofisga kirsangiz «keldi», 17:00 dan keyin chiqib ketsangiz «ketdi» oʻzi belgilanadi."
)


_WHY_NOT = {
    "not_linked": "Avval /ulanish Ism Familiya bilan davomatga ulaning.",
    "no_office": "Ofis joylashuvi hali sozlanmagan, «keldi» qoʻyilmadi. Rahbarga xabar bering.",
    "outside": "📍 Siz ofis (U-Enter) hududidan tashqaridasiz, «keldi» qoʻyilmadi. Ofisga kirgach qayta yuboring.",
    "unsure": "📍 GPS aniq emas. Deraza yoniga yoki ochiq joyga chiqib, /keldim bilan qayta yuboring.",
}
_KELDIM_HINT = "📍 Davomat uchun /keldim yozing va pastdagi tugmani bosing."
# Jonli lokatsiya davom etadi: «keldi qoʻyilmadi» demaymiz (xodim allaqachon kelgan boʻlishi mumkin).
_LIVE_OUTSIDE = ("📍 Rahmat, jonli lokatsiyangizni koʻrdim, hozir ofisdan tashqaridasiz. Oʻchirmay turing: "
                 "ofisga kirganingizda «keldingiz» deb oʻzim belgilayman.")
_STATUS_FAILED = "📍 Joylashuvni hozir tekshirib boʻlmadi. Bir daqiqadan keyin /keldim bilan qayta urinib koʻring."
_LIVE_FALLBACK = ("📍 Telefoningiz joylashuv aniqligini yubormadi, shuning uchun «keldi» qoʻyilmadi. "
                  "Oʻrniga: 📎 → Lokatsiya → «Jonli lokatsiyani ulashish» → «15 daqiqa». "
                  "15 daqiqadan keyin oʻzi oʻchadi.")
_REJECTED = {
    "no_accuracy": _LIVE_FALLBACK,
    "forwarded": "Forward qilingan lokatsiya qabul qilinmaydi. /keldim yozib, tugmani bosing.",
    "stale": "Lokatsiya eskirgan. /keldim yozib, tugmani qayta bosing.",
}


def rejection_text(reason: str) -> str:
    """Rad etilgan lokatsiya uchun foydalanuvchiga aniq sabab va keyingi qadam."""
    return _REJECTED.get(reason, _KELDIM_HINT)


_KELDIM_PROMPT = "Tugmani bosing — joriy joylashuvingiz yuboriladi."


def location_rejection(message: Any, loc: Any, *, edited: bool, now: datetime | None = None) -> str | None:
    """Lokatsiya haqiqiy GPS emasligi ehtimoli bor boʻlsa sabab kodi, aks holda None.

    Xaritadan qoʻlda tanlangan nuqta (horizontal_accuracy yoʻq), forward qilingan yoki eskirgan
    xabar davomat belgisi boʻla olmaydi. Soxta GPS ilovasini Telegram orqali aniqlab boʻlmaydi:
    buni ofis Wi-Fi/IP tasdigʻi yoki yuz tekshiruvi qisman yopadi.
    """
    if getattr(message, "forward_origin", None) or getattr(message, "forward_date", None):
        return "forwarded"
    # Xaritadan qoʻlda tanlangan nuqtada horizontal_accuracy boʻlmaydi, shu orqali ajratiladi.
    # Jonli lokatsiyani xaritadan tanlab boʻlmaydi, ayrim Android telefonlar esa unga aniqlik
    # qoʻshmaydi: bunday holda jonli lokatsiya qabul qilinadi (aniqlik standart qiymat bilan olinadi).
    accuracy = getattr(loc, "horizontal_accuracy", None)
    has_accuracy = isinstance(accuracy, (int, float)) and accuracy > 0
    if not has_accuracy and not getattr(loc, "live_period", None):
        return "no_accuracy"
    stamp = (getattr(message, "edit_date", None) if edited else None) or getattr(message, "date", None)
    # Bot API edit_date ni Unix soniya (int) qilib beradi, date esa datetime boʻlib keladi.
    if isinstance(stamp, int):
        stamp = datetime.fromtimestamp(stamp, timezone.utc)
    if not isinstance(stamp, datetime):
        return "no_timestamp"
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    if abs(((now or datetime.now(timezone.utc)) - stamp).total_seconds()) > MAX_LOCATION_AGE_S:
        return "stale"
    return None


async def _hint_private_location(message: Any, chat: Any, *, edited: bool) -> None:
    """Davomat guruhiga tashlangan lokatsiya ishlanmaydi: xodim shaxsiy chatga yoʻnaltiriladi."""
    from src.handlers.presence_chat_reply import location_button
    from src.services.core.attendance import presence_chat

    if edited or not presence_chat.enabled() or getattr(chat, "id", None) != presence_chat.group_id():
        return
    if int(message.from_user.id) not in {p.telegram_id for p in presence_chat.staff()}:
        return
    await message.reply(presence_chat.GROUP_LOCATION, reply_markup=await location_button(message.bot))


async def _note_location_answer(message: Any, *, on_way: bool) -> None:
    """Oishaning davomat savoliga soʻz oʻrniga lokatsiya keldi: "javob bermadi" deb hisoblanmaydi."""
    from src.database_pool import db_pool
    from src.services.core.attendance import presence_chat, presence_location
    from src.time_utils import get_local_now

    try:
        if presence_chat.enabled():
            await presence_location.shared(db_pool, int(message.from_user.id), get_local_now(), on_way=on_way)
    except Exception as exc:
        logger.warning("[AUTO-ATT] lokatsiya suhbatga yozilmadi: %s", type(exc).__name__)


async def handle_location(message: Any, *, edited: bool) -> None:
    from src.database_pool import db_pool
    from src.services.core.attendance import auto_presence

    chat = getattr(message, "chat", None)
    loc = getattr(message, "location", None)
    if loc is None or message.from_user is None:
        return
    if getattr(chat, "type", "") != "private":
        await _hint_private_location(message, chat, edited=edited)
        return
    reason = location_rejection(message, loc, edited=edited)
    if reason:
        logger.warning("[AUTO-ATT] lokatsiya rad etildi: %s", reason)
        if not edited:
            await message.answer(rejection_text(reason))
        return
    try:
        allow_check_in = True
        if face_verify.required():
            emp = await repo.employee_by_telegram(db_pool, str(message.from_user.id))
            if emp is not None:
                allow_check_in = await face_verify.recently_verified(db_pool, int(emp["id"]))
        result = await auto_presence.on_location(
            db_pool, int(message.from_user.id), float(loc.latitude), float(loc.longitude),
            getattr(loc, "horizontal_accuracy", None), allow_check_in=allow_check_in,
        )
    except Exception as exc:
        logger.warning("[AUTO-ATT] lokatsiya ishlanmadi: %s", type(exc).__name__)
        return
    if result == "face_required":
        if not edited:
            await message.answer(_LABELS[result])
    elif result:
        await message.answer(_LABELS[result])
    elif not edited:
        # Jonli lokatsiyaning birinchi xabari ham sababini aytadi, aks holda xodim jim qoladi.
        live = bool(getattr(loc, "live_period", None))
        try:
            status = await auto_presence.location_status(
                db_pool, int(message.from_user.id), float(loc.latitude), float(loc.longitude),
                getattr(loc, "horizontal_accuracy", None))
        except Exception as exc:
            logger.warning("[AUTO-ATT] lokatsiya sababi aniqlanmadi: %s", type(exc).__name__)
            status = "failed"
        if status in ("outside", "unsure"):
            await _note_location_answer(message, on_way=live and status == "outside")
        if status == "failed":
            await message.answer(_STATUS_FAILED)
        elif live and status == "outside":
            await message.answer(_LIVE_OUTSIDE)
        elif status in _WHY_NOT:
            await message.answer(_WHY_NOT[status])
        elif not live:
            await message.answer(_HOWTO, parse_mode="HTML")


async def handle_keldim(message: Any) -> None:
    """/keldim — joylashuv tugmasi; yuz tasdigʻi yoqilgan boʻlsa avval yuz tekshiriladi."""
    from src.database_pool import db_pool

    if getattr(message.chat, "type", "") != "private" or message.from_user is None:
        return
    if face_verify.required():
        emp = await repo.employee_by_telegram(db_pool, str(message.from_user.id))
        if emp is not None:
            employee_id = int(emp["id"])
            if not await face_verify.is_enrolled(db_pool, employee_id):
                await message.answer(_FACE_MSGS["not_enrolled"])
                return
            if not await face_verify.recently_verified(db_pool, employee_id):
                await face_verify.start_verify(db_pool, employee_id)
                await message.answer(_FACE_MSGS["verify_start"])
                return
    await message.answer(_KELDIM_PROMPT, reply_markup=_location_keyboard())


def register_attendance_handlers(dp: Any) -> None:
    from aiogram import F

    @dp.message(F.location)
    async def _location(message: Any) -> None:
        await handle_location(message, edited=False)

    @dp.edited_message(F.location)
    async def _live_update(message: Any) -> None:
        await handle_location(message, edited=True)

    @dp.message(F.text.regexp(r"(?i)^/keldim"))
    async def _keldim(message: Any) -> None:
        await handle_keldim(message)

    @dp.message(F.text.regexp(r"(?i)^/yuz_reset"))
    async def _face_reset(message: Any) -> None:
        await handle_face_reset(message)

    @dp.message(F.text.regexp(r"(?i)^/yuz(?!\w)"))
    async def _face_enroll(message: Any) -> None:
        await handle_face_enroll(message)

    @dp.message(F.photo)
    async def _face_photo(message: Any) -> Any:
        return await handle_photo(message)

    @dp.message(F.text.regexp(r"(?i)^/ulanish"))
    async def _link(message: Any) -> None:
        await handle_link(message)

    @dp.message(F.text.regexp(r"(?i)^/davomat"))
    async def _report(message: Any) -> None:
        await handle_report(message)

    @dp.callback_query(F.data.startswith("att_link:"))
    async def _decision(callback: Any) -> None:
        await handle_link_decision(callback)
