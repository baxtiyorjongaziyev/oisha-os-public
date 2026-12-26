"""Matnni holat GIFʼi bilan bitta xabarda yuborish (Bot API ``sendAnimation``, @jonairobot)."""
from __future__ import annotations

import asyncio
import hashlib
import html
import json
import logging
import os
import re
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, Optional

import httpx

from src.services.core.oisha_mood.store import (
    MOODS, PUBLIC_COOLDOWN_SECONDS, PUBLIC_DAILY_LIMIT, PUBLIC_MOODS, MoodStore,
)

logger = logging.getLogger("OishaMood")

GIF_DIR = Path(__file__).resolve().parent / "gif"
CAPTION_LIMIT = 1024
_TAG_RE = re.compile(r"<[^>]+>")

Api = Callable[[Dict[str, Any], Optional[bytes]], Awaitable[Dict[str, Any]]]


class MoodDeliveryUnknown(RuntimeError):
    """Soʻrov ketdi, javob kelmadi: xabar yetgan boʻlishi mumkin, shuning uchun qayta yuborilmaydi."""


def enabled() -> bool:
    return (os.getenv("OISHA_MOOD_GIF") or "1").strip() != "0"


def allowed_chats() -> frozenset[int]:
    """Egasi, ichki guruhlar va faol xodimlar. Oʻzicha ketadigan GIF faqat shularga boradi."""
    from src.services.core.jamoa_ritm.config import load_config
    from src.services.core.team_pulse import internal_group_ids
    from src.services.core.telegram_mcp.policy import team_chats
    from src.settings import settings

    chats = set(internal_group_ids()) | {item for item in team_chats() if isinstance(item, int)}
    chats |= {int(settings.OWNER_ID or 0), int(load_config().group_id or 0),
              int(getattr(settings, "CRM_SALES_REPORT_GROUP_ID", None) or 0)}
    return frozenset(chats - {0})


def fits_caption(text: str) -> bool:
    """Telegram chegarasi UTF-16 birliklarida va teglarsiz sanaladi."""
    plain = html.unescape(_TAG_RE.sub("", text))
    return len(plain.encode("utf-16-le")) // 2 <= CAPTION_LIMIT


async def _bot_api(payload: Dict[str, Any], media: Optional[bytes]) -> Dict[str, Any]:
    from src.settings import settings

    url = f"https://api.telegram.org/bot{settings.BOT_TOKEN.get_secret_value()}/sendAnimation"
    async with httpx.AsyncClient(timeout=30.0) as client:
        if media is None:
            response = await client.post(url, json=payload)
        else:
            form = {k: v if isinstance(v, str) else json.dumps(v) for k, v in payload.items()}
            files = {"animation": ("oisha.mp4", media, "video/mp4")}
            response = await client.post(url, data=form, files=files)
    return response.json()


async def _deliver(mood: str, gif: str, payload: Dict[str, Any], store: MoodStore, api: Api) -> bool:
    """Oisha avatarining GIFʼi (file_id, keyin fayl). Qidiruv yoqilgan boʻlsa avval topilgani. False — hech narsa ketmadi."""
    from src.services.core.oisha_mood.finder import enabled as search_enabled

    found = await asyncio.to_thread(store.take_found, mood) if gif == mood and search_enabled() else None
    if found:
        data = await api(payload, found)
        if data.get("ok"):
            return True
        logger.warning("[MOOD] Topilgan GIF qabul qilinmadi: %s", data.get("description"))
    media = await asyncio.to_thread((GIF_DIR / f"{gif}.mp4").read_bytes)
    digest = hashlib.sha256(media).hexdigest()
    cached = await asyncio.to_thread(store.file_id, gif, digest)
    if cached:
        data = await api({**payload, "animation": cached}, None)
        if data.get("ok"):
            return True
        await asyncio.to_thread(store.forget_file, gif)
    data = await api(payload, media)
    if not data.get("ok"):
        logger.warning("[MOOD] Telegram GIFʼni qabul qilmadi: %s", data.get("description"))
        return False
    file_id = ((data.get("result") or {}).get("animation") or {}).get("file_id")
    if file_id:
        await asyncio.to_thread(store.save_file_id, gif, digest, str(file_id))
    return True


async def _reserve(store: MoodStore, chat: int, mood: str, asked: bool, sale: bool) -> tuple[bool, Optional[int]]:
    """(yuborish mumkinmi, band qilingan joy). Begona chatga faqat soʻralganda va ichki ishsiz holat ketadi."""
    if chat not in await asyncio.to_thread(allowed_chats):
        if not asked or mood not in PUBLIC_MOODS:
            return False, None
        slot = await asyncio.to_thread(
            store.reserve, chat, cooldown=PUBLIC_COOLDOWN_SECONDS, limit=PUBLIC_DAILY_LIMIT)
        return slot is not None, slot
    if asked:
        return True, None
    from src.time_utils import is_quiet_hours

    if is_quiet_hours():
        return False, None
    if sale:
        return True, None
    slot = await asyncio.to_thread(store.reserve, chat)
    return slot is not None, slot


async def send_with_mood(
    mood: str,
    chat_id: Any,
    text: str,
    *,
    parse_mode: Optional[str] = "HTML",
    reply_to: Optional[int] = None,
    thread_id: Optional[int] = None,
    event: bool = True,
    asked: bool = False,
    sale: bool = False,
    business_connection_id: str = "",
    store: Optional[MoodStore] = None,
    api: Optional[Api] = None,
) -> bool:
    """``text`` ni GIF izohi qilib yuboradi. False — GIF ketmadi, chaqiruvchi matnni odatdagidek yuborsin.

    ``event`` — holat tarixga yoziladi (GIF ketmasa ham). ``asked`` — odam oʻzi soʻradi:
    tun chegarasi qoʻllanmaydi, begona (mijoz) chatga ham ketadi. ``sale`` — sotuv tabrigi: xursand,
    tabrik va qarsak navbat bilan, har sotuvga ketadi (3 soatlik chegarasiz). Yetgan-yetmagani nomaʼlum boʻlsa
    ``MoodDeliveryUnknown`` chiqadi (oddiy sendMessage taymauti kabi).
    """
    if mood not in MOODS or not enabled():
        return False
    store = store or MoodStore()
    slot: Optional[int] = None
    try:
        if event:
            await asyncio.to_thread(store.record, mood)
        chat = int(chat_id)
        if not fits_caption(text):
            return False
        allowed, slot = await _reserve(store, chat, mood, asked, sale)
        if not allowed:
            return False
        payload: Dict[str, Any] = {"chat_id": chat, "caption": text}
        if parse_mode:
            payload["parse_mode"] = parse_mode
        if thread_id:
            payload["message_thread_id"] = int(thread_id)
        if business_connection_id:
            payload["business_connection_id"] = business_connection_id
        if reply_to:
            payload["reply_parameters"] = {"message_id": int(reply_to), "allow_sending_without_reply": True}
        gif = await asyncio.to_thread(store.next_sale_gif) if sale else mood
        delivered = await _deliver(mood, gif, payload, store, api or _bot_api)
    except (httpx.ConnectError, httpx.ConnectTimeout):
        delivered = False
    except httpx.HTTPError as exc:
        # Xato matnida token boʻlishi mumkin: faqat turi koʻrsatiladi.
        raise MoodDeliveryUnknown(type(exc).__name__) from None
    except Exception as exc:
        logger.error("[MOOD] GIF yuborilmadi: %s", type(exc).__name__)
        delivered = False
    if not delivered:
        await _release(store, slot)
    return delivered


async def _release(store: MoodStore, slot: Optional[int]) -> None:
    try:
        await asyncio.to_thread(store.release, slot)
    except Exception:
        logger.debug("[MOOD] Band qilingan joy boʻshatilmadi.", exc_info=True)
