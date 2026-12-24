"""Egasi soʻraganda Oisha boti nomidan jamoa guruhiga bitta xabar yuboradi.

Faqat TARGETS dagi boʻlimlarga yozadi. Repo ochiq: matn GitHub jurnaliga chiqmasligi uchun
hodisa faylidan oʻqiladi, chiqishda faqat xabar raqami yoki xato turi boʻladi.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

from src.private_identity import real_id
from src.services.core.name_checks.tekshiruv_group import GENERAL_TOPIC_ID, TEKSHIRUV_GROUP_ID

FINANCE_GROUP_ID, FINANCE_EXPENSE_TOPIC_ID = real_id(-1009000001010), 4  # Moliya guruhi, Chiqim boʻlimi
TARGETS = {
    "umumiy-tekshiruv": (TEKSHIRUV_GROUP_ID, GENERAL_TOPIC_ID),
    "moliya-chiqim": (FINANCE_GROUP_ID, FINANCE_EXPENSE_TOPIC_ID),
}
MAX_LENGTH = 1500


def read_request(event_path: str) -> tuple[str, str]:
    inputs = json.loads(Path(event_path).read_text(encoding="utf-8")).get("inputs") or {}
    target, text = str(inputs.get("target") or ""), str(inputs.get("text") or "").strip()
    if target not in TARGETS:
        raise ValueError("bunday boʻlim roʻyxatda yoʻq")
    if not 0 < len(text) <= MAX_LENGTH:
        raise ValueError(f"matn 1–{MAX_LENGTH} belgi boʻlishi kerak")
    return target, text


async def send(target: str, text: str, client) -> int:
    chat_id, topic_id = TARGETS[target]
    result = await client.call("sendMessage", {
        "chat_id": chat_id, "message_thread_id": topic_id, "text": text,
        "link_preview_options": {"is_disabled": True},
    })
    return int(result["message_id"])


def main() -> int:
    from dotenv import load_dotenv

    from src.services.core.telegram.ai_features.bot_api_client import TelegramBotAPI10Client

    load_dotenv(override=True)
    try:
        target, text = read_request(os.environ["GITHUB_EVENT_PATH"])
    except ValueError as exc:
        print(f"yuborilmadi: {exc}")
        return 2
    try:
        message_id = asyncio.run(send(target, text, TelegramBotAPI10Client(os.environ["BOT_TOKEN"])))
    except Exception as exc:
        # Xato matnida kalit yoki xabar boʻlishi mumkin: faqat turi yoziladi, qayta yuborilmaydi.
        print(f"yuborilmadi: {type(exc).__name__} {getattr(exc, 'error_code', '') or ''}".strip())
        return 1
    print(f"yuborildi: {target} message_id={message_id}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
