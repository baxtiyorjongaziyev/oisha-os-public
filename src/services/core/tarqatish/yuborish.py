"""Tasdiqlangan postni guruhlarga forward qilish (mavjud userbot ulanishi orqali)."""
from __future__ import annotations

import asyncio
import hashlib
import logging
import random
from typing import Any

from telethon.errors import (
    FloodWaitError,
    PeerFloodError,
    RandomIdDuplicateError,
    SlowModeWaitError,
)
from telethon.tl.functions.messages import ForwardMessagesRequest

logger = logging.getLogger("Tarqatish")

PAUZA_SEK = (20.0, 45.0)
MAX_FLOOD_SEK = 300
TARIX_LIMIT = 200  # takrorni qidirish uchun guruhdagi oxirgi xabarlar
MIN_IZ = 40  # bundan qisqa matn boʻyicha takror aniqlanmaydi


def _random_id(kanal: int, msg_id: int, chat: int) -> int:
    """Doimiy random_id: qayta yuborilsa Telegram oʻzi rad etadi."""
    digest = hashlib.sha256(f"{kanal}:{msg_id}:{chat}".encode()).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


def _iz(matn: str) -> str:
    """Matnni solishtirish uchun: faqat harf va raqam."""
    return "".join(c for c in (matn or "").casefold() if c.isalnum())[:200]


async def _allaqachon_bor(client: Any, chat: int, kanal: int, ids: list[int], matn: str) -> bool:
    """Post guruhga avval (qoʻlda ham) yuborilganmi: forward belgisi yoki bir xil matn."""
    kanal_id = -kanal - 1_000_000_000_000
    async for m in client.iter_messages(chat, limit=TARIX_LIMIT):
        fwd = getattr(m, "fwd_from", None)
        if fwd and fwd.channel_post in ids and getattr(fwd.from_id, "channel_id", None) == kanal_id:
            return True
    iz = _iz(matn)
    if len(iz) < MIN_IZ:
        return False
    # Butun tarix boʻyicha qidiruv: eski tarqatma yoki qayta joylangan post.
    qidiruv = matn.strip().splitlines()[0][:60]
    async for m in client.iter_messages(chat, search=qidiruv, limit=20):
        if _iz(getattr(m, "message", None) or "") == iz:
            return True
    return False


async def _bitta(
    client: Any, kanal: int, ids: list[int], chat: int, topic: int | None, matn: str,
) -> str:
    """Bitta guruhga yuboradi: "yuborildi" yoki "avvaldan"."""
    if await _allaqachon_bor(client, chat, kanal, ids, matn):
        return "avvaldan"
    try:
        await client(ForwardMessagesRequest(
            from_peer=await client.get_input_entity(kanal),
            id=ids,
            to_peer=await client.get_input_entity(chat),
            top_msg_id=topic,
            random_id=[_random_id(kanal, i, chat) for i in ids],
        ))
    except RandomIdDuplicateError:
        return "avvaldan"
    return "yuborildi"


async def tolqin(
    client: Any, holat: dict, guruhlar: list, saqla: Any, *, sleep: Any = asyncio.sleep,
    toxtatildi: Any = lambda: False,
) -> dict:
    """Guruhlarga ketma-ket yuboradi. Har qadam saqlanadi, qayta chaqirilsa davom etadi.

    holat: {"kanal", "ids", "natija": {chat: holat}, "status"}; status "tugadi" yoki "toxtadi".
    """
    natija = holat.setdefault("natija", {})
    holat.pop("sabab", None)
    for chat, topic, nom in guruhlar:
        if natija.get(str(chat)) in ("yuborildi", "avvaldan"):
            continue
        if toxtatildi():
            holat.update(status="bekor", sabab="egasi toʻxtatdi")
            await saqla(holat)
            return holat
        for urinish in (1, 2):
            try:
                natija[str(chat)] = await _bitta(
                    client, holat["kanal"], holat["ids"], chat, topic, holat.get("matn", "")
                )
            except SlowModeWaitError as exc:
                natija[str(chat)] = f"xato: slow mode {exc.seconds}s"
            except FloodWaitError as exc:
                if urinish == 1 and exc.seconds <= MAX_FLOOD_SEK:
                    await sleep(exc.seconds + 5)
                    continue
                holat.update(status="toxtadi", sabab=f"FloodWait {exc.seconds}s")
            except PeerFloodError:
                holat.update(status="bekor", sabab="PeerFlood: Telegram chekladi, qayta yuborilmaydi")
            except Exception as exc:  # noqa: BLE001 - bitta guruh xatosi toʻlqinni toʻxtatmaydi
                logger.warning("[TARQATISH] %s: %s", nom, exc)
                natija[str(chat)] = f"xato: {type(exc).__name__}"
            break
        await saqla(holat)
        if holat.get("status") in ("toxtadi", "bekor"):
            return holat
        if natija.get(str(chat)) != "avvaldan":
            await sleep(random.uniform(*PAUZA_SEK))
    holat["status"] = "tugadi"
    await saqla(holat)
    return holat


def hisobot(holat: dict, guruhlar: list) -> str:
    natija = holat.get("natija", {})
    nomlar = {str(chat): nom for chat, _, nom in guruhlar}
    yuborildi = sum(v == "yuborildi" for v in natija.values())
    avvaldan = sum(v == "avvaldan" for v in natija.values())
    qatorlar = [f"Tarqatish: {yuborildi}/{len(guruhlar)} guruhga yuborildi, avvaldan bor: {avvaldan}."]
    qatorlar += [f"• {nomlar.get(c, c)}: {v}" for c, v in natija.items() if v.startswith("xato")]
    if holat.get("status") == "bekor":
        qatorlar.append(f"Toʻxtatildi ({holat.get('sabab')}).")
    if holat.get("status") == "toxtadi":
        qatorlar.append(f"Toʻxtadi ({holat.get('sabab')}). Keyinroq tasdiq tugmasini qayta bosing.")
    return "\n".join(qatorlar)
