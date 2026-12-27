"""Owner-only commands for the isolated server workspace."""
from __future__ import annotations

import logging
import re
import time
from collections import deque

from src.services.core.dispatcher import codex_mobile

log = logging.getLogger(__name__)
COMMAND = r"(?is)^/codex(?:\s+(.*))?$"
HELP = (
    "Serverdagi Oisha nusxasi bilan ishlayman. Har topshiriq alohida suhbatda ochiladi.\n"
    "/codex loyiha holatini tekshir\n/codex status — holat\n/codex stop — toʻxtatish"
)


def _owner_dm(message, owner_id):
    sender = getattr(message, "from_user", None)
    chat = getattr(message, "chat", None)
    if not owner_id or not sender or not chat or sender.is_bot:
        return False
    if chat.type != "private" or sender.id != owner_id or chat.id != owner_id:
        return False
    return not any(getattr(message, key, None) for key in (
        "forward_origin", "forward_date", "sender_chat", "via_bot", "business_connection_id",
        "sender_business_bot", "edit_date", "is_automatic_forward", "is_from_offline",
    ))


async def _send(message, text):
    for i in range(0, min(len(text), 10500), 3500):
        await message.answer(
            text[i:i + 3500], parse_mode=None, disable_web_page_preview=True, protect_content=True,
        )
    if len(text) > 10500:
        await message.answer("Javobning davomini ChatGPT ichidagi Codex suhbatidan oching.")


class OwnerCommands:
    def __init__(self, owner_id):
        self.owner_id = owner_id
        self.active = None
        self.seen = deque(maxlen=128)

    async def handle(self, message):
        if not _owner_dm(message, self.owner_id):
            return
        match = re.fullmatch(COMMAND, message.text or "")
        if not match or message.message_id in self.seen:
            return
        self.seen.append(message.message_id)
        if not -30 <= time.time() - message.date.timestamp() <= 300:
            await _send(message, "Bu buyruq eskirgan. Hali kerak boʻlsa, qayta yuboring.")
            return
        text = (match[1] or "").strip()
        try:
            answer = await self._dispatch(message, text)
        except codex_mobile.REQUEST_ERRORS as error:
            log.warning("Codex mobile request unconfirmed (%s)", type(error).__name__)
            answer = "Natijani tasdiqlay olmadim. Takrorlashdan oldin Codex suhbatini tekshiring."
        await _send(message, answer)

    async def _dispatch(self, message, text):
        if not text:
            return HELP
        pending = self.active
        if pending and pending.uncertain and not await pending.running() and self.active is pending:
            self.active = None
        if text.lower() == "status":
            connected = await codex_mobile.relay_connected()
            relay = "ChatGPT Remote bilan aloqa bor." if connected else "ChatGPT Remote uzilgan."
            work = "Vazifa ishlayapti." if self.active else "Faol Telegram vazifasi yoʻq."
            return f"Codex ishlayapti. {relay} {work}"
        if text.lower() == "stop":
            if not self.active:
                return "Faol Telegram vazifasi yoʻq."
            if await self.active.stop():
                return "Toʻxtatish soʻrovi yuborildi."
            return "Vazifa hali boshlanmoqda. Birozdan keyin /codex stop buyrugʻini takrorlang."
        if self.active:
            return "Oldingi vazifa ishlayapti. Toʻxtatish uchun /codex stop yuboring."
        task = self.active = codex_mobile.Task()
        try:
            await _send(message, "Vazifani serverdagi Codex’ga uzatyapman.")
            return await task.run(text)
        finally:
            if not task.uncertain and self.active is task:
                self.active = None


def register_codex_handlers(dispatcher, owner_id):
    from aiogram import F

    commands = OwnerCommands(owner_id)

    @dispatcher.message(F.text.regexp(COMMAND))
    async def _codex(message):
        await commands.handle(message)
