"""Kanal posti -> egasiga reja -> 5 daqiqadan keyin userbotdan forward."""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from src.context import app_ctx
from src.services.core.tarqatish.mavzu import MATN_LIMIT, mavzu_tekshir
from src.services.core.tarqatish.reja import (
    KANALLAR,
    KUTISH_DAQIQA,
    kalit,
    karta,
    qoidalar,
    reja,
    turi,
)
from src.services.core.tarqatish.yuborish import hisobot, tolqin
from src.settings import settings
from src.time_utils import get_local_now

logger = logging.getLogger("Tarqatish")

ALBOM_KUTISH_SEK = 5.0
_lock = asyncio.Lock()
_ishlayotgan: set[str] = set()
_toxtat: set[str] = set()
FAOL_KALIT = "tarqatish:faol"  # oxirgi postlar: restartdan keyin tiklash uchun
TIKLASH_SEK = 60
_vazifalar: set[asyncio.Task] = set()


def _db() -> Any:
    return app_ctx.msg_controller.db if app_ctx.msg_controller else None


def _klaviatura(tugmalar: list) -> Any:
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=t, callback_data=d) for t, d in qator] for qator in tugmalar
    ])


async def _egasiga(text: str, tugmalar: list | None = None) -> None:
    head = app_ctx.aiogram_bot_head
    if head is None:
        logger.error("[TARQATISH] @jonairobot ishlamayapti, xabar yuborilmadi")
        return
    await head.bot.send_message(
        settings.OWNER_ID, text,
        reply_markup=_klaviatura(tugmalar) if tugmalar else None,
    )


async def kanal_post_handler(event: Any) -> None:
    """Yangi kanal posti: turini aniqlab, egasiga reja yuboradi. KUTISH_DAQIQA dan keyin oʻzi tarqatadi."""
    db = _db()
    if not db:
        logger.warning("[TARQATISH] DB yoʻq, post oʻtkazib yuborildi: %s", event.id)
        return
    kanal, messages = int(event.chat_id), [event.message]
    guruh_id = event.message.grouped_id
    if guruh_id:
        await asyncio.sleep(ALBOM_KUTISH_SEK)
        yaqin = await event.client.get_messages(kanal, ids=list(range(event.id - 9, event.id + 10)))
        messages = [m for m in yaqin if m and m.grouped_id == guruh_id] or messages
    ids = sorted(m.id for m in messages)
    key = kalit(kanal, ids[0])
    async with _lock:
        if await db.get_state(key):
            return
        tur = turi(kanal, messages)
        matn = "\n".join(m.message for m in messages if m.message)[:MATN_LIMIT]
        holat = {"kanal": kanal, "ids": ids, "tur": tur, "status": "kutmoqda", "matn": matn}
        await db.set_state(key, holat)
        faol = await db.get_state(FAOL_KALIT) or []
        await db.set_state(FAOL_KALIT, [*faol, [kanal, ids[0]]][-10:])
    holat = await _mavzu(key, holat)
    await _egasiga(*_karta(kanal, ids[0], holat))
    _fonda(_avto(kanal, ids[0]))


async def _mavzu(key: str, holat: dict) -> dict:
    """Mavzu hukmini bir marta oladi va saqlaydi (yuboriladigan turlar uchun)."""
    if "mos" in holat or not reja(holat["tur"], qoidalar()):
        return holat
    mos, sabab = await mavzu_tekshir(holat.get("matn", ""))
    async with _lock:
        holat = {**(await _db().get_state(key) or holat), "mos": mos, "sabab_mavzu": sabab}
        await _db().set_state(key, holat)
    return holat


def _karta(kanal: int, msg_id: int, holat: dict) -> tuple[str, list]:
    rad = None if holat.get("mos", True) else holat.get("sabab_mavzu", "")
    return karta(kanal, msg_id, holat["tur"], qoidalar(), rad)


def _fonda(coro: Any) -> None:
    task = asyncio.create_task(coro)
    _vazifalar.add(task)
    task.add_done_callback(_vazifalar.discard)


async def _avto(kanal: int, msg_id: int) -> None:
    """Kutish oynasidan keyin, toʻxtatilmagan boʻlsa, oʻzi tarqatadi."""
    await asyncio.sleep(KUTISH_DAQIQA * 60)
    holat = await _db().get_state(kalit(kanal, msg_id))
    if not holat or holat["status"] != "kutmoqda" or not reja(holat["tur"], qoidalar()):
        return
    if not await app_ctx.client.get_messages(kanal, ids=msg_id):
        await _db().set_state(kalit(kanal, msg_id), {**holat, "status": "bekor"})
        return  # post kanaldan oʻchirilgan
    eski = "mos" in holat
    holat = await _mavzu(kalit(kanal, msg_id), holat)
    if not holat.get("mos"):
        if not eski:  # hukm hozir chiqdi (restart yoki tur almashgan): egasiga aytiladi
            await _egasiga(*_karta(kanal, msg_id, holat))
        return
    javob, _ = await amal("ok", kanal, msg_id)
    if not javob.startswith("Boshlandi"):
        await _egasiga(f"https://t.me/{KANALLAR[kanal]}/{msg_id}\n{javob}")


async def _tiklash() -> None:
    """Restartdan keyin: kutayotgan post taymeri va uzilgan toʻlqin davom etadi."""
    await asyncio.sleep(TIKLASH_SEK)  # DB va userbot ulanib olsin
    db = _db()
    for kanal, msg_id in (await db.get_state(FAOL_KALIT) or []) if db else []:
        holat = await db.get_state(kalit(kanal, msg_id))
        if holat and holat["status"] == "kutmoqda":
            _fonda(_avto(kanal, msg_id))
        elif holat and holat["status"] == "yuborilmoqda":
            await amal("ok", kanal, msg_id)


async def _yurgiz(key: str, holat: dict) -> None:
    db = _db()
    try:
        guruhlar = reja(holat["tur"], qoidalar())

        async def saqla(h: dict) -> None:
            await db.set_state(key, h)

        await tolqin(
            app_ctx.client, holat, guruhlar, saqla, toxtatildi=lambda: key in _toxtat
        )
        if "yuborildi" not in holat.get("natija", {}).values() and holat["status"] == "tugadi":
            # Hammasida avvaldan bor edi: bugungi limit boʻsh qoladi.
            await db.set_state(f"tarqatish:kun:{get_local_now().date().isoformat()}", "")
        await _egasiga(hisobot(holat, guruhlar))
    except Exception as exc:
        logger.exception("[TARQATISH] Toʻlqin yiqildi")
        await _egasiga(f"Tarqatish toʻxtadi: {type(exc).__name__}. Tasdiq tugmasini qayta bosing.")
    finally:
        _ishlayotgan.discard(key)
        _toxtat.discard(key)


async def amal(action: str, kanal: int, msg_id: int) -> tuple[str, tuple | None]:
    """Tugma bosildi. Qaytaradi: (qisqa javob, yangilangan karta yoki None)."""
    db = _db()
    if not db:
        return "DB ulanmagan", None
    key = kalit(kanal, msg_id)
    async with _lock:
        holat = await db.get_state(key)
        if not holat:
            return "Post topilmadi", None
        if key in _ishlayotgan:
            if action == "no":
                _toxtat.add(key)
                return "Toʻxtatilyapti, yuborilganlari qoladi", None
            return "Tarqatilmoqda, kuting", None
        status = holat["status"]
        if status in ("tugadi", "bekor"):
            return "Bu post yopilgan", None
        if action == "no":
            await db.set_state(key, {**holat, "status": "bekor"})
            return "Bekor qilindi", None
        if action != "ok":
            if status != "kutmoqda":
                return "Tarqatish boshlangan, faqat davom ettirish mumkin", None
            await db.set_state(key, {**holat, "tur": action})
            return f"Turi: {action}", _karta(kanal, msg_id, {**holat, "tur": action})
        if not reja(holat["tur"], qoidalar()):
            return "Bu turda guruh yoʻq", None
        kun_key = f"tarqatish:kun:{get_local_now().date().isoformat()}"
        band = await db.get_state(kun_key)
        if band and band != key:
            return "Bugun bitta toʻlqin boʻldi. Ertaga bosing.", None
        holat["status"] = "yuborilmoqda"
        await db.set_state(kun_key, key)
        await db.set_state(key, holat)
        _ishlayotgan.add(key)
    _fonda(_yurgiz(key, holat))
    return "Boshlandi, tugagach hisobot yuboraman", None


def register_tarqatish_callbacks(dispatcher: Any, *, owner_id: int) -> None:
    from aiogram import F

    _fonda(_tiklash())

    @dispatcher.callback_query(F.data.startswith("tarq:"))
    async def _tarqatish_tugmasi(callback: Any) -> None:
        if callback.from_user.id != owner_id:
            await callback.answer("Faqat egasi tasdiqlaydi", show_alert=True)
            return
        _, action, kanal, msg_id = callback.data.split(":")
        javob, yangi = await amal(action, int(kanal), int(msg_id))
        await callback.answer(javob, show_alert=yangi is None)
        if yangi:
            await callback.message.edit_text(yangi[0], reply_markup=_klaviatura(yangi[1]))
