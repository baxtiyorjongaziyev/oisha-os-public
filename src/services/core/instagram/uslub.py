"""One checklist per reader, only after Instagram confirms the follow."""

from __future__ import annotations

import asyncio
import re
from datetime import datetime, timezone

import requests

from src.services.core.instagram import follow_gate_store as store
from src.services.core.instagram.graph_version import graph_base

START = datetime(2026, 12, 18, 11, 31, tzinfo=timezone.utc)
CHECKLIST = """Vaʼda qilgan beshta savolim. Instagram sahifangiz, qadoq va reklamangizni yonma-yon qoʻyib koʻring.

1. Logotipni berkitsangiz, uchalasida ham sizni eslatadigan qaysi detal qoladi?
2. Bir xil asosiy ranglarni koʻryapsizmi?
3. Sarlavhalarda bir xil shrift ishlatilganmi?
4. Suratlarni yonma-yon qoʻysangiz, yorugʻligi va ranglari bir-biriga mosmi?
5. Yangi mahsulot chiqarsangiz, uni avvalgilari bilan bogʻlab turadigan qaysi belgini saqlaysiz?

Endi eng koʻp farq qilgan bitta joyni tanlang. Masalan, qadoqdagi naqshni keyingi postingizda ham ishlatib koʻring."""


def matches(text: str) -> bool:
    return bool(re.fullmatch(r"[^\w@#]*(?:uslub|услуб)[^\w@#]*", text or "", re.IGNORECASE))


def _creation_time(comment_id, token):
    if not str(comment_id).isdecimal():
        return None
    try:
        response = requests.get(
            f"{graph_base()}/{comment_id}", params={"fields": "timestamp"},
            headers={"Authorization": f"Bearer {token}"}, timeout=10,
        )
        if response.ok:
            return response.json().get("timestamp")
    except (requests.RequestException, ValueError):
        return None
    return None


FOLLOW = (
    "5 ta savolni olish uchun @baxtiyorjongaziyev sahifasiga obuna boʻling. "
    "Keyin shu xabarga «Obuna boʻldim» deb javob yozing. Obunani tekshirib, savollarni yuboraman."
)
UNKNOWN = (
    "Hozircha obunangizni tekshira olmadim. @baxtiyorjongaziyev sahifasiga obuna "
    "boʻlgan boʻlsangiz, shu yerga «USLUB» deb yozing. Obunani qayta tekshiraman."
)


def _reply(text: str) -> bool:
    words = re.sub(r"[ʼʻ‘’'\x60]", "", (text or "").casefold())
    return matches(text) or " ".join(re.findall(r"\w+", words)) in {
        "obuna boldim", "обуна бўлдим", "обуна булдим", "tayyor", "тайёр",
    }


async def deliver(comment_id, user_id, timestamp, token, post, check):
    if not comment_id or not user_id or not token:
        return "held"
    if timestamp is None:
        timestamp = await asyncio.to_thread(_creation_time, comment_id, token)
    from src.services.core.instagram.comment_ai import is_recent, parse_time
    if not is_recent(timestamp) or parse_time(timestamp) < START:
        return "held"
    key = f"uslub:v1:{user_id}"
    attempt_key = f"uslub:attempt:{comment_id}"
    if not await asyncio.to_thread(store.claim_checklist, key, attempt_key):
        return "held"
    follows = await asyncio.to_thread(check, user_id, token)
    prompted = follows is not True
    message = CHECKLIST if not prompted else FOLLOW if follows is False else UNKNOWN
    sent = await asyncio.to_thread(post, {"comment_id": comment_id}, {"text": message}, token, "uslub")
    if sent and prompted:
        # Namespace the pending request so an existing lead dialogue stays intact.
        await asyncio.to_thread(store.set_session, key, 0, "uslub_wait", {"cid": comment_id}, restart=True)
    elif sent:
        await asyncio.to_thread(store.clear_session, key)
    await asyncio.to_thread(store.finish_checklist, key, attempt_key, sent, prompted=prompted)
    return "sent" if sent else "failed"


async def confirm(user_id, text, token, check, send):
    if not user_id or not token or not _reply(text):
        return False
    key = f"uslub:v1:{user_id}"
    pending = await asyncio.to_thread(store.get_session, key)
    if not pending or pending["state"] != "uslub_wait":
        return False
    follows = await asyncio.to_thread(check, user_id, token)
    if follows is not True:
        await send(user_id, {"text": FOLLOW if follows is False else UNKNOWN}, token, "uslub check")
        return True
    attempt = f"uslub:confirmed:{pending['data']['cid']}"
    if await asyncio.to_thread(store.claim_checklist, key, attempt, confirmation=True):
        sent = await send(user_id, {"text": CHECKLIST}, token, "uslub confirmed")
        await asyncio.to_thread(store.finish_checklist, key, attempt, sent)
        if sent:
            await asyncio.to_thread(store.clear_session, key)
    return True
