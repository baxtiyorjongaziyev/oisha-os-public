#!/usr/bin/env python3
"""Direct javobi yoʻlini haqiqiy amoCRM maʼlumotida mashq qilish: faqat oʻqiladi, xabar ham, oʻzgarish ham yoʻq.

«Неразобранное»da turgan Instagram suhbatlariga mijoz hozir yozgandek qaraladi: xabar saqlanadimi (vaqtinchalik
bazaga), bitimi topiladimi, soʻrovi koʻrinadimi. Model chaqirilmaydi. Repo ochiq: chiqishda faqat sonlar.
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

import requests

from scripts.prod.instagram_webhook_probe import _env, crm_key

_TRY = 10


class Reader:
    """amoCRM kaliti. Faqat oʻqiydi va yangilamaydi: yangilansa, asosiy servisning kaliti bekor boʻladi."""

    def __init__(self, base_url: str, key: str) -> None:
        self.base_url, self._key = base_url, key

    def refresh_token(self) -> bool:
        return False

    async def _request_with_auth(self, send, url: str, **kwargs):
        if send is not requests.get:
            raise PermissionError("read only")
        return await asyncio.to_thread(send, url, headers={"Authorization": f"Bearer {self._key}"}, **kwargs)


async def rehearse(crm, folder) -> str:
    from src.services.core.instagram import crm_deal, direct_intake

    direct_intake.sees_replies = True  # obunani instagram_webhook_probe alohida koʻrsatadi (crm_events)
    try:
        await crm_deal.setup(crm)
        ready = "yes"
    except LookupError as exc:
        ready = str(exc).removeprefix("amoCRM: ")
    chats = sorted([row async for row in direct_intake._rows(crm)], key=lambda row: row.created, reverse=True)
    steps = Counter([await _walk(row, crm, folder) for row in chats[:_TRY]])
    return " ".join([f"ready={ready} waiting={len(chats)} tried={len(chats[:_TRY])}",
                     *(f"{step}={count}" for step, count in sorted(steps.items()))])


async def _walk(row, crm, folder) -> str:
    """Suhbat qayergacha yetadi. ok: javob yuborsa boʻladi."""
    from src.services.core.chat_manager import store
    from src.services.core.instagram import crm_deal, crm_inbox

    if store._db_path().parent != Path(folder):  # haqiqiy bazaga tushsa, Oisha shu mijozlarga javob yuborardi
        raise RuntimeError("temporary database expected")
    crm_inbox.record({"message": {"add": [{
        "id": f"mashq-{row.lead}", "chat_id": row.chat, "contact_id": str(row.contact), "origin": "instagram_business",
        "author": {"type": "external"}, "text": "oisha sinov", "entity_type": "lead", "entity_id": str(row.lead),
        "created_at": str(int(time.time()) - 60)}]}})
    talks = crm_inbox.waiting(time.time(), pause=0, human_wait=0, window=3600)
    talk = next((talk for talk in talks if talk.chat == row.chat), None)
    if not talk:
        return "not_stored"
    try:
        lead = await crm_deal.find(talk, crm)
    except (crm_deal.NoDeal, crm_deal.Person, crm_deal.Quiet) as exc:
        return type(exc).__name__
    return "ok" if await crm_deal.request_of(lead["id"], crm) else "no_request"


def main() -> int:
    from dotenv import load_dotenv

    load_dotenv(override=True)
    from src.services.core.instagram.direct_intake import DirectCRM

    reader = Reader(f"https://{_env('AMOCRM_SUBDOMAIN') or 'jonbranding'}.amocrm.ru", crm_key())
    with tempfile.TemporaryDirectory() as folder:
        os.environ.update(OISHA_CHAT_DB_PATH=f"{folder}/chat.db", INSTAGRAM_CRM_REPLY="test")
        try:
            print("crm_rehearsal:", asyncio.run(rehearse(DirectCRM(reader, max_retries=1), folder)))
        except Exception as exc:  # noqa: BLE001 - xato matnida maʼlumot boʻlishi mumkin
            print("crm_rehearsal: error", type(exc).__name__)
    return 0


if __name__ == "__main__":
    sys.exit(main())
